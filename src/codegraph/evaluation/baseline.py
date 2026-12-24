"""Eval 2, Phase 5: several runs of one release set side by side, under one judge (free).

``codegraph eval release-baseline RUN RUN RUN`` reads the saved runs and their judge-v2
judgments and writes ``results/<name>.md``: the four numbers per run, their mean and the spread
between runs, for all cases, for v1's cases and the new ones, and per category; every case whose
verdict moved; and the gate limits those runs give.

**The spread** is the standard deviation of the runs' totals, or the one estimated from how much
each case moves, whichever is larger: three totals alone say little about it. **A limit** is the
mean minus two such deviations (plus, for a number that should be low), rounded away from the
mean. Judges are never mixed: one report is one judge.

**The answer score** (retrieval-v2; the formula is the user's) stands beside "fully correct" and
never replaces it: the share of a case's essential points that its answer states, halved when the
answer has a wrong claim (once, however many), and 0 when it invents a feature. It is worked out
from the saved marks when a report is written, so judgments and the gate do not know it. It is a
new way of measuring: a higher number than "fully correct" is not a better system. "Invents a
feature" is judged only on the missing-feature cases; elsewhere an invention is a wrong claim.
"""

import math
import statistics
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from codegraph.evaluation.judge_v2 import KNOWN_LIMITS, METRICS_V2
from codegraph.evaluation.release import matches, scored
from codegraph.evaluation.retrieval_metrics import bootstrap_ci

SAID = {
    "fully_correct": "Fully correct",
    "incomplete": "Incomplete",
    "completeness": "Completeness",
    "wrong_claim": "Wrong claims",
    "answer_score": "Answer score (new metric)",
    "unnecessary_not_found": 'Unneeded "not found"',
}
LOWER_IS_BETTER = {"wrong_claim", "unnecessary_not_found"}
# What a table shows: the first three add up to 100, then the score they are shown beside.
SHOWN = (
    "fully_correct",
    "incomplete",
    "wrong_claim",
    "answer_score",
    "completeness",
    "unnecessary_not_found",
)

# Proposed limits on numbers no judge gives: name, metric, slice.
UNJUDGED: tuple[tuple[str, str, dict[str, Any]], ...] = (
    ("Evidence in context", "pool_recall", {"kinds": ["single"], "answerable": True}),
    ("Evidence in context, multi-hop", "pool_recall", {"categories": ["multi_hop"]}),
    ("Evidence in context, verified set", "pool_recall", {"sources": ["verified"]}),
    ("Evidence cited", "essential_cited", {"kinds": ["single"], "answerable": True}),
    ("Library citations, verified set", "citations_library", {"sources": ["verified"]}),
    ("Route, v1 questions", "route_correct", {"sources": ["v1"]}),
    ("Passed the agent's own check", "grounded", {}),
    ("Passed through unchanged", "passed_through", {"kinds": ["switch", "standalone"]}),
    ("Names kept in follow-ups", "entities_kept", {"kinds": ["follow_up"]}),
)

SCORE_NOTE = (
    "Fully correct, incomplete and wrong claims add up to 100. The answer score is a new metric, "
    "not an improvement of the system: essential points stated, halved for an answer with a "
    "wrong claim, 0 for an invented feature."
)

Rows = Mapping[str, Mapping[str, Any]]  # a run's judged cases, by case id


def spread(per_run: Sequence[float], by_case: Sequence[Sequence[float]]) -> float:
    """The deviation between runs, in the values' own unit; see the module's docstring."""
    between = statistics.stdev(per_run) if len(per_run) > 1 else 0.0
    moved = sum(statistics.variance(v) for v in by_case if len(v) > 1)
    counted = sum(bool(v) for v in by_case)
    return max(between, math.sqrt(moved) / counted if counted else 0.0)


def measure(runs: Sequence[Mapping[str, float | None]], cases: Sequence[str]) -> dict[str, Any]:
    """One number over the runs; ``runs``: its value (0 to 1, or None) by case, per run."""
    by_case = [[100 * v for r in runs if (v := r.get(c)) is not None] for c in cases]
    values = [[100 * v for c in cases if (v := r.get(c)) is not None] for r in runs]
    per_run = [statistics.mean(v) for v in values]
    means = [statistics.mean(v) for v in by_case if v]
    low, high = bootstrap_ci(means)
    return {
        "per_run": per_run,
        "n": [len(v) for v in values],
        "mean": statistics.mean(per_run),
        "interval": (low, high),
        "spread": spread(per_run, by_case),
    }


def limit(m: Mapping[str, Any], *, lower_is_better: bool = False) -> int:
    if lower_is_better:
        return math.ceil(m["mean"] + 2 * m["spread"])
    return math.floor(m["mean"] - 2 * m["spread"])


def answer_score(metrics: Mapping[str, float | None]) -> float:
    """One case's answer score, 0 to 1; see the module's docstring."""
    if metrics["invented"]:
        return 0.0
    points = metrics["essential_coverage"]
    assert points is not None  # every case has an essential point
    return points * (0.5 if metrics["wrong_claim"] else 1.0)


def judged(judgments: Mapping[str, Any]) -> Rows:
    """A run's judged cases, with the two numbers worked out from their marks."""
    rows = {}
    for row in judgments["cases"]:
        if "metrics" in row:
            extra = {
                "answer_score": answer_score(row["metrics"]),
                "incomplete": float(row["label"] == "incomplete"),
            }
            row = {**row, "metrics": {**row["metrics"], **extra}}
        rows[row["case"]] = row
    return rows


def _metric(rows: Sequence[Rows], name: str) -> list[dict[str, float | None]]:
    return [{c: (r.get("metrics") or {}).get(name) for c, r in run.items()} for run in rows]


def groups(rows: Rows, older: Sequence[str]) -> dict[str, list[str]]:
    """The groups a report shows: all, the older set's cases and the new ones, categories, and
    every missing feature whatever its category."""
    out = {"All": list(rows)}
    if set(older) < set(rows):
        out[f"release-v1's {len(older)}"] = [c for c in rows if c in set(older)]
        out[f"The {len(rows) - len(older)} new"] = [c for c in rows if c not in set(older)]
    for case, row in rows.items():
        out.setdefault(row["category"].replace("_", " ").capitalize(), []).append(case)
    out["All missing features"] = [c for c, r in rows.items() if not r["answerable"]]
    return out


def _cells(m: Mapping[str, Any]) -> str:
    runs = " | ".join(f"{v:.1f}" for v in m["per_run"])
    low, high = m["interval"]
    spread_said = f"{m['spread']:.1f}" if len(m["per_run"]) > 1 else "-"
    return f"{runs} | **{m['mean']:.1f}** [{low:.0f}, {high:.0f}] | {spread_said}"


def _verdict(row: Mapping[str, Any]) -> str:
    if "metrics" not in row:
        return "unscored"
    return {"fully correct": "yes", "incomplete": "no", "wrong claim": "wrong claim"}[row["label"]]


def _limits(
    rows: Sequence[Rows],
    runs: Sequence[Mapping[str, Any]],
    everything: Mapping[str, list[str]],
    head: str,
    line: str,
) -> list[str]:
    out = ["", "## Limits these runs give", "", f"| | {head} | Mean | Spread | Limit |", line]
    wanted = [("Fully correct", "fully_correct", "All")]
    wanted += [
        (f"Fully correct, {g.lower()}", "fully_correct", g)
        for g in ("Lookup", "Multi hop", "Conversation", "All missing features")
        if g in everything
    ]
    wanted += [(SAID[m], m, "All") for m in METRICS_V2 if m != "fully_correct"]
    for said, name, group in wanted:
        m, low = measure(_metric(rows, name), everything[group]), name in LOWER_IS_BETTER
        bound = f"{'at most' if low else 'at least'} {limit(m, lower_is_better=low)}"
        out.append(f"| {said} | {_cells(m)} | {bound} |")
    for said, name, chosen in UNJUDGED:
        found = [
            {
                r["case"]: r["metrics"].get(name)
                for r in scored(run["questions"])
                if matches(r, chosen)
            }
            for run in runs
        ]
        if any(v is not None for v in found[0].values()):
            m = measure(found, list(found[0]))
            out.append(f"| {said} | {_cells(m)} | at least {limit(m)} |")
    return out


def _moved(rows: Sequence[Rows], head: str) -> list[str]:
    moved = [c for c in rows[0] if len({_verdict(run[c]) == "yes" for run in rows}) > 1]
    always = sum(all(_verdict(run[c]) == "yes" for run in rows) for c in rows[0])
    out = [
        "",
        "## Cases that changed between runs",
        "",
        f"Fully correct in every run: {always}. In some: {len(moved)}. In none: "
        f"{len(rows[0]) - always - len(moved)}.",
        "",
        f"| Case | Category | {head} |",
        "|---" * (len(rows) + 2) + "|",
    ]
    for c in moved:
        out.append(
            f"| {c} | {rows[0][c]['category']} | {' | '.join(_verdict(r[c]) for r in rows)} |"
        )
    return out


def report(
    names: Sequence[str],
    runs: Sequence[Mapping[str, Any]],
    judgments: Sequence[Mapping[str, Any]],
    older: Sequence[str],
    cost: Callable[[Mapping[str, Any]], float | None],
) -> str:
    models = {(j["judge"]["model"], j["judge"]["prompt_version"]) for j in judgments}
    if len(models) != 1:
        raise ValueError(f"one report is one judge, these runs have {sorted(models)}")
    if len({r["dataset"]["sha256"] for r in runs}) != 1:
        raise ValueError("the runs are of different release sets")
    model, prompt = models.pop()
    rows = [judged(j) for j in judgments]
    head = " | ".join(f"Run {i}" for i in range(1, len(runs) + 1))
    line = "|---" * (len(runs) + 4) + "|"
    out = [
        f"# {', '.join(names)}",
        "",
        f"Written by `codegraph eval release-baseline`. Judge: {model}, {prompt}. Percent; the "
        "interval is a 95% bootstrap over cases; the spread is one standard deviation between "
        "runs.",
        "",
        *([f"**Note:** {KNOWN_LIMITS[model]}.", ""] if model in KNOWN_LIMITS else []),
        "## The numbers",
        "",
        SCORE_NOTE,
    ]
    for group, cases in groups(rows[0], older).items():
        out += ["", f"**{group}** ({len(cases)})", "", f"| | {head} | Mean | Spread |", line[:-4]]
        for name in SHOWN:
            out.append(f"| {SAID[name]} | {_cells(measure(_metric(rows, name), cases))} |")
    several = len(runs) > 1  # one run has no spread, so it gives no limit and nothing moves
    if several:
        out += _limits(rows, runs, groups(rows[0], older), head, line)
    invented = [
        (i, c, r["wrong"])
        for i, run in enumerate(rows, start=1)
        for c, r in run.items()
        if (r.get("metrics") or {}).get("invented")
    ]
    out += ["", f"**Invented features:** {len(invented)}, limit 0."]
    out += [f"- Run {i}, {c}: {'; '.join(repr(w) for w in wrong)}" for i, c, wrong in invented]
    if several:
        out += _moved(rows, head)
    out += ["", "## Unscored, and the cost", ""]
    for i, (run, j) in enumerate(zip(runs, judgments, strict=True), start=1):
        s = j["summary"]
        spent = sum(cost(r) or 0.0 for r in scored(run["questions"]))
        out.append(
            f"- Run {i}: unscored {', '.join(s['failed']) or 'none'}; 'not found' part unscored "
            f"{', '.join(s['not_found_unscored']) or 'none'}; agent ${spent:.3f}, "
            f"judge ${j['judge']['cost_usd']:.3f}."
        )
    return "\n".join(out) + "\n"


# --- two systems on the same cases --------------------------------------------------------------


def _averaged(judgments: Sequence[Mapping[str, Any]], name: str) -> dict[str, float]:
    """A case's mean over a system's runs, for the cases every run scored."""
    runs = _metric([judged(j) for j in judgments], name)
    shared = set.intersection(*({c for c, v in r.items() if v is not None} for r in runs))
    return {c: 100 * statistics.mean(r[c] for r in runs) for c in runs[0] if c in shared}  # type: ignore[misc]


def compare_systems(
    before: Sequence[Mapping[str, Any]],
    after: Sequence[Mapping[str, Any]],
    names: tuple[str, str],
    *,
    name_cases: bool = True,
) -> str:
    """The four numbers of two systems on the cases both have, as paired differences. This is
    how to judge a change: the gate catches only large drops. ``name_cases=False`` counts the
    changed cases without naming them, for a file someone may read before grading blind."""
    models = {(j["judge"]["model"], j["judge"]["prompt_version"]) for j in (*before, *after)}
    if len(models) != 1:
        raise ValueError(f"both systems need one judge, these have {sorted(models)}")
    model, prompt = models.pop()
    first = judged(before[0])
    other = judged(after[0])
    shared = [c for c in first if c in other]
    kinds = groups({c: first[c] for c in shared}, [])
    # a run of another dataset is all "new" to release-v1: say it once, under "All"
    kinds = {
        g: cases
        for g, cases in kinds.items()
        if cases and (g == "All" or not g.startswith("The ") or len(cases) < len(shared))
    }
    out = [
        f"# {names[1]} against {names[0]}",
        "",
        f"Written by `codegraph eval release-compare`: the same cases before and after, averaged "
        f"over {len(before)} and {len(after)} run(s). Judge: {model}, {prompt}. Percent; the "
        "interval is a 95% paired bootstrap over cases, and *clear* means it excludes zero.",
        "",
        SCORE_NOTE,
    ]
    for group, cases in kinds.items():
        out += ["", f"**{group}** ({len(cases)})", "", f"| | n | {names[0]} | {names[1]} | "
                "Difference |", "|---|---|---|---|---|"]  # fmt: skip
        for name in SHOWN:
            a, b = _averaged(before, name), _averaged(after, name)
            both = [c for c in cases if c in a and c in b]
            if not both:
                continue
            moved = [b[c] - a[c] for c in both]
            low, high = bootstrap_ci(moved) if len(moved) > 1 else (moved[0], moved[0])
            clear = ", clear" if len(moved) > 1 and (low > 0 or high < 0) else ""
            out.append(
                f"| {SAID[name]} | {len(both)} | {statistics.mean(a[c] for c in both):.1f} | "
                f"{statistics.mean(b[c] for c in both):.1f} | "
                f"{statistics.mean(moved):+.1f} [{low:+.1f}, {high:+.1f}]{clear} |"
            )
    for name, more, less in (
        ("fully_correct", "Fully correct more often", "Less often"),
        ("answer_score", "Answer score higher", "Answer score lower"),
    ):
        a, b = _averaged(before, name), _averaged(after, name)
        both = [c for c in shared if c in a and c in b]
        better, worse = [c for c in both if b[c] > a[c]], [c for c in both if b[c] < a[c]]
        for said, changed in ((more, better), (less, worse)):
            listed = f": {', '.join(changed) or 'none'}." if name_cases else ""
            out += ["", f"**{said}** ({len(changed)}){listed}"]
    return "\n".join(out) + "\n"
