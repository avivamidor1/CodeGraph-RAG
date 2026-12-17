"""Stage 8.7: the query-rewrite step's settings, checked offline on a run's recorded rewrites.

The agent rewrites the query when the pool is not sufficient (``QueryWriter.rewrite_query`` on
Haiku). A rewrite takes about 2.5 s to write one line, so ``codegraph eval rewrites --from RUN
--effort low --thinking disabled`` asks whether a cheaper setting writes queries that find as
much. Each recorded rewrite is rebuilt from the run file (the question, the queries tried, the
graded pool and its labels: the writer's whole input) and written again with the candidate
settings; the recorded query and the new one each go through the agent's hybrid search (its
top ``top_k``, no filter), and a query is scored by the **essential gold groups it adds**:
found in its results and not already in the pool the rewrite started from. The writer's
latency is measured on the fresh calls (uncached).
"""

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from codegraph.evaluation.agent_report import essential_found


@dataclass(frozen=True)
class RewriteInput:
    """One rewrite as the run made it: the writer's input and what it wrote."""

    id: str  # the question's id
    round: int  # the grading round it followed
    question: str
    tried: tuple[str, ...]
    labels: tuple[tuple[str, str], ...]  # the graded pool, in order, with each chunk's label
    pool: tuple[str, ...]  # the pool after that round's pruning (what the search adds to)
    query: str  # the query the run wrote
    elapsed_s: float | None


def recorded_rewrites(run: Mapping[str, Any]) -> list[RewriteInput]:
    """The rewrites of a run whose grades carry ``pool`` and ``labels`` (8.1, or backfilled)."""
    found = []
    for q in run["questions"]:
        a = q["answer"]
        queries = list(a.get("queries") or [])
        grades = a.get("grades") or []
        steps = [s for s in a.get("steps") or () if s["node"] == "rewrite_query"]
        for index, step in enumerate(steps):
            round_ = int(step.get("round", index))
            if round_ + 1 >= len(queries) or round_ >= len(grades):
                continue  # it stopped (repeated or failed): no query went to the search
            grade = grades[round_]
            if "pool" not in grade or "labels" not in grade:
                raise ValueError(f"{q['id']}: the run file has no per-round pools (before 8.1)")
            labels = grade["labels"]
            found.append(
                RewriteInput(
                    id=q["id"],
                    round=round_,
                    question=a["question"],
                    tried=tuple(queries[: round_ + 1]),
                    labels=tuple((c, labels.get(c, "partial")) for c in grade["pool"]),
                    pool=tuple(c for c in grade["pool"] if labels.get(c) != "irrelevant"),
                    query=queries[round_ + 1],
                    elapsed_s=step["elapsed_ms"] / 1000 if "elapsed_ms" in step else None,
                )
            )
    return found


def grade_for(rewrite: RewriteInput) -> Any:
    """What ``QueryWriter.rewrite_query`` reads of a grade: its chunks and an insufficient
    verdict (a rewrite follows only an insufficient grade)."""
    chunks = [SimpleNamespace(chunk_id=c, label=label) for c, label in rewrite.labels]
    return SimpleNamespace(chunks=chunks, sufficient=SimpleNamespace(sufficient=False))


def added_groups(item: Any, pool: Sequence[str], results: Sequence[str]) -> int:
    """Essential groups found in ``pool`` plus ``results`` but not in ``pool`` alone."""
    before, _ = essential_found(item, list(pool))
    after, _ = essential_found(item, [*pool, *results])
    return after - before


def check_rewrites(
    rewrites: Sequence[RewriteInput],
    writers: Mapping[str, Any],
    search: Callable[[str], Sequence[str]],
    items: Mapping[str, Any],
) -> dict[str, Any]:
    """Every rewrite written again by each writer, every query searched and scored."""
    rows = []
    for r in rewrites:
        item = items[r.id]
        row: dict[str, Any] = {
            "id": r.id,
            "round": r.round,
            "recorded": {
                "query": r.query,
                "elapsed_s": r.elapsed_s,
                "added": added_groups(item, r.pool, search(r.query)) if item.answerable else None,
            },
        }
        for name, writer in writers.items():
            start = time.perf_counter()
            written = writer.rewrite_query(r.question, grade_for(r), list(r.tried))
            elapsed = time.perf_counter() - start
            row[name] = {
                "query": written.query,
                "entity": written.entity,
                "elapsed_s": elapsed,
                "cost_usd": written.meta.cost_usd,
                "added": added_groups(item, r.pool, search(written.query))
                if item.answerable
                else None,
            }
        rows.append(row)
    arms = ["recorded", *writers]
    summary = {}
    for arm in arms:
        added = [row[arm]["added"] for row in rows if row[arm]["added"] is not None]
        elapsed = sorted(row[arm]["elapsed_s"] for row in rows if row[arm]["elapsed_s"] is not None)
        summary[arm] = {
            "rewrites": len(rows),
            "added_groups": sum(added),
            "rewrites_adding": sum(a > 0 for a in added),
            "elapsed_p50_s": elapsed[len(elapsed) // 2] if elapsed else None,
            "elapsed_mean_s": sum(elapsed) / len(elapsed) if elapsed else None,
        }
    return {"rows": rows, "summary": summary}


def format_check(report: Mapping[str, Any]) -> str:
    lines = [
        "| Writer | Rewrites | Essential groups added | Rewrites adding one | p50 s | mean s |",
        "|---|---|---|---|---|---|",
    ]
    for arm, s in report["summary"].items():
        p50 = "-" if s["elapsed_p50_s"] is None else f"{s['elapsed_p50_s']:.1f}"
        mean = "-" if s["elapsed_mean_s"] is None else f"{s['elapsed_mean_s']:.1f}"
        lines.append(
            f"| {arm} | {s['rewrites']} | {s['added_groups']} | {s['rewrites_adding']} "
            f"| {p50} | {mean} |"
        )
    lines.append("")
    arms = list(report["summary"])
    for row in report["rows"]:
        lines.append(f"{row['id']} round {row['round']}:")
        for arm in arms:
            added = row[arm]["added"]
            lines.append(f"  {arm:<10} +{'-' if added is None else added}  {row[arm]['query']}")
    return "\n".join(lines)
