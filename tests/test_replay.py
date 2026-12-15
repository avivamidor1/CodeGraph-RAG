"""Stage 8.5: replaying the answer step on recorded contexts (fakes, no API keys)."""

from pathlib import Path
from typing import Any

import pytest

from codegraph.agent.answer import SourceLines
from codegraph.agent.graph import AgentComponents, AgentConfig
from codegraph.decider import Prices
from codegraph.evaluation.replay import (
    Replay,
    Variant,
    context_size,
    documents_for,
    estimate_cost,
    read_variants,
    recorded_context,
    replay_name,
    replay_state,
)
from codegraph.graph.context import ChunkStore
from tests.decider_support import RecordingLangfuse
from tests.test_agent_answer import PRICES
from tests.test_agent_e2e import Decider, check_trace
from tests.test_agent_grounding import TwoAnswers
from tests.test_graph_context import code_chunk

ROOT = Path(__file__).resolve().parents[1]
A = code_chunk("lib.m.a", "function", 1, 3)
B = code_chunk("lib.m.b", "function", 5, 9)
C = code_chunk("lib.m.c", "function", 11, 12)
CHUNKS = ChunkStore([A, B, C])
QUESTION = "What does a do?"
ANSWER = "It returns one (lib/m.py:1-3)."


def record(**answer: Any) -> dict[str, Any]:
    base = {
        "question": QUESTION,
        "route": "both",
        "route_reason": "decided",
        "route_confidence": 0.7,
        "chunk_ids": [B.chunk_id, A.chunk_id],
        "status": "partial",
        "context_tokens": None,
        "tool_calls": [
            {
                "round": 0,
                "tool": "get_callers",
                "arguments": {"name": "a"},
                "chunk_ids": [A.chunk_id],
                "outline": "a is called by b",
            },
            {
                "round": 1,
                "tool": "get_callees",
                "arguments": {"name": "b"},
                "chunk_ids": [],
                "outline": "b calls nothing",
            },
        ],
        "grades": [
            {
                "round": 0,
                "sufficient": False,
                "failed": False,
                "pool": [A.chunk_id, C.chunk_id],
                "labels": {A.chunk_id: "partial", C.chunk_id: "irrelevant"},
            },
            {
                "round": 1,
                "sufficient": True,
                "failed": False,
                "pool": [A.chunk_id, B.chunk_id],
                "labels": {A.chunk_id: "relevant", B.chunk_id: "relevant"},
            },
        ],
    }
    return {"id": "q1", "answer": {**base, **answer}}


def test_the_final_context_is_the_recorded_one() -> None:
    r = recorded_context(record())
    assert r.chunk_ids == (B.chunk_id, A.chunk_id) and r.status == "partial"
    assert [c.tool for c in r.tool_calls] == ["get_callers", "get_callees"]
    docs = documents_for(r.chunk_ids, CHUNKS)
    assert [d.metadata["chunk_id"] for d in docs] == list(r.chunk_ids)
    assert docs[0].metadata["start_line"] == 5 and docs[0].metadata["rank"] == 1
    state = replay_state(r, CHUNKS)
    assert list(state["pool"]) == list(r.chunk_ids) and state["fixed_status"] == "partial"
    assert state["route"] == "both" and len(state["tool_calls"]) == 2


def test_an_earlier_round_prunes_and_takes_its_own_status() -> None:
    first = recorded_context(record(), 0)
    assert first.chunk_ids == (A.chunk_id,)  # C was graded irrelevant
    assert first.status == "refused"  # insufficient, and nothing relevant
    assert [c.round for c in first.tool_calls] == [0] and first.context_tokens is None
    second = recorded_context(record(), 1)
    assert second.status == "answered" and len(second.tool_calls) == 2
    with pytest.raises(ValueError, match="no grading round 2"):
        recorded_context(record(), 2)
    old = record(grades=[{"round": 0, "sufficient": False}])
    with pytest.raises(ValueError, match=r"before 8\.1"):
        recorded_context(old, 0)


def test_unknown_chunks_and_sizes() -> None:
    with pytest.raises(ValueError, match="not in the chunk store"):
        documents_for(["lib.m.nope"], CHUNKS)
    lines = SourceLines(CHUNKS)
    with_outlines = context_size(recorded_context(record()), CHUNKS, lines)
    without = context_size(recorded_context(record(tool_calls=[])), CHUNKS, lines)
    assert with_outlines > without > 0


def test_variants_file_and_cost_estimate(tmp_path: Path) -> None:
    variants = read_variants(ROOT / "evals/fastapi-0124309/answer-variants.yaml")
    assert variants["haiku"].answer.settings_update() == {
        "answer_llm_model": "claude-haiku-5-5",
        "answer_llm_fallbacks": "none",
    }
    with pytest.raises(ValueError, match="context policy"):
        Variant(name="x", context="relevant-only")
    path = tmp_path / "v.yaml"
    path.write_text("- {name: a}\n- {name: a}\n")
    with pytest.raises(ValueError, match="repeat"):
        read_variants(path)
    prices = Prices({"m": {"input": 1.0, "output": 2.0}})
    one = estimate_cost([1000], "m", prices)
    assert one is not None and one > (1000 * 1.6 * 1.0 + 1000 * 2.0) / 1e6
    assert estimate_cost([1000], "unpriced", prices) is None
    assert replay_name("haiku", "agent-v2-dev", None) == "replay-haiku-agent-v2-dev"
    assert replay_name("haiku", "agent-v2-dev", 0).endswith("-round0")


def test_replay_runs_only_the_answer_step_on_the_recorded_context() -> None:
    langfuse = RecordingLangfuse()
    model = TwoAnswers([ANSWER, ANSWER])
    components = AgentComponents(
        decider=Decider(None, [], [[0.9]]),
        writer=None,
        retriever=None,
        toolkit=None,
        planner=None,
        answer_model=model,
        lines=SourceLines(CHUNKS),
    )
    r = recorded_context(record())
    replay = Replay(
        components,
        AgentConfig(commit="0124309abc"),
        {QUESTION: r},
        variant=Variant(name="haiku"),
        source="agent-v2-dev",
        round_=None,
        prices=PRICES,
        langfuse=langfuse,
    )
    answer = replay.run(QUESTION)
    check_trace_for(langfuse, answer)
    assert answer.nodes == ("generate", "grounding_check")
    assert (answer.status, answer.route, answer.grounded) == ("partial", "both", True)
    assert answer.chunk_ids == r.chunk_ids and answer.citations[0].chunk_id == A.chunk_id
    assert replay.system == "replay haiku"
    assert replay.metadata(replay.options)["replay"]["from"] == "agent-v2-dev"
    human = model.seen[0][1].content
    assert "a is called by b" in human and "b calls nothing" in human  # the outlines too


def check_trace_for(langfuse: RecordingLangfuse, answer: Any) -> None:
    """The trace contract, with the replay's own question."""
    import tests.test_agent_e2e as e2e

    original = e2e.QUESTION
    e2e.QUESTION = QUESTION
    try:
        check_trace(langfuse, answer)
    finally:
        e2e.QUESTION = original
