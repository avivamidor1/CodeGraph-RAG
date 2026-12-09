"""The unresolved-call report (Stage 4.8) and the Jedi decision.

Reads the build's stats and ``.unresolved.jsonl`` files (no rebuild):

- the unresolved share per source kind, of calls that are not builtins, overall
  and by reason;
- the share without ``dynamic_callable``, which the Jedi rule uses: unresolved
  calls other than ``dynamic_callable``, over calls that are neither builtins nor
  ``dynamic_callable`` (a call through a variable holding a callable has no
  static answer for Jedi either);
- the most frequent unresolved callees in library code;
- a seeded random sample of unresolved library sites, with their source lines,
  for checking by hand that each reason is right.

The rule, fixed in the plan before anything was measured: run Jedi (4.9) if the
library's share without ``dynamic_callable`` is above 15%, or CALLS low
precision is below 80%.
"""

import json
import random
from collections import Counter
from pathlib import Path
from typing import Any

from codegraph.graph.schema import UNRESOLVED_REASONS
from codegraph.ingestion.files import source_kind

REVIEW_SEED = 8
REVIEW_SIZE = 20
TOP = 20
JEDI_UNRESOLVED_THRESHOLD = 0.15
JEDI_LOW_PRECISION_THRESHOLD = 0.80


def read_unresolved(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def unresolved_report(stats: dict[str, Any], calls: list[dict[str, Any]]) -> dict[str, Any]:
    """Shares by source kind and reason, and the most frequent library callees."""
    outcomes = stats["calls"]["by_source_kind"]  # "library/resolved" -> n
    reasons = Counter((source_kind(c["file_path"]), c["reason"]) for c in calls)
    rows: dict[str, Any] = {}
    for kind in sorted({key.split("/", 1)[0] for key in outcomes}):
        resolved = outcomes.get(f"{kind}/resolved", 0)
        unresolved = outcomes.get(f"{kind}/unresolved", 0)
        builtin = outcomes.get(f"{kind}/builtin", 0)
        considered = resolved + unresolved
        dynamic = reasons[kind, "dynamic_callable"]
        rows[kind] = {
            "calls": considered + builtin,
            "builtin": builtin,
            "resolved": resolved,
            "unresolved": unresolved,
            "share": unresolved / considered if considered else 0.0,
            "share_without_dynamic": (unresolved - dynamic) / (considered - dynamic)
            if considered - dynamic
            else 0.0,
            "by_reason": {
                reason: {
                    "calls": reasons[kind, reason],
                    "share": reasons[kind, reason] / considered if considered else 0.0,
                }
                for reason in UNRESOLVED_REASONS
            },
        }
    top = Counter(c["callee"] for c in calls if source_kind(c["file_path"]) == "library")
    return {
        "by_source_kind": rows,
        "library_top": [{"callee": k, "calls": n} for k, n in top.most_common(TOP)],
    }


def jedi_decision(report: dict[str, Any], low_precision: float) -> dict[str, Any]:
    share = report["by_source_kind"]["library"]["share_without_dynamic"]
    run = share > JEDI_UNRESOLVED_THRESHOLD or low_precision < JEDI_LOW_PRECISION_THRESHOLD
    return {
        "library_share_without_dynamic": share,
        "threshold": JEDI_UNRESOLVED_THRESHOLD,
        "calls_low_precision": low_precision,
        "low_precision_threshold": JEDI_LOW_PRECISION_THRESHOLD,
        "run_jedi": run,
    }


def review_sample(
    calls: list[dict[str, Any]], repo_root: Path, seed: int = REVIEW_SEED
) -> list[dict[str, Any]]:
    """A seeded random sample of unresolved library sites, ready for a verdict."""
    library = sorted(
        (c for c in calls if source_kind(c["file_path"]) == "library"),
        key=lambda c: (c["file_path"], c["line"], c["callee"]),
    )
    chosen = random.Random(seed).sample(library, min(REVIEW_SIZE, len(library)))
    lines: dict[str, list[str]] = {}
    out = []
    for number, call in enumerate(sorted(chosen, key=lambda c: (c["file_path"], c["line"])), 1):
        path = call["file_path"]
        if path not in lines:
            lines[path] = (repo_root / path).read_text(encoding="utf-8").splitlines()
        out.append(
            {
                "id": f"U{number:02d}",
                **call,
                "text": lines[path][call["line"] - 1].strip(),
                "reason_correct": None,
                "note": "",
            }
        )
    return out


def format_report(report: dict[str, Any], decision: dict[str, Any] | None = None) -> str:
    lines = [
        "| Source kind | Calls | Builtin | Resolved | Unresolved | Share % | "
        + " | ".join(f"{r} %" for r in UNRESOLVED_REASONS)
        + " | Share without dynamic % |",
        "|---" * (7 + len(UNRESOLVED_REASONS)) + "|",
    ]
    for kind, row in report["by_source_kind"].items():
        reasons = " | ".join(
            f"{row['by_reason'][r]['calls']:,} ({100 * row['by_reason'][r]['share']:.1f})"
            for r in UNRESOLVED_REASONS
        )
        lines.append(
            f"| {kind} | {row['calls']:,} | {row['builtin']:,} | {row['resolved']:,} | "
            f"{row['unresolved']:,} | {100 * row['share']:.1f} | {reasons} | "
            f"{100 * row['share_without_dynamic']:.1f} |"
        )
    lines += ["", "Most frequent unresolved callees in library code:"]
    lines += [f"- `{' '.join(t['callee'].split())}`: {t['calls']}" for t in report["library_top"]]
    if decision is not None:
        lines += [
            "",
            f"Jedi rule: library share without dynamic_callable "
            f"{100 * decision['library_share_without_dynamic']:.1f}% (run if above "
            f"{100 * decision['threshold']:.0f}%); CALLS low precision "
            f"{100 * decision['calls_low_precision']:.1f}% (run if below "
            f"{100 * decision['low_precision_threshold']:.0f}%): "
            + ("run Jedi (4.9)" if decision["run_jedi"] else "skip Jedi"),
        ]
    return "\n".join(lines)
