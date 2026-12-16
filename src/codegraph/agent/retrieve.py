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
  partial ones, each group by round and rank (the hybrid and graph lists interleaved).
"""

import json
import threading
from collections.abc import Sequence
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
from codegraph.retrieval.filters import SearchFilter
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
                        context = toolkit.call(name, **args)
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


def pool_order(state: AgentState, round_: int) -> list[str]:
    """The pool's chunks, best first: relevant, then this round's new ones, then partial,
    then anything else; within a group by round and rank."""
    pool = state.get("pool") or {}
    grades = state.get("grades") or []
    labels: dict[str, str] = {}
    if grades and grades[-1].grade is not None:
        labels = {g.chunk_id: g.label for g in grades[-1].grade.chunks}

    def key(item: tuple[int, str]) -> tuple[int, int, int, int]:
        position, cid = item
        meta = pool[cid].metadata
        found = int(meta.get("found_in_round", 0))
        label = labels.get(cid)
        group = (
            0 if label == "relevant" else 1 if found == round_ else 2 if label == "partial" else 3
        )
        return (group, found, int(meta.get("rank") or 10_000), position)

    return [cid for _, cid in sorted(enumerate(pool), key=key)]


def make_merge(max_chunks: int) -> Any:
    def merge(state: AgentState, call: NodeCall) -> NodeOutcome:
        order = pool_order(state, call.round)
        keep, cut = order[:max_chunks], order[max_chunks:]
        pool = state.get("pool") or {}
        new = [cid for cid in keep if pool[cid].metadata.get("found_in_round") == call.round]
        both = [cid for cid in keep if len(pool[cid].metadata.get("routes") or []) > 1]
        return NodeOutcome(
            update={"pool": PoolUpdate(order=keep)},
            decision={
                "pool": len(keep),
                "new": len(new),
                "found_by_both": both,
                "cut": cut,
            },
            chunk_ids=keep,
        )

    return merge
