from pathlib import Path
from types import SimpleNamespace

import pytest

from codegraph.decider import Decider
from codegraph.evaluation import decider_eval as de
from codegraph.evaluation import decider_gold as dg
from codegraph.evaluation import decider_metrics as dm
from codegraph.evaluation import decider_sets as ds
from codegraph.evaluation.build import DatasetPaths
from codegraph.evaluation.dataset import read_items
from codegraph.evaluation.retrieval_eval import LocalBackend
from tests.decider_support import ScriptedBackend

ROOT = Path(__file__).resolve().parents[1]
PATHS = DatasetPaths(ROOT / "evals" / "fastapi-0124309")

# --- Metrics -------------------------------------------------------------------------------------


def test_p_yes_prefers_the_backends_probability() -> None:
    assert dm.p_yes(True, 0.3, 0.9) == 0.3
    assert dm.p_yes(True, None, 0.9) == 0.9
    assert dm.p_yes(False, None, 0.9) == pytest.approx(0.1)


def test_percentile_and_mean() -> None:
    assert dm.percentile([1, 2, 3, 4], 50) == 2.5
    assert dm.percentile([10.0], 95) == 10.0
    assert dm.percentile([], 50) is None and dm.mean([]) is None


def test_kappa() -> None:
    assert dm.cohen_kappa(["a", "b", "a", "b"], ["a", "b", "a", "b"]) == 1.0
    assert dm.cohen_kappa(["a", "a", "b", "b"], ["a", "b", "a", "b"]) == pytest.approx(0.0)
    assert dm.cohen_kappa(["a", "a"], ["a", "a"]) == 1.0


def test_confusion_and_per_label() -> None:
    gold, got = ["x", "x", "y"], ["x", "y", "y"]
    assert dm.confusion(gold, got, ["x", "y"]) == {"x": {"x": 1, "y": 1}, "y": {"x": 0, "y": 1}}
    assert dm.per_label(gold, got, ["x"])["x"] == {
        "recall": 0.5,
        "precision": 1.0,
        "gold": 2,
        "predicted": 1,
    }


def test_buckets_and_coverage() -> None:
    pairs = [(0.2, False), (0.6, True), (0.9, True), (0.95, False)]
    assert [b["n"] for b in dm.by_bucket(pairs)] == [1, 1, 2]
    top = dm.coverage(pairs)[-1]
    assert top == {"threshold": 0.9, "coverage": 0.5, "accuracy": 0.5}


def test_sufficiency_scores_all_and_clean() -> None:
    sets = [
        {"gold": True, "p": 0.9, "clean": True},
        {"gold": False, "p": 0.7, "clean": True},
        {"gold": False, "p": 0.2, "clean": False},
    ]
    s = dm.sufficiency_scores(sets, 0.5)
    assert s["all"]["accuracy"] == pytest.approx(2 / 3)
    assert s["all"]["false_sufficient"] == 0.5
    assert s["clean"]["n"] == 2 and s["clean"]["false_sufficient"] == 1.0
    assert dm.sufficiency_scores(sets, 0.8)["all"]["accuracy"] == 1.0


def test_grounding_scores() -> None:
    pairs = [
        {"reference": [0.9, 0.8], "variant": [0.9, 0.1], "changed": 1, "kind": "wrong_value"},
        {"reference": [0.4, 0.9], "variant": [0.2, 0.9], "changed": 1, "kind": "wrong_name"},
    ]
    s = dm.grounding_scores(pairs, 0.5)
    assert s["catch_rate"] == 0.5  # the second variant is flagged, but on the wrong sentence
    assert s["variant_flagged"] == 1.0 and s["false_alarm"] == 0.5
    assert s["accuracy"] == 0.75
    assert s["catch_by_kind"] == {"wrong_name": 0.0, "wrong_value": 1.0}


def test_tuning_picks_the_best_and_breaks_ties_toward_one_half() -> None:
    assert dm.tune(lambda t: 1.0) == 0.5
    assert dm.tune(lambda t: 1.0 if t >= 0.8 else 0.0) == 0.8


# --- A run on the scripted backend, with the committed labels ----------------------------------


def _inputs() -> de.Inputs:
    items = read_items(PATHS.items)
    sets = ds.read_sufficiency(ds.sufficiency_path(PATHS))
    grounding = ds.read_grounding(ds.grounding_path(PATHS))
    ids = {c for s in sets for c in s.chunk_ids}
    ids |= {c.chunk_id for i in items for g in i.resolved_gold for c in g.chunks}
    chunks = {
        i: SimpleNamespace(
            chunk_id=i,
            qualified_name=i,
            location=f"{i}:1-2",
            source=f"source of {i}",
            header="",
            source_kind="library",
        )
        for i in ids
    }
    return de.Inputs(
        items,
        dg.read_test_policy(dg.test_policy_path(PATHS)),
        ds.read_grader_labels(ds.grader_labels_path(PATHS)),
        sets,
        grounding,
        chunks,
    )


@pytest.fixture(scope="module")
def run() -> dict:
    return de.run_decider_eval(
        _inputs(),
        Decider([ScriptedBackend()]),
        LocalBackend(),
        backend="scripted",
        split="dev",
        dataset={"name": "fastapi-0124309-v1"},
        config={},
        decisions=("plan", "grade", "ground"),
        filter_recall=lambda item, policy: {"none": 0.5, "chosen": 1.0},
    )


def test_a_run_covers_every_dev_question_and_decision(run: dict) -> None:
    qs = run["questions"]
    assert len(qs) == 20 and all(q["split"] == "dev" for q in qs)
    assert sum(len(q["grade"]) for q in qs) == 36  # every dev sufficiency set
    assert sum("ground" in q for q in qs) == 17  # every answerable dev question
    assert all(q["errors"] == [] for q in qs)
    labeled = [x for q in qs for g in q["grade"] for x in g.get("labeled", [])]
    assert len(labeled) == 100  # C's top 5 for 20 questions
    assert all(q["ground"]["changed"] is not None for q in qs if "ground" in q)


def test_a_summary_has_every_planned_metric(run: dict) -> None:
    thresholds = de.tuned_thresholds(run)
    s = de.summarize(run, thresholds)
    assert set(s) >= {"route", "tests", "chunks", "sufficiency", "grounding", "calls"}
    assert s["tests"]["recall@10_none"] == 0.5 and s["tests"]["recall@10_chosen"] == 1.0
    assert s["route"]["n"] == 20 and len(s["route"]["coverage"]) == 5
    assert s["calls"]["grade"]["n"] == 36 and s["calls"]["grade"]["uncached"] == 36
    assert set(s["sufficiency"]) == {"at_0.5", "at_tuned"}
    assert "| Route accuracy |" in de.format_comparison([s])


def test_flips_between_identical_runs_are_zero(run: dict) -> None:
    counts = de.flips(run, run)
    assert all(v["flipped"] == 0 for v in counts.values())
    assert counts["route"]["n"] == 20


def test_question_metrics_for_langfuse(run: dict) -> None:
    metrics = run["questions"][0]["metrics"]
    assert {"route_correct", "tests_accepted", "tests_safe", "sufficiency_accuracy"} <= set(metrics)
