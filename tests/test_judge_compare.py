"""Eval 2, Phase 3: comparing a model's marks with the sheet."""

import json
from pathlib import Path
from typing import Any

import yaml

from codegraph.evaluation import judge_compare as jp
from codegraph.evaluation import judge_sheet as js
from codegraph.evaluation import points_v2 as p2

ROOT = Path(__file__).resolve().parents[1] / "evals/fastapi-0124309"
FOLDER = ROOT / js.SHEET_DIR
RULES = jp.read_rules(FOLDER)
KP = p2.PointsV2(
    reference_sha256="x",
    points=(
        p2.PointV2(role="essential", text="first"),
        p2.PointV2(role="essential", text="second"),
        p2.PointV2(role="supporting", text="third"),
    ),
)


def item(label: str = "A03", half: str = "tune") -> js.SheetItem:
    return js.SheetItem(label, "lookup", "run", "q", "q", half)


def entry(*points: str, wrong: tuple[str, ...] = (), not_found: str = "none") -> dict[str, Any]:
    marks = {f"K{i}": v for i, v in enumerate(points)}
    note = f"note on {points}"
    return {"points": marks, "wrong_claims": list(wrong), "not_found": not_found, "notes": note}


def row(*points: str, wrong: tuple[str, ...] = (), not_found: tuple[str, ...] = ()) -> Any:
    return {
        "marks": {
            "points": [{"index": i, "quote": f"q{i}", "verdict": v} for i, v in enumerate(points)],
            "wrong_claims": [{"quote": w, "evidence": "e", "why": "w"} for w in wrong],
            "must_not_claim": [],
            "not_found": [{"quote": "x", "verdict": v, "evidence": ""} for v in not_found],
        }
    }


def run(sheet: Any, model: Any, rules: jp.Rules = RULES, label: str = "A03") -> dict[str, Any]:
    return jp.compare([item(label)], {"q": KP}, {label: sheet}, {label: model}, rules)


def test_directions_of_points_and_fully_correct() -> None:
    out = run(entry("stated", "missing", "stated"), row("stated", "stated", "missing"))
    both = out["agreement"]["all/both"]
    assert (both["points"]["lenient"], both["points"]["strict"]) == (1, 1)
    assert both["fully_correct"]["lenient"] == 1  # K1 is what the sheet found missing
    assert both["wrong_claims"]["agree"] == 1.0
    assert "all/held" not in out["agreement"]


def test_a_missed_wrong_claim_is_lenient_and_an_extra_one_strict() -> None:
    ok = ("stated", "stated", "stated")
    missed = run(entry(*ok, wrong=("it runs twice",)), row(*ok))
    assert missed["agreement"]["all/both"]["wrong_claims"]["lenient"] == 1
    extra = run(entry(*ok), row(*ok, wrong=("it runs twice",)))
    assert extra["agreement"]["all/both"]["fully_correct"]["strict"] == 1
    same = run(entry(*ok, wrong=("So it runs twice",)), row(*ok, wrong=("it runs twice",)))
    assert same["differences"] == []


def test_the_same_mistake_marked_as_point_or_claim_agrees_on_the_answer() -> None:
    out = run(
        entry("stated", "contradicted", "stated"), row("stated", "missing", "stated", wrong=("c",))
    )
    assert out["agreement"]["all/both"]["wrong_claims"]["agree"] == 1.0
    assert [d["direction"] for d in out["differences"]] == ["lenient", "other"]


def test_the_first_unnecessary_thing_not_found_is_compared() -> None:
    ok = ("stated", "stated", "stated")
    out = run(entry(*ok, not_found="needed"), row(*ok, not_found=("needed", "not_asked")))
    assert out["agreement"]["all/both"]["not_found"]["strict"] == 1
    reason = run(entry(*ok, not_found="in_context"), row(*ok, not_found=("not_asked",)))
    both = reason["agreement"]["all/both"]
    assert both["not_found"]["agree"] == 1.0 and both["not_found_reason"]["other"] == 1
    model = {**row(*ok), "not_found_unscored": ["x"]}
    assert run(entry(*ok), model)["agreement"]["all/both"]["not_found"]["n"] == 0


def test_excluded_and_borderline_marks() -> None:
    rules = RULES.model_copy(update={"excluded": {"A03": ("K2",)}, "borderline": {"A03": ("K1",)}})
    out = run(entry("stated", "missing", "stated"), row("stated", "stated", "missing"), rules)
    assert out["agreement"]["all/both"]["points"]["n"] == 2
    clear = out["agreement"]["clear/both"]
    assert clear["points"]["n"] == 1 and clear["fully_correct"]["agree"] == 1.0
    assert [d["borderline"] for d in out["differences"]] == [True]


def test_counts_can_be_kept_to_the_answers_every_model_scored() -> None:
    args = (entry("stated", "missing", "stated"), row("stated", "stated", "stated"))
    sheet, model = {"A03": args[0]}, {"A03": args[1]}
    out = jp.compare([item()], {"q": KP}, sheet, model, RULES, counted=set())
    assert out["agreement"] == {} and len(out["differences"]) == 1


def test_withheld_answers_are_never_shown() -> None:
    label = RULES.withheld[0]
    out = run(entry("stated", "missing", "stated"), row("stated", "stated", "stated"), label=label)
    assert label not in jp.format_comparison(out, "m")
    assert label not in jp.format_differences({"m": out}, None, but=RULES.withheld)
    assert label in jp.format_differences({"m": out}, RULES.withheld, but=())


def test_the_committed_rules_and_sheet_fit_the_selection() -> None:
    key = json.loads((FOLDER / "key.json").read_text(encoding="utf-8"))
    labels = {i["label"] for i in key["items"]}
    assert len(RULES.withheld) == 12 and set(RULES.withheld) <= labels
    assert set(RULES.borderline) | set(RULES.excluded) <= labels
    assert "human review pending" in RULES.graded_by
    sheet = yaml.safe_load((FOLDER / "sheet.yaml").read_text(encoding="utf-8"))
    assert set(sheet) == labels
    for table in (RULES.borderline, RULES.excluded):
        for name, marks in table.items():
            assert all(m == "not_found" or m in sheet[name]["points"] for m in marks)
