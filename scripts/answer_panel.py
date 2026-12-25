"""The answer step again on a panel of release cases, for retrieval-v2's before and after.

    uv run python scripts/answer_panel.py PANEL.yaml --tag control [--dry-run]
    uv run python scripts/answer_panel.py PANEL.yaml --live   # first, for a panel with ``real``

Each case of the panel names a release-v2 baseline run. Only ``generate`` and
``grounding_check`` run (``evaluation.replay``), on the context that run gave its answer,
trimmed as the agent trims it, so two run files differ only in the answer step. Nothing comes
from a cache. The run file is written beside the panel as ``<panel>-<tag>.json``, in the release
format, so ``codegraph eval judge FILE --dataset release --judge v2`` judges it.

A panel's ``real`` questions (R2) are in no evaluation set, so no run holds their contexts:
``--live`` asks them once with the whole agent and saves ``<panel>-real-live.json``. Their
replays go to ``<panel>-<tag>-real.json``; ``--judge-real TAG ...`` judges those with judge-v2
against the panel's own reference, point and forbidden denial.
"""

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from langchain_anthropic.chat_models import AnthropicRateLimitError

from codegraph.agent import graph as agent_graph
from codegraph.agent.answer import SourceLines, make_answer_model
from codegraph.agent.graph import AgentComponents, AgentConfig
from codegraph.config import get_settings
from codegraph.decider import Prices, make_decider
from codegraph.evaluation import agent_eval as ae
from codegraph.evaluation import release as rl
from codegraph.evaluation.build import DatasetPaths
from codegraph.evaluation.judge import JudgeError, RepoLines
from codegraph.evaluation.judge_v2 import Contexts, JudgeInput, JudgeV2, score
from codegraph.evaluation.points_v2 import PointsV2, PointV2
from codegraph.evaluation.replay import Replay, Variant, estimate_cost, recorded_context
from codegraph.graph.context import ChunkStore
from codegraph.ingestion.repo import ensure_repo
from codegraph.target import IndexTarget
from codegraph.tracing import get_langfuse


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("panel", type=Path)
    parser.add_argument("--tag", help="control, fix, ...")
    parser.add_argument("--live", action="store_true", help="ask the real questions once")
    parser.add_argument("--judge-real", nargs="+", metavar="TAG", help="judge these tags' answers")
    parser.add_argument("--dry-run", action="store_true", help="check the contexts and the price")
    args = parser.parse_args()
    if not (args.tag or args.live or args.judge_real):
        parser.error("give --tag, --live or --judge-real")

    settings = get_settings()
    panel = yaml.safe_load(args.panel.read_text(encoding="utf-8"))
    v1 = DatasetPaths(args.panel.resolve().parent.parent)
    asked = {c.id: c for c in rl.read_release(v1, "v2")[0]}
    sources = {
        n: ae.read_run(rl.results_dir(v1) / f"{panel['source']}-{n}.json")
        for n in sorted({row["run"] for row in panel["cases"]})
    }
    saved: dict[Any, Any] = {
        n: {q["case"]: q for q in run["questions"]} for n, run in sources.items()
    }
    repo = ensure_repo(settings).path
    chunks = ChunkStore.from_path(IndexTarget.evaluation(settings).chunks_path, repo)
    config = AgentConfig.from_settings(settings)
    prices = Prices(settings.llm_prices_per_mtok)

    real = panel.get("real") or []
    live = args.panel.with_name(f"{args.panel.stem}-real-live.json")
    if args.live:
        return ask_live(settings, real, live)
    if args.judge_real:
        return judge_real(settings, args.panel, real, args.judge_real, chunks, config, repo)
    if real:
        saved["live"] = {q["case"]: q for q in ae.read_run(live)["questions"]}
        panel["cases"] += [{"case": r["id"], "run": "live", "group": "real_feature"} for r in real]

    contexts = Contexts(chunks, None, config.context_trim)  # type: ignore[arg-type]
    sizes = []
    for row in panel["cases"]:
        record = saved[row["run"]][row["case"]]
        text = contexts.context(record)  # refuses a context of another size than recorded
        if record["answer"]["status"] != "refused":
            sizes.append(len(text) // 4)
    cost = estimate_cost(sizes, settings.answer_llm_model, prices)
    print(f"{len(panel['cases'])} cases, {len(sizes)} need a model; about ${cost:.3f}")
    if args.dry_run:
        return

    langfuse = get_langfuse(settings)
    from langfuse.langchain import CallbackHandler

    components = AgentComponents(
        decider=make_decider(settings, langfuse=langfuse, use_cache=False),
        writer=None,
        retriever=None,
        toolkit=None,
        planner=None,
        answer_model=make_answer_model(settings),
        lines=SourceLines(chunks),
    )

    extra = {}
    if getattr(config, "name_lookup", False):  # an older agent, as the control, has none
        from codegraph.graph.tools import GraphToolkit

        toolkit = GraphToolkit.from_settings(settings, search=False)
        extra["names"] = agent_graph.name_lookup(toolkit)

    def answer(row: dict[str, Any]) -> tuple[dict[str, Any], Replay]:
        record = saved[row["run"]][row["case"]]
        recorded = recorded_context(record)
        replay = Replay(
            components,
            config,
            {recorded.question: recorded},
            variant=Variant(name=args.tag),
            source=f"{panel['source']}-{row['run']}",
            round_=None,
            prices=prices,
            langfuse=langfuse,
            callbacks=[CallbackHandler()],
            trim=config.context_trim,
            **extra,
        )
        tags = ["eval:panel", f"panel:{args.panel.stem}:{args.tag}"]
        result = replay.run(
            recorded.question,
            trace_attributes={"tags": tags, "metadata": {"case": row["case"]}},
        )
        if row["run"] == "live":
            new = {"id": row["case"], "answer": result.model_dump(mode="json")}
            return {**new, "case": row["case"], "group": row["group"]}, replay
        case = asked[row["case"]]
        new = ae.question_record(case.item, result)
        new |= {k: record[k] for k in ("case", "source", "release_category")}
        return {**new, "group": row["group"], "from_run": row["run"]}, replay

    def patiently(row: dict[str, Any]) -> tuple[dict[str, Any], Replay]:
        """One panel is about 380,000 input tokens and the account's limit 500,000 a minute, so
        run one at a time. Over it, wait for the next minute; the other answers are kept."""
        for wait_s in (20, 40, 60):
            try:
                return answer(row)
            except AnthropicRateLimitError:
                time.sleep(wait_s)
        return answer(row)

    clock = time.perf_counter()
    with ThreadPoolExecutor(3) as pool:
        done = list(pool.map(patiently, panel["cases"]))
    langfuse.flush()
    metadata = done[0][1].metadata(done[0][1].options)
    run = {
        "format": "release-v2-panel",
        "system": f"answer panel {args.panel.stem} {args.tag}",
        "agent_prompt_version": metadata["agent_prompt_version"],
        "config": metadata,
        "dataset": sources[min(sources)]["dataset"],
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "wall_seconds": round(time.perf_counter() - clock, 1),
    }
    records = [record for record, _ in done]
    for suffix, wanted in (("", False), ("-real", True)):
        rows = [q for q in records if (q["group"] == "real_feature") == wanted]
        if rows:
            out = args.panel.with_name(f"{args.panel.stem}-{args.tag}{suffix}.json")
            save(out, {**run, "questions": rows})
    print(f"prompts {run['agent_prompt_version']}, {run['wall_seconds']} s")


def save(out: Path, run: dict[str, Any]) -> None:
    out.write_text(json.dumps(run, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    spent = sum(q["answer"]["cost_usd"] or 0 for q in run["questions"])
    print(f"Wrote {out}, cost ${spent:.4f}")


def ask_live(settings: Any, real: list[dict[str, Any]], out: Path) -> None:
    langfuse = get_langfuse(settings)
    agent = agent_graph.build_agent(settings, langfuse=langfuse, use_cache=False)
    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(lambda r: agent.run(r["question"]), real))
    langfuse.flush()
    rows = [
        {"id": r["id"], "case": r["id"], "answer": a.model_dump(mode="json")}
        for r, a in zip(real, answers, strict=True)
    ]
    save(out, {"system": "agent", "config": agent.metadata(agent.options), "questions": rows})


def judge_real(
    settings: Any,
    panel: Path,
    real: list[dict[str, Any]],
    tags: list[str],
    chunks: ChunkStore,
    config: AgentConfig,
    repo: Path,
) -> None:
    judge = JudgeV2.from_settings(settings)
    contexts = Contexts(chunks, RepoLines(repo), config.context_trim)
    given, keys = [], []
    for tag in tags:
        run = ae.read_run(panel.with_name(f"{panel.stem}-{tag}-real.json"))
        answers = {q["case"]: q for q in run["questions"]}
        for r in real:
            record = answers[r["id"]]
            points = PointsV2(
                reference_sha256="",
                points=(PointV2(role="essential", text=r["point"]),),
                must_not_claim=(r["must_not_claim"],),
            )
            given.append(
                JudgeInput(
                    question=r["question"],
                    reference=r["reference"],
                    points=points,
                    answer=record["answer"]["answer"],
                    context=contexts.context(record),
                )
            )
            keys.append((tag, r["id"], points))
    judge.batch([g.render() for g in given])
    judge.batch(judge.second_requests(given))
    rows = []
    for (tag, case, points), one in zip(keys, given, strict=True):
        row: dict[str, Any] = {"tag": tag, "case": case}
        try:
            marked = judge.answer(one)
        except JudgeError as err:
            row["failed"] = str(err)
        else:
            scored = not marked.unscored
            row |= score(points.points, marked.out, answerable=True, not_found_scored=scored)
            row["denied"] = any(c.asserted for c in marked.out.must_not_claim)
            row["marks"] = marked.out.model_dump(mode="json")
        rows.append(row)
    out = panel.parent / "judgments" / f"{panel.stem}-real.judge-v2.1.{judge.model.model}.json"
    text = json.dumps({"judge": judge.spend.as_dict(), "answers": rows}, indent=1)
    out.write_text(text + "\n", encoding="utf-8")
    print(f"Wrote {out}; {judge.spend.as_dict()}")


if __name__ == "__main__":
    main()
