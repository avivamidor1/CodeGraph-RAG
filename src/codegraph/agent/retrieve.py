"""The agent's first half: route, the two searches, and merge (Stage 7.3).

Each ``make_*`` returns a node function ``fn(state, call) -> NodeOutcome`` for
``codegraph.agent.node.traced_node``; ``build_agent`` (7.7) wires them together with
``search_branches``, which says which searches a round runs.

- ``route``: ``Decider.plan``, then, when the route uses the graph, ``extract_entities``
  (unless the run's ``extract_entities`` option is off, 8.9).
  A failed plan searches ``both`` (a superset of either route); a failed extraction leaves the
  planner without names. Both are recorded, neither is guessed.
- ``hybrid_search``: configuration C's top k for the round's query.
- ``graph_search``: the planner (``FAST_LLM_MODEL`` with the seven graph tools bound) chooses
  the calls, at most ``max_calls`` over ``max_rounds`` rounds; this node runs them through
  ``GraphToolkit.call``, so each call is recorded once, by the toolkit's ``tool`` observation.
  Arguments a tool refuses come back to the planner as an error it can correct. A call that
  repeats one already run for this question (same tool and arguments) is not run again and
  costs no budget: its chunks are in the pool already (added in 7.5).
- ``merge``: the branches already added their chunks to the pool (``merge_pool``); merge keeps
  at most ``max_chunks``: chunks graded relevant first, then the round's new chunks, then
  partial ones, each group by round and rank (the hybrid and graph lists interleaved). Fix 1:
  the round's new chunks are ordered by their rerank score for the round's query (graph-only
  chunks scored by the same reranker), and up to ``bridge_pins`` cut chunks that connect two
  strong kept ones in the code graph (graded relevant, or in the first ``AGENT_HYBRID_TOP_K``)
  are pinned in (``find_bridges``).
"""

import json
import threading
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from langchain_core.documents import Document
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage, ToolMessage

from codegraph.agent.models import ToolCallRecord
from codegraph.agent.node import NodeCall, NodeOutcome
from codegraph.agent.prompts import (
    ALREADY_RUN,
    BUDGET_SPENT,
    PLANNER_SYSTEM,
    ROUND_NOTE,
    planner_message,
)
from codegraph.agent.state import AgentState, PoolUpdate, chunk_id
from codegraph.decider import DeciderError
from codegraph.graph.schema import at_least
from codegraph.retrieval.filters import SearchFilter
from codegraph.retrieval.meter import metered
from codegraph.retrieval.retriever import DEFAULT_CONFIG

GRAPH_ROUTES = ("structural", "both")


class PlannerError(RuntimeError):
    """The planner's model stopped without a usable answer (a refusal or max_tokens)."""


def search_branches(state: AgentState) -> list[str]:
    """The searches a round runs: on the first, those the route names; after a rewrite, the
    hybrid search again, plus the graph when the route uses it and the rewrite gave an
    entity to start from."""
    route = state.get("route", "both")
    uses_graph = route in GRAPH_ROUTES
    if state.get("round", 0) == 0:
        branches = [] if route == "structural" else ["hybrid_search"]
        return [*branches, "graph_search"] if uses_graph else branches
    if uses_graph and state.get("graph_entity"):
        return ["hybrid_search", "graph_search"]
    return ["hybrid_search"]


# --- route ------------------------------------------------------------------------------------


def make_route(decider: Any, writer: Any) -> Any:
    def route(state: AgentState, call: NodeCall) -> NodeOutcome:
        question = state["question"]
        errors: list[BaseException] = []
        try:
            plan = decider.plan(question)
        except DeciderError as exc:
            plan, errors = None, [exc]
        if plan is None:
            chosen, reason = "both", "plan_failed"
        else:
            call.usage.add_decision(plan.meta)
            chosen, reason = plan.route.label, "decided"
            floor = call.options.route_fallback_confidence
            if floor is not None and chosen != "both" and plan.route.confidence < floor:
                chosen, reason = "both", "fallback"
        if call.options.force_route is not None:  # an ablation; the plan is still recorded
            chosen, reason = call.options.force_route, "forced"

        entities = None
        if chosen in GRAPH_ROUTES and call.options.extract_entities:
            try:
                entities = writer.extract_entities(question)
                call.usage.add_decision(entities.meta)
            except DeciderError as exc:
                errors.append(exc)

        decision = {
            "route": chosen,
            "reason": reason,
            "decided": plan.route.label if plan else None,
            "probabilities": dict(plan.route.probabilities) if plan else {},
            "test_policy": plan.tests.label if plan else None,
            "test_policy_applied": bool(plan and call.options.apply_test_policy),
            "backend": plan.meta.backend if plan else None,
            "entities": [e.model_dump(mode="json") for e in entities.entities]
            if entities
            else None,
        }
        error = None
        if errors:
            error = DeciderError("; ".join(f"{type(e).__name__}: {e}" for e in errors))
        return NodeOutcome(
            update={
                "plan": plan,
                "route": chosen,
                "route_reason": reason,
                "entities": entities,
                "queries": [question],
            },
            decision=decision,
            confidence=plan.route.confidence if plan else None,
            error=error,
        )

    return route


# --- hybrid search ----------------------------------------------------------------------------


def search_filter_for(state: AgentState, apply: bool) -> SearchFilter:
    """The decided test policy as a filter, only when the option applies it (Stage 6)."""
    plan = state.get("plan")
    if not apply or plan is None:
        return SearchFilter()
    policy = plan.tests.label
    if policy == "exclude":
        return SearchFilter(exclude_source_kinds=("test",))
    if policy == "only":
        return SearchFilter(source_kinds=("test",))
    return SearchFilter()


_SEARCH_LOCK = threading.Lock()


def _voyage_counters(retriever: Any) -> dict[str, tuple[int, float]]:
    counters = {}
    for name in ("embedder", "reranker"):
        usage = getattr(getattr(retriever, name, None), "usage", None)
        if usage is not None:
            counters[name] = (int(usage.tokens), float(usage.cost_usd))
    return counters


def make_hybrid_search(retriever: Any, top_k: int, retrieval: Any = None) -> Any:
    """``retrieval``: a ``RetrievalConfig`` (configuration C when None), searched to ``top_k``."""
    config = (retrieval or DEFAULT_CONFIG).model_copy(update={"top_k": top_k})

    def hybrid_search(state: AgentState, call: NodeCall) -> NodeOutcome:
        query = (state.get("queries") or [state["question"]])[-1]
        search_filter = search_filter_for(state, call.options.apply_test_policy)
        changes: dict[str, Any] = {}
        if call.options.test_weight is not None:
            changes["test_weight"] = call.options.test_weight
        if call.options.rerank_depth is not None:
            changes["rerank_depth"] = call.options.rerank_depth
        searched = config.model_copy(update=changes) if changes else config
        # The cost is read from the retriever's running Voyage counters, so concurrent
        # questions (8.11, ``--concurrency``) search one at a time to keep each one's cost.
        with _SEARCH_LOCK:
            before = _voyage_counters(retriever)
            result = retriever.search(query, searched, search_filter)
            after = _voyage_counters(retriever)
        models = {
            "embedder": getattr(retriever.embedder, "model", "voyage"),
            "reranker": result.rerank_model or "voyage-rerank",
        }
        for name, (tokens, cost) in after.items():
            old_tokens, old_cost = before.get(name, (0, 0.0))
            spent = tokens - old_tokens
            if spent:
                call.usage.add_voyage(models[name], spent, cost - old_cost)
        documents = []
        for chunk in result.chunks:
            document = chunk.to_document(config.header)
            document.metadata.update(retrieval="hybrid", query=query)
            documents.append(document)
        ids = [chunk_id(d) for d in documents]
        return NodeOutcome(
            update={"pool": PoolUpdate(add=documents, round=call.round)},
            decision={
                "query": query,
                "filter": search_filter.describe(),
                "found": len(ids),
                "rerank_model": result.rerank_model,
            },
            chunk_ids=ids,
        )

    return hybrid_search


# --- graph search -----------------------------------------------------------------------------


def call_key(tool: str, arguments: dict[str, Any]) -> str:
    """A tool call's identity: the tool and its arguments, in a fixed order (list arguments
    such as ``contexts`` sorted too, since their order does not change the result)."""
    normal = {k: sorted(v, key=str) if isinstance(v, list) else v for k, v in arguments.items()}
    return tool + json.dumps(normal, sort_keys=True, default=str)


def _stop_reason(message: BaseMessage) -> str | None:
    meta = getattr(message, "response_metadata", None) or {}
    return meta.get("stop_reason")


def make_graph_search(
    toolkit: Any,
    planner: Any,
    *,
    max_calls: int,
    max_rounds: int,
    callbacks: Sequence[Any] | None = None,
    cache_prefix: bool = False,
) -> Any:
    """``planner`` is a LangChain chat model; the graph tools are bound to it here. With
    ``cache_prefix`` the system prompt carries Anthropic's ``cache_control``, which caches the
    tool definitions and the system prompt before it (8.11)."""
    model = planner.bind_tools(toolkit.tools())
    text = PLANNER_SYSTEM.format(budget=max_calls, rounds=max_rounds)
    system: Any = text
    if cache_prefix:
        system = [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]

    def graph_search(state: AgentState, call: NodeCall) -> NodeOutcome:
        later = call.round > 0
        entities = state.get("entities")
        messages: list[BaseMessage] = [
            SystemMessage(system),
            HumanMessage(
                planner_message(
                    state["question"],
                    entities.entities if entities else (),
                    query=(state.get("queries") or [None])[-1] if later else None,
                    entity=state.get("graph_entity") if later else None,
                )
            ),
        ]
        left = max_calls
        done = {call_key(r.tool, r.arguments) for r in state.get("tool_calls") or () if not r.error}
        records: list[ToolCallRecord] = []
        documents: dict[str, Document] = {}
        stopped: str | None = None
        error: BaseException | None = None
        for planning_round in range(1, max_rounds + 1):
            if planning_round > 1:
                note = ROUND_NOTE.format(round=planning_round, rounds=max_rounds, left=left)
                messages.append(HumanMessage(note))
            reply = model.invoke(
                messages,
                config={"callbacks": list(callbacks or []), "run_name": "graph-plan"},
            )
            call.usage.add_message(reply)
            if _stop_reason(reply) in ("refusal", "max_tokens"):
                error = PlannerError(f"the planner stopped with {_stop_reason(reply)!r}")
                break
            messages.append(reply)
            if not reply.tool_calls:
                stopped = reply.text
                break
            for tool_call in reply.tool_calls:
                name, args = tool_call["name"], dict(tool_call.get("args") or {})
                key = call_key(name, args)
                if key in done:
                    records.append(
                        ToolCallRecord(
                            round=call.round, tool=name, arguments=args, error="repeated"
                        )
                    )
                    content = ALREADY_RUN
                elif left <= 0:
                    records.append(
                        ToolCallRecord(round=call.round, tool=name, arguments=args, error="budget")
                    )
                    content = BUDGET_SPENT
                else:
                    done.add(key)
                    left -= 1
                    try:
                        with metered() as paid:  # a description search asks Voyage (12.10)
                            try:
                                context = toolkit.call(name, **args)
                            finally:
                                for request in paid:
                                    call.usage.add_voyage(
                                        request.model, request.tokens, request.cost_usd
                                    )
                    except ValueError as exc:  # an unknown tool, or arguments it refuses
                        content = f"Error: {exc}"
                        records.append(
                            ToolCallRecord(
                                round=call.round, tool=name, arguments=args, error=str(exc)
                            )
                        )
                    else:
                        content = context.content
                        for document in context.documents:
                            documents.setdefault(chunk_id(document), document)
                        records.append(
                            ToolCallRecord(
                                round=call.round,
                                tool=name,
                                arguments=args,
                                chunk_ids=tuple(context.chunk_ids),
                                outline=context.content,
                            )
                        )
                messages.append(ToolMessage(content, tool_call_id=tool_call["id"]))
            if left <= 0:
                break

        found = []
        for rank, document in enumerate(documents.values(), start=1):
            meta = {**document.metadata, "rank": rank, "retrieval": "graph"}
            found.append(
                Document(id=document.id, page_content=document.page_content, metadata=meta)
            )
        return NodeOutcome(
            update={
                "pool": PoolUpdate(add=found, round=call.round),
                "tool_calls": records,
                "graph_entity": None,
            },
            decision={
                "calls": [r.model_dump(mode="json", exclude={"outline"}) for r in records],
                "calls_left": left,
                "stopped": stopped,
            },
            chunk_ids=[chunk_id(d) for d in found],
            error=error,
        )

    return graph_search


# --- merge ------------------------------------------------------------------------------------


def pool_order(
    state: AgentState, round_: int, scores: Mapping[str, float] | None = None
) -> list[str]:
    """The pool's chunks, best first: relevant, then this round's new ones, then partial,
    then anything else; within a group by round and rank. With ``scores`` (Fix 1: the rerank
    score of this round's new chunks for the round's query), the new group is ordered by score,
    so a graph chunk found late but relevant is not cut for one found early."""
    pool = state.get("pool") or {}
    grades = state.get("grades") or []
    labels: dict[str, str] = {}
    if grades and grades[-1].grade is not None:
        labels = {g.chunk_id: g.label for g in grades[-1].grade.chunks}
    scores = scores or {}

    def key(item: tuple[int, str]) -> tuple[int, int, float, int, int]:
        position, cid = item
        meta = pool[cid].metadata
        found = int(meta.get("found_in_round", 0))
        label = labels.get(cid)
        group = (
            0 if label == "relevant" else 1 if found == round_ else 2 if label == "partial" else 3
        )
        score = -scores[cid] if group == 1 and cid in scores else 0.0
        return (group, found, score, int(meta.get("rank") or 10_000), position)

    return [cid for _, cid in sorted(enumerate(pool), key=key)]


def new_chunk_scores(
    state: AgentState, round_: int, reranker: Any
) -> tuple[dict[str, float], dict[str, Any]]:
    """Rerank scores for this round's new chunks, for the round's query: the hybrid search's
    own, and the reranker's for the chunks only the graph found (one request, on the same text
    the hybrid search reranks, so cached and on one scale)."""
    pool = state.get("pool") or {}
    query = (state.get("queries") or [state["question"]])[-1]
    new = [cid for cid, d in pool.items() if d.metadata.get("found_in_round") == round_]
    scores = {
        cid: float(pool[cid].metadata["rerank_score"])
        for cid in new
        if pool[cid].metadata.get("rerank_score") is not None
    }
    unscored = [cid for cid in new if cid not in scores]
    info: dict[str, Any] = {"query": query, "scored": 0, "model": None}
    if unscored:
        result = reranker.rerank(query, [pool[cid].page_content for cid in unscored])
        scores.update(zip(unscored, result.scores, strict=True))
        info.update(scored=len(unscored), model=result.model)
    return scores, info


@dataclass(frozen=True)
class Bridge:
    """A cut chunk that connects two kept ones in the code graph (Fix 1): ``source``'s node
    calls ``node`` at ``source_line`` (in the kept text), and ``node`` calls ``target``'s node at
    ``target_line``, inside ``chunk_id``."""

    node: str
    chunk_id: str
    source: str
    target: str
    source_line: int
    target_line: int
    added: bool  # taken from the chunk store: the part with the call was not in the pool

    def record(self) -> dict[str, Any]:
        return {
            "node": self.node,
            "chunk_id": self.chunk_id,
            "from": self.source,
            "to": self.target,
            "lines": [self.source_line, self.target_line],
            "added": self.added,
        }


BRIDGE_EDGES = ("CALLS", "REFERENCES")
BRIDGE_MIN_CONFIDENCE = "medium"  # the graph tools' default


def _sites(edge: Any) -> list[int]:
    return [s.line for s in edge.sites if at_least(s.confidence, BRIDGE_MIN_CONFIDENCE)]


def _holding(documents: Sequence[Any], lines: Sequence[int]) -> tuple[Any, int] | None:
    """The first document (or chunk) whose lines hold one of ``lines``, and that line."""
    for document in documents:
        meta = getattr(document, "metadata", None)
        start = meta["start_line"] if meta is not None else document.start_line
        end = meta["end_line"] if meta is not None else document.end_line
        for line in lines:
            if start <= line <= end:
                return document, line
    return None


def find_bridges(
    pool: Mapping[str, Document],
    keep: Sequence[str],
    cut: Sequence[str],
    graph: Any,
    chunks: Any,
    limit: int,
    strong: Collection[str] | None = None,
) -> list[Bridge]:
    """Up to ``limit`` bridges among the cut chunks' nodes, earliest in the order first.

    A node N qualifies when a kept chunk A shows a call from A's node to N, and N calls the
    node of another kept chunk B. The pinned chunk is the part of N that holds the N->B call:
    a part already in the pool, or else that part from the chunk store. With ``strong``, both
    A and B must be in it (the strict policy: see ``strong_chunks``)."""
    in_context = {str(pool[cid].metadata.get("qualified_name")) for cid in keep}
    kept: dict[str, list[Document]] = {}  # the chunks a bridge may connect, by node
    for cid in keep:
        if strong is None or cid in strong:
            kept.setdefault(str(pool[cid].metadata.get("qualified_name")), []).append(pool[cid])
    by_node: dict[str, list[Document]] = {}
    for cid in cut:
        by_node.setdefault(str(pool[cid].metadata.get("qualified_name")), []).append(pool[cid])
    bridges: list[Bridge] = []
    for node in by_node:
        if len(bridges) >= limit:
            break
        if node in in_context or not graph.has_node(node):
            continue
        callers = []
        for edge in graph.in_edges(node, BRIDGE_EDGES, BRIDGE_MIN_CONFIDENCE):
            if edge.source != node and edge.source in kept:
                found = _holding(kept[edge.source], _sites(edge))
                if found is not None:
                    callers.append((edge.source, found))
        if not callers:
            continue
        for edge in graph.out_edges(node, BRIDGE_EDGES, BRIDGE_MIN_CONFIDENCE):
            target = edge.target
            if target == node or target not in kept:
                continue
            caller = next(((s, f) for s, f in callers if s != target), None)
            if caller is None:
                continue
            lines = _sites(edge)
            part, added = _holding(by_node[node], lines), False
            if part is None and chunks is not None and graph.node(node) is not None:
                part, added = _holding(chunks.chunks_of(graph.node(node)), lines), True
            if part is None:
                continue
            piece, line = part
            (source_doc, source_line) = caller[1]
            bridges.append(
                Bridge(
                    node=node,
                    chunk_id=chunk_id(piece) if not added else piece.chunk_id,
                    source=chunk_id(source_doc),
                    target=chunk_id(kept[target][0]),
                    source_line=source_line,
                    target_line=line,
                    added=added,
                )
            )
            break
    return bridges


def strong_chunks(
    state: AgentState, order: Sequence[str], depth: int | None
) -> frozenset[str] | None:
    """The chunks a bridge may connect under the strict policy: those the last grade called
    ``relevant``, and the first ``depth`` of this merge's order (the depth at which the hybrid
    search itself returns its results, ``AGENT_HYBRID_TOP_K``). None: any kept chunk."""
    if depth is None:
        return None
    grades = state.get("grades") or []
    relevant: set[str] = set()
    if grades and grades[-1].grade is not None:
        relevant = {g.chunk_id for g in grades[-1].grade.chunks if g.label == "relevant"}
    return frozenset(order[:depth]) | frozenset(relevant)


def pin_bridges(keep: Sequence[str], bridges: Sequence[Bridge], cap: int) -> list[str]:
    """``keep`` with the bridges in it, still at most ``cap``: each bridge takes the place of
    the last kept chunk that is not an endpoint of a bridge (none is dropped otherwise)."""
    protected = {b.source for b in bridges} | {b.target for b in bridges}
    base = list(keep)
    pinned: list[str] = []
    for bridge in bridges:
        if len(base) + len(pinned) >= cap:
            drop = next((c for c in reversed(base) if c not in protected), None)
            if drop is None:
                break
            base.remove(drop)
        pinned.append(bridge.chunk_id)
    return base + pinned


def bridge_document(chunk: Any, bridge: Bridge) -> Document:
    """A bridge's part taken from the chunk store, as the graph tools would return it."""
    from codegraph.ingestion.header import embedding_text

    return Document(
        id=chunk.chunk_id,
        page_content=embedding_text(chunk, True),
        metadata={
            "chunk_id": chunk.chunk_id,
            "qualified_name": chunk.qualified_name,
            "kind": chunk.kind,
            "source_kind": chunk.source_kind,
            "location": chunk.location,
            "file_path": chunk.file_path,
            "start_line": chunk.start_line,
            "end_line": chunk.end_line,
            "retrieval": "graph",
            "bridge": bridge.record(),
        },
    )


def make_merge(
    max_chunks: int,
    *,
    reranker: Any = None,
    graph: Any = None,
    chunks: Any = None,
    bridge_pins: int = 0,
    strong_depth: int | None = None,
) -> Any:
    """``reranker`` (Fix 1, D1): order this round's new chunks by rerank score; None keeps the
    discovery order. ``graph`` and ``bridge_pins`` (D2): pin up to that many bridges; the
    chunk store (``chunks``) gives a bridge's part when the pool lacks it. ``strong_depth``
    (D9): a bridge's ends must be graded relevant or in the order's first ``strong_depth``
    (the agent passes ``AGENT_HYBRID_TOP_K``); None lets any kept chunk be an end."""

    def merge(state: AgentState, call: NodeCall) -> NodeOutcome:
        pool = state.get("pool") or {}
        scores: dict[str, float] = {}
        ranked: dict[str, Any] | None = None
        error: BaseException | None = None
        if reranker is not None:
            with _SEARCH_LOCK:  # the cost is read from the reranker's running counters
                before = _usage_of(reranker)
                try:
                    scores, ranked = new_chunk_scores(state, call.round, reranker)
                except Exception as exc:  # the discovery order stands; the error is recorded
                    error, ranked = exc, {"error": f"{type(exc).__name__}: {exc}"}
                after = _usage_of(reranker)
            if after[0] > before[0]:
                model = (ranked or {}).get("model") or getattr(reranker, "model", "rerank")
                call.usage.add_voyage(model, after[0] - before[0], after[1] - before[1])
        order = pool_order(state, call.round, scores)
        keep, cut = order[:max_chunks], order[max_chunks:]
        bridges: list[Bridge] = []
        if graph is not None and bridge_pins > 0 and cut:
            strong = strong_chunks(state, order, strong_depth)
            bridges = find_bridges(pool, keep, cut, graph, chunks, bridge_pins, strong)
            keep = pin_bridges(keep, bridges, max_chunks)
            cut = [cid for cid in order if cid not in keep]
        added = []
        for bridge in bridges:
            if bridge.added and chunks is not None:
                added.append(bridge_document(chunks.get(bridge.chunk_id), bridge))
        new = [
            cid
            for cid in keep
            if cid not in pool or pool[cid].metadata.get("found_in_round") == call.round
        ]
        both = [
            cid for cid in keep if cid in pool and len(pool[cid].metadata.get("routes") or []) > 1
        ]
        decision: dict[str, Any] = {
            "pool": len(keep),
            "new": len(new),
            "found_by_both": both,
            "cut": cut,
        }
        if ranked is not None:
            decision["reranked"] = ranked
        if graph is not None and bridge_pins > 0:
            decision["bridges"] = [b.record() for b in bridges]
        return NodeOutcome(
            update={"pool": PoolUpdate(add=added, round=call.round, order=keep)},
            decision=decision,
            chunk_ids=keep,
            error=error,
        )

    return merge


def _usage_of(reranker: Any) -> tuple[int, float]:
    usage = getattr(reranker, "usage", None)
    if usage is None:
        return 0, 0.0
    return int(usage.tokens), float(usage.cost_usd)
