"""The agent's state: what LangGraph carries between nodes (Stage 7.2).

Lists grow through ``operator.add``, so parallel branches (the hybrid and graph searches
of the ``both`` route) can both append in one step. The chunk pool has its own reducer,
``merge_pool``: a node sends a ``PoolUpdate`` (chunks to add, chunk ids to drop) and the
reducer adds by chunk id, keeping both routes' metadata when two find the same chunk.
"""

import operator
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Annotated, Any, TypedDict

from langchain_core.documents import Document

from codegraph.agent.models import (
    Draft,
    ErrorRecord,
    GradeRecord,
    GroundingRecord,
    RouteReason,
    Status,
    StepRecord,
    ToolCallRecord,
)
from codegraph.decider.models import EntityExtraction, RetrievalPlan, Route

Pool = dict[str, Document]


@dataclass(frozen=True)
class PoolUpdate:
    """Chunks a node adds to the pool and chunk ids it takes out (adds first)."""

    add: Sequence[Document] = ()
    drop: Sequence[str] = ()
    round: int = 0  # the round the added chunks were found in
    # Chunks to keep, best first, when the pool is over a cap; None keeps everything.
    order: Sequence[str] | None = field(default=None)


def chunk_id(document: Document) -> str:
    return str(document.metadata.get("chunk_id") or document.id)


def _routes(metadata: Mapping[str, Any]) -> list[str]:
    routes = metadata.get("routes")
    if routes:
        return list(routes)
    return [metadata.get("retrieval") or "hybrid"]


def _merged(old: Document, new: Document) -> Document:
    """One chunk found again: keep the first copy's text, add what the new copy knows."""
    meta = dict(old.metadata)
    routes = _routes(meta)
    for route in _routes(new.metadata):
        if route not in routes:
            routes.append(route)
    meta["routes"] = routes
    if new.metadata.get("graph"):
        meta["graph"] = [*(meta.get("graph") or []), *new.metadata["graph"]]
    for key, value in new.metadata.items():
        meta.setdefault(key, value)  # for example a hybrid score on a chunk the graph found
    ranks = [r for r in (old.metadata.get("rank"), new.metadata.get("rank")) if r is not None]
    if ranks:
        meta["rank"] = min(ranks)  # its best place in any route's list
    return Document(id=old.id, page_content=old.page_content, metadata=meta)


def merge_pool(current: Pool | None, update: PoolUpdate | Pool | None) -> Pool:
    """The pool's reducer. A plain dict replaces the pool (the initial state)."""
    if update is None:
        return dict(current or {})
    if isinstance(update, dict):
        return dict(update)
    pool = dict(current or {})
    for document in update.add:
        key = chunk_id(document)
        if key in pool:
            pool[key] = _merged(pool[key], document)
        else:
            meta = {
                **document.metadata,
                "routes": _routes(document.metadata),
                "found_in_round": update.round,
            }
            pool[key] = Document(id=key, page_content=document.page_content, metadata=meta)
    for key in update.drop:
        pool.pop(key, None)
    if update.order is not None:
        keep = [key for key in update.order if key in pool]
        pool = {key: pool[key] for key in keep}
    return pool


class AgentState(TypedDict, total=False):
    question: str
    plan: RetrievalPlan | None  # None when every decider backend failed
    route: Route
    route_reason: RouteReason
    entities: EntityExtraction | None
    queries: Annotated[list[str], operator.add]  # each round's search query
    round: int  # 0, then 1 and 2 after rewrites
    graph_entity: str | None  # a rewrite's entity, for the next graph round
    rewrite_stopped: bool  # the last rewrite gave nothing new to search: answer now
    pool: Annotated[Pool, merge_pool]  # each chunk's metadata says its routes and first round
    tool_calls: Annotated[list[ToolCallRecord], operator.add]
    grades: Annotated[list[GradeRecord], operator.add]
    drafts: Annotated[list[Draft], operator.add]
    groundings: Annotated[list[GroundingRecord], operator.add]
    errors: Annotated[list[ErrorRecord], operator.add]
    steps: Annotated[list[StepRecord], operator.add]
    # The answer's status when nothing grades the pool (8.4: the pipeline baselines and the
    # no-grading ablation): "answered" unless the pool is empty.
    fixed_status: Status | None


def initial_state(question: str) -> AgentState:
    return AgentState(
        question=question,
        queries=[],
        round=0,
        pool={},
        tool_calls=[],
        grades=[],
        drafts=[],
        groundings=[],
        errors=[],
        steps=[],
    )
