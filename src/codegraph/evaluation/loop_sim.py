"""Stage 8.8: the loop's settings simulated on a run's recorded rounds.

The agent grades the pool after each round and rewrites the query while the pool is not
sufficient (the grader's ``p_sufficient`` below the threshold), at most ``max_rewrites``
times. A setting that stops sooner than the recorded run (a lower threshold, fewer rewrites,
a stop rule, an early refusal) is simulated exactly: the loop would have stopped after an
earlier grading round, with that round's pool and the status its grade gives under the
setting, so the answer is the replay of that round's pool with that status (``eval replay
--round N --threshold T``). A setting that would search longer than the run did (a higher
threshold) cannot be simulated and is not offered.

``LoopSetting``: ``threshold``, ``max_rewrites``, ``stop_no_new_relevant`` (stop after a round
whose grade found no chunk relevant that the previous grade had not) and ``early_refusal``
(refuse after round 0 when nothing is relevant and ``p_sufficient`` is below it).

``simulate`` gives each question's stop round and status; ``needed_replays`` lists the
(round, threshold) replays the settings need; ``combine`` reads the answers from the replays
and the loop's cost and time from the source run's steps.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from codegraph.agent.models import Status

LOOP_NODES = ("rewrite_query", "hybrid_search", "graph_search", "merge", "grade_context")
SEARCH_NODES = ("hybrid_search", "graph_search")  # they run in parallel within a round


@dataclass(frozen=True)
class LoopSetting:
    threshold: float = 0.90
    max_rewrites: int = 2
    stop_no_new_relevant: bool = False
    early_refusal: float | None = None

    @property
    def name(self) -> str:
        parts = [f"t{self.threshold:.2f}", f"rw{self.max_rewrites}"]
        if self.stop_no_new_relevant:
            parts.append("stop")
        if self.early_refusal is not None:
            parts.append(f"refuse{self.early_refusal:.2f}")
        return "-".join(parts)


@dataclass(frozen=True)
class Stop:
    round: int  # the grading round after which the loop stops
    status: Status
    last: bool  # the run's own last round (its final context)


def _relevant(grade: Mapping[str, Any]) -> set[str]:
    return {c for c, label in (grade.get("labels") or {}).items() if label == "relevant"}


def round_status(grade: Mapping[str, Any], threshold: float) -> Status:
    """The status a grading round gives when the loop stops after it (as ``answer_status``)."""
    labels = grade.get("labels") or {}
    if grade.get("failed"):
        return "partial"
    if not any(label != "irrelevant" for label in labels.values()):
        return "refused"
    if (grade.get("p_sufficient") or 0.0) >= threshold:
        return "answered"
    return "partial" if any(label == "relevant" for label in labels.values()) else "refused"


def simulate(
    record: Mapping[str, Any], setting: LoopSetting, recorded_threshold: float = 0.90
) -> Stop:
    """Where the loop would have stopped for this question, and with what status."""
    a = record["answer"]
    grades = a.get("grades") or []
    if not grades:  # nothing was graded (an empty first search): the recorded answer
        return Stop(0, a["status"], True)
    last = len(grades) - 1
    for r, grade in enumerate(grades):
        if (
            r == 0
            and setting.early_refusal is not None
            and not _relevant(grade)
            and (grade.get("p_sufficient") or 0.0) < setting.early_refusal
        ):
            return Stop(0, "refused", r == last)
        done = (grade.get("p_sufficient") or 0.0) >= setting.threshold or grade.get("failed")
        stalled = (
            setting.stop_no_new_relevant
            and r > 0
            and not (_relevant(grade) - _relevant(grades[r - 1]))
        )
        if done or stalled or r >= setting.max_rewrites or r == last:
            if r == last and setting.threshold == recorded_threshold:
                return Stop(r, a["status"], True)  # the run's own end
            return Stop(r, round_status(grade, setting.threshold), r == last)
    raise AssertionError("unreachable")


Key = tuple[str, int, str]  # (question id, grading round, status): one answer to replay


def answer_key(record: Mapping[str, Any], stop: Stop) -> Key:
    a = record["answer"]
    round_ = len(a.get("grades") or [None]) - 1 if stop.last else stop.round
    return (record["id"], round_, stop.status)


def needed_replays(
    records: Sequence[Mapping[str, Any]],
    settings: Sequence[LoopSetting],
    recorded_threshold: float = 0.90,
    have: Iterable[Key] = (),
) -> dict[tuple[int, float], list[str]]:
    """The replays the settings need and ``have`` lacks, as ``eval replay --round R
    --threshold T --question ...`` runs: (round, threshold) -> question ids. Each distinct
    (question, round, status) is replayed once, with the highest threshold that gives that
    status; refusals need none (a fixed sentence)."""
    owned = set(have)
    needed: dict[tuple[int, float], set[str]] = {}
    for record in records:
        grades = record["answer"].get("grades") or []
        for setting in settings:
            stop = simulate(record, setting, recorded_threshold)
            key = answer_key(record, stop)
            if stop.status == "refused" or key in owned:
                continue
            owned.add(key)
            grade = grades[stop.round]
            threshold = next(
                t
                for t in sorted(
                    {recorded_threshold, *(s.threshold for s in settings)}, reverse=True
                )
                if round_status(grade, t) == stop.status
            )
            needed.setdefault((stop.round, threshold), set()).add(record["id"])
    return {k: sorted(v) for k, v in sorted(needed.items())}


def replay_index(
    runs: Iterable[tuple[int | None, Mapping[str, Any]]],
    records: Sequence[Mapping[str, Any]],
) -> dict[Key, Mapping[str, Any]]:
    """Replayed answers by (question, round, status), from (round replayed, run) pairs; a
    final-context replay (round None) counts as the source run's last round."""
    last = {r["id"]: len(r["answer"].get("grades") or [None]) - 1 for r in records}
    index: dict[Key, Mapping[str, Any]] = {}
    for round_, run in runs:
        for q in run["questions"]:
            r = last[q["id"]] if round_ is None else round_
            index[(q["id"], r, q["answer"]["status"])] = q
    return index


def loop_spend(record: Mapping[str, Any], stop_round: int) -> tuple[float, float]:
    """(cost in USD, seconds) of the run's loop rounds after ``stop_round``: what stopping
    there saves. Searches in one round run in parallel, so a round's time counts the slower."""
    cost = 0.0
    rounds: dict[int, dict[str, float]] = {}
    for step in record["answer"].get("steps") or ():
        if step["node"] not in LOOP_NODES:
            continue
        r = int(step.get("round", 0))
        node = step["node"]
        # a rewrite after round r's grade belongs to the next round's work
        owner = r + 1 if node == "rewrite_query" else r
        if owner <= stop_round:
            continue
        cost += step.get("cost_usd") or 0.0
        times = rounds.setdefault(owner, {})
        elapsed = step["elapsed_ms"] / 1000
        if node in SEARCH_NODES:
            times["search"] = max(times.get("search", 0.0), elapsed)
        else:
            times[node] = times.get(node, 0.0) + elapsed
    seconds = sum(sum(t.values()) for t in rounds.values())
    return cost, seconds


def combine(
    records: Sequence[Mapping[str, Any]],
    setting: LoopSetting,
    replays: Mapping[Key, Mapping[str, Any]],
    answerable: Mapping[str, bool],
    recorded_threshold: float = 0.90,
) -> dict[str, Any]:
    """The setting's per-question outcome: the replayed answer's metrics, the loop's cost and
    time saved against the run, rewrites made."""
    rows = []
    for record in records:
        stop = simulate(record, setting, recorded_threshold)
        saved_cost, saved_s = loop_spend(record, stop.round)
        metrics: Mapping[str, Any]
        answer_cost = 0.0
        if stop.status == "refused":
            # a refusal is a fixed sentence: right exactly when the question is unanswerable
            right = not answerable[record["id"]]
            metrics = {"correctness": 1.0 if right else 0.0, "pool_recall": None}
        else:
            replayed = replays[answer_key(record, stop)]
            metrics = replayed["metrics"]
            answer_cost = replayed["answer"]["cost_usd"] or 0.0
        rows.append(
            {
                "id": record["id"],
                "round": stop.round,
                "status": stop.status,
                "rewrites": stop.round,
                "correctness": metrics.get("correctness"),
                "pool_recall": metrics.get("pool_recall"),
                "answer_cost": answer_cost,
                "saved_cost": saved_cost,
                "saved_s": saved_s,
            }
        )
    return {"setting": setting.name, "rows": rows, "summary": summarize(rows)}


def _mean(values: Sequence[float | None]) -> float | None:
    known = [v for v in values if v is not None]
    return sum(known) / len(known) if known else None


def summarize(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    return {
        "correctness": _mean([r["correctness"] for r in rows]),
        "pool_recall": _mean([r["pool_recall"] for r in rows]),
        "rewrites": _mean([r["rewrites"] for r in rows]),
        "answer_cost": _mean([r["answer_cost"] for r in rows]),
        "saved_cost": _mean([r["saved_cost"] for r in rows]),
        "saved_s": _mean([r["saved_s"] for r in rows]),
        "statuses": {
            s: sum(r["status"] == s for r in rows) for s in ("answered", "partial", "refused")
        },
    }


def replay_round(name: str) -> int | None:
    """The grading round a replay run's name says it replayed (``...-round1-t0.85``), or None
    for a final-context replay."""
    match = re.search(r"-round(\d+)(?:-t[0-9.]+)?$", name)
    return int(match.group(1)) if match else None


def default_grid(thresholds: Sequence[float] = (0.80, 0.85, 0.90)) -> list[LoopSetting]:
    return [
        LoopSetting(t, m, stop, refuse)
        for t in thresholds
        for m in (0, 1, 2)
        for stop in (False, True)
        for refuse in (None, 0.5)
        if not (stop and m == 0)  # with no rewrite the stop rule never acts
    ]


def format_settings(results: Sequence[Mapping[str, Any]]) -> str:
    lines = [
        "| Setting | Correctness | Essential in context | Rewrites/q "
        "| Answered / partial / refused "
        "| Loop $ saved/q | Loop s saved/q | Answer $/q |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        s = r["summary"]
        statuses = " / ".join(str(s["statuses"][k]) for k in ("answered", "partial", "refused"))
        lines.append(
            f"| {r['setting']} | {100 * s['correctness']:.1f} | {100 * s['pool_recall']:.1f} "
            f"| {s['rewrites']:.2f} | {statuses} | {s['saved_cost']:.4f} | {s['saved_s']:.1f} "
            f"| {s['answer_cost']:.4f} |"
        )
    return "\n".join(lines)
