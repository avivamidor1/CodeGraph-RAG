"""Stage 10.8: the conversation eval on fakes, and the frozen set against the dataset."""

import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from codegraph.agent.models import AgentAnswer, Citation
from codegraph.conversation.condenser import Condensation
from codegraph.evaluation import conversation_eval as ce
from codegraph.evaluation.dataset import read_items

ROOT = Path(__file__).resolve().parents[1] / "evals" / "fastapi-0124309"


def items() -> dict[str, Any]:
    return {i.id: i for i in read_items(ROOT / "v1.jsonl")}


def test_the_frozen_set_matches_its_manifest_and_the_dataset() -> None:
    dialogues, info = ce.read_set(ROOT)
    assert info["dialogues"] == len(dialogues) == 33
    assert {d.kind for d in dialogues} == {"follow_up", "switch", "standalone"}
    assert ce.check_targets(dialogues, items()) == []
    assert not {"conv-006", "conv-017"} & {d.id for d in dialogues}  # rejected in review
    for d in dialogues:
        assert d.expect_standalone == (d.kind != "follow_up")


def test_a_changed_set_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "conversations"
    shutil.copytree(ROOT / "conversations", folder)
    path = folder / ce.SET_FILE
    path.write_text(path.read_text().replace("conv-001", "conv-999"))
    with pytest.raises(ce.SetError, match="hash"):
        ce.read_set(tmp_path)


class FakeCondenser:
    """Rewrites the questions it is told to (the follow-ups), passes the rest through."""

    def __init__(self, rewrite: set[str]) -> None:
        self.rewrite = rewrite
        self.record = {"prompt_version": "condense-v1"}
        self.seen: list[tuple[str, int]] = []

    def condense(self, question, history, *, session_id=None, as_written=False) -> Condensation:
        self.seen.append((question, len(history)))
        if not history or question not in self.rewrite:
            return Condensation(question=question, standalone=True, called=bool(history))
        return Condensation(
            question=f"[{history[0].cited[0]}] {question}",
            standalone=False,
            called=True,
            cost_usd=0.0001,
            source="model",
        )


class FakeAgent:
    options = None

    def __init__(self) -> None:
        self.asked: list[str] = []

    def metadata(self, options: Any) -> dict[str, Any]:
        return {"agent_prompt_version": "v2", "decider_prompt_version": "v1"}

    def run(self, question: str, options: Any = None, *, trace_attributes: Any = None):
        self.asked.append(question)
        return AgentAnswer(
            question=question,
            answer="It does (fastapi/security/oauth2.py:1-2).",
            status="answered",
            route="lookup",
            citations=(
                Citation(
                    text="fastapi/security/oauth2.py:1-2",
                    file_path="fastapi/security/oauth2.py",
                    start_line=1,
                    end_line=2,
                    chunk_id="c1",
                ),
            ),
            cost_usd=0.002,
            trace_id="t" * 32,
        )


CHUNKS = {"c1": SimpleNamespace(qualified_name="fastapi.security.oauth2.OAuth2PasswordBearer")}


def test_a_dialogue_is_played_turn_by_turn_and_scored() -> None:
    dialogues, info = ce.read_set(ROOT)
    pick = [d for d in dialogues if d.id in ("conv-001", "conv-023", "conv-031")]
    agent = FakeAgent()
    condenser = FakeCondenser({d.question for d in pick if d.kind == "follow_up"})
    run = ce.run_conversation_eval(
        pick,
        items(),
        agent,
        condenser,
        CHUNKS,
        window=3,
        dataset={"name": "x"},
        conversation_set=info,
        concurrency=1,
    )
    follow, two_back, standalone = run["questions"]
    # conv-001: the follow-up got the cited name from the first turn's answer.
    assert follow["dialogue"] == "conv-001" and follow["id"] == "multi_hop-009"
    assert follow["interpreted_as"].startswith("[fastapi.security.oauth2.OAuth2PasswordBearer]")
    assert follow["metrics"]["entities_kept"] == 1.0
    assert follow["metrics"]["passed_through"] == 0.0
    assert len(follow["turns"]) == 2 and follow["turns"][0]["cited"] == [
        "fastapi.security.oauth2.OAuth2PasswordBearer"
    ]
    assert follow["metrics"]["dialogue_cost_usd"] == pytest.approx(0.0041)
    # conv-023: two turns of history; the condenser saw 0, then 1, then 2 turns.
    assert [n for q, n in condenser.seen if q in two_back["turns"][-1]["question"]] == [2]
    # A standalone final turn passed through byte for byte.
    assert standalone["kind"] == "standalone" and standalone["metrics"]["passed_through"] == 1.0
    assert standalone["metrics"]["entities_kept"] is None
    assert run["format"] == ce.RUN_FORMAT and run["condenser"] == {"prompt_version": "condense-v1"}


def record(kind: str, target: str, correctness: float, *, through: bool, kept=None) -> dict:
    final = "q" if through else "rewritten"
    return {
        "id": target,
        "kind": kind,
        "final_question": "q",
        "interpreted_as": final,
        "answer": {"status": "answered"},
        "metrics": {
            "correctness": correctness,
            "passed_through": float(through),
            "entities_kept": kept,
        },
        "turns": [
            {
                "cost_usd": 0.002,
                "condensation": {
                    "called": True,
                    "standalone": through,
                    "error": None,
                    "cost_usd": 0.0001,
                },
            }
        ],
    }


def test_the_summary_compares_with_the_baseline_and_applies_the_thresholds() -> None:
    baseline = {
        "questions": [
            {"id": "a", "metrics": {"correctness": 1.0}},
            {"id": "b", "metrics": {"correctness": 0.5}},
        ]
    }
    run = {
        "questions": [
            *[record("follow_up", "a", 0.97, through=False, kept=1.0) for _ in range(22)],
            record("follow_up", "b", 0.5, through=False, kept=0.0),
            *[record("switch", "a", 1.0, through=True) for _ in range(5)],
            *[record("standalone", "b", 0.5, through=True) for _ in range(5)],
            record("standalone", "b", 0.5, through=False),
        ]
    }
    summary = ce.summarize(run, baseline)
    assert summary["pass_through"] == {"passed": 10, "of": 11}
    assert summary["entities"] == {"kept": 22, "of": 23}
    gap = summary["end_to_end"]["follow_up"]
    assert gap["n"] == 23 and gap["gap_points"] == pytest.approx(100 * 0.03 * 22 / 23, abs=0.1)
    assert summary["thresholds"] == {"pass_through": True, "entities": True, "end_to_end": True}
    assert summary["condensations"]["rewritten"] == 24
    text = ce.format_summary({"summary": summary})
    assert "pass-through: 10/11" in text and "gap +2.9 points" in text

    for r in run["questions"][:2]:  # two follow-ups judged wrong: the gap passes 5 points
        r["metrics"]["correctness"] = 0.0
    assert ce.summarize(run, baseline)["thresholds"]["end_to_end"] is False


def test_the_estimate_comes_from_the_baseline_run() -> None:
    dialogues, _ = ce.read_set(ROOT)
    baseline = {
        "questions": [{"answer": {"cost_usd": c}} for c in (0.001, 0.002, 0.003, 0.010)],
        "judge": {"cost_usd": 0.004},
    }
    plan = ce.estimate(dialogues, baseline, condense_usd=0.0001)
    turns = sum(len(d.history) + 1 for d in dialogues)
    assert plan["agent_runs"] == turns and plan["condenser_calls"] == turns - len(dialogues)
    assert plan["agent_usd"]["expected"] == pytest.approx(turns * 0.004, abs=1e-3)
    assert plan["judge_usd"] == pytest.approx(33 * 0.001, abs=1e-3)
    assert json.dumps(plan)
