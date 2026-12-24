"""Eval 2, E2.6: the blind sheet: its selection, what it shows, and what it refuses."""

import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
import yaml

from codegraph.evaluation import judge_sheet as js
from codegraph.evaluation import points_v2 as p2
from codegraph.evaluation import release as rl
from codegraph.evaluation.build import DatasetPaths
from codegraph.evaluation.judge_v2 import cases_of, is_fixed_refusal

ROOT = Path(__file__).resolve().parents[1] / "evals/fastapi-0124309"


def _run(name: str) -> dict[str, Any]:
    return json.loads((ROOT / f"{name}.json").read_text(encoding="utf-8"))


RUNS = {
    n: {js.record_key(q): q for q in _run(n)["questions"]}
    for names in js.RUNS.values()
    for n in names
}
RELEASE = cases_of(_run("release/results/release-v1-dstar-fix1"))
CHOSEN = js.select(RUNS, RELEASE)
POINTS = p2.apply_edits(rl.key_points(DatasetPaths(ROOT)), p2.read_edits(ROOT))
_v1, _verified, _ = rl.load_sources(DatasetPaths(ROOT))
ITEMS = {**_v1, **_verified}


def test_the_selection_is_fixed_and_matches_the_committed_key() -> None:
    assert js.select(RUNS, RELEASE) == CHOSEN
    key = json.loads((ROOT / js.SHEET_DIR / "key.json").read_text(encoding="utf-8"))
    assert [js.SheetItem(**i) for i in key["items"]] == CHOSEN


def test_48_answers_in_two_equal_halves_that_share_no_question() -> None:
    assert Counter(c.group for c in CHOSEN) == js.GROUPS
    halves = {h: {c.question_id for c in CHOSEN if c.half == h} for h in ("tune", "held")}
    assert Counter(c.half for c in CHOSEN) == {"tune": 24, "held": 24}
    assert not halves["tune"] & halves["held"]


def test_no_answer_was_reported_or_discussed_before_the_grading() -> None:
    reported = {r["answer"]["answer"].strip() for r in RELEASE}
    for c in CHOSEN:
        text = RUNS[c.run][c.record]["answer"]["answer"].strip()
        assert text not in reported and not is_fixed_refusal(text), c.label
        assert c.question_id not in js.DISCUSSED


def test_the_packet_hides_the_run_the_verdicts_and_the_roles() -> None:
    packet = (ROOT / js.SHEET_DIR / "packet.md").read_text(encoding="utf-8")
    names = {Path(c.run).name for c in CHOSEN}
    assert not [n for n in names if n in packet]
    assert "(essential)" not in packet and "(supporting)" not in packet
    assert packet.count("\n## A") == 48


def test_a_new_sheet_is_empty_and_an_old_one_is_kept(tmp_path: Path) -> None:
    class NoContext:
        def context(self, record: Any) -> str:
            return ""

        def code(self, record: Any, item: Any) -> str:
            return ""

    contexts: Any = {name: NoContext() for name in RUNS}
    js.write_sheet(tmp_path, CHOSEN, RUNS, ITEMS, POINTS, contexts)
    sheet = yaml.safe_load((tmp_path / "sheet.yaml").read_text(encoding="utf-8"))
    by_label = {c.label: POINTS[c.question_id] for c in CHOSEN}
    problems = js.sheet_problems(sheet, by_label)
    assert len(problems) == sum(
        len(p.points) + len(p.must_not_claim) + 2 for p in by_label.values()
    )  # nothing is filled in for the grader
    (tmp_path / "sheet.yaml").write_text("A01: graded\n", encoding="utf-8")
    js.write_sheet(tmp_path, CHOSEN, RUNS, ITEMS, POINTS, contexts)
    assert (tmp_path / "sheet.yaml").read_text(encoding="utf-8") == "A01: graded\n"


@pytest.mark.parametrize(
    ("field", "value", "ok"),
    [
        ("points", {"K0": "stated"}, True),
        ("points", {"K0": "covered"}, False),
        ("wrong_claims", ["a claim"], True),
        ("wrong_claims", None, False),
        ("must_not_claim", {"M0": False}, True),
        ("must_not_claim", {"M0": "no"}, False),
        ("not_found", "in_context", True),
        ("not_found", None, False),
    ],
)
def test_grades_outside_the_rubric_are_reported(field: str, value: Any, ok: bool) -> None:
    points = p2.PointsV2(
        reference_sha256="x",
        points=(p2.PointV2(role="essential", text="t"),),
        must_not_claim=("c",),
    )
    good = {
        "points": {"K0": "missing"},
        "wrong_claims": [],
        "must_not_claim": {"M0": True},
        "not_found": "none",
    }
    assert (js.sheet_problems({"A01": {**good, field: value}}, {"A01": points}) == []) == ok
