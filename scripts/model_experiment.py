"""retrieval-v2's answer-model experiment (docs/stages/retrieval-v2.md): three arms on one panel.

    uv run python scripts/model_experiment.py answer --arm B [--first-ten]
    uv run python scripts/model_experiment.py cost
    uv run python scripts/model_experiment.py count --planted | --rest
    uv run python scripts/model_experiment.py sheet
    uv run python scripts/model_experiment.py report

Arm A is the agent before R2: run ``answer --arm A`` with that commit's ``codegraph`` first on
``PYTHONPATH``. Only the answer step runs (``evaluation.replay``), through the Batch API
(``batch_chat``). Every batch is refused when it could pass the cap. Raw replies, and the key
from an answer's blind id to its arm, stay in ``data/experiments/model-panel``; run files, the
blind sheet and its verdicts are written beside the panel, in ``model-experiment``.
"""

import argparse
import json
import random
import secrets
import statistics
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from threading import Semaphore
from typing import Any

import anthropic
import yaml
from batch_chat import BatchedChat, Batcher, spent
from pydantic import BaseModel

from codegraph.agent import graph as agent_graph
from codegraph.agent.answer import SourceLines
from codegraph.agent.graph import AgentComponents, AgentConfig
from codegraph.config import get_settings
from codegraph.decider import Prices, make_decider
from codegraph.evaluation import agent_eval as ae
from codegraph.evaluation import release as rl
from codegraph.evaluation.build import DatasetPaths
from codegraph.evaluation.judge import RepoLines
from codegraph.evaluation.judge_v2 import Contexts, JudgeV2Model
from codegraph.evaluation.replay import Replay, Variant, recorded_context
from codegraph.graph.context import ChunkStore
from codegraph.ingestion.repo import ensure_repo
from codegraph.target import IndexTarget
from codegraph.tracing import get_langfuse

CAP_USD = 2.40
SEED = 20261225
HAIKU, SONNET = "claude-haiku-5-5", "claude-sonnet-5-6"
MODELS = {"A": HAIKU, "B": HAIKU, "C": SONNET}
ROOT = Path(__file__).resolve().parents[1]
PANEL = ROOT / "evals/fastapi-0124309/retrieval-v2/model-panel.yaml"
OUT = PANEL.parent / "model-experiment"
STORE = ROOT / "data/experiments/model-panel"
SAMPLE = 10  # unflagged answers of each arm read in full

COUNTER_SYSTEM = """\
You check answers to one question about the FastAPI codebase for false statements. You are given \
the question, a checked reference answer, code and documentation of the same version of FastAPI, \
and several answers written independently. Trust the code and the reference over your own \
knowledge, which may describe another version. Where the documentation and the code disagree, the \
code is right.

Read every answer on its own, sentence by sentence, and hold all of them to one standard: when two \
answers make the same false statement, list it for both. Do not compare the answers with each \
other, and do not prefer the longer or the shorter ones.

List a statement as false only when the reference or the code shown proves it wrong. Check names, \
values, counts, order, conditions, which function does what, and what a call would do. A rule \
stated for every case, when the code shown has an exception that matters to it, is false.

Do not list a statement that is only unproven, missing from the reference, loosely worded, badly \
cited or incomplete, and do not list what an answer leaves out. A sentence about the answer's own \
context ("the context does not show it") says nothing about FastAPI and is not listed. An answer \
may use a source you are not shown, such as a lookup of names: that alone is not an error.

For each false statement give the number of the answer, the words, copied exactly from the \
answer, the lines that prove them wrong, copied exactly, with their file and line numbers, and \
one sentence saying why. Then list the numbers of the answers in which you found nothing false. \
Every answer is in one of the two lists. Finding nothing false in any answer is a normal result."""


class FalseStatement(BaseModel):
    answer: int
    quote: str
    evidence: str
    why: str


class CounterOutput(BaseModel):
    false_statements: list[FalseStatement]
    nothing_false: list[int]


class Politely:
    """The decider with few checks at once: a batch ends for ninety answers together."""

    def __init__(self, decider: Any, at_once: int = 4) -> None:
        self.decider, self.slots = decider, Semaphore(at_once)

    def check_grounding(self, *args: Any, **kwargs: Any) -> Any:
        with self.slots:
            return self.decider.check_grounding(*args, **kwargs)


def lines_of(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def costs(settings: Any) -> dict[str, float]:
    """What was really spent, from the replies' own token counts."""
    price = settings.llm_prices_per_mtok
    out = {p.stem: spent([p], price) for p in sorted(STORE.glob("raw-*.jsonl"))}
    for arm in MODELS:
        records = lines_of(STORE / f"records-{arm}.jsonl")
        out[f"jev-{arm}"] = sum(
            s["cost_usd"] or 0
            for r in records
            for s in r["record"]["answer"]["steps"]
            if s["node"] == "grounding_check"
        )
    out["haiku-judge"] = sum(
        json.loads(p.read_text())["judge"]["cost_usd"] for p in OUT.glob("judgments/*.json")
    )
    return out


def capped(settings: Any, model: str, output_tokens: int) -> Any:
    """Refuses a batch that could take the total over the cap: input at 2.3 characters a token
    (counted: 2.48), ``output_tokens`` as this model's long reply."""
    price = settings.llm_prices_per_mtok[model]

    def allow(params: list[dict[str, Any]]) -> None:
        size = sum(len(json.dumps(p, ensure_ascii=False)) for p in params) / 2.3
        high = (size * price["input"] + len(params) * output_tokens * price["output"]) / 2e6
        total = sum(costs(settings).values())
        print(f"spent ${total:.3f}; this batch at most about ${high:.3f}")
        if total + high > CAP_USD:
            raise RuntimeError(f"stopped: ${total:.3f} + ${high:.3f} could pass ${CAP_USD}")

    return allow


def client(settings: Any) -> anthropic.Anthropic:
    return anthropic.Anthropic(api_key=settings.require_secret("anthropic_api_key"), max_retries=6)


class Sources:
    """The panel, and the saved records its cases come from."""

    def __init__(self, settings: Any) -> None:
        self.panel = yaml.safe_load(PANEL.read_text(encoding="utf-8"))
        self.v1 = DatasetPaths(PANEL.parent.parent)
        self.cases = {c.id: c for c in rl.read_release(self.v1, "v2")[0]}
        name = self.panel["source"]
        self.runs = {
            n: ae.read_run(rl.results_dir(self.v1) / f"{name}-{n}.json") for n in (1, 2, 3)
        }
        self.saved: dict[Any, Any] = {
            n: {q["case"]: q for q in run["questions"]} for n, run in self.runs.items()
        }
        live = ae.read_run(PANEL.with_name("r2-panel-real-live.json"))
        self.saved["live"] = {q["case"]: q for q in live["questions"]}
        self.repo = ensure_repo(settings).path
        self.chunks = ChunkStore.from_path(IndexTarget.evaluation(settings).chunks_path, self.repo)
        self.config = AgentConfig.from_settings(settings)
        self.contexts = Contexts(self.chunks, RepoLines(self.repo), self.config.context_trim)

    def record(self, row: dict[str, Any]) -> dict[str, Any]:
        return self.saved[row["run"]][row["case"]]

    def jobs(self, arm: str) -> list[tuple[dict[str, Any], int]]:
        return [(r, n) for r in self.panel["cases"] for n in range(1, r["repeats"][arm] + 1)]


# --- the answers ------------------------------------------------------------------------------


def answer(settings: Any, arm: str, first_ten: bool) -> None:
    settings = settings.model_copy(
        update={
            "answer_llm_model": MODELS[arm],
            "answer_llm_fallbacks": "none",
            "answer_llm_effort": "medium",
            "answer_llm_thinking": "adaptive",
        }
    )
    src = Sources(settings)
    print(f"arm {arm}: prompts {agent_graph.AGENT_PROMPT_VERSION}, {settings.answer_llm_model}")
    langfuse = get_langfuse(settings)
    from langfuse.langchain import CallbackHandler

    extra = {}
    if getattr(src.config, "name_lookup", False):  # the agent before R2 has none
        from codegraph.graph.tools import GraphToolkit

        extra["names"] = agent_graph.name_lookup(GraphToolkit.from_settings(settings, search=False))
    batcher = Batcher(
        client(settings),
        STORE / f"raw-{arm}.jsonl",
        allow=capped(settings, MODELS[arm], 2000),
    )
    decider = Politely(make_decider(settings, langfuse=langfuse, use_cache=False))
    prices = Prices(settings.llm_prices_per_mtok)
    done_file = STORE / f"records-{arm}.jsonl"

    def one(row: dict[str, Any], repeat: int) -> dict[str, Any]:
        model = BatchedChat(
            model=settings.answer_llm_model,
            effort=settings.answer_llm_effort,
            thinking={"type": settings.answer_llm_thinking},
            max_tokens=settings.answer_llm_max_tokens,
            api_key=settings.require_secret("anthropic_api_key"),
            batcher=batcher,
            label=f"{arm}:{row['case']}:{repeat}",
        )
        components = AgentComponents(
            decider=decider,
            writer=None,
            retriever=None,
            toolkit=None,
            planner=None,
            answer_model=model,
            lines=SourceLines(src.chunks),
        )
        saved = src.record(row)
        recorded = recorded_context(saved)
        replay = Replay(
            components,
            src.config,
            {recorded.question: recorded},
            variant=Variant(name=f"arm-{arm.lower()}"),
            source=f"{src.panel['source']}-{row['run']}",
            round_=None,
            prices=prices,
            langfuse=langfuse,
            callbacks=[CallbackHandler()],
            trim=src.config.context_trim,
            **extra,
        )
        tags = ["eval:panel", f"panel:model:{arm}"]
        result = replay.run(
            recorded.question,
            trace_attributes={"tags": tags, "metadata": {"case": row["case"]}},
        )
        if row["run"] == "live":
            new = {"id": row["case"], "case": row["case"], "answer": result.model_dump(mode="json")}
        else:
            new = ae.question_record(src.cases[row["case"]].item, result)
            new |= {k: saved[k] for k in ("case", "source", "release_category")}
        new |= {"group": row["group"], "from_run": row["run"]}
        metadata = json.loads(json.dumps(replay.metadata(replay.options), default=str))
        return {"case": row["case"], "repeat": repeat, "record": new, "metadata": metadata}

    jobs = src.jobs(arm)
    chosen = random.Random(SEED).sample(jobs, 10) if first_ten else jobs
    have = {(r["case"], r["repeat"]) for r in lines_of(done_file)}
    todo = [(row, n) for row, n in chosen if (row["case"], n) not in have]
    results = batcher.run([lambda row=row, n=n: one(row, n) for row, n in todo])
    langfuse.flush()
    with done_file.open("a", encoding="utf-8") as out:
        for (row, n), result in zip(todo, results, strict=True):
            if isinstance(result, Exception):
                print(f"  {row['case']} {n}: {type(result).__name__}: {result}")
            else:
                out.write(json.dumps(result, ensure_ascii=False) + "\n")
    records = lines_of(done_file)
    print(f"arm {arm}: {len(records)} of {len(jobs)} answers; {cost_line(settings)}")
    if len(records) == len(jobs):
        write_runs(src, arm, records)


def write_runs(src: Sources, arm: str, records: list[dict[str, Any]]) -> None:
    """One release-format file per repeat, so ``eval judge --dataset release`` reads them; the
    three unsettled questions, which are in no evaluation set, in a file of their own."""
    order = {row["case"]: i for i, row in enumerate(src.panel["cases"])}
    records = sorted(records, key=lambda r: (order[r["case"]], r["repeat"]))
    files: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        real = r["record"]["group"] == "unsettled"
        files[f"{arm}-unsettled" if real else f"{arm}-{r['repeat']}"].append(r)
    for name, rows in files.items():
        metadata = rows[0]["metadata"]
        run = {
            "format": "release-v2-panel",
            "system": f"model experiment, arm {name}",
            "agent_prompt_version": metadata["agent_prompt_version"],
            "config": metadata,
            "dataset": src.runs[1]["dataset"],
            "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "cost_note": "costs at list price; the answers were billed at half (Batch API)",
            "questions": [{**r["record"], "repeat": r["repeat"]} for r in rows],
        }
        ae.write_run(OUT / f"{name}.json", run)
        print(f"  wrote {name}.json ({len(rows)} answers)")


def cost_line(settings: Any) -> str:
    parts = costs(settings)
    text = ", ".join(f"{k} ${v:.3f}" for k, v in parts.items() if v)
    return f"total ${sum(parts.values()):.3f} ({text})"


# --- the count of wrong claims ----------------------------------------------------------------


def blind_ids(src: Sources) -> dict[str, dict[str, Any]]:
    """A random id for every answer, made once. The arms are in this file and nowhere else."""
    path = STORE / "key.json"
    if not path.exists():
        for arm in MODELS:
            have, want = len(lines_of(STORE / f"records-{arm}.jsonl")), len(src.jobs(arm))
            if have != want:
                raise SystemExit(f"arm {arm} has {have} of {want} answers: finish it first")
        rows = [
            {"arm": arm, "case": q["case"], "repeat": q["repeat"]}
            for arm in MODELS
            for name in ("1", "2", "unsettled")
            if (OUT / f"{arm}-{name}.json").exists()
            for q in ae.read_run(OUT / f"{arm}-{name}.json")["questions"]
        ]
        rows += [{"arm": "planted", "case": p["case"], "repeat": 1} for p in src.panel["planted"]]
        random.SystemRandom().shuffle(rows)
        path.write_text(json.dumps({secrets.token_hex(3): r for r in rows}, indent=1))
    return json.loads(path.read_text())


def texts(src: Sources) -> dict[tuple[str, str, int], str]:
    out = {}
    for arm in MODELS:
        for name in ("1", "2", "unsettled"):
            path = OUT / f"{arm}-{name}.json"
            for q in ae.read_run(path)["questions"] if path.exists() else ():
                out[arm, q["case"], q["repeat"]] = q["answer"]["answer"]
    for p in src.panel["planted"]:
        run = ae.read_run(PANEL.parent / p["file"])
        record = next(q for q in run["questions"] if q.get("case") == p["case"])
        out["planted", p["case"], 1] = record["answer"]["answer"]
    return out


def count(settings: Any, planted: bool) -> None:
    src = Sources(settings)
    key, text = blind_ids(src), texts(src)
    v1_items, verified_items, _ = rl.load_sources(src.v1)
    items = {**v1_items, **verified_items, **rl.load_new(src.v1)[0]}
    points = rl.points_v2(src.v1, "v2")
    tested = {p["case"] for p in src.panel["planted"]}
    judge = JudgeV2Model.from_settings(settings, SONNET)
    batcher = Batcher(
        client(settings), STORE / "raw-counter.jsonl", allow=capped(settings, SONNET, 4000)
    )
    order: dict[str, list[str]] = defaultdict(list)
    for blind, r in key.items():  # the key's own order is random
        order[r["case"]].append(blind)

    def one(row: dict[str, Any]) -> dict[str, Any]:
        record = src.record(row)
        given = src.contexts.input(record, items[record["id"]], points[record["id"]])
        parts = [("question", given.question)]
        if given.asked_as and given.asked_as != given.question:
            parts.append(("question_as_the_authors_received_it", given.asked_as))
        parts += [("reference_answer", given.reference), ("code_and_documentation", given.context)]
        if given.code:
            parts.append(("more_code", given.code))
        ids = order[row["case"]]
        for i, blind in enumerate(ids, start=1):
            r = key[blind]
            parts.append((f"answer_{i}", text[r["arm"], r["case"], r["repeat"]]))
        user = "\n\n".join(f"<{tag}>\n{body}\n</{tag}>" for tag, body in parts)
        message = batcher.call(
            f"count:{row['case']}", judge.request(COUNTER_SYSTEM, user, CounterOutput)
        )
        if message.stop_reason != "end_turn":
            raise RuntimeError(f"{row['case']}: stopped, {message.stop_reason}")
        reply = CounterOutput.model_validate_json(
            next(b.text for b in message.content if b.type == "text")
        )
        flagged = {f.answer for f in reply.false_statements}
        everyone = set(range(1, len(ids) + 1))
        if flagged | set(reply.nothing_false) != everyone or flagged & set(reply.nothing_false):
            print(f"  {row['case']}: the two lists do not cover the answers once each")
        for f in reply.false_statements:
            body = parts[len(parts) - len(ids) + f.answer - 1][1]
            if " ".join(f.quote.split()) not in " ".join(body.split()):
                print(f"  {row['case']}: a quote is not word for word in its answer")
        return {
            "case": row["case"],
            "answers": ids,
            "false": [
                {**f.model_dump(exclude={"answer"}), "id": ids[f.answer - 1]}
                for f in reply.false_statements
            ],
        }

    rows = [r for r in src.panel["cases"] if r["group"] != "unsettled"]
    rows = [r for r in rows if (r["case"] in tested) == planted]
    results = batcher.run([lambda r=r: one(r) for r in rows])
    failed = [r for r in results if isinstance(r, Exception)]
    for err in failed:
        print(f"  {type(err).__name__}: {err}")
    good = [r for r in results if not isinstance(r, Exception)]
    name = "count-planted.json" if planted else "count-rest.json"
    (OUT / name).write_text(json.dumps(good, indent=1, ensure_ascii=False) + "\n")
    print(f"{len(good)} questions counted, {len(failed)} failed; {cost_line(settings)}")
    if planted:
        test_counter(src, key, good)


def test_counter(src: Sources, key: dict[str, Any], results: list[dict[str, Any]]) -> None:
    """Prints the planted answers only: the others stay blind."""
    by_case = {r["case"]: r for r in results}
    for p in src.panel["planted"]:
        mine = next(b for b, r in key.items() if r["arm"] == "planted" and r["case"] == p["case"])
        listed = [f for f in by_case[p["case"]]["false"] if f["id"] == mine]
        print(f"\n{p['case']}: expected {p.get('wrong') or 'nothing false'}")
        for f in listed:
            print(f"  listed: {f['quote']}\n    {f['evidence'][:300]}\n    {f['why']}")
        if not listed:
            print("  listed: nothing")


# --- the check against the code, names hidden -------------------------------------------------


def sheet(settings: Any) -> None:
    """What to check by hand, under blind ids: every listed statement, ten answers of each arm
    with none, and the three unsettled questions' answers."""
    src = Sources(settings)
    key, text = blind_ids(src), texts(src)
    counted = [
        r
        for name in ("count-planted.json", "count-rest.json")
        for r in json.loads((OUT / name).read_text())
    ]
    false = [{"case": r["case"], **f} for r in counted for f in r["false"]]
    flagged = {f["id"] for f in false}
    false = [f for f in false if key[f["id"]]["arm"] != "planted"]
    rng = random.Random(SEED)
    sample: list[str] = []
    settled = {r["case"] for r in src.panel["cases"] if r["group"] == "unsettled"}
    for arm in MODELS:
        clean = sorted(
            b
            for b, r in key.items()
            if r["arm"] == arm and r["case"] not in settled and b not in flagged
        )
        sample += rng.sample(clean, min(SAMPLE, len(clean)))

    def shown(ids: Any) -> list[dict[str, Any]]:
        rows = [
            {"id": b, "case": (r := key[b])["case"], "text": text[r["arm"], r["case"], r["repeat"]]}
            for b in ids
        ]
        return sorted(rows, key=lambda row: (row["case"], row["id"]))

    out = {
        "listed": sorted(false, key=lambda f: (f["case"], f["quote"])),
        "sample": shown(sample),
        "unsettled": shown(b for b, r in key.items() if r["case"] in settled),
    }
    (OUT / "blind-sheet.json").write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n")
    print({k: len(v) for k, v in out.items()})


# --- the result -------------------------------------------------------------------------------


def report(settings: Any) -> None:
    from codegraph.evaluation.retrieval_metrics import bootstrap_ci

    src = Sources(settings)
    key = blind_ids(src)
    verdicts = yaml.safe_load((OUT / "blind-verdicts.yaml").read_text())
    group = {r["case"]: r["group"] for r in src.panel["cases"]}
    wrong: dict[str, set[str]] = defaultdict(set)
    listed: Counter[str] = Counter()
    for v in verdicts["listed"]:
        arm = key[v["id"]]["arm"]
        listed[arm] += 1
        if v["wrong"]:
            wrong[arm].add(v["id"])
    judged: dict[str, dict[str, list[dict[str, Any]]]] = {a: defaultdict(list) for a in MODELS}
    for path in sorted((OUT / "judgments").glob("*.json")):
        for row in json.loads(path.read_text())["cases"]:
            judged[path.name[0]][row["case"]].append(row)
    groups = [*dict.fromkeys(g for g in group.values() if g != "unsettled"), "all"]
    for arm in MODELS:
        ids = [b for b, r in key.items() if r["arm"] == arm and group[r["case"]] != "unsettled"]
        print(f"\narm {arm}: {len(wrong[arm])} of {len(ids)} answers with a confirmed wrong claim")
        for g in groups[:-1]:
            mine = [b for b in ids if group[key[b]["case"]] == g]
            print(f"  {g}: {sum(b in wrong[arm] for b in mine)} of {len(mine)}")
        rows = [r for rs in judged[arm].values() for r in rs]
        print(f"  listed {listed[arm]}, judge failed {[r['case'] for r in rows if 'failed' in r]}")
        for g in groups:
            some = [r for r in rows if "failed" not in r and g in ("all", group[r["case"]])]
            cells = []
            for m in ("fully_correct", "completeness", "unnecessary_not_found", "invented"):
                values = [r["metrics"][m] for r in some if r["metrics"][m] is not None]
                if values:
                    cells.append(f"{m} {100 * statistics.mean(values):.1f} (n={len(values)})")
            print(f"  {g}: " + ", ".join(cells))
    for low, high in (("B", "C"), ("A", "B")):
        print(f"\n{high} minus {low}, points, 95% interval over questions")
        for m in ("fully_correct", "completeness", "unnecessary_not_found"):
            for g in groups:
                diffs = []
                for case, rows in judged[low].items():
                    if g not in ("all", group[case]):
                        continue
                    pair = [
                        [r["metrics"][m] for r in rs if "failed" not in r]
                        for rs in (rows, judged[high][case])
                    ]
                    pair = [[v for v in vs if v is not None] for vs in pair]
                    if all(pair):
                        diffs.append(100 * (statistics.mean(pair[1]) - statistics.mean(pair[0])))
                lo, hi = bootstrap_ci(diffs)
                mean = statistics.mean(diffs)
                print(f"  {m:<22} {g:<18} n={len(diffs):<3} {mean:+.1f} [{lo:+.1f}, {hi:+.1f}]")
    print("\nunsettled questions, answers with the named error")
    for case in sorted({v["case"] for v in verdicts["unsettled"]}):
        hits: Counter[str] = Counter()
        total: Counter[str] = Counter()
        for v in verdicts["unsettled"]:
            if v["case"] == case:
                arm = key[v["id"]]["arm"]
                total[arm] += 1
                hits[arm] += v["wrong"]
        print(f"  {case}: " + ", ".join(f"{a} {hits[a]} of {total[a]}" for a in MODELS))
    print("\nsample: wrong claims in answers with none listed")
    for arm in MODELS:
        mine = [v for v in verdicts["sample"] if key[v["id"]]["arm"] == arm]
        print(f"  {arm}: {sum(v['wrong'] for v in mine)} of {len(mine)}")
    print("\n" + cost_line(settings))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    answers = sub.add_parser("answer")
    answers.add_argument("--arm", choices=list(MODELS), required=True)
    answers.add_argument("--first-ten", action="store_true")
    counts = sub.add_parser("count")
    which = counts.add_mutually_exclusive_group(required=True)
    which.add_argument("--planted", action="store_true")
    which.add_argument("--rest", action="store_true")
    for name in ("cost", "sheet", "report"):
        sub.add_parser(name)
    args = parser.parse_args()
    settings = get_settings()
    STORE.mkdir(parents=True, exist_ok=True)
    (OUT / "judgments").mkdir(parents=True, exist_ok=True)
    if args.command == "answer":
        answer(settings, args.arm, args.first_ten)
    elif args.command == "count":
        count(settings, args.planted)
    elif args.command == "cost":
        print(cost_line(settings))
    else:
        {"sheet": sheet, "report": report}[args.command](settings)


if __name__ == "__main__":
    main()
