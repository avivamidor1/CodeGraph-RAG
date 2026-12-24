"""Eval 2, Phase 3: judge-v2's models against the filled sheet of ``judge/check-v2/``.

``comparison-rules.yaml`` was written before any model judged these answers: what is excluded,
which marks the grader called borderline (reported with and without them), who graded, and
which answers are ``withheld`` because a person will still grade them blind. Their details go
into a file of their own, and ``format_comparison`` never names them.

A difference has a direction. **Lenient**: the model credits what the sheet does not (a point, a
fully correct answer), misses a wrong claim the sheet has, or excuses a "not found" the sheet
calls unnecessary. **Strict**: the opposite.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict

from codegraph.evaluation.judge_check import cohen_kappa
from codegraph.evaluation.judge_sheet import SheetItem
from codegraph.evaluation.judge_v2 import quoted_in
from codegraph.evaluation.points_v2 import PointsV2

RULES_FILE = "comparison-rules.yaml"
FIELDS = ("points", "fully_correct", "wrong_claims", "not_found", "not_found_reason")
SAID = {
    "points": "Key points",
    "fully_correct": "Fully correct",
    "wrong_claims": "Has a wrong claim",
    "not_found": '"Not found" unnecessary or not',
    "not_found_reason": '"Not found", exact mark',
}
Direction = Literal["lenient", "strict", "other"]


class Rules(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    graded_by: str
    grader_had_seen: str
    excluded: dict[str, tuple[str, ...]]
    borderline: dict[str, tuple[str, ...]]
    withheld: tuple[str, ...]


def read_rules(directory: Path) -> Rules:
    return Rules.model_validate(yaml.safe_load((directory / RULES_FILE).read_text("utf-8")))


@dataclass(frozen=True)
class Grade:
    """One side's marks of one answer, in the sheet's terms."""

    points: Mapping[str, str]  # K0 ...: stated, missing, contradicted
    claims: tuple[str, ...]  # wrong claims beyond contradicted points
    asserted: tuple[str, ...]  # must-not-claim entries it makes
    not_found: str | None  # None: not scored
    reasons: Mapping[str, str] = field(default_factory=dict)

    def wrong(self, skip: Sequence[str] = ()) -> bool:
        contradicted = any(v == "contradicted" for k, v in self.points.items() if k not in skip)
        return contradicted or bool(self.claims) or bool(self.asserted)

    def fully_correct(self, points: PointsV2, skip: Sequence[str] = ()) -> bool:
        essential = [f"K{i}" for i, p in enumerate(points.points) if p.role == "essential"]
        stated = all(self.points[k] == "stated" for k in essential if k not in skip)
        return stated and not self.wrong(skip)


def from_sheet(entry: Mapping[str, Any]) -> Grade:
    asserted = tuple(k for k, v in (entry.get("must_not_claim") or {}).items() if v)
    note = " ".join(str(entry.get("notes") or "").split())
    return Grade(
        points=dict(entry["points"]),
        claims=tuple(entry["wrong_claims"]),
        asserted=asserted,
        not_found=entry["not_found"],
        reasons={"all": note},
    )


def from_judgment(row: Mapping[str, Any]) -> Grade:
    """The sheet asks for the first unnecessary thing not found, so that is what is read."""
    marks = row["marks"]
    reasons = {f"K{p['index']}": p["quote"] for p in marks["points"]}
    for claim in marks["wrong_claims"]:
        reasons[claim["quote"]] = f"{claim['why']} Proof: {claim['evidence']!r}"
    verdict: str | None = None
    if "not_found_unscored" not in row:
        found = marks["not_found"]
        first = next((n for n in found if n["verdict"] != "needed"), found[0] if found else None)
        verdict = first["verdict"] if first else "none"
        if first:
            proof = f" Proof: {first['evidence']!r}" if first["evidence"] else ""
            reasons["not_found"] = f"{first['quote']!r}.{proof}"
    return Grade(
        points={f"K{p['index']}": p["verdict"] for p in marks["points"]},
        claims=tuple(c["quote"] for c in marks["wrong_claims"]),
        asserted=tuple(f"M{c['index']}" for c in marks["must_not_claim"] if c["asserted"]),
        not_found=verdict,
        reasons=reasons,
    )


def unnecessary(mark: str) -> str:
    return "none" if mark == "none" else "needed" if mark == "needed" else "unnecessary"


def _direction(name: str, sheet: str, model: str) -> Direction:
    if name in ("points", "fully_correct"):
        good = "stated" if name == "points" else "yes"
        if model == good:
            return "lenient"
        if sheet == good:
            return "strict"
        return "strict" if model == "contradicted" else "lenient"
    if name == "wrong_claims":
        return "lenient" if sheet == "yes" else "strict"
    before, after = unnecessary(sheet) == "unnecessary", unnecessary(model) == "unnecessary"
    return "other" if before == after else "lenient" if before else "strict"


def _yes(value: bool) -> str:
    return "yes" if value else "no"


def pairs(
    item: SheetItem, points: PointsV2, sheet: Grade, model: Grade, skip: Sequence[str]
) -> list[tuple[str, str, str, str]]:
    """(field, what, the sheet's mark, the model's), without the marks in ``skip``."""
    out = [("points", k, v, model.points[k]) for k, v in sheet.points.items() if k not in skip]
    out.append(
        (
            "fully_correct",
            "answer",
            _yes(sheet.fully_correct(points, skip)),
            _yes(model.fully_correct(points, skip)),
        )
    )
    out.append(("wrong_claims", "answer", _yes(sheet.wrong(skip)), _yes(model.wrong(skip))))
    if model.not_found is not None and sheet.not_found is not None and "not_found" not in skip:
        a, b = sheet.not_found, model.not_found
        out.append(("not_found", "answer", unnecessary(a), unnecessary(b)))
        out.append(("not_found_reason", "answer", a, b))
    return out


def agreement(rows: Sequence[tuple[str, str, str, str]]) -> dict[str, dict[str, Any]]:
    out = {}
    for name in FIELDS:
        marks = [(a, b) for f, _, a, b in rows if f == name]
        ways = [_direction(name, a, b) for a, b in marks if a != b]
        out[name] = {
            "n": len(marks),
            "agree": sum(a == b for a, b in marks) / len(marks) if marks else None,
            "kappa": cohen_kappa([a for a, _ in marks], [b for _, b in marks]),
            "lenient": ways.count("lenient"),
            "strict": ways.count("strict"),
            "other": ways.count("other"),
        }
    return out


def _claims(sheet: Grade, model: Grade) -> list[dict[str, Any]]:
    """Wrong claims only one side lists. Two quotes that hold each other are one claim. A claim
    of the model beside a point that only the sheet calls contradicted is likely that same
    mistake, so it is neither lenient nor strict."""

    def same(a: str, b: str) -> bool:
        return quoted_in(a, b) or quoted_in(b, a)

    missed = [c for c in sheet.claims if not any(same(c, m) for m in model.claims)]
    extra = [c for c in model.claims if not any(same(c, s) for s in sheet.claims)]
    known = any(
        v == "contradicted" and model.points[k] != "contradicted" for k, v in sheet.points.items()
    )
    way = "other" if known else "strict"
    return [{"claim": c, "direction": "lenient", "model_reason": ""} for c in missed] + [
        {"claim": c, "direction": way, "model_reason": model.reasons.get(c, "")} for c in extra
    ]


def compare(
    items: Sequence[SheetItem],
    points: Mapping[str, PointsV2],  # by question id
    sheet: Mapping[str, Mapping[str, Any]],
    rows: Mapping[str, Mapping[str, Any]],  # the model's judgments by label
    rules: Rules,
    *,
    counted: set[str] | None = None,  # the answers every model scored; None: all of them
) -> dict[str, Any]:
    kept: dict[tuple[str, str], list[tuple[str, str, str, str]]] = {}
    differences, failed, unscored = [], [], []
    for item in items:
        row = rows[item.label]
        if "marks" not in row:
            failed.append(item.label)
            continue
        kp, human = points[item.question_id], from_sheet(sheet[item.label])
        model = from_judgment(row)
        if model.not_found is None:
            unscored.append(item.label)
        excluded = rules.excluded.get(item.label, ())
        borderline = rules.borderline.get(item.label, ())
        for name, skip in (("all", excluded), ("clear", (*excluded, *borderline))):
            if counted is not None and item.label not in counted:
                continue
            found = pairs(item, kp, human, model, skip)
            for half in ("both", item.half):
                kept.setdefault((name, half), []).extend(found)
        for name, what, a, b in pairs(item, kp, human, model, excluded):
            if a == b or name in ("fully_correct", "wrong_claims", "not_found"):
                continue  # these follow from the marks listed here
            text = kp.points[int(what[1:])].text if name == "points" else ""
            differences.append(
                {
                    "label": item.label,
                    "group": item.group,
                    "half": item.half,
                    "question": item.question_id,
                    "what": what if name == "points" else "not_found",
                    "text": text,
                    "role": kp.points[int(what[1:])].role if name == "points" else "",
                    "sheet": a,
                    "model": b,
                    "direction": _direction(name, a, b),
                    "borderline": (what if name == "points" else "not_found") in borderline,
                    "sheet_reason": human.reasons["all"],
                    "model_reason": model.reasons.get(what if name == "points" else name[:9], ""),
                }
            )
        for claim in _claims(human, model):
            lenient = claim["direction"] == "lenient"
            differences.append(
                {
                    "label": item.label,
                    "group": item.group,
                    "half": item.half,
                    "question": item.question_id,
                    "what": "wrong claim",
                    "text": claim["claim"],
                    "role": "",
                    "sheet": "wrong" if lenient else "not listed",
                    "model": "not listed" if lenient else "wrong",
                    "direction": claim["direction"],
                    "borderline": False,
                    "sheet_reason": human.reasons["all"],
                    "model_reason": claim["model_reason"],
                }
            )
    return {
        "failed": failed,
        "not_found_unscored": unscored,
        "agreement": {
            f"{name}/{half}": agreement(found) for (name, half), found in sorted(kept.items())
        },
        "differences": differences,
    }


def format_comparison(result: Mapping[str, Any], model: str) -> str:
    """Counts only: safe to show before the withheld answers are graded by a person."""
    said = {"all": "with borderline marks", "clear": "without borderline marks"}
    lines = [f"## {model}", ""]
    failed, unscored = result["failed"], result["not_found_unscored"]
    lines.append(f"{len(failed)} answers failed; {len(unscored)} with 'not found' unscored.")
    for name in ("all", "clear"):
        for half in ("both", "tune", "held"):
            if f"{name}/{half}" not in result["agreement"]:
                continue
            lines += [
                "",
                f"**{said[name]}, {half if half != 'both' else 'both halves'}**",
                "",
                "| | n | Agree % | Kappa | Too lenient | Too strict | Other |",
                "|---|---|---|---|---|---|---|",
            ]
            for f, a in result["agreement"][f"{name}/{half}"].items():
                kappa = "-" if a["kappa"] is None else f"{a['kappa']:.2f}"
                agree = "-" if a["agree"] is None else f"{100 * a['agree']:.1f}"
                lines.append(
                    f"| {SAID[f]} | {a['n']} | {agree} | {kappa} | {a['lenient']} | "
                    f"{a['strict']} | {a['other']} |"
                )
    return "\n".join(lines) + "\n"


def format_differences(
    results: Mapping[str, Mapping[str, Any]], labels: Sequence[str] | None, *, but: Sequence[str]
) -> str:
    """Every difference of the answers in ``labels`` (None: all) that are not in ``but``."""
    lines = []
    for model, result in results.items():
        shown = [
            d
            for d in result["differences"]
            if d["label"] not in but and (labels is None or d["label"] in labels)
        ]
        lines += [f"## {model}: {len(shown)} differences", ""]
        for d in sorted(shown, key=lambda d: (d["label"], d["what"])):
            role = f", {d['role']}" if d["role"] else ""
            mark = ", borderline" if d["borderline"] else ""
            lines += [
                f"- **{d['label']} {d['what']}** ({d['question']}, {d['half']}{role}{mark}): "
                f"sheet {d['sheet']}, model {d['model']} (**{d['direction']}**)",
                *([f"  - {d['text']}"] if d["text"] else []),
                f"  - Sheet: {d['sheet_reason'] or '(no note)'}",
                f"  - Model: {d['model_reason'] or '(no words quoted)'}",
            ]
        lines.append("")
    return "\n".join(lines)
