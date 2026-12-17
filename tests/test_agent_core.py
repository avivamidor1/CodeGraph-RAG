"""Stage 7.2: the agent's settings, usage accounting, state reducer, node frame and result."""

import json
from pathlib import Path
from typing import Any

import pytest
from langchain_core.documents import Document
from langchain_core.messages import AIMessage
from langgraph.graph import END, START, StateGraph

from codegraph.agent.models import (
    AgentAnswer,
    AgentOptions,
    Citation,
    Draft,
    GroundingRecord,
    StepRecord,
)
from codegraph.agent.node import CONTRACT_FIELDS, NodeOutcome, traced_node
from codegraph.agent.state import AgentState, PoolUpdate, initial_state, merge_pool
from codegraph.agent.usage import NodeUsage, langchain_usage, sum_costs
from codegraph.config.settings import Settings
from codegraph.decider import DeciderError, Prices
from codegraph.decider.models import (
    DecisionMeta,
    ModelCall,
    RetrievalPlan,
    RouteDecision,
    TestsDecision,
)
from tests.decider_support import RecordingLangfuse

ROOT = Path(__file__).resolve().parents[1]
PRICES = Prices(Settings(_env_file=None).llm_prices_per_mtok)
AGENT_SETTINGS = (
    "AGENT_HYBRID_TOP_K",
    "AGENT_MAX_CONTEXT_CHUNKS",
    "AGENT_MAX_REWRITES",
    "AGENT_GRAPH_MAX_TOOL_CALLS",
    "AGENT_GRAPH_MAX_ROUNDS",
    "AGENT_PLANNER_EFFORT",
    "AGENT_PLANNER_MAX_TOKENS",
    "AGENT_SUFFICIENT_THRESHOLDS",
    "AGENT_SUPPORTED_THRESHOLD",
    "AGENT_APPLY_TEST_POLICY",
    "AGENT_ROUTE_FALLBACK_CONFIDENCE",
    "ANSWER_LLM_EFFORT",
    "ANSWER_LLM_THINKING",
    "ANSWER_LLM_MAX_TOKENS",
    "ANSWER_LLM_FALLBACKS",
    "LLM_PRICES_PER_MTOK",
)


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in [*Settings.model_fields, "decider_prices_per_mtok"]:
        monkeypatch.delenv(name.upper(), raising=False)
    return monkeypatch


def doc(chunk_id: str, retrieval: str = "hybrid", **meta: Any) -> Document:
    return Document(
        id=chunk_id,
        page_content=f"# {chunk_id}",
        metadata={"chunk_id": chunk_id, "retrieval": retrieval, **meta},
    )


def meta(cost: float | None = 0.001, cached: bool = False, model: str = "jev-1.14.0"):
    call = ModelCall(backend="jev", model=model, usage={"input": 1000}, cost_usd=cost)
    return DecisionMeta(backend="jev", model=model, calls=(call,), cached=cached)


# --- settings -------------------------------------------------------------------------------


def test_agent_settings_defaults(clean_env: pytest.MonkeyPatch) -> None:
    s = Settings(_env_file=None)
    assert (s.agent_hybrid_top_k, s.agent_max_context_chunks, s.agent_max_rewrites) == (10, 20, 1)
    # Stage 8.12's final configuration (from 8.6, 8.7 and 8.11)
    assert s.agent_planner_cache is True
    assert (s.agent_context_test_max_lines, s.agent_context_outline_max_entries) == (30, 12)
    assert (s.writer_rewrite_effort, s.writer_rewrite_thinking) == ("low", "disabled")
    assert s.agent_sufficient_thresholds == {"jev": 0.90, "llm": 0.80}
    assert s.agent_supported_threshold == 0.50
    assert s.agent_apply_test_policy is False
    assert s.agent_route_fallback_confidence is None
    assert (s.answer_llm_effort, s.answer_llm_thinking) == ("medium", "adaptive")
    assert (s.answer_llm_model, s.answer_llm_fallbacks) == ("claude-haiku-5-5", "none")
    assert s.llm_prices_per_mtok["claude-sonnet-5-5"]["output"] == 10.00
    assert AgentOptions.from_settings(s) == AgentOptions()


def test_old_price_setting_name_is_still_read(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DECIDER_PRICES_PER_MTOK", json.dumps({"m": {"input": 1.0}}))
    assert Settings(_env_file=None).llm_prices_per_mtok == {"m": {"input": 1.0}}


def test_thresholds_must_be_probabilities(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("AGENT_SUFFICIENT_THRESHOLDS", json.dumps({"jev": 1.5}))
    with pytest.raises(ValueError):
        Settings(_env_file=None)


def test_env_example_lists_the_agent_settings(clean_env: pytest.MonkeyPatch) -> None:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    for name in AGENT_SETTINGS:
        assert f"\n{name}=" in text, name
    s = Settings(_env_file=ROOT / ".env.example")
    assert s.agent_route_fallback_confidence is None  # empty means off
    assert s.llm_prices_per_mtok == Settings(_env_file=None).llm_prices_per_mtok


# --- usage and cost ---------------------------------------------------------------------------


def test_langchain_usage_takes_cache_tokens_out_of_input() -> None:
    usage = langchain_usage(
        {
            "input_tokens": 1500,
            "output_tokens": 200,
            "input_token_details": {
                "cache_read": 800,
                "cache_creation": 0,
                "ephemeral_5m_input_tokens": 300,
            },
        }
    )
    assert usage == {
        "input": 400,
        "output": 200,
        "cache_read_input_tokens": 800,
        "cache_creation_input_tokens": 300,
    }
    assert langchain_usage(None) == {}


def test_chat_message_is_priced_by_its_reported_model() -> None:
    usage = NodeUsage(PRICES)
    message = AIMessage(
        content="x",
        usage_metadata={"input_tokens": 4450, "output_tokens": 519, "total_tokens": 4969},
        response_metadata={"model_name": "claude-sonnet-5-5"},
    )
    call = usage.add_message(message)
    # The spike's Sonnet call, which Langfuse also priced at $0.01409.
    assert call.cost_usd == pytest.approx(0.01409)
    assert usage.usage == {"input": 4450, "output": 519}


def test_unpriced_model_makes_the_total_unknown() -> None:
    usage = NodeUsage(PRICES)
    usage.add_decision(meta())
    usage.add_message(
        AIMessage(
            content="",
            usage_metadata={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
            response_metadata={"model_name": "claude-new"},
        )
    )
    assert usage.cost_usd is None
    assert sum_costs([0.1, 0.2]) == pytest.approx(0.3)


def test_cached_decision_costs_nothing_now() -> None:
    usage = NodeUsage(PRICES)
    (call,) = usage.add_decision(meta(cached=True))
    assert (call.cost_usd, call.usage, call.cached) == (0.0, {}, True)
    usage.add_voyage("rerank-3", 500, 0.000025)
    assert usage.cost_usd == pytest.approx(0.000025)


# --- the pool ---------------------------------------------------------------------------------


def test_pool_adds_by_id_and_merges_routes() -> None:
    pool = merge_pool({}, PoolUpdate(add=[doc("a", rank=1), doc("b", rank=2)]))
    graph_a = doc("a", "graph", graph=[{"tool": "get_callers"}])
    pool = merge_pool(pool, PoolUpdate(add=[graph_a, doc("c", "graph")], round=1))
    assert list(pool) == ["a", "b", "c"]
    assert pool["a"].metadata["routes"] == ["hybrid", "graph"]
    assert pool["a"].metadata["graph"] == [{"tool": "get_callers"}]
    assert pool["a"].metadata["rank"] == 1  # the first copy's metadata stays
    assert pool["a"].metadata["found_in_round"] == 0
    assert pool["c"].metadata["found_in_round"] == 1


def test_pool_drops_and_caps_in_order() -> None:
    pool = merge_pool({}, PoolUpdate(add=[doc("a"), doc("b"), doc("c")]))
    pool = merge_pool(pool, PoolUpdate(drop=["b"]))
    assert list(pool) == ["a", "c"]
    pool = merge_pool(pool, PoolUpdate(order=["c", "x"]))
    assert list(pool) == ["c"]
    assert merge_pool(pool, {}) == {}  # a plain dict replaces


# --- the node frame ---------------------------------------------------------------------------


def _grade_node(state: AgentState, call) -> NodeOutcome:
    call.usage.add_decision(meta())
    return NodeOutcome(
        update={"route": "lookup"},
        decision={"sufficient": False},
        confidence=0.69,
        chunk_ids=["a", "b"],
    )


def test_node_span_fills_the_contract() -> None:
    langfuse = RecordingLangfuse()
    node = traced_node(
        "grade_context",
        _grade_node,
        prices=PRICES,
        langfuse=langfuse,
        inputs=lambda s: {"chunk_ids": ["a", "b"]},
    )
    update = node({**initial_state("Q?"), "round": 1})
    (span,) = langfuse.named("agent.grade_context")
    assert span["metadata"] == {"node": "grade_context", "round": 1}
    assert span["input"] == {"question": "Q?", "chunk_ids": ["a", "b"]}
    assert set(CONTRACT_FIELDS) <= set(span["output"])
    assert span["output"]["confidence"] == 0.69
    assert span["output"]["cost_usd"] == 0.001
    assert span["output"]["error"] is None and "level" not in span
    (step,) = update["steps"]
    assert (step.node, step.round, step.cost_usd, step.error) == ("grade_context", 1, 0.001, False)
    assert update["route"] == "lookup" and "errors" not in update


def test_handled_failure_marks_the_span_and_goes_on() -> None:
    langfuse = RecordingLangfuse()

    def failing(state, call):
        return NodeOutcome(update={"route": "both"}, error=DeciderError("all backends failed"))

    update = traced_node("route", failing, prices=PRICES, langfuse=langfuse)(initial_state("Q"))
    (span,) = langfuse.named("agent.route")
    assert span["level"] == "ERROR"
    assert span["output"]["error"] == {"type": "DeciderError", "message": "all backends failed"}
    assert update["errors"][0].node == "route" and update["steps"][0].error


def test_exception_is_recorded_then_raised() -> None:
    langfuse = RecordingLangfuse()

    def broken(state, call):
        raise RuntimeError("qdrant down")

    with pytest.raises(RuntimeError):
        traced_node("hybrid_search", broken, prices=PRICES, langfuse=langfuse)(initial_state("Q"))
    (span,) = langfuse.named("agent.hybrid_search")
    assert span["level"] == "ERROR" and span["output"]["error"]["type"] == "RuntimeError"


def test_nodes_in_a_langgraph_run_share_the_pool_and_options() -> None:
    """Two branches in parallel, each with its own span; the options reach every node."""
    langfuse = RecordingLangfuse()
    seen: list[int] = []

    def search(route: str, ids: list[str]):
        def fn(state, call):
            seen.append(call.options.max_rewrites)
            return NodeOutcome(
                update={"pool": PoolUpdate(add=[doc(i, route) for i in ids])}, chunk_ids=ids
            )

        return fn

    def merge(state, call):
        return NodeOutcome(decision={"pool": sorted(state["pool"])})

    builder = StateGraph(AgentState, context_schema=AgentOptions)
    for name, fn in [
        ("hybrid_search", search("hybrid", ["a", "b"])),
        ("graph_search", search("graph", ["b", "c"])),
        ("merge", merge),
    ]:
        builder.add_node(name, traced_node(name, fn, prices=PRICES, langfuse=langfuse))
    builder.add_conditional_edges(START, lambda s: ["hybrid_search", "graph_search"])
    builder.add_edge("hybrid_search", "merge")  # one edge each: merge runs once either way
    builder.add_edge("graph_search", "merge")
    builder.add_edge("merge", END)
    final = builder.compile().invoke(initial_state("Q"), context=AgentOptions(max_rewrites=1))

    assert sorted(final["pool"]) == ["a", "b", "c"]
    assert sorted(final["pool"]["b"].metadata["routes"]) == ["graph", "hybrid"]
    assert seen == [1, 1]
    assert [s.node for s in final["steps"]].count("merge") == 1
    assert len(langfuse.named("agent.merge")) == 1


# --- the result -------------------------------------------------------------------------------


def test_answer_from_state() -> None:
    plan = RetrievalPlan(
        route=RouteDecision(label="structural", confidence=0.8),
        tests=TestsDecision(label="exclude", confidence=0.5),
        meta=meta(),
    )
    cite = Citation(
        text="fastapi/routing.py:1-5",
        file_path="fastapi/routing.py",
        start_line=1,
        end_line=5,
        chunk_id=None,
    )
    state = {
        **initial_state("Q"),
        "plan": plan,
        "route": "structural",
        "round": 1,
        "queries": ["Q", "Q2"],
        "drafts": [Draft(text="A.", status="answered", citations=(cite,), chunk_ids=("a",))],
        "groundings": [GroundingRecord(result=None, threshold=0.5, grounded=True)],
        "steps": [
            StepRecord(node="route", usage={"input": 10}, cost_usd=0.001),
            StepRecord(node="generate", usage={"input": 5, "output": 3}, cost_usd=0.002),
        ],
    }
    answer = AgentAnswer.from_state(state, elapsed_ms=12.0, trace_id="t")
    assert (answer.status, answer.grounded, answer.route, answer.rewrites) == (
        "answered",
        True,
        "structural",
        1,
    )
    assert (answer.route_confidence, answer.test_policy) == (0.8, "exclude")
    assert answer.nodes == ("route", "generate")
    assert answer.usage == {"input": 15, "output": 3}
    assert answer.cost_usd == pytest.approx(0.003)
    assert answer.outside_context == (cite,)


def test_answer_needs_a_draft_and_skips_stale_checks() -> None:
    with pytest.raises(ValueError):
        AgentAnswer.from_state({**initial_state("Q"), "route": "lookup"})
    drafts = [
        Draft(text="A.", status="answered"),
        Draft(text="B.", status="answered", revision=True),
    ]
    state = {
        **initial_state("Q"),
        "route": "lookup",
        "drafts": drafts,
        "groundings": [GroundingRecord(result=None, threshold=0.5, grounded=False)],
    }
    answer = AgentAnswer.from_state(state)
    assert answer.grounded is None and answer.revised  # the revision was not checked yet
