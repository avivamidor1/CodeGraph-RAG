"""What the committed agent runs would cost, and how long they would take, with no disk cache.

Decisions, embeddings and rerank scores are cached in ``data/cache``, and most of Stage 8's
runs were made with that cache on, so their recorded cost and time leave out calls an earlier
run had paid for. Stage 7's dev run was not cached, so comparing the two as recorded flatters
the later one (found in Stage 13.1). This reads only the run files, calls nothing, and gives
every cached step the mean time and cost of the paid steps of the same node. A round's two
searches run in parallel, so the longer one counts. It is an estimate, not a measurement.

Run it with ``uv run python scripts/estimate_uncached.py``.
"""

import json
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "evals" / "fastapi-0124309"
AGENT = ROOT / "results" / "agent"
CACHED_NODES = ("route", "hybrid_search", "grade_context", "rewrite_query")
RUNS = (
    AGENT / "agent-v2-dev.json",
    AGENT / "agent-v2-dev-dstar-sonnet.json",
    AGENT / "agent-v2-dev-dstar-haiku.json",
    AGENT / "pipeline-c-rerank50-v2-test-haiku.json",
    AGENT / "agent-v2-test-dstar-haiku.json",
    AGENT / "agent-v2-test-dstar-fix1.json",
    ROOT / "release" / "results" / "release-v1-dstar-fix1.json",
)
# Where each node's paid steps are taken from: runs with the same settings for that node.
PAID_FROM = {
    "route": ("agent-v2-dev",),
    "hybrid_search": ("agent-v2-dev", "pipeline-c-rerank50-v2-dev"),
    "grade_context": ("agent-v2-dev", "agent-v2-test-dstar-haiku"),
    "rewrite_query": ("agent-v2-test-dstar-haiku",),  # effort low, as in D*
}


def answers(path: Path) -> list[dict]:
    return [q["answer"] for q in json.loads(path.read_text(encoding="utf-8"))["questions"]]


def cached(step: dict) -> bool:
    return step["node"] in CACHED_NODES and not step.get("cost_usd")


def paid_means() -> dict[str, tuple[float, float]]:
    """Per node: the mean milliseconds and dollars of a paid step."""
    means = {}
    for node, runs in PAID_FROM.items():
        steps = [
            s
            for run in runs
            for a in answers(AGENT / f"{run}.json")
            for s in a["steps"]
            if s["node"] == node and not cached(s)
        ]
        means[node] = (
            statistics.mean(s["elapsed_ms"] for s in steps),
            statistics.mean(s["cost_usd"] for s in steps),
        )
    return means


def without_cache(answer: dict, means: dict[str, tuple[float, float]]) -> tuple[float, float, int]:
    """One question's estimated milliseconds and dollars, and its cached steps."""
    ms, usd, hits = answer["elapsed_ms"], answer["cost_usd"] or 0.0, 0
    graph = {s["round"]: s["elapsed_ms"] for s in answer["steps"] if s["node"] == "graph_search"}
    for step in answer["steps"]:
        if not cached(step):
            continue
        hits += 1
        mean_ms, mean_usd = means[step["node"]]
        usd += mean_usd
        beside = graph.get(step["round"], 0.0) if step["node"] == "hybrid_search" else 0.0
        ms += max(mean_ms, beside) - max(step["elapsed_ms"], beside)
    return ms, usd, hits


def percentile(values: list[float], q: float) -> float:
    """As ``codegraph.evaluation.agent_eval`` reports it."""
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))]


def main() -> None:
    means = paid_means()
    print("| Run | Cached steps | $/1k recorded | $/1k estimated | p50 s recorded | estimated |")
    print("|---|---|---|---|---|---|")
    for path in RUNS:
        found = answers(path)
        estimates = [without_cache(a, means) for a in found]
        steps = sum(s["node"] in CACHED_NODES for a in found for s in a["steps"])
        recorded = 1000 * statistics.mean(a["cost_usd"] or 0.0 for a in found)
        estimated = 1000 * statistics.mean(e[1] for e in estimates)
        p50 = percentile([a["elapsed_ms"] for a in found], 0.5) / 1000
        p50_estimated = percentile([e[0] for e in estimates], 0.5) / 1000
        print(
            f"| `{path.stem}` | {sum(e[2] for e in estimates)} of {steps} | {recorded:.2f} "
            f"| {estimated:.2f} | {p50:.1f} | {p50_estimated:.1f} |"
        )


if __name__ == "__main__":
    main()
