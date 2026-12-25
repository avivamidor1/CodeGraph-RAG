"""Stage 8.13: the CI regression gate on committed runs (no API keys, no services)."""

import copy
from pathlib import Path
from typing import Any

import pytest

from codegraph.agent.prompts import AGENT_PROMPT_VERSION
from codegraph.config.settings import Settings
from codegraph.evaluation.gate import (
    Expected,
    GatedRun,
    GateFile,
    Threshold,
    check_gate,
    check_run,
    expected_fingerprint,
    format_gate,
    gate_path,
    read_gate,
)
from codegraph.evaluation.judge_prompts import JUDGE_PROMPT_VERSION

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "evals/fastapi-0124309"
V1_GATE = DATASET / "gate-v1.yaml"  # release-v1's, superseded and kept runnable


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    """The code's defaults, as CI sees them (no .env, no overrides)."""
    for name in [*Settings.model_fields, "decider_prices_per_mtok"]:
        monkeypatch.delenv(name.upper(), raising=False)
    return Settings(_env_file=None)


def expected_for(settings: Settings, **changes: Any) -> Expected:
    base = {
        "fingerprint": expected_fingerprint(settings),
        "judge_prompt_version": JUDGE_PROMPT_VERSION,
        "points_sha256": "points",
        "dataset_sha256": "data",
        "split_sizes": {"dev": 2},
    }
    return Expected(**{**base, **changes})


def question(qid: str, correctness: float) -> dict[str, Any]:
    return {
        "id": qid,
        "category": "lookup",
        "metrics": {"correctness": correctness, "trace_ok": 1.0, "route_correct": 1.0},
        "answer": {
            "status": "answered",
            "cost_usd": 0.003,
            "elapsed_ms": 5000,
            "steps": [],
            "rewrites": 0,
            "tool_calls": [],
        },
    }


def run_of(settings: Settings, correctness: float = 0.9) -> dict[str, Any]:
    return {
        "split": "dev",
        "dataset": {"sha256": "data"},
        "config": copy.deepcopy(expected_fingerprint(settings)),
        "judge": {"prompt_version": JUDGE_PROMPT_VERSION, "points_sha256": "points", "failed": []},
        "questions": [question("q1", correctness), question("q2", correctness)],
    }


GATED = GatedRun(
    name="r",
    split="dev",
    thresholds={
        "correctness": Threshold(min=0.85),
        "trace_ok": Threshold(min=1.0),
        "per_1000_usd": Threshold(max=5.0),
    },
)


def test_a_run_of_this_code_that_is_good_enough_passes(settings: Settings) -> None:
    result = check_run(run_of(settings), GATED, expected_for(settings))
    assert result.passed and result.warnings == []
    assert result.run_hash == result.code_hash
    assert result.values["correctness"] == pytest.approx(0.9)
    assert result.values["per_1000_usd"] == pytest.approx(3.0)


def test_a_changed_agent_fails_until_a_fresh_run(settings: Settings) -> None:
    run = run_of(settings)
    changed = settings.model_copy(update={"agent_max_rewrites": 2, "answer_llm_model": "x"})
    result = check_run(run, GATED, expected_for(changed))
    assert not result.passed and result.run_hash != result.code_hash
    assert "config.options.max_rewrites: 1 in the run, 2 in the code" in result.failures
    assert any(f.startswith("config.config.answer_model") for f in result.failures)
    # a prompt version, a setting outside AgentConfig, a field the run lacks
    run["config"]["agent_prompt_version"] = "v1"
    run["config"]["settings"]["writer_rewrite_effort"] = "medium"
    del run["config"]["config"]["planner_cache"]
    failures = check_run(run, GATED, expected_for(settings)).failures
    now = f"config.agent_prompt_version: 'v1' in the run, {AGENT_PROMPT_VERSION!r} in the code"
    assert now in failures
    assert any("writer_rewrite_effort" in f for f in failures)
    assert any("planner_cache: not in the run" in f for f in failures)


def test_a_run_before_8_13_is_checked_without_its_settings(settings: Settings) -> None:
    run = run_of(settings)
    del run["config"]["settings"]
    result = check_run(run, GATED, expected_for(settings))
    assert result.passed and "does not record its settings" in result.warnings[0]


def test_thresholds_and_what_the_run_was_scored_on(settings: Settings) -> None:
    low = check_run(run_of(settings, correctness=0.8), GATED, expected_for(settings))
    assert low.failures == ["correctness 0.8 below the minimum 0.85"]
    run = run_of(settings)
    run["judge"]["prompt_version"] = "judge-v0"
    run["judge"]["failed"] = ["q2"]
    run["dataset"]["sha256"] = "older"
    run["questions"].pop()
    failures = check_run(run, GATED, expected_for(settings)).failures
    assert any("judged with judge-v0" in f for f in failures)
    assert any("judge failed on: q2" in f for f in failures)
    assert any(f.startswith("dataset older") for f in failures)
    assert "1 questions, the dev split has 2" in failures
    unjudged = run_of(settings)
    del unjudged["judge"]
    assert "the run is not judged" in check_run(unjudged, GATED, expected_for(settings)).failures[0]
    bad = GatedRun(name="r", split="dev", thresholds={"nope": Threshold(min=1)})
    assert "unknown metric" in check_run(run_of(settings), bad, expected_for(settings)).failures[0]
    with pytest.raises(ValueError, match="min or max"):
        Threshold()


def test_a_missing_run_file_fails_the_gate(settings: Settings) -> None:
    gate = GateFile(format=1, runs=[GATED])
    results = check_gate(gate, {"r": None}, expected_for(settings))
    assert results[0].failures == ["no committed run file"]
    assert format_gate(results, gate).endswith("gate failed: 1 of 1 run(s)")


def test_the_committed_gate_passes_on_the_committed_runs(settings: Settings) -> None:
    """What CI runs: the gate file and the run files in the repository, the code's defaults."""
    from codegraph.evaluation.gate import expected_for_gate, load_runs

    for file, dataset in ((gate_path(DATASET), "release-v2"), (V1_GATE, "release")):
        gate = read_gate(file)
        assert [g.dataset for g in gate.runs] == [dataset]  # Eval 1: one run replaced three
        results = check_gate(
            gate, load_runs(DATASET, gate), expected_for_gate(settings, DATASET, gate)
        )
        failures = [f for r in results for f in r.failures]
        if file == V1_GATE:  # retired by release-v2: its limits hold, its run is of an older agent
            failures = [f for f in failures if not f.startswith("config.")]
        assert not failures, format_gate(results, gate)


def test_a_gated_run_is_checked_against_its_own_dataset(settings: Settings) -> None:
    """Fix 1: a run on the verified set is checked against that set's hash and split."""
    verified = GatedRun(
        name="v", dataset="verified", split="test", thresholds={"correctness": Threshold(min=0.8)}
    )
    gate = GateFile(format=1, runs=[GATED, verified])
    run = run_of(settings)
    expected = {
        "v1": expected_for(settings),
        "verified": expected_for(settings, dataset_sha256="other"),
    }
    results = check_gate(gate, {"r": run, "v": run}, expected)
    assert results[0].passed, results[0].failures
    assert any("dataset" in f for f in results[1].failures)
    unknown = check_gate(gate, {"r": run, "v": run}, {"v1": expected["v1"]})
    assert unknown[1].failures == ["unknown dataset verified"]


# --- conversation runs (Stage 10.8) -----------------------------------------------------------

CONV_GATED = GatedRun(
    name="c",
    kind="conversation",
    split="dev",
    thresholds={
        "pass_through": Threshold(min=0.9),
        "entities_kept": Threshold(min=0.9),
        "gap_points": Threshold(max=5.0),
        "follow_up_correctness": Threshold(min=0.8),
    },
)


def conversation_run(settings: Settings) -> dict[str, Any]:
    from codegraph.evaluation.gate import expected_condenser

    run = run_of(settings)
    run["questions"][0]["kind"] = "follow_up"
    run["questions"][1]["kind"] = "switch"
    run.update(
        condenser=expected_condenser(settings),
        window=settings.app_conversation_window,
        conversation_set={"sha256": "set", "dialogues": 2},
        summary={
            "pass_through": {"passed": 1, "of": 1},
            "entities": {"kept": 1, "of": 1},
            "end_to_end": {"follow_up": {"gap_points": 2.0}},
        },
    )
    return run


def conversation_expected(settings: Settings) -> Expected:
    from codegraph.evaluation.gate import expected_condenser

    return expected_for(
        settings,
        condenser=expected_condenser(settings),
        conversation_window=settings.app_conversation_window,
        conversation_set={"sha256": "set", "dialogues": 2},
    )


def test_a_conversation_run_of_this_code_passes(settings: Settings) -> None:
    result = check_run(conversation_run(settings), CONV_GATED, conversation_expected(settings))
    assert result.passed, result.failures
    assert result.values == {
        "pass_through": 1.0,
        "entities_kept": 1.0,
        "gap_points": 2.0,
        "follow_up_correctness": pytest.approx(0.9),
    }


def test_a_changed_condenser_window_or_set_fails(settings: Settings) -> None:
    changed = settings.model_copy(
        update={"condense_llm_effort": "medium", "app_conversation_window": 5}
    )
    expected = conversation_expected(changed)
    expected = Expected(
        **{**expected.__dict__, "conversation_set": {"sha256": "v2", "dialogues": 3}}
    )
    result = check_run(conversation_run(settings), CONV_GATED, expected)
    assert "condenser.effort: 'low' in the run, 'medium' in the code" in result.failures
    assert "window 3 in the run, 5 in the code" in result.failures
    assert "played on another conversation set than the frozen one" in result.failures
    assert "2 dialogues, the set has 3" in result.failures


def test_a_conversation_run_below_its_thresholds_fails(settings: Settings) -> None:
    run = conversation_run(settings)
    run["summary"]["end_to_end"]["follow_up"]["gap_points"] = 7.5
    run["summary"]["entities"] = {"kept": 0, "of": 1}
    result = check_run(run, CONV_GATED, conversation_expected(settings))
    assert "gap_points 7.5 above the maximum 5" in result.failures
    assert "entities_kept 0 below the minimum 0.9" in result.failures


def test_a_run_name_is_gated_once() -> None:
    twice = GatedRun(name="r", dataset="verified", split="test", thresholds=GATED.thresholds)
    with pytest.raises(ValueError, match="gated twice"):
        GateFile(format=1, runs=[GATED, twice])
