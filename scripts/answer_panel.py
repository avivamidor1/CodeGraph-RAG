"""The answer step again on a panel of release cases, for retrieval-v2's before and after.

    uv run python scripts/answer_panel.py PANEL.yaml --tag control [--dry-run]

Each case of the panel names a release-v2 baseline run. Only ``generate`` and
``grounding_check`` run (``evaluation.replay``), on the context that run gave its answer,
trimmed as the agent trims it, so two run files differ only in the answer step. Nothing comes
from a cache. The run file is written beside the panel as ``<panel>-<tag>.json``, in the release
format, so ``codegraph eval judge FILE --dataset release --judge v2`` judges it.
"""

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from codegraph.agent.answer import SourceLines, make_answer_model
from codegraph.agent.graph import AgentComponents, AgentConfig
from codegraph.config import get_settings
from codegraph.decider import Prices, make_decider
from codegraph.evaluation import agent_eval as ae
from codegraph.evaluation import release as rl
from codegraph.evaluation.build import DatasetPaths
from codegraph.evaluation.judge_v2 import Contexts
from codegraph.evaluation.replay import Replay, Variant, estimate_cost, recorded_context
from codegraph.graph.context import ChunkStore
from codegraph.ingestion.repo import ensure_repo
from codegraph.target import IndexTarget
from codegraph.tracing import get_langfuse


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("panel", type=Path)
    parser.add_argument("--tag", required=True, help="control, fix, ...")
    parser.add_argument("--dry-run", action="store_true", help="check the contexts and the price")
    args = parser.parse_args()

    settings = get_settings()
    panel = yaml.safe_load(args.panel.read_text(encoding="utf-8"))
    v1 = DatasetPaths(args.panel.resolve().parent.parent)
    asked = {c.id: c for c in rl.read_release(v1, "v2")[0]}
    sources = {
        n: ae.read_run(rl.results_dir(v1) / f"{panel['source']}-{n}.json")
        for n in sorted({row["run"] for row in panel["cases"]})
    }
    saved = {n: {q["case"]: q for q in run["questions"]} for n, run in sources.items()}
    repo = ensure_repo(settings).path
    chunks = ChunkStore.from_path(IndexTarget.evaluation(settings).chunks_path, repo)
    config = AgentConfig.from_settings(settings)
    prices = Prices(settings.llm_prices_per_mtok)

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
        )
        tags = ["eval:panel", f"panel:{args.panel.stem}:{args.tag}"]
        result = replay.run(
            recorded.question,
            trace_attributes={"tags": tags, "metadata": {"case": row["case"]}},
        )
        case = asked[row["case"]]
        new = ae.question_record(case.item, result)
        new |= {k: record[k] for k in ("case", "source", "release_category")}
        return {**new, "group": row["group"], "from_run": row["run"]}, replay

    clock = time.perf_counter()
    with ThreadPoolExecutor(4) as pool:
        done = list(pool.map(answer, panel["cases"]))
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
        "questions": [record for record, _ in done],
    }
    out = args.panel.with_name(f"{args.panel.stem}-{args.tag}.json")
    out.write_text(json.dumps(run, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    spent = sum(q["answer"]["cost_usd"] or 0 for q in run["questions"])
    print(f"Wrote {out} (prompts {run['agent_prompt_version']}), cost ${spent:.4f}")


if __name__ == "__main__":
    main()
