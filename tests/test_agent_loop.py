"""Stage 7.4: grading, the rewrite loop and its stopping rules, on fakes."""

from typing import Any

import pytest
from langchain_core.documents import Document
from langgraph.graph import END, START, StateGraph

from codegraph.agent.loop import (
    after_grade,
    after_rewrite,
    make_grade_context,
    make_rewrite_query,
    threshold_for,
)
from codegraph.agent.models import AgentOptions, Draft, GradeRecord, grade_summary
from codegraph.agent.node import NodeCall, NodeOutcome, traced_node
from codegraph.agent.retrieve import make_hybrid_search, make_merge, search_branches
from codegraph.agent.state import AgentState, PoolUpdate, initial_state, merge_pool
from codegraph.agent.usage import NodeUsage
from codegraph.config.settings import Settings
from codegraph.decider import DeciderError, Prices
from codegraph.decider.models import (
    ChunkGrade,
    ContextGrade,
    DecisionMeta,
    ModelCall,
    RewrittenQuery,
    SufficiencyDecision,
)
from tests.decider_support import RecordingLangfuse
from tests.test_agent_retrieve import FakeRetriever, doc

PRICES = Prices(Settings(_env_file=None).llm_prices_per_mtok)
THRESHOLDS = {"jev": 0.90, "llm": 0.80}


def meta(backend: str = "jev") -> DecisionMeta:
    model = "jev-1.14.0" if backend == "jev" else "claude-haiku-5-5"
    call = ModelCall(backend=backend, model=model, usage={"input": 100}, cost_usd=0.0001)
    return DecisionMeta(backend=backend, model=model, calls=(call,))


def node_call(round_: int = 0, max_rewrites: int = 2) -> NodeCall:
    return NodeCall("test", round_, AgentOptions(max_rewrites=max_rewrites), NodeUsage(PRICES))


class ScriptedDecider:
    """Grades by script: each call takes the next (p, labels by chunk id, backend)."""

    def __init__(self, script: list[tuple[float | None, dict[str, str], str] | None]) -> None:
        self.script = script
        self.seen: list[list[str]] = []

    def grade_context(self, question: str, documents: list[Document]) -> ContextGrade:
        self.seen.append([d.metadata["chunk_id"] for d in documents])
        step = self.script.pop(0)
        if step is None:
            raise DeciderError("every backend failed")
        p, labels, backend = step
        chunks = tuple(
            ChunkGrade(
                chunk_id=d.metadata["chunk_id"],
                label=labels.get(d.metadata["chunk_id"], "partial"),
                confidence=0.8,
            )
            for d in documents
        )
        if backend == "llm":  # Haiku: a verdict and a confidence, no probability
            sufficient = SufficiencyDecision(
                sufficient=p >= 0.5, confidence=p if p >= 0.5 else 1 - p
            )
        else:
            sufficient = SufficiencyDecision(
                sufficient=p >= 0.5, confidence=abs(2 * p - 1), probability=p
            )
        return ContextGrade(chunks=chunks, sufficient=sufficient, meta=meta(backend))


class ScriptedWriter:
    def __init__(self, script: list[tuple[str, str | None] | None]) -> None:
        self.script = script
        self.seen: list[tuple[ContextGrade, list[str]]] = []

    def rewrite_query(self, question: str, grade: ContextGrade, previous: list[str]):
        self.seen.append((grade, list(previous)))
        step = self.script.pop(0)
        if step is None:
            raise DeciderError("haiku down")
        query, entity = step
        return RewrittenQuery(query=query, entity=entity, meta=meta("llm"))


def pooled(*ids: str, round_: int = 0) -> dict[str, Document]:
    return merge_pool(
        {}, PoolUpdate(add=[doc(i, rank=n) for n, i in enumerate(ids, 1)], round=round_)
    )


# --- grading ----------------------------------------------------------------------------------


def test_sufficient_at_the_jev_threshold() -> None:
    decider = ScriptedDecider([(0.93, {}, "jev")])
    call = node_call()
    outcome = make_grade_context(decider, THRESHOLDS)(
        {**initial_state("Q"), "pool": pooled("a", "b")}, call
    )
    (record,) = outcome.update["grades"]
    assert (record.sufficient, record.threshold, record.p_sufficient, record.next) == (
        True,
        0.90,
        0.93,
        "generate",
    )
    assert outcome.confidence == 0.93 and call.usage.cost_usd == pytest.approx(0.0001)


def test_jev_yes_under_its_threshold_is_not_enough_and_irrelevant_chunks_leave() -> None:
    decider = ScriptedDecider([(0.69, {"b": "irrelevant", "a": "relevant"}, "jev")])
    outcome = make_grade_context(decider, THRESHOLDS)(
        {**initial_state("Q"), "pool": pooled("a", "b", "c")}, node_call()
    )
    (record,) = outcome.update["grades"]
    assert not record.sufficient and record.next == "rewrite_query"
    assert record.pruned == ("b",) and outcome.chunk_ids == ["a", "c"]
    pool = merge_pool(pooled("a", "b", "c"), outcome.update["pool"])
    assert list(pool) == ["a", "c"]
    assert outcome.decision["grades"] == {"a": "relevant", "b": "irrelevant", "c": "partial"}
    # 8.1: the run file keeps what was graded, before pruning, and how.
    summary = grade_summary(record)
    assert summary["pool"] == ["a", "b", "c"]
    assert summary["labels"] == {"a": "relevant", "b": "irrelevant", "c": "partial"}


def test_haiku_fallback_uses_its_own_threshold_and_confidence() -> None:
    # Haiku says sufficient with confidence 0.85: yes probability 0.85, over its 0.80 (but
    # it would not pass Jev's 0.90).
    decider = ScriptedDecider([(0.85, {}, "llm")])
    outcome = make_grade_context(decider, THRESHOLDS)(
        {**initial_state("Q"), "pool": pooled("a")}, node_call()
    )
    (record,) = outcome.update["grades"]
    assert (record.threshold, record.p_sufficient, record.sufficient) == (0.80, 0.85, True)
    assert threshold_for("scripted", THRESHOLDS) == 0.90  # unknown backend: the strictest
    assert threshold_for("x", {}) == 0.5


def test_no_rewrite_left_goes_to_generate() -> None:
    decider = ScriptedDecider([(0.2, {}, "jev")])
    outcome = make_grade_context(decider, THRESHOLDS)(
        {**initial_state("Q"), "round": 2, "pool": pooled("a")}, node_call(2)
    )
    assert outcome.update["grades"][0].next == "generate"
    decider = ScriptedDecider([(0.2, {}, "jev")])
    outcome = make_grade_context(decider, THRESHOLDS)(
        {**initial_state("Q"), "pool": pooled("a")}, node_call(0, max_rewrites=0)
    )
    assert outcome.update["grades"][0].next == "generate"


def test_failed_grade_answers_from_the_ungraded_pool() -> None:
    outcome = make_grade_context(ScriptedDecider([None]), THRESHOLDS)(
        {**initial_state("Q"), "pool": pooled("a", "b")}, node_call()
    )
    (record,) = outcome.update["grades"]
    assert record.failed and record.next == "generate"
    assert record.pool == ("a", "b") and grade_summary(record)["labels"] == {}
    assert isinstance(outcome.error, DeciderError) and "pool" not in outcome.update


def test_empty_pool_is_not_graded_and_searches_the_question_next() -> None:
    decider = ScriptedDecider([])
    outcome = make_grade_context(decider, THRESHOLDS)(initial_state("Q"), node_call())
    (record,) = outcome.update["grades"]
    assert record.empty and not record.failed and record.next == "rewrite_query"
    assert decider.seen == []
    state = {**initial_state("Q"), "queries": ["Q"], "grades": [record]}
    rewrite = make_rewrite_query(ScriptedWriter([]))(state, node_call())
    assert rewrite.update == {"queries": ["Q"], "round": 1, "graph_entity": None}


# --- rewriting --------------------------------------------------------------------------------


def graded_state(**extra: Any) -> AgentState:
    decider = ScriptedDecider([(0.4, {"a": "relevant"}, "jev")])
    grade = make_grade_context(decider, THRESHOLDS)(
        {**initial_state("Q"), "pool": pooled("a")}, node_call()
    ).update["grades"]
    return {**initial_state("Q"), "queries": ["Q"], "grades": grade, **extra}


def test_rewrite_adds_a_round_with_its_query_and_entity() -> None:
    writer = ScriptedWriter([("api_route decorators of APIRouter", "APIRouter.api_route")])
    call = node_call()
    outcome = make_rewrite_query(writer)(graded_state(), call)
    assert outcome.update == {
        "queries": ["api_route decorators of APIRouter"],
        "round": 1,
        "graph_entity": "APIRouter.api_route",
    }
    grade, tried = writer.seen[0]
    assert tried == ["Q"] and grade.chunks[0].label == "relevant"
    assert len(call.usage.calls) == 1


def test_repeated_query_without_entity_stops_the_loop() -> None:
    outcome = make_rewrite_query(ScriptedWriter([(" q ", None)]))(graded_state(), node_call())
    assert outcome.update == {"rewrite_stopped": True}
    assert outcome.decision["reason"] == "repeated"
    with_entity = make_rewrite_query(ScriptedWriter([("Q", "solve_dependencies")]))(
        graded_state(), node_call()
    )
    assert with_entity.update["round"] == 1  # a new place to start the graph from


def test_failed_rewrite_stops_the_loop() -> None:
    outcome = make_rewrite_query(ScriptedWriter([None]))(graded_state(), node_call())
    assert outcome.update == {"rewrite_stopped": True} and outcome.error is not None


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ({"rewrite_stopped": True, "route": "both", "round": 1}, ["generate"]),
        ({"route": "lookup", "round": 1}, ["hybrid_search"]),
        ({"route": "both", "round": 1, "graph_entity": "X"}, ["hybrid_search", "graph_search"]),
    ],
)
def test_after_rewrite(extra, expected) -> None:
    assert after_rewrite({**initial_state("Q"), **extra}) == expected


def test_after_grade_reads_the_record() -> None:
    record = GradeRecord(round=0, grade=None, next="rewrite_query", empty=True)
    assert after_grade({**initial_state("Q"), "grades": [record]}) == "rewrite_query"
    assert after_grade(initial_state("Q")) == "generate"


# --- the loop in LangGraph --------------------------------------------------------------------


class QueryRetriever(FakeRetriever):
    """Each query finds its own chunks."""

    def __init__(self, by_query: dict[str, list[str]]) -> None:
        super().__init__([])
        self.by_query = by_query

    def search(self, query, config, search_filter):
        self.ids = self.by_query[query]
        return super().search(query, config, search_filter)


def run_loop(grades, rewrites, by_query, max_rewrites=2, max_chunks=20):
    langfuse = RecordingLangfuse()
    retriever = QueryRetriever(by_query)
    decider, writer = ScriptedDecider(grades), ScriptedWriter(rewrites)

    def route(state, call):
        return NodeOutcome(update={"route": "lookup", "queries": [state["question"]]})

    def generate(state, call):
        return NodeOutcome(
            update={"drafts": [Draft(text="A.", status="answered", chunk_ids=tuple(state["pool"]))]}
        )

    nodes = {
        "route": route,
        "hybrid_search": make_hybrid_search(retriever, top_k=10),
        "merge": make_merge(max_chunks),
        "grade_context": make_grade_context(decider, THRESHOLDS),
        "rewrite_query": make_rewrite_query(writer),
        "generate": generate,
    }
    builder = StateGraph(AgentState, context_schema=AgentOptions)
    for name, fn in nodes.items():
        builder.add_node(name, traced_node(name, fn, prices=PRICES, langfuse=langfuse))
    builder.add_edge(START, "route")
    builder.add_conditional_edges("route", search_branches, ["hybrid_search"])
    builder.add_edge("hybrid_search", "merge")
    builder.add_edge("merge", "grade_context")
    builder.add_conditional_edges("grade_context", after_grade, ["generate", "rewrite_query"])
    builder.add_conditional_edges("rewrite_query", after_rewrite, ["hybrid_search", "generate"])
    builder.add_edge("generate", END)
    final = builder.compile().invoke(
        initial_state("Q"), context=AgentOptions(max_rewrites=max_rewrites)
    )
    return final, decider, retriever


def test_sufficient_at_once_makes_no_loop() -> None:
    final, _decider, _ = run_loop([(0.95, {}, "jev")], [], {"Q": ["a", "b"]})
    assert final["round"] == 0
    assert [s.node for s in final["steps"]] == [
        "route",
        "hybrid_search",
        "merge",
        "grade_context",
        "generate",
    ]


def test_one_loop_adds_to_the_pool() -> None:
    final, decider, retriever = run_loop(
        [(0.4, {"b": "irrelevant"}, "jev"), (0.95, {}, "jev")],
        [("Q2", None)],
        {"Q": ["a", "b"], "Q2": ["c", "a"]},
    )
    assert [q for q, _ in retriever.searches] == ["Q", "Q2"]
    # b pruned; c added and, being new, ahead of a (graded partial); a kept once.
    assert decider.seen == [["a", "b"], ["c", "a"]]
    assert final["drafts"][0].chunk_ids == ("c", "a")
    assert final["round"] == 1 and final["queries"] == ["Q", "Q2"]


def test_two_loops_then_answer_whatever_the_grade() -> None:
    final, decider, _retriever = run_loop(
        [(0.3, {}, "jev"), (0.5, {}, "jev"), (0.6, {}, "jev")],
        [("Q2", None), ("Q3", None)],
        {"Q": ["a"], "Q2": ["b"], "Q3": ["c"]},
    )
    assert final["round"] == 2 and len(decider.seen) == 3
    assert decider.seen[-1] == ["c", "a", "b"]  # the newest round first, then partial ones
    assert final["grades"][-1].next == "generate" and not final["grades"][-1].sufficient
    assert [s.node for s in final["steps"]].count("rewrite_query") == 2


def test_option_turns_the_loop_off() -> None:
    final, _decider, _ = run_loop([(0.3, {}, "jev")], [], {"Q": ["a"]}, max_rewrites=0)
    assert final["round"] == 0 and "rewrite_query" not in [s.node for s in final["steps"]]


def test_a_stopped_rewrite_goes_straight_to_generate() -> None:
    final, _decider, retriever = run_loop([(0.3, {}, "jev")], [("Q", None)], {"Q": ["a"]})
    assert len(retriever.searches) == 1 and final["drafts"]
    assert final["steps"][-2].node == "rewrite_query"
