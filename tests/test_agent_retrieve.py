"""Stage 7.3: route, the hybrid and graph searches, and merge, on fakes."""

import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.documents import Document
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.graph import END, START, StateGraph

from codegraph.agent.models import AgentOptions, GradeRecord, ToolCallRecord
from codegraph.agent.node import NodeCall, traced_node
from codegraph.agent.prompts import planner_message
from codegraph.agent.retrieve import (
    make_graph_search,
    make_hybrid_search,
    make_merge,
    make_route,
    pool_order,
    search_branches,
    search_filter_for,
)
from codegraph.agent.state import AgentState, PoolUpdate, initial_state, merge_pool
from codegraph.agent.usage import NodeUsage
from codegraph.config.settings import Settings
from codegraph.decider import DeciderError, Prices
from codegraph.decider.models import (
    ChunkGrade,
    ContextGrade,
    DecisionMeta,
    EntityExtraction,
    ModelCall,
    ResolvedEntity,
    RetrievalPlan,
    RouteDecision,
    SufficiencyDecision,
    TestsDecision,
)
from codegraph.graph.context import GraphContext
from tests.decider_support import RecordingLangfuse
from tests.test_embeddings import make as make_embedder
from tests.test_rerank import reranker

PRICES = Prices(Settings(_env_file=None).llm_prices_per_mtok)


def meta(backend: str = "jev", model: str = "jev-1.14.0") -> DecisionMeta:
    call = ModelCall(backend=backend, model=model, usage={"input": 100}, cost_usd=0.0001)
    return DecisionMeta(backend=backend, model=model, calls=(call,))


def plan(route: str = "lookup", confidence: float = 0.9, tests: str = "include") -> RetrievalPlan:
    return RetrievalPlan(
        route=RouteDecision(label=route, confidence=confidence, probabilities={route: 0.9}),
        tests=TestsDecision(label=tests, confidence=0.5),
        meta=meta(),
    )


def doc(cid: str, retrieval: str = "hybrid", rank: int = 1) -> Document:
    return Document(
        id=cid,
        page_content=f"# {cid}\ndef f(): ...",
        metadata={
            "chunk_id": cid,
            "location": f"{cid}.py:1-2",
            "file_path": f"{cid}.py",
            "start_line": 1,
            "end_line": 2,
            "rank": rank,
            "retrieval": retrieval,
        },
    )


def node_call(round_: int = 0, **options: Any) -> NodeCall:
    return NodeCall("test", round_, AgentOptions(**options), NodeUsage(PRICES))


# --- fakes ------------------------------------------------------------------------------------


class FakeDecider:
    def __init__(self, result: RetrievalPlan | None = None) -> None:
        self.result = result

    def plan(self, question: str) -> RetrievalPlan:
        if self.result is None:
            raise DeciderError("every backend failed")
        return self.result


class FakeWriter:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.asked: list[str] = []

    def extract_entities(self, question: str) -> EntityExtraction:
        self.asked.append(question)
        if self.fail:
            raise DeciderError("haiku down")
        entity = ResolvedEntity(
            text="solve_dependencies",
            kind="name",
            status="resolved",
            resolved_to="fastapi.dependencies.utils.solve_dependencies",
        )
        return EntityExtraction(entities=(entity,), meta=meta("llm", "claude-haiku-5-5"))


@dataclass
class _Hit:
    document: Document

    def to_document(self, header: bool) -> Document:
        return Document(
            id=self.document.id,
            page_content=self.document.page_content,
            metadata=dict(self.document.metadata),
        )


@dataclass
class FakeRetriever:
    ids: list[str]
    searches: list[tuple[str, Any]] = field(default_factory=list)
    seen_configs: list[Any] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.embedder = SimpleNamespace(
            model="voyage-code-4", usage=SimpleNamespace(tokens=0, cost_usd=0.0)
        )
        self.reranker = SimpleNamespace(usage=SimpleNamespace(tokens=0, cost_usd=0.0))

    def search(self, query: str, config: Any, search_filter: Any) -> Any:
        self.searches.append((query, search_filter))
        self.seen_configs.append(config)
        self.embedder.usage.tokens += 10
        self.embedder.usage.cost_usd += 0.0000012
        self.reranker.usage.tokens += 1000
        self.reranker.usage.cost_usd += 0.00005
        hits = [_Hit(doc(cid, rank=i)) for i, cid in enumerate(self.ids[: config.top_k], 1)]
        return SimpleNamespace(chunks=hits, rerank_model="rerank-3")


class FakeToolkit:
    def __init__(self, results: dict[str, list[str]]) -> None:
        self.results = results  # tool name -> chunk ids
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def tools(self) -> list[str]:
        return list(self.results)

    def call(self, tool: str, **arguments: Any) -> GraphContext:
        self.calls.append((tool, arguments))
        if tool not in self.results:
            raise ValueError(f"no graph tool {tool!r}")
        if "name" not in arguments and "source" not in arguments:
            raise ValueError("1 validation error: name Field required")
        ids = self.results[tool]
        return GraphContext(
            content=f"{tool}: {', '.join(ids)}",
            documents=[doc(i, "graph", r) for r, i in enumerate(ids, 1)],
        )


class ScriptedPlanner:
    """A chat model that answers each invoke with the next scripted reply."""

    def __init__(self, replies: list[AIMessage]) -> None:
        self.replies = replies
        self.seen: list[list[Any]] = []
        self.bound: list[Any] = []

    def bind_tools(self, tools: list[Any]) -> "ScriptedPlanner":
        self.bound = tools
        return self

    def invoke(self, messages: list[Any], config: Any = None) -> AIMessage:
        self.seen.append(list(messages))
        return self.replies.pop(0)


def reply(*calls: tuple[str, dict[str, Any]], text: str = "", stop: str = "tool_use") -> AIMessage:
    return AIMessage(
        content=text,
        tool_calls=[
            {"name": n, "args": a, "id": f"call-{i}-{n}"} for i, (n, a) in enumerate(calls)
        ],
        usage_metadata={"input_tokens": 1000, "output_tokens": 50, "total_tokens": 1050},
        response_metadata={
            "model_name": "claude-haiku-5-5",
            "stop_reason": stop if calls else "end_turn",
        },
    )


# --- route ------------------------------------------------------------------------------------


def test_lookup_route_asks_no_entities() -> None:
    writer = FakeWriter()
    call = node_call()
    outcome = make_route(FakeDecider(plan("lookup")), writer)(initial_state("Q?"), call)
    assert outcome.update["route"] == "lookup" and outcome.update["route_reason"] == "decided"
    assert outcome.update["queries"] == ["Q?"] and outcome.update["entities"] is None
    assert writer.asked == [] and outcome.error is None
    assert outcome.confidence == 0.9 and call.usage.cost_usd == pytest.approx(0.0001)
    assert outcome.decision["test_policy"] == "include"
    assert outcome.decision["test_policy_applied"] is False


def test_structural_route_extracts_entities() -> None:
    call = node_call()
    outcome = make_route(FakeDecider(plan("structural")), FakeWriter())(initial_state("Q"), call)
    assert outcome.update["entities"].resolved == ("fastapi.dependencies.utils.solve_dependencies",)
    assert len(call.usage.calls) == 2  # the plan and the extraction
    assert outcome.decision["entities"][0]["status"] == "resolved"


def test_graph_route_without_entity_extraction() -> None:
    writer = FakeWriter()
    call = node_call(extract_entities=False)
    outcome = make_route(FakeDecider(plan("structural")), writer)(initial_state("Q"), call)
    assert outcome.update["route"] == "structural" and outcome.update["entities"] is None
    assert writer.asked == [] and len(call.usage.calls) == 1  # the plan alone


def test_failed_plan_searches_both_and_says_so() -> None:
    outcome = make_route(FakeDecider(None), FakeWriter())(initial_state("Q"), node_call())
    assert (outcome.update["route"], outcome.update["route_reason"]) == ("both", "plan_failed")
    assert outcome.update["plan"] is None and outcome.confidence is None
    assert isinstance(outcome.error, DeciderError)
    assert outcome.update["entities"] is not None  # the graph route still gets its names


def test_failed_extraction_is_recorded_and_the_route_stands() -> None:
    outcome = make_route(FakeDecider(plan("both")), FakeWriter(fail=True))(
        initial_state("Q"), node_call()
    )
    assert outcome.update["route"] == "both" and outcome.update["entities"] is None
    assert "haiku down" in str(outcome.error)


def test_route_fallback_below_the_confidence_floor() -> None:
    route = make_route(FakeDecider(plan("lookup", confidence=0.6)), FakeWriter())
    off = route(initial_state("Q"), node_call())
    on = route(initial_state("Q"), node_call(route_fallback_confidence=0.7))
    assert off.update["route"] == "lookup"
    assert (on.update["route"], on.update["route_reason"]) == ("both", "fallback")


# --- which searches run -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("route", "round_", "entity", "expected"),
    [
        ("lookup", 0, None, ["hybrid_search"]),
        ("structural", 0, None, ["graph_search"]),
        ("both", 0, None, ["hybrid_search", "graph_search"]),
        ("structural", 1, None, ["hybrid_search"]),
        ("structural", 1, "APIRouter", ["hybrid_search", "graph_search"]),
        ("lookup", 1, "APIRouter", ["hybrid_search"]),
    ],
)
def test_search_branches(route, round_, entity, expected) -> None:
    state = {**initial_state("Q"), "route": route, "round": round_, "graph_entity": entity}
    assert search_branches(state) == expected


# --- hybrid search ----------------------------------------------------------------------------


def test_hybrid_search_adds_top_k_with_voyage_cost() -> None:
    retriever = FakeRetriever([f"c{i}" for i in range(15)])
    call = node_call()
    state = {**initial_state("Q"), "queries": ["Q", "rewritten"]}
    outcome = make_hybrid_search(retriever, top_k=10)(state, call)
    assert retriever.searches[0][0] == "rewritten"  # the round's query
    assert outcome.chunk_ids == [f"c{i}" for i in range(10)]
    added = outcome.update["pool"].add
    assert added[0].metadata["retrieval"] == "hybrid" and added[0].metadata["query"] == "rewritten"
    assert {c.model for c in call.usage.calls} == {"voyage-code-4", "rerank-3"}
    assert call.usage.cost_usd == pytest.approx(0.0000512)


def test_hybrid_search_weights_test_chunks_when_the_option_says() -> None:
    retriever = FakeRetriever(["c1"])
    search = make_hybrid_search(retriever, top_k=10)
    search(initial_state("Q"), node_call())
    search(initial_state("Q"), node_call(test_weight=0.85))
    assert [c.test_weight for c in retriever.seen_configs] == [1.0, 0.85]
    assert retriever.seen_configs[1].top_k == 10


@pytest.mark.parametrize(
    ("policy", "apply", "expected"),
    [
        ("exclude", False, {}),
        ("exclude", True, {"exclude_source_kinds": ["test"]}),
        ("only", True, {"source_kinds": ["test"]}),
        ("include", True, {}),
    ],
)
def test_test_policy_filters_only_when_applied(policy, apply, expected) -> None:
    state = {**initial_state("Q"), "plan": plan(tests=policy)}
    assert search_filter_for(state, apply).describe() == expected


# --- graph search -----------------------------------------------------------------------------


def graph_state(**extra: Any) -> AgentState:
    entities = FakeWriter().extract_entities("Q")
    return {
        **initial_state("Who calls solve_dependencies?"),
        "route": "structural",
        "entities": entities,
        "queries": ["Who calls solve_dependencies?"],
        **extra,
    }


def test_planner_calls_tools_and_stops() -> None:
    toolkit = FakeToolkit({"get_callers": ["a", "b"], "get_callees": ["b", "c"]})
    planner = ScriptedPlanner(
        [
            reply(
                ("get_callers", {"name": "solve_dependencies"}),
                ("get_callees", {"name": "solve_dependencies"}),
            ),
            reply(text="Enough."),
        ]
    )
    call = node_call()
    outcome = make_graph_search(toolkit, planner, max_calls=4, max_rounds=2)(graph_state(), call)
    assert planner.bound == ["get_callers", "get_callees"]
    first = planner.seen[0]
    assert (
        "solve_dependencies' is fastapi.dependencies.utils.solve_dependencies" in first[1].content
    )
    assert outcome.chunk_ids == ["a", "b", "c"]  # deduplicated, in the order found
    assert [d.metadata["rank"] for d in outcome.update["pool"].add] == [1, 2, 3]
    records = outcome.update["tool_calls"]
    assert [r.tool for r in records] == ["get_callers", "get_callees"]
    assert records[0].outline == "get_callers: a, b" and records[0].chunk_ids == ("a", "b")
    assert outcome.decision["stopped"] == "Enough." and outcome.decision["calls_left"] == 2
    assert "outline" not in outcome.decision["calls"][0]
    # The second round saw the tool results and the round note.
    second = planner.seen[1]
    assert sum(isinstance(m, ToolMessage) for m in second) == 2
    assert isinstance(second[-1], HumanMessage) and "2 tool call(s) left" in second[-1].content
    assert len(call.usage.calls) == 2 and outcome.update["graph_entity"] is None


class SearchingToolkit(FakeToolkit):
    """A tool that searches by description, as ``find_entity`` does, with the real Voyage
    clients over fake services: the requests are several calls below the node."""

    def __init__(self, fail: bool = False, gate: threading.Barrier | None = None) -> None:
        super().__init__({"find_entity": ["a"]})
        self.embedder, self.reranker = make_embedder()[0], reranker()
        self.fail, self.gate = fail, gate

    def call(self, tool: str, **arguments: Any) -> GraphContext:
        if self.gate:
            self.gate.wait(5)  # every question is inside its tool call at the same time
        self.embedder.embed_query(arguments["name"])
        self.reranker.rerank(arguments["name"], ["one", "two"])
        if self.gate:
            self.gate.wait(5)
        if self.fail:
            raise ValueError("no such entity")
        return super().call(tool, **arguments)


def voyage_calls(call: NodeCall) -> list[tuple[str, int]]:
    return [(c.model, c.usage["input"]) for c in call.usage.calls if c.source == "voyage"]


@pytest.mark.parametrize("fail", [False, True])
def test_a_tools_description_search_is_counted_even_when_it_fails(fail: bool) -> None:
    call = node_call()
    planner = ScriptedPlanner([reply(("find_entity", {"name": "abcd"})), reply(text="done")])
    make_graph_search(SearchingToolkit(fail), planner, max_calls=2, max_rounds=2)(
        graph_state(), call
    )
    # 4 characters embedded; the query with each of 2 documents of 3 characters reranked
    assert voyage_calls(call) == [("voyage-code-4", 4), ("rerank-3", 14)]
    planner_usd = sum(c.cost_usd for c in call.usage.calls if c.source == "llm")
    voyage_usd = (4 * 0.12 + 14 * 0.05) / 1_000_000
    assert call.usage.cost_usd == pytest.approx(planner_usd + voyage_usd)


def test_questions_at_the_same_time_each_count_only_their_own_search() -> None:
    names = ["a", "bb", "ccc", "dddd"]
    toolkit = SearchingToolkit(gate=threading.Barrier(len(names)))

    def ask(name: str) -> list[tuple[str, int]]:
        call = node_call()
        planner = ScriptedPlanner([reply(("find_entity", {"name": name})), reply(text="done")])
        make_graph_search(toolkit, planner, max_calls=1, max_rounds=2)(graph_state(), call)
        return voyage_calls(call)

    with ThreadPoolExecutor(len(names)) as pool:
        counted = list(pool.map(ask, names))
    assert counted == [[("voyage-code-4", len(n)), ("rerank-3", 2 * len(n) + 6)] for n in names]


def test_planner_budget_is_enforced() -> None:
    toolkit = FakeToolkit({"get_callers": ["a"]})
    planner = ScriptedPlanner([reply(*[("get_callers", {"name": f"f{i}"}) for i in range(3)])])
    outcome = make_graph_search(toolkit, planner, max_calls=2, max_rounds=2)(
        graph_state(), node_call()
    )
    assert len(toolkit.calls) == 2
    assert [r.error for r in outcome.update["tool_calls"]] == [None, None, "budget"]
    assert len(planner.seen) == 1  # no second round once the budget is spent


def test_bad_tool_calls_come_back_as_errors_the_planner_can_fix() -> None:
    toolkit = FakeToolkit({"get_callers": ["a"]})
    planner = ScriptedPlanner(
        [
            reply(("get_everything", {"name": "x"}), ("get_callers", {"nam": "x"})),
            reply(("get_callers", {"name": "x"})),
        ]
    )
    outcome = make_graph_search(toolkit, planner, max_calls=4, max_rounds=2)(
        graph_state(), node_call()
    )
    errors = [r.error for r in outcome.update["tool_calls"]]
    assert "no graph tool" in errors[0] and "validation" in errors[1] and errors[2] is None
    tool_messages = [m for m in planner.seen[1] if isinstance(m, ToolMessage)]
    assert tool_messages[0].content.startswith("Error:")
    assert outcome.chunk_ids == ["a"] and outcome.error is None


def test_planner_that_names_no_tool_adds_nothing() -> None:
    planner = ScriptedPlanner([reply(text="The graph cannot help with configuration values.")])
    outcome = make_graph_search(FakeToolkit({}), planner, max_calls=4, max_rounds=2)(
        graph_state(), node_call()
    )
    assert outcome.chunk_ids == [] and outcome.update["tool_calls"] == []
    assert outcome.decision["stopped"].startswith("The graph cannot help")


def test_planner_refusal_is_a_handled_error() -> None:
    planner = ScriptedPlanner([reply(text="", stop="refusal")])
    planner.replies[0].response_metadata["stop_reason"] = "refusal"
    outcome = make_graph_search(FakeToolkit({}), planner, max_calls=4, max_rounds=2)(
        graph_state(), node_call()
    )
    assert "refusal" in str(outcome.error) and outcome.chunk_ids == []


def test_later_round_starts_from_the_rewrite() -> None:
    planner = ScriptedPlanner([reply(text="done")])
    state = graph_state(
        round=1, queries=["Q", "APIRouter route decorators"], graph_entity="APIRouter.api_route"
    )
    make_graph_search(FakeToolkit({}), planner, max_calls=4, max_rounds=2)(state, node_call(1))
    message = planner.seen[0][1].content
    assert (
        "'APIRouter route decorators'" in message and "Start from: 'APIRouter.api_route'" in message
    )


def test_planner_message_lists_ties_and_descriptions() -> None:
    entities = (
        ResolvedEntity(
            text="api_route",
            kind="name",
            status="tie",
            candidates=("fastapi.FastAPI.api_route", "fastapi.APIRouter.api_route"),
        ),
        ResolvedEntity(text="the 422 handler", kind="description"),
        ResolvedEntity(text="nope", kind="name", status="not_found"),
    )
    text = planner_message("Q", entities)
    assert "could be any of: fastapi.FastAPI.api_route, fastapi.APIRouter.api_route" in text
    assert "described: 'the 422 handler'" in text and "'nope' was not found" in text
    assert "No code names" in planner_message("Q")


# --- merge ------------------------------------------------------------------------------------


def grade(labels: dict[str, str]) -> GradeRecord:
    chunks = tuple(ChunkGrade(chunk_id=c, label=lab, confidence=0.9) for c, lab in labels.items())
    result = ContextGrade(
        chunks=chunks,
        sufficient=SufficiencyDecision(sufficient=False, confidence=0.5, probability=0.4),
        meta=meta(),
    )
    return GradeRecord(round=0, grade=result, threshold=0.9, sufficient=False)


def test_merge_interleaves_routes_and_caps() -> None:
    pool = merge_pool({}, PoolUpdate(add=[doc("h1", rank=1), doc("h2", rank=2), doc("h3", rank=3)]))
    pool = merge_pool(
        pool, PoolUpdate(add=[doc("g1", "graph", 1), doc("g2", "graph", 2), doc("h2", "graph", 3)])
    )
    state = {**initial_state("Q"), "pool": pool}
    outcome = make_merge(4)(state, node_call())
    assert outcome.chunk_ids == ["h1", "g1", "h2", "g2"]
    assert outcome.decision["cut"] == ["h3"] and outcome.decision["found_by_both"] == ["h2"]
    assert list(merge_pool(pool, outcome.update["pool"])) == ["h1", "g1", "h2", "g2"]


def test_merge_keeps_relevant_then_new_then_partial() -> None:
    pool = merge_pool({}, PoolUpdate(add=[doc("old_rel", rank=3), doc("old_part", rank=1)]))
    pool = merge_pool(pool, PoolUpdate(add=[doc("new1", rank=1), doc("new2", rank=2)], round=1))
    state = {
        **initial_state("Q"),
        "pool": pool,
        "grades": [grade({"old_rel": "relevant", "old_part": "partial"})],
    }
    assert pool_order(state, 1) == ["old_rel", "new1", "new2", "old_part"]
    assert make_merge(3)(state, node_call(1)).decision["cut"] == ["old_part"]


# --- in a LangGraph run -----------------------------------------------------------------------


def test_both_route_runs_the_searches_in_parallel_into_merge() -> None:
    langfuse = RecordingLangfuse()
    toolkit = FakeToolkit({"get_callers": ["g1", "h1"]})
    planner = ScriptedPlanner(
        [reply(("get_callers", {"name": "solve_dependencies"})), reply(text="done")]
    )
    nodes = {
        "route": make_route(FakeDecider(plan("both")), FakeWriter()),
        "hybrid_search": make_hybrid_search(FakeRetriever(["h1", "h2"]), top_k=10),
        "graph_search": make_graph_search(toolkit, planner, max_calls=4, max_rounds=2),
        "merge": make_merge(20),
    }
    builder = StateGraph(AgentState, context_schema=AgentOptions)
    for name, fn in nodes.items():
        builder.add_node(name, traced_node(name, fn, prices=PRICES, langfuse=langfuse))
    builder.add_edge(START, "route")
    builder.add_conditional_edges("route", search_branches, ["hybrid_search", "graph_search"])
    builder.add_edge("hybrid_search", "merge")
    builder.add_edge("graph_search", "merge")
    builder.add_edge("merge", END)
    final = builder.compile().invoke(
        initial_state("Who calls solve_dependencies?"), context=AgentOptions()
    )

    # h1 keeps its best rank (1, from hybrid); ties keep the order the branches were applied.
    assert final["pool"]["h1"].metadata["rank"] == 1
    assert sorted(final["pool"]) == ["g1", "h1", "h2"]
    assert list(final["pool"])[-1] == "h2"
    assert sorted(final["pool"]["h1"].metadata["routes"]) == ["graph", "hybrid"]
    assert final["steps"][0].node == "route"
    assert final["steps"][-1].node == "merge"
    for name in nodes:
        (span,) = langfuse.named(f"agent.{name}")
        assert span["parent"] is None and span["output"]["error"] is None
    assert final["tool_calls"][0].tool == "get_callers"


def test_repeated_call_is_not_run_again_and_costs_no_budget() -> None:
    toolkit = FakeToolkit({"get_subclasses": ["a"]})
    earlier = ToolCallRecord(round=0, tool="get_subclasses", arguments={"name": "S", "depth": 1})
    planner = ScriptedPlanner(
        [
            reply(
                ("get_subclasses", {"depth": 1, "name": "S"}),
                ("get_subclasses", {"name": "T"}),
                ("get_subclasses", {"name": "T"}),
            ),
            reply(text="done"),
        ]
    )
    state = graph_state(round=1, tool_calls=[earlier], queries=["Q", "Q2"])
    outcome = make_graph_search(toolkit, planner, max_calls=2, max_rounds=2)(state, node_call(1))
    assert [r.error for r in outcome.update["tool_calls"]] == ["repeated", None, "repeated"]
    assert toolkit.calls == [("get_subclasses", {"name": "T"})]
    assert outcome.decision["calls_left"] == 1
    messages = [m for m in planner.seen[1] if isinstance(m, ToolMessage)]
    assert messages[0].content.startswith("Not run: this exact call was already made")


def test_call_key_ignores_the_order_of_list_arguments() -> None:
    from codegraph.agent.retrieve import call_key

    a = call_key("get_callers", {"name": "f", "contexts": ["body", "signature"]})
    b = call_key("get_callers", {"contexts": ["signature", "body"], "name": "f"})
    assert a == b
    assert a != call_key("get_callers", {"name": "f", "contexts": ["body"], "depth": 2})


# --- 8.11: the planner's cached prefix, the rerank depth --------------------------------------


def test_planner_prefix_is_marked_for_the_prompt_cache_only_when_asked() -> None:
    plain, cached = (ScriptedPlanner([reply(text="Enough.")]) for _ in range(2))
    toolkit = FakeToolkit({})
    make_graph_search(toolkit, plain, max_calls=4, max_rounds=2)(graph_state(), node_call())
    make_graph_search(toolkit, cached, max_calls=4, max_rounds=2, cache_prefix=True)(
        graph_state(), node_call()
    )
    assert isinstance(plain.seen[0][0].content, str)
    (block,) = cached.seen[0][0].content
    assert block["cache_control"] == {"type": "ephemeral"}
    assert block["text"] == plain.seen[0][0].content  # the same prompt, only marked


def test_hybrid_search_reranks_to_the_depth_the_option_sets() -> None:
    retriever = FakeRetriever(["c1"])
    make_hybrid_search(retriever, top_k=10)(initial_state("Q"), node_call(rerank_depth=25))
    (config,) = retriever.seen_configs
    assert config.rerank_depth == 25 and config.test_weight == 1.0
