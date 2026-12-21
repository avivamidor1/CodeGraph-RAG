"""Fix 1: the merge orders new chunks by rerank score and pins bridge chunks (no services).

The replay tests use ``fixtures/agent/merge-body-validation.json``: what the two traces of the
JSON-request-body question recorded for each round (the queries, the hybrid list, each graph
call's chunks in order, the grades and the merge's output), the reranker's scores for every
chunk of a round for that round's query (rerank-3, from the cache), the chunks' lines, and the
code graph's CALLS and REFERENCES edges among their nodes (at least medium confidence)."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.documents import Document

from codegraph.agent.models import AgentOptions, GradeRecord
from codegraph.agent.node import NodeCall
from codegraph.agent.retrieve import (
    Bridge,
    find_bridges,
    make_merge,
    pin_bridges,
    pool_order,
    strong_chunks,
)
from codegraph.agent.state import AgentState, PoolUpdate, initial_state, merge_pool
from codegraph.agent.usage import NodeUsage
from codegraph.config.settings import Settings
from codegraph.decider import Prices
from codegraph.decider.models import (
    ChunkGrade,
    ContextGrade,
    DecisionMeta,
    ModelCall,
    SufficiencyDecision,
)
from codegraph.graph.schema import at_least

PRICES = Prices(Settings(_env_file=None).llm_prices_per_mtok)
FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures/agent/merge-body-validation.json").read_text("utf-8")
)
SOLVE = "fastapi.dependencies.utils.solve_dependencies#part1"
VALIDATE = "fastapi._compat.v2.ModelField.validate"


def node_call(round_: int = 0) -> NodeCall:
    return NodeCall("merge", round_, AgentOptions(), NodeUsage(PRICES))


def grade(labels: dict[str, str]) -> GradeRecord:
    meta = DecisionMeta(
        backend="jev",
        model="jev-1.14.0",
        calls=(ModelCall(backend="jev", model="jev-1.14.0", usage={}, cost_usd=0.0),),
    )
    result = ContextGrade(
        chunks=tuple(
            ChunkGrade(chunk_id=c, label=lab, confidence=0.9) for c, lab in labels.items()
        ),
        sufficient=SufficiencyDecision(sufficient=False, confidence=0.5, probability=0.4),
        meta=meta,
    )
    return GradeRecord(round=0, grade=result, threshold=0.9, sufficient=False)


# --- fakes: the reranker, the code graph and the chunk store ---------------------------------


class FakeReranker:
    """Scores a text (here a chunk's id) for a query from a table; counts its requests."""

    model = "rerank-3"

    def __init__(self, scores: dict[str, dict[str, float]], fail: bool = False) -> None:
        self.scores = scores
        self.fail = fail
        self.requests: list[tuple[str, list[str]]] = []
        self.usage = SimpleNamespace(tokens=0, cost_usd=0.0)

    def rerank(self, query: str, texts: list[str]) -> Any:
        if self.fail:
            raise RuntimeError("voyage down")
        self.requests.append((query, list(texts)))
        self.usage.tokens += 100 * len(texts)
        self.usage.cost_usd += 0.000005 * len(texts)
        return SimpleNamespace(scores=[self.scores[query][t] for t in texts], model=self.model)


def site(line: int, confidence: str = "high") -> Any:
    return SimpleNamespace(line=line, confidence=confidence)


def edge(source: str, target: str, *lines: int, confidence: str = "high") -> Any:
    sites = tuple(site(n, confidence) for n in lines)
    return SimpleNamespace(source=source, target=target, type="CALLS", sites=sites)


class FakeGraph:
    def __init__(self, edges: list[Any], nodes: set[str]) -> None:
        self.edges = edges
        self.nodes = nodes | {e.source for e in edges} | {e.target for e in edges}

    def has_node(self, node: str) -> bool:
        return node in self.nodes

    def node(self, node: str) -> Any:
        return SimpleNamespace(id=node) if node in self.nodes else None

    def _ok(self, e: Any, types: Any, minimum: str) -> bool:
        return e.type in types and any(at_least(s.confidence, minimum) for s in e.sites)

    def in_edges(self, node: str, types: Any, minimum: str = "low") -> list[Any]:
        return [e for e in self.edges if e.target == node and self._ok(e, types, minimum)]

    def out_edges(self, node: str, types: Any, minimum: str = "low") -> list[Any]:
        return [e for e in self.edges if e.source == node and self._ok(e, types, minimum)]


class FakeChunks:
    def __init__(self, chunks: dict[str, dict[str, Any]]) -> None:
        self.by_id = {
            cid: SimpleNamespace(
                chunk_id=cid,
                location=f"{c['file_path']}:{c['start_line']}-{c['end_line']}",
                header="",
                source=f"# {cid}",
                **c,
            )
            for cid, c in chunks.items()
        }

    def get(self, cid: str) -> Any:
        return self.by_id.get(cid)

    def chunks_of(self, node: Any) -> list[Any]:
        return [c for c in self.by_id.values() if c.qualified_name == node.id]


def chunk_doc(cid: str, info: dict[str, Any], retrieval: str, rank: int, **meta: Any) -> Document:
    return Document(
        id=cid,
        page_content=cid,  # the fake reranker scores by id
        metadata={
            "chunk_id": cid,
            "qualified_name": info["qualified_name"],
            "kind": info["kind"],
            "source_kind": info["source_kind"],
            "file_path": info["file_path"],
            "start_line": info["start_line"],
            "end_line": info["end_line"],
            "rank": rank,
            "retrieval": retrieval,
            **meta,
        },
    )


# --- the replay of the two traces ------------------------------------------------------------


def discovery_ranks(recorded: dict[str, Any]) -> dict[str, int]:
    """Each chunk's best place in a round's lists: the hybrid list, or the graph calls' chunks
    in the order they were found (what ``merge_pool`` keeps as ``rank``)."""
    found: list[str] = []
    for call in recorded["graph_calls"]:
        found.extend(c for c in call if c not in found)
    ranks = {c: i for i, c in enumerate(found, 1)}
    for i, c in enumerate(recorded["hybrid"], 1):
        ranks[c] = min(i, ranks.get(c, i))
    return ranks


def round_state(run: str, number: int) -> tuple[AgentState, str]:
    """The state the merge of ``run``'s round ``number`` saw: the previous round as recorded
    (its kept chunks less those graded irrelevant, and its grade), plus this round's searches,
    graph first, as LangGraph applied them."""
    rounds = FIXTURE["runs"][run]["rounds"]
    info = FIXTURE["chunks"]
    pool: dict[str, Document] = {}
    grades = []
    queries = [rounds[0]["query"]]
    if number == 1:
        before = rounds[0]
        labels = before["grades"]
        kept = [c for c in before["recorded_keep"] if labels.get(c) != "irrelevant"]
        ranks = discovery_ranks(before)
        docs = [chunk_doc(c, info[c], "hybrid", ranks[c]) for c in kept]
        pool = merge_pool({}, PoolUpdate(add=docs, round=0))
        grades = [grade(labels)]
        queries.append(rounds[1]["query"])
    now = rounds[number]
    query = now["query"]
    found: list[str] = []
    for call in now["graph_calls"]:
        found.extend(c for c in call if c not in found)
    graph_docs = [chunk_doc(c, info[c], "graph", i) for i, c in enumerate(found, 1)]
    hybrid_docs = [
        chunk_doc(c, info[c], "hybrid", i, rerank_score=FIXTURE["scores"][query][c])
        for i, c in enumerate(now["hybrid"], 1)
    ]
    pool = merge_pool(pool, PoolUpdate(add=graph_docs, round=number))
    pool = merge_pool(pool, PoolUpdate(add=hybrid_docs, round=number))
    state = {**initial_state(FIXTURE["question"]), "pool": pool, "grades": grades}
    state["queries"] = queries
    return state, query


def fixed_merge(reranker: Any = None, strong_depth: int | None = 10) -> Any:
    """The merge as the agent builds it: rerank on, 2 pins, ends in the first 10 or relevant."""
    info = FIXTURE["chunks"]
    edges = [
        edge(e["source"], e["target"], *[s[0] for s in e["sites"]], confidence=e["sites"][0][1])
        for e in FIXTURE["edges"]
    ]
    graph = FakeGraph(edges, {c["qualified_name"] for c in info.values()})
    return make_merge(
        20,
        reranker=reranker or FakeReranker(FIXTURE["scores"]),
        graph=graph,
        chunks=FakeChunks(info),
        bridge_pins=2,
        strong_depth=strong_depth,
    )


@pytest.mark.parametrize(("run", "number"), [("run1", 0), ("run1", 1), ("run2", 0), ("run2", 1)])
def test_the_merge_before_the_fix_reproduces_the_traces(run: str, number: int) -> None:
    """The harness is faithful: with both fixes off, each recorded merge comes out as traced."""
    state, _ = round_state(run, number)
    outcome = make_merge(20)(state, node_call(number))
    assert outcome.chunk_ids == FIXTURE["runs"][run]["rounds"][number]["recorded_keep"]


def test_run_1_keeps_both_lost_chunks_in_both_rounds() -> None:
    for number in (0, 1):
        state, _ = round_state("run1", number)
        before = make_merge(20)(state, node_call(number)).chunk_ids
        assert SOLVE not in before and VALIDATE not in before  # what the traces show
        outcome = fixed_merge()(state, node_call(number))
        assert SOLVE in outcome.chunk_ids, outcome.decision
        assert VALIDATE in outcome.chunk_ids
        assert len(outcome.chunk_ids) == 20
    # ModelField.validate is kept by its score; solve_dependencies as the bridge between the
    # request handler's app (which calls it at routing.py:529) and request_body_to_args (797)
    state, _ = round_state("run1", 0)
    bridges = fixed_merge()(state, node_call(0)).decision["bridges"]
    assert bridges[0]["chunk_id"] == SOLVE and bridges[0]["lines"] == [529, 797]
    assert bridges[0]["from"] == "fastapi.routing.get_request_handler.<locals>.app#part1"
    assert bridges[0]["to"] == "fastapi.dependencies.utils.request_body_to_args"


def test_run_2_keeps_model_field_validate_in_the_first_round() -> None:
    state, _ = round_state("run2", 0)
    assert VALIDATE not in make_merge(20)(state, node_call(0)).chunk_ids
    assert VALIDATE in fixed_merge()(state, node_call(0)).chunk_ids
    # solve_dependencies was never found in run 2: no merge can keep it
    assert all(not c.startswith("fastapi.dependencies.utils.solve") for c in state["pool"])


# --- the ranking ------------------------------------------------------------------------------


def small_doc(cid: str, retrieval: str, rank: int, **meta: Any) -> Document:
    info = {
        "qualified_name": cid,
        "kind": "function",
        "source_kind": "library",
        "file_path": f"{cid}.py",
        "start_line": 1,
        "end_line": 10,
    }
    return chunk_doc(cid, info, retrieval, rank, **meta)


def late_graph_state() -> AgentState:
    hybrid = [small_doc(f"h{i}", "hybrid", i, rerank_score=0.9 - i / 100) for i in range(1, 4)]
    graph = [small_doc(f"g{i}", "graph", i) for i in range(1, 7)]  # g6 is the relevant one
    pool = merge_pool({}, PoolUpdate(add=graph, round=0))
    pool = merge_pool(pool, PoolUpdate(add=hybrid, round=0))
    state = {**initial_state("Q"), "pool": pool}
    state["queries"] = ["Q"]
    return state


SCORES = {"Q": {"g1": 0.2, "g2": 0.3, "g3": 0.1, "g4": 0.25, "g5": 0.15, "g6": 0.95}}


def test_a_relevant_graph_chunk_found_late_is_kept() -> None:
    state = late_graph_state()
    assert "g6" not in make_merge(4)(state, node_call()).chunk_ids  # discovery order cuts it
    reranker = FakeReranker(SCORES)
    outcome = make_merge(4, reranker=reranker)(state, node_call())
    assert outcome.chunk_ids == ["g6", "h1", "h2", "h3"]
    # only the graph-only chunks are scored; the hybrid search's scores are used as they are
    assert reranker.requests == [("Q", ["g1", "g2", "g3", "g4", "g5", "g6"])]
    assert outcome.decision["reranked"] == {"query": "Q", "scored": 6, "model": "rerank-3"}


def test_the_rerank_is_paid_by_the_merge() -> None:
    call = node_call()
    make_merge(4, reranker=FakeReranker(SCORES))(late_graph_state(), call)
    (cost,) = call.usage.calls
    assert (cost.source, cost.model, cost.usage) == ("voyage", "rerank-3", {"input": 600})


def test_a_failed_rerank_keeps_the_discovery_order_and_is_recorded() -> None:
    state = late_graph_state()
    outcome = make_merge(4, reranker=FakeReranker(SCORES, fail=True))(state, node_call())
    assert outcome.chunk_ids == make_merge(4)(state, node_call()).chunk_ids
    assert isinstance(outcome.error, RuntimeError)
    assert outcome.decision["reranked"] == {"error": "RuntimeError: voyage down"}


def test_scores_reorder_only_the_new_group() -> None:
    old = [small_doc("rel", "hybrid", 5), small_doc("part", "hybrid", 1)]
    pool = merge_pool({}, PoolUpdate(add=old, round=0))
    new = [small_doc("n1", "graph", 1), small_doc("n2", "graph", 2)]
    pool = merge_pool(pool, PoolUpdate(add=new, round=1))
    state = {
        **initial_state("Q"),
        "pool": pool,
        "grades": [grade({"rel": "relevant", "part": "partial"})],
    }
    assert pool_order(state, 1) == ["rel", "n1", "n2", "part"]
    scores = {"n1": 0.1, "n2": 0.9, "rel": 0.0, "part": 1.0}
    assert pool_order(state, 1, scores) == ["rel", "n2", "n1", "part"]


# --- the bridges ------------------------------------------------------------------------------


def bridge_case(*, s_in_pool: bool = True, s_site_part: int = 1) -> tuple[Any, ...]:
    """A (kept) calls S at line 5; S calls B (kept) at line 15 (in S's part 1, lines 10-19, or
    part 2, lines 20-29). S is graph-found and ranked last, so the cap cuts it."""
    info = {
        "A": {"qualified_name": "m.A", "kind": "function", "source_kind": "library",
              "file_path": "m.py", "start_line": 1, "end_line": 9},
        "B": {"qualified_name": "m.B", "kind": "function", "source_kind": "library",
              "file_path": "m.py", "start_line": 30, "end_line": 39},
        "S#part1": {"qualified_name": "m.S", "kind": "function", "source_kind": "library",
                    "file_path": "m.py", "start_line": 10, "end_line": 19},
        "S#part2": {"qualified_name": "m.S", "kind": "function", "source_kind": "library",
                    "file_path": "m.py", "start_line": 20, "end_line": 29},
        "X": {"qualified_name": "m.X", "kind": "function", "source_kind": "library",
              "file_path": "x.py", "start_line": 1, "end_line": 5},
    }  # fmt: skip
    site_line = 15 if s_site_part == 1 else 25
    edges = [edge("m.A", "m.S", 5), edge("m.S", "m.B", site_line)]
    graph = FakeGraph(edges, {i["qualified_name"] for i in info.values()})
    docs = [chunk_doc("A", info["A"], "hybrid", 1), chunk_doc("B", info["B"], "hybrid", 2)]
    docs.append(chunk_doc("X", info["X"], "hybrid", 3))
    if s_in_pool:
        docs.append(chunk_doc("S#part1", info["S#part1"], "graph", 9))
    pool = merge_pool({}, PoolUpdate(add=docs, round=0))
    state = {**initial_state("Q"), "pool": pool}
    return state, graph, FakeChunks(info)


def test_a_bridge_between_two_kept_chunks_is_pinned() -> None:
    state, graph, chunks = bridge_case()
    outcome = make_merge(3, graph=graph, chunks=chunks, bridge_pins=2)(state, node_call())
    assert outcome.chunk_ids == ["A", "B", "S#part1"]  # X, the last unprotected, made room
    assert outcome.decision["cut"] == ["X"]
    assert outcome.decision["bridges"] == [
        {"node": "m.S", "chunk_id": "S#part1", "from": "A", "to": "B", "lines": [5, 15],
         "added": False}
    ]  # fmt: skip


def test_the_part_holding_the_call_is_pinned_from_the_chunk_store() -> None:
    state, graph, chunks = bridge_case(s_site_part=2)
    outcome = make_merge(3, graph=graph, chunks=chunks, bridge_pins=2)(state, node_call())
    assert outcome.chunk_ids == ["A", "B", "S#part2"]
    assert outcome.decision["bridges"][0]["added"] is True
    pool = merge_pool(state["pool"], outcome.update["pool"])
    assert list(pool) == ["A", "B", "S#part2"]
    meta = pool["S#part2"].metadata
    assert (meta["retrieval"], meta["start_line"], meta["found_in_round"]) == ("graph", 20, 0)
    assert meta["bridge"]["lines"] == [5, 25]


def test_no_bridge_without_both_ends_kept_or_with_weak_edges() -> None:
    state, graph, chunks = bridge_case()
    # B cut too: S connects only one kept chunk
    assert (
        make_merge(1, graph=graph, chunks=chunks, bridge_pins=2)(state, node_call()).decision[
            "bridges"
        ]
        == []
    )
    # the A->S call below medium confidence
    weak = FakeGraph([edge("m.A", "m.S", 5, confidence="low"), graph.edges[1]], graph.nodes)
    outcome = make_merge(3, graph=weak, chunks=chunks, bridge_pins=2)(state, node_call())
    assert outcome.decision["bridges"] == [] and "S#part1" not in outcome.chunk_ids
    # the call site outside A's kept lines
    far = FakeGraph([edge("m.A", "m.S", 50), graph.edges[1]], graph.nodes)
    assert (
        make_merge(3, graph=far, chunks=chunks, bridge_pins=2)(state, node_call()).decision[
            "bridges"
        ]
        == []
    )
    # pins off: the old merge
    off = make_merge(3, graph=graph, chunks=chunks, bridge_pins=0)(state, node_call())
    assert off.chunk_ids == ["A", "B", "X"] and "bridges" not in off.decision


def test_pins_respect_the_cap_and_never_drop_an_endpoint() -> None:
    bridges = [
        Bridge("n1", "S1", "A", "B", 1, 2, False),
        Bridge("n2", "S2", "A", "C", 1, 2, False),
    ]
    # D makes room for S1; S2 would need C's place, but C is S2's own endpoint
    assert pin_bridges(["A", "B", "C", "D"], bridges, 4) == ["A", "B", "C", "S1"]
    assert pin_bridges(["A", "B", "C", "D", "E"], bridges, 5) == ["A", "B", "C", "S1", "S2"]
    assert pin_bridges(["A", "B", "C"], bridges, 3) == ["A", "B", "C"]  # no room: none pinned
    assert pin_bridges(["A", "B"], bridges, 5) == ["A", "B", "S1", "S2"]


def test_find_bridges_stops_at_the_limit() -> None:
    state, graph, chunks = bridge_case()
    pool = state["pool"]
    assert find_bridges(pool, ["A", "B"], ["X", "S#part1"], graph, chunks, 0) == []
    (bridge,) = find_bridges(pool, ["A", "B"], ["X", "S#part1"], graph, chunks, 1)
    assert bridge.chunk_id == "S#part1"


# --- the strict ends (D9) ---------------------------------------------------------------------


def test_strong_chunks_are_the_first_k_and_the_relevant() -> None:
    state = {**initial_state("Q"), "grades": [grade({"deep": "relevant", "p": "partial"})]}
    order = ["a", "b", "c", "p", "deep"]
    assert strong_chunks(state, order, 2) == {"a", "b", "deep"}
    assert strong_chunks(state, order, None) is None


def deep_end_case() -> tuple[Any, ...]:
    """A (1st) calls S, S calls B; B is kept but 4th, past a depth of 2 (as the weak pins seen on
    the verified set and the v1 test run had one end at the 12th to 18th place of 20)."""
    state, graph, chunks = bridge_case()
    info = {"qualified_name": "m.Y", "kind": "function", "source_kind": "library",
            "file_path": "y.py", "start_line": 1, "end_line": 5}  # fmt: skip
    pool = dict(state["pool"])
    b = pool.pop("B")
    pool = {"A": pool["A"], "X": pool["X"], "Y": chunk_doc("Y", info, "hybrid", 3)}
    pool["B"] = Document(id="B", page_content="B", metadata={**b.metadata, "rank": 4})
    pool["S#part1"] = state["pool"]["S#part1"]
    return {**state, "pool": pool}, graph, chunks


def test_a_bridge_to_a_deep_end_is_not_pinned() -> None:
    state, graph, chunks = deep_end_case()
    loose = make_merge(4, graph=graph, chunks=chunks, bridge_pins=2)(state, node_call())
    assert [b["chunk_id"] for b in loose.decision["bridges"]] == ["S#part1"]
    strict = make_merge(4, graph=graph, chunks=chunks, bridge_pins=2, strong_depth=2)
    outcome = strict(state, node_call())
    assert outcome.decision["bridges"] == [] and "S#part1" not in outcome.chunk_ids


def test_a_deep_end_graded_relevant_still_counts() -> None:
    state, graph, chunks = deep_end_case()
    state = {**state, "grades": [grade({"B": "relevant"})]}
    # B (4th by rank, past the depth of 2) is strong because the grader called it relevant
    assert strong_chunks(state, ["A", "X", "Y", "B"], 2) == {"A", "X", "B"}
    strict = make_merge(4, graph=graph, chunks=chunks, bridge_pins=2, strong_depth=2)
    outcome = strict(state, node_call(1))
    assert [b["chunk_id"] for b in outcome.decision["bridges"]] == ["S#part1"]


def test_the_original_bridge_passes_the_strict_rule_with_its_ends_1st_and_4th() -> None:
    state, _ = round_state("run1", 0)
    outcome = fixed_merge()(state, node_call(0))
    (bridge,) = outcome.decision["bridges"]
    assert bridge["chunk_id"] == SOLVE
    assert outcome.chunk_ids.index(bridge["to"]) + 1 == 1  # request_body_to_args
    assert outcome.chunk_ids.index(bridge["from"]) + 1 == 4  # get_request_handler's app
    # without any bridge, the ranking alone cuts it in this round
    rerank_only = make_merge(20, reranker=FakeReranker(FIXTURE["scores"]))(state, node_call(0))
    assert SOLVE not in rerank_only.chunk_ids
