"""Stage 8.3: choosing the answers to hand-grade, the packet and sheet, and agreement."""

from pathlib import Path
from typing import Any

import pytest

from codegraph.evaluation.dataset import read_items
from codegraph.evaluation.judge import KeyPoint, KeyPoints, RepoLines, reference_sha256
from codegraph.evaluation.judge_check import (
    CATEGORIES,
    PER_CATEGORY,
    build_packet,
    cohen_kappa,
    compare_check,
    format_check,
    read_key,
    read_sheet,
    repeatability,
    select_items,
    sheet_problems,
    write_check,
)

ROOT = Path(__file__).resolve().parents[1]
ITEMS = {i.id: i for i in read_items(ROOT / "evals/fastapi-0124309/v1.jsonl")}
DEV = [i for i in ITEMS.values() if i.split == "dev"]
ANSWER = (
    "It sends 422 with the errors. The handler builds it (fastapi/exception_handlers.py:20-26)."
)


def question(item: Any, status: str = "answered") -> dict[str, Any]:
    return {"id": item.id, "answer": {"answer": ANSWER, "status": status}}


def runs(refused: tuple[str, ...] = ()) -> dict[str, dict[str, Any]]:
    a = {"questions": [question(i) for i in DEV]}
    b = {"questions": [question(i, "refused" if i.id in refused else "answered") for i in DEV]}
    return {"run-a": a, "run-b": b}


POINTS = {
    i.id: KeyPoints(
        reference_sha256=reference_sha256(i),
        source="test",
        reviewed_by="claude",
        points=(KeyPoint(role="essential", text="A."), KeyPoint(role="supporting", text="B.")),
    )
    for i in DEV
}


def test_selection_is_fixed_balanced_and_paired_by_question() -> None:
    first = select_items(runs(("lookup-004",)), ITEMS)
    assert first == select_items(runs(("lookup-004",)), ITEMS)  # seeded
    assert len(first) == 2 * PER_CATEGORY * len(CATEGORIES)
    assert [c.label for c in first] == [f"A{i:02d}" for i in range(1, 25)]
    questions = {c.question_id for c in first}
    assert "lookup-004" not in questions  # refused in one run
    for category in CATEGORIES:
        assert sum(ITEMS[q].category == category for q in questions) == PER_CATEGORY
    for qid in questions:
        pair = [c for c in first if c.question_id == qid]
        assert {c.run for c in pair} == {"run-a", "run-b"}
        assert len({c.half for c in pair}) == 1  # a question is in one half only
        assert sum(c.faithfulness for c in pair) == 1
    assert sum(c.half == "tune" for c in first) == 12
    assert sum(c.faithfulness and c.run == "run-a" for c in first) == 6


def test_selection_needs_enough_questions_per_category() -> None:
    lookups = tuple(i.id for i in DEV if i.category == "lookup")
    with pytest.raises(ValueError, match="lookup"):
        select_items(runs(lookups), ITEMS)


@pytest.fixture
def repo(tmp_path: Path) -> RepoLines:
    target = tmp_path / "repo" / "fastapi" / "exception_handlers.py"
    target.parent.mkdir(parents=True)
    target.write_text("\n".join(f"line {n}" for n in range(1, 31)) + "\n")
    return RepoLines(tmp_path / "repo")


def test_packet_is_blind_and_the_sheet_matches_it(tmp_path: Path, repo: RepoLines) -> None:
    r = runs()
    check = select_items(r, ITEMS)
    packet, sheet = build_packet(check, r, ITEMS, POINTS, repo)
    assert "run-a" not in packet and "run-b" not in packet and 'judge"' not in packet
    assert packet.count("\n## A") == 24
    graded = [c for c in check if c.faithfulness]
    entry = sheet[graded[0].label]
    assert entry["correctness"]["points"] == {"K0": None, "K1": None}
    assert list(entry["faithfulness"]) == ["S0", "S1"]  # numbered as the judge numbers them
    assert "faithfulness" not in sheet[next(c for c in check if not c.faithfulness).label]
    assert "   20 | line 20" in packet
    write_check(tmp_path / "check", check, packet, sheet)
    assert read_key(tmp_path / "check") == check
    assert read_sheet(tmp_path / "check") == sheet
    assert (tmp_path / "check" / "sheet.yaml").read_text().startswith("# Grading sheet")
    problems, _ = sheet_problems(read_sheet(tmp_path / "check"), check)
    assert f"{check[0].label} K0: None is not one of" in problems[0]


def test_kappa() -> None:
    assert cohen_kappa(["a", "b", "a", "b"], ["a", "b", "a", "b"]) == 1.0
    assert cohen_kappa(["a", "a", "b", "b"], ["a", "b", "a", "b"]) == 0.0
    assert cohen_kappa(["a"] * 3, ["a"] * 3) is None  # one label throughout: undefined
    assert cohen_kappa([], []) is None
    # 8 of 10 agree; marginals 6/4 and 6/4: expected 0.52.
    a = ["y"] * 5 + ["n"] + ["y"] + ["n"] * 3
    b = ["y"] * 5 + ["y"] + ["n"] + ["n"] * 3
    assert cohen_kappa(a, b) == pytest.approx((0.8 - 0.52) / 0.48)


def judged_runs(check: list[Any]) -> dict[str, dict[str, Any]]:
    """Every answer judged: K0 covered, K1 missing; S0 a supported claim, S1 partly."""
    r = runs()
    for run in r.values():
        for q in run["questions"]:
            q["judge"] = {
                "correctness": {
                    "points": [{"verdict": "covered"}, {"verdict": "missing"}],
                    "label": "correct",
                    "score": 1.0,
                    "errors": [],
                },
                "faithfulness": {
                    "sentences": [
                        {"text": "s0", "claim": True, "verdict": "supported", "reason": ""},
                        {"text": "s1", "claim": True, "verdict": "partly", "reason": "narrow"},
                    ]
                },
            }
    return r


def filled_sheet(check: list[Any]) -> dict[str, Any]:
    sheet = {}
    for c in check:
        entry: dict[str, Any] = {
            "correctness": {"points": {"K0": "covered", "K1": "missing"}, "errors": []},
            "notes": "",
        }
        if c.faithfulness:
            entry["faithfulness"] = {
                "S0": {"claim": True, "verdict": "supported"},
                "S1": {"claim": True, "verdict": "partly"},
            }
        sheet[c.label] = entry
    return sheet


def test_full_agreement_and_one_disagreement() -> None:
    check = select_items(runs(), ITEMS)
    r = judged_runs(check)
    sheet = filled_sheet(check)
    assert sheet_problems(sheet, check, POINTS) == ([], [])
    report = compare_check(check, sheet, r, POINTS)
    overall = report["halves"]["all"]
    assert overall["points"]["agree"] == 1.0 and overall["labels"]["agree"] == 1.0
    assert overall["sentences"]["n"] == 24 and overall["sentences"]["kappa"] == 1.0
    assert overall["correctness_mae"] == 0.0

    held = next(c for c in check if c.half == "held" and c.faithfulness)
    sheet[held.label]["correctness"]["points"]["K0"] = "contradicted"
    sheet[held.label]["faithfulness"]["S1"]["verdict"] = "unsupported"
    report = compare_check(check, sheet, r, POINTS)
    assert report["halves"]["tune"]["points"]["agree"] == 1.0
    assert report["halves"]["held"]["points"]["confusion"] == {"contradicted->covered": 1}
    assert report["halves"]["held"]["labels"]["confusion"] == {"incorrect->correct": 1}
    text = format_check(report, "judge-v1")
    assert f"{held.label} (held" in text and "K0: contradicted -> covered" in text
    assert "S1: unsupported -> partly (narrow)" in text


def test_an_unjudged_answer_is_an_error() -> None:
    check = select_items(runs(), ITEMS)
    with pytest.raises(ValueError, match="has not been judged"):
        compare_check(check, filled_sheet(check), runs(), POINTS)


def test_a_missing_supporting_point_is_left_out_and_an_essential_one_stops() -> None:
    check = select_items(runs(), ITEMS)
    r = judged_runs(check)
    sheet = filled_sheet(check)
    first = check[0].label
    del sheet[first]["correctness"]["points"]["K1"]  # supporting
    problems, warnings = sheet_problems(sheet, check, POINTS)
    assert problems == [] and warnings == [f"{first} K1: not in the sheet (supporting point)"]
    report = compare_check(check, sheet, r, POINTS)
    row = next(x for x in report["rows"] if x["label"] == first)
    assert row["ungraded"] == ["K1"] and row["points"] == [("covered", "covered")]
    assert report["halves"]["all"]["points"]["n"] == 2 * 24 - 1
    del sheet[first]["correctness"]["points"]["K0"]  # essential
    problems, _ = sheet_problems(sheet, check, POINTS)
    assert problems == [f"{first} K0: not in the sheet (essential point)"]


def test_repeatability_compares_the_judge_with_itself(monkeypatch, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    check = select_items(runs(), ITEMS)
    r = judged_runs(check)
    flipped = check[0]

    def fake_judge_record(record, item, kp, judge, repo):  # type: ignore[no-untyped-def]
        out = {k: v for k, v in record["judge"].items()}
        if record["id"] == flipped.question_id:
            out["correctness"] = {
                **out["correctness"],
                "points": [{"verdict": "missing"}] * 2,
                "label": "incorrect",
            }
        return out

    monkeypatch.setattr("codegraph.evaluation.judge.judge_record", fake_judge_record)
    again = repeatability(check, r, ITEMS, POINTS, judge=None, repo=RepoLines(tmp_path))
    # Both answers of the flipped question change K0 (covered -> missing); K1 stays missing.
    assert again["points"]["n"] == 48 and again["points"]["agree"] == pytest.approx(46 / 48)
    assert again["labels"]["confusion"] == {"correct->incorrect": 2}
    assert again["sentences"]["agree"] == 1.0 and again["sentences"]["n"] == 24
