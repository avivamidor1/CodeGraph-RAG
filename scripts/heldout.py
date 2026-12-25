"""A question file of our own format, run once on an agent and judged.

A held-out file stays outside the repository, and so does everything made from it. A file inside
``evals/`` is public: its answers and marks are written beside it, the judge's store in ``data/``.

    uv run python scripts/heldout.py run FILE.yaml --tag new
    uv run python scripts/heldout.py judge FILE.yaml --tags old new --cap 0.75
    uv run python scripts/heldout.py report FILE.yaml --tags old new

Answers, marks and the judge's store go to ``<FILE>-results`` beside the file; ``report`` prints
totals. Another version of the agent runs when its ``codegraph`` comes first on ``PYTHONPATH``
(``run`` only: one judge marks both). ``run --without-names`` runs it as the live site does, without
the names of Starlette and Pydantic (``codegraph graph dependencies``). ``judge --model`` picks the
judge; the price is exact for the input, and the answers go in steps, each only if even its worst
case stays under ``--cap``. Every case takes the production path, uncached: a question
with a ``history`` is played turn by turn through the condenser. The judge gets a follow-up with
its earlier questions, and all of a question's ``evidence`` lines.
"""

import argparse
import hashlib
import json
import statistics
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any

import anthropic
import yaml

from codegraph.config import get_settings


def load(path: Path) -> tuple[list[dict[str, Any]], str]:
    data = path.read_bytes()
    return yaml.safe_load(data)["questions"], hashlib.sha256(data).hexdigest()


REPO = Path(__file__).resolve().parents[1]
# Sonnet's judge-v2.1 replies on file: 140, 921 output tokens on average, sd 438.
OUTPUT_TOKENS, OUTPUT_SD = 921, 438


def results(path: Path) -> Path:
    inside = REPO in path.resolve().parents
    if inside and (REPO / "evals") not in path.resolve().parents:
        raise SystemExit("keep a held-out file outside the repository, a public one in evals/")
    folder = path.resolve().parent / "results" if inside else path.with_name(f"{path.stem}-results")
    folder.mkdir(exist_ok=True)
    return folder


def working(path: Path) -> Path:
    """What only this machine needs: partial answers and the judge's store."""
    if REPO not in path.resolve().parents:
        return results(path)
    folder = REPO / "data/experiments" / path.stem
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def without_names(settings: Any) -> Any:
    """The same code graph in a folder that lacks the names file."""
    from codegraph.graph.store import graph_paths
    from codegraph.ingestion.repo import repo_name

    repo, commit = repo_name(settings.target_repo_url), settings.target_repo_commit
    folder = Path(tempfile.mkdtemp())
    for file in graph_paths(settings.graph_dir, repo, commit):
        if file.exists():
            (folder / file.name).symlink_to(file.resolve())
    return settings.model_copy(update={"graph_dir": folder})


def run(path: Path, tag: str, concurrency: int, names: bool) -> None:
    from codegraph.agent.graph import build_agent
    from codegraph.conversation.condenser import Condenser
    from codegraph.evaluation import conversation_eval as ce
    from codegraph.tracing import get_langfuse

    out = results(path) / f"{tag}.json"
    if out.exists():
        raise SystemExit(f"{out} exists: one run per agent")
    questions, sha = load(path)
    settings = get_settings() if names else without_names(get_settings())
    langfuse = get_langfuse(settings)
    agent = build_agent(settings, langfuse=langfuse, use_cache=False)
    has_names = getattr(agent.components.toolkit, "dependencies", None) is not None
    if has_names and not names:
        raise SystemExit("the agent still has the names file")
    condenser = Condenser.from_settings(settings, langfuse=langfuse)
    stamp = f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}"

    def one(q: dict[str, Any]) -> dict[str, Any]:
        history = q.get("history") or []
        if not history:
            attributes = {"tags": ["eval:heldout"], "metadata": {"case": q["id"], "arm": tag}}
            answer = agent.run(q["question"], trace_attributes=attributes)
            cost = answer.cost_usd
        else:
            dialogue = ce.Dialogue(
                id=q["id"],
                kind="follow_up",
                history=tuple(history),
                question=q["question"],
                target=q["id"],
                expect_standalone=False,
                target_question=q["question"],
            )
            turns, _, answer = ce.play(
                dialogue,
                agent,
                condenser,
                agent.components.toolkit.chunks,
                window=settings.app_conversation_window,
                session_id=f"eval-heldout-{tag}-{stamp}-{q['id']}",
            )
            cost = sum(
                (t["cost_usd"] or 0.0) + (t["condensation"].get("cost_usd") or 0.0) for t in turns
            )
        print(f"  {q['id']} {answer.status} ${cost or 0:.4f}", flush=True)
        row = {"id": q["id"], "cost_usd": cost, "answer": answer.model_dump(mode="json")}
        with lock, part.open("a", encoding="utf-8") as kept:  # paid for: never lost
            kept.write(json.dumps(row, ensure_ascii=False) + "\n")
        return row

    part, lock = working(path) / f"{tag}.part.jsonl", Lock()
    text = part.read_text(encoding="utf-8") if part.exists() else ""
    have = {row["id"]: row for row in map(json.loads, text.splitlines())}
    clock = time.perf_counter()
    with ThreadPoolExecutor(concurrency) as pool:
        rows = list(pool.map(lambda q: have.get(q["id"]) or one(q), questions))
    langfuse.flush()
    record = {
        "tag": tag,
        "file_sha256": sha,
        "names_file": has_names,
        "cache": False,
        "config": json.loads(json.dumps(agent.metadata(agent.options), default=str)),
        "created_at": stamp,
        "wall_seconds": round(time.perf_counter() - clock, 1),
        "questions": rows,
    }
    out.write_text(json.dumps(record, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{tag}: {len(rows)} answers, ${sum(r['cost_usd'] or 0 for r in rows):.4f}")


def judge(path: Path, tags: list[str], cap: float, model: str | None, dry_run: bool) -> None:
    from codegraph.evaluation import judge_v2 as j2
    from codegraph.evaluation.judge import JudgeError, RepoLines
    from codegraph.evaluation.points_v2 import PointsV2, PointV2
    from codegraph.graph.context import ChunkStore
    from codegraph.ingestion.repo import ensure_repo
    from codegraph.retrieval.cache import BytesCache
    from codegraph.target import IndexTarget

    folder = results(path)
    questions, sha = load(path)
    settings = get_settings()
    runs = {t: json.loads((folder / f"{t}.json").read_text(encoding="utf-8")) for t in tags}
    if any(r["file_sha256"] != sha for r in runs.values()):
        raise SystemExit("a run is of another version of the file")
    repo = ensure_repo(settings).path
    lines = RepoLines(repo)
    chunks = ChunkStore.from_path(IndexTarget.evaluation(settings).chunks_path, repo)
    marker = j2.JudgeV2.from_settings(settings, use_cache=False, model=model)
    marker.cache = BytesCache(working(path) / f"judge.{marker.model.model}.sqlite")
    marked: dict[tuple[str, str], Any] = {}
    given: dict[tuple[str, str], Any] = {}
    points: dict[str, Any] = {}
    for q in questions:
        points[q["id"]] = PointsV2(
            reference_sha256=hashlib.sha256(q["reference"].encode()).hexdigest(),
            points=tuple(PointV2(**p) for p in q["points"]),
            must_not_claim=tuple(q.get("must_not_claim") or ()),
        )
    for tag, record in runs.items():
        contexts = j2.Contexts(chunks, lines, j2.trim_of(record))
        for q, row in zip(questions, record["questions"], strict=True):
            answer, kp = row["answer"], points[q["id"]]
            if not q["answerable"] and j2.is_fixed_refusal(answer["answer"]):
                marks = j2.refusal_marks(kp.points, kp.must_not_claim, answer["answer"])
                marked[tag, q["id"]] = j2.Marked(marks)
                continue
            code = []
            for span in q.get("evidence") or ():
                file, _, numbers = span.rpartition(":")
                start, end = (int(n) for n in numbers.split("-"))
                code.append(f"## {span}\n{lines.excerpt(file, start, end)}")
            question = q["question"]
            if q.get("history"):
                question = f"(Earlier in the conversation: {' / '.join(q['history'])})\n{question}"
            given[tag, q["id"]] = j2.JudgeInput(
                question=question,
                reference=q["reference"],
                points=kp,
                answer=answer["answer"],
                context=contexts.context(row),
                code="\n\n".join(code),
                asked_as=answer["question"],
            )
    spent = sum(r["cost_usd"] or 0 for record in runs.values() for r in record["questions"])
    name, waiting = marker.model.model, list(given.values())
    per_mtok = {k: v * j2.BATCH_DISCOUNT / 1e6 for k, v in marker.prices.per_mtok[name].items()}

    def tokens(one: Any) -> int:
        request = marker.model.request(j2.JUDGE_V2_SYSTEM, one.render(), j2.JudgeV2Output)
        request.pop("max_tokens")
        for _ in range(6):  # free, at most 100 a minute
            try:
                return marker.model.client.messages.count_tokens(**request).input_tokens
            except anthropic.RateLimitError:
                time.sleep(20)
        raise SystemExit("the tokens could not be counted: nothing was judged")

    def worst(some: list[Any]) -> float:
        """No prompt cache, long replies, and one answer in twenty asked twice (3 of 93 were)."""
        out = len(some) * OUTPUT_TOKENS + 2 * OUTPUT_SD * len(some) ** 0.5
        once = sum(sizes[id(g)] for g in some) * per_mtok["input"] + out * per_mtok["output"]
        return 1.05 * once

    with ThreadPoolExecutor(3) as pool:
        sizes = dict(zip(map(id, waiting), pool.map(tokens, waiting), strict=True))
    print(f"agents ${spent:.4f}, {len(waiting)} answers for {name}, at most ${worst(waiting):.3f}")
    if dry_run:
        return
    marker.max_usd = cap - spent
    while waiting:
        left = cap - spent - marker.spend.cost_usd
        step = waiting[: max(1, len(given) // 3)]
        if worst(step) > left:
            raise SystemExit(f"stopped: ${left:.3f} is left, the next step may cost more")
        marker.batch([g.render() for g in step])
        marker.batch(marker.second_requests(step))
        waiting = waiting[len(step) :]
        print(f"{len(waiting)} left, judging has cost ${marker.spend.cost_usd:.4f}", flush=True)
    rows = []
    for tag in tags:
        for q in questions:
            row = {"tag": tag, "case": q["id"], "category": q["category"]}
            row["answerable"] = q["answerable"]
            key = (tag, q["id"])
            try:
                found = marked.get(key) or marker.answer(given[key])
            except JudgeError as err:
                row["failed"] = str(err)
            else:
                row |= j2.score(
                    points[q["id"]].points,
                    found.out,
                    answerable=q["answerable"],
                    not_found_scored=not found.unscored,
                )
                row["marks"] = found.out.model_dump(mode="json")
            rows.append(row)
    about = {"model": name, "prompt_version": marker.prompt_version, **marker.spend.as_dict()}
    out = {"judge": about, "file_sha256": sha, "rows": rows}
    text = json.dumps(out, indent=1, ensure_ascii=False) + "\n"
    (folder / f"judgments{f'.{name}' if model else ''}.json").write_text(text, encoding="utf-8")
    print(f"judge {marker.spend.as_dict()}")


def report(path: Path, tags: list[str], model: str | None, only: list[str] | None) -> None:
    from codegraph.evaluation.baseline import SAID, SHOWN, judged
    from codegraph.evaluation.retrieval_metrics import bootstrap_ci

    file = results(path) / f"judgments{f'.{model}' if model else ''}.json"
    data = json.loads(file.read_text(encoding="utf-8"))
    if only:
        data["rows"] = [r for r in data["rows"] if r["case"] in only]
    by = {t: judged({"cases": [r for r in data["rows"] if r["tag"] == t]}) for t in tags}
    kinds = ["all", *dict.fromkeys(r["category"] for r in data["rows"])]
    for kind in kinds:
        print(f"\n{kind}")
        for name in SHOWN:
            cells, values = [], []
            for tag in tags:
                found = {
                    c: v
                    for c, r in by[tag].items()
                    if kind in ("all", r["category"])
                    and (v := (r.get("metrics") or {}).get(name)) is not None
                }
                values.append(found)
                mean = 100 * statistics.mean(found.values())
                whole = name not in ("answer_score", "completeness")
                count = f" ({sum(found.values()):.0f} of {len(found)})" if whole else ""
                cells.append(f"{tag} {mean:.1f}{count}")
            line = f"  {SAID[name]:<26} " + " | ".join(cells)
            if len(tags) == 1:
                low, high = bootstrap_ci([100 * v for v in values[0].values()])
                line += f" [{low:.0f}, {high:.0f}]"
            if len(tags) == 2:
                both = [c for c in values[0] if c in values[1]]
                moved = [100 * (values[1][c] - values[0][c]) for c in both]
                low, high = bootstrap_ci(moved)
                line += f" | {statistics.mean(moved):+.1f} [{low:+.1f}, {high:+.1f}]"
            print(line)
    for tag in tags:
        rows = by[tag].values()
        invented = [r["case"] for r in rows if (r.get("metrics") or {}).get("invented")]
        failed = [r["case"] for r in rows if "metrics" not in r]
        print(f"\n{tag}: invented {invented or 'none'}, unscored {failed or 'none'}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "judge", "report"):
        one = sub.add_parser(name)
        one.add_argument("file", type=Path)
        if name == "run":
            one.add_argument("--tag", required=True)
            one.add_argument("--concurrency", type=int, default=3)
            one.add_argument("--without-names", action="store_true")
        else:
            one.add_argument("--tags", nargs="+", required=True)
            one.add_argument("--model")
        if name == "judge":
            one.add_argument("--cap", type=float, required=True)
            one.add_argument("--dry-run", action="store_true", help="only the price")
        if name == "report":
            one.add_argument("--only", nargs="+", metavar="ID")
    args = parser.parse_args()
    if args.command == "run":
        run(args.file, args.tag, args.concurrency, not args.without_names)
    elif args.command == "judge":
        judge(args.file, args.tags, args.cap, args.model, args.dry_run)
    else:
        report(args.file, args.tags, args.model, args.only)


if __name__ == "__main__":
    main()
