"""Eval 2, Phase 5: several runs side by side: the spread, the limits, and what moved."""

import json
from pathlib import Path
from typing import Any

import pytest

from codegraph.evaluation import baseline as bl
from codegraph.evaluation import judge_v2 as j2
from codegraph.evaluation import release as rl
from codegraph.evaluation.build import DatasetPaths

ROOT = Path(__file__).resolve().parents[1] / "evals/fastapi-0124309"
RESULTS = ROOT / "release/results"
NAMES = [f"release-v2-baseline-{n}" for n in (1, 2, 3)]


def load(name: str, model: str = "claude-haiku-5-5") -> tuple[dict[str, Any], dict[str, Any]]:
    run = RESULTS / f"{name}.json"
    judged = j2.judgments_path(run, model)
    return json.loads(run.read_text("utf-8")), json.loads(judged.read_text("utf-8"))


def write(names: list[str], model: str) -> str:
    runs, judgments = zip(*(load(n, model) for n in names), strict=True)
    older = [c.id for c in rl.read_release(DatasetPaths(ROOT))[0]]
    return bl.report(names, runs, judgments, older, rl.case_cost)


@pytest.mark.parametrize(
    ("names", "model"), [(NAMES, "claude-haiku-5-5"), (NAMES[:1], "claude-sonnet-5-6")]
)
def test_the_committed_reports_are_what_the_runs_give(names: list[str], model: str) -> None:
    text = write(names, model)
    assert (RESULTS / f"release-v2-baseline.{model}.md").read_text("utf-8") == text
    assert ("## Limits" in text) == (len(names) > 1)  # one run has no spread


def test_every_run_is_uncached_and_of_the_frozen_set() -> None:
    manifest = rl.read_release(DatasetPaths(ROOT), "v2")[1]
    for name in NAMES:
        run, judgments = load(name)
        assert run["cache"] is False and run["dataset"]["sha256"] == manifest["sha256"]
        assert judgments["run_sha256"] == j2.file_sha256(RESULTS / f"{name}.json")


def test_the_larger_spread_is_used() -> None:
    assert bl.spread([50.0, 60.0, 70.0], [[50.0, 60.0, 70.0]]) == pytest.approx(10.0)
    # the totals agree by chance, but the cases move
    assert bl.spread([50.0, 50.0], [[0.0, 100.0], [100.0, 0.0]]) == pytest.approx(50.0)
    assert bl.spread([50.0], [[50.0]]) == 0.0


def test_measures_leave_out_unscored_cases_and_limits_round_away() -> None:
    runs = [{"a": 1.0, "b": 0.0}, {"a": 1.0, "b": None}]
    m = bl.measure(runs, ["a", "b"])
    assert m["per_run"] == [50.0, 100.0] and m["n"] == [2, 1]
    assert bl.limit({"mean": 65.2, "spread": 4.7}) == 55  # 55.8
    assert bl.limit({"mean": 6.9, "spread": 1.8}, lower_is_better=True) == 11


def test_judges_and_sets_are_never_mixed() -> None:
    run, haiku = load(NAMES[0])
    _, sonnet = load(NAMES[0], "claude-sonnet-5-6")
    with pytest.raises(ValueError, match="one judge"):
        bl.report(["a", "b"], [run, run], [haiku, sonnet], [], rl.case_cost)
    other = {**run, "dataset": {**run["dataset"], "sha256": "x"}}
    with pytest.raises(ValueError, match="different release sets"):
        bl.report(["a", "b"], [run, other], [haiku, haiku], [], rl.case_cost)


def test_a_change_is_judged_on_the_same_cases() -> None:
    before = [load(NAMES[0])[1]]
    same = bl.compare_systems(before, before, ("a", "b"))
    assert "+0.0 [+0.0, +0.0]" in same and "clear |" not in same
    changed = json.loads(json.dumps(before[0]))
    for row in changed["cases"]:
        row["metrics"]["fully_correct"] = 1.0
    changed["cases"] = changed["cases"][:-1]  # a case only one of them has is left out
    text = bl.compare_systems(before, [changed], ("a", "b"))
    assert "**All** (101)" in text and "clear |" in text and "**Less often** (0): none." in text
    assert "release-v1's" not in text and "(0)\n\n|" not in text  # no empty or repeated group
    one = changed["cases"][0]["case"]
    alone = {**before[0], "cases": [r for r in before[0]["cases"] if r["case"] == one]}
    assert ", clear" not in bl.compare_systems([alone], [changed], ("a", "b"))  # one case
    unnamed = bl.compare_systems(before, [changed], ("a", "b"), name_cases=False)
    assert "**Less often** (0)\n" in unnamed and "conv-" not in unnamed
    _, sonnet = load(NAMES[0], "claude-sonnet-5-6")
    with pytest.raises(ValueError, match="one judge"):
        bl.compare_systems(before, [sonnet], ("a", "b"))


# --- the answer score (retrieval-v2) ---


@pytest.mark.parametrize(
    ("coverage", "wrong", "invented", "score"),
    [
        (1.0, 0.0, None, 1.0),
        (1.0, 1.0, None, 0.5),  # everything said, and something false
        (2 / 3, 0.0, None, 2 / 3),
        (2 / 3, 1.0, None, 1 / 3),
        (0.0, 0.0, None, 0.0),  # a refusal of a question that has an answer
        (1.0, 0.0, 0.0, 1.0),  # a missing feature, rightly refused
        (0.5, 1.0, 1.0, 0.0),  # an invented feature, whatever else it says
    ],
)
def test_answer_score_is_the_users_formula(coverage, wrong, invented, score) -> None:
    metrics = {"essential_coverage": coverage, "wrong_claim": wrong, "invented": invented}
    assert bl.answer_score(metrics) == pytest.approx(score)


@pytest.mark.parametrize("run", ["1", "2", "3"])
def test_the_split_adds_up_and_the_saved_judgments_are_left_alone(run) -> None:
    saved = load(f"release-v2-baseline-{run}")[1]
    before = json.dumps(saved)
    rows = bl.judged(saved)
    assert json.dumps(saved) == before and len(rows) == 102
    for row in rows.values():
        if "metrics" not in row:  # the judge could not score it: left out of every average
            continue
        m = row["metrics"]
        assert m["fully_correct"] + m["incomplete"] + m["wrong_claim"] == 1
        assert m["fully_correct"] <= m["answer_score"] <= 1
