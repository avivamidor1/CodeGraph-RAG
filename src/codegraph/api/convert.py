"""From the agent's records to the API's public models (contract v1).

The subgraph "used" by an answer (D9): the code-graph nodes its citations fall in (role
``cited``) and its graph tool calls returned (``tool``), the edges among them, then one hop
out (``neighbor``) along CALLS, INHERITS and REFERENCES edges of at least medium confidence
(the graph tools' default, Stage 4), up to 40 nodes.
"""

import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from codegraph.agent.models import AgentAnswer, NodeEvent
from codegraph.api.schemas import (
    Answer,
    ChunkOut,
    Citation,
    DebugInfo,
    GraphEdge,
    GraphNode,
    IndexRef,
    ProgressEvent,
    RouteInfo,
    SourceLine,
    SourceSlice,
    Subgraph,
    ToolCall,
    TraceRef,
    Usage,
)
from codegraph.graph.schema import Edge, Node

MAX_NODES = 40
NEIGHBOR_EDGES = ("CALLS", "INHERITS", "REFERENCES")
MIN_CONFIDENCE = "medium"

_GITHUB = re.compile(r"^(?:https://|git@)github\.com[/:]([\w.-]+)/([\w.-]+?)(?:\.git)?/?$")


def github_permalink(repo_url: str, commit: str, path: str, start: int, end: int) -> str | None:
    """``https://github.com/<owner>/<repo>/blob/<commit>/<path>#L<a>-L<b>``, for GitHub only."""
    match = _GITHUB.match(repo_url)
    if match is None:
        return None
    owner, repo = match.groups()
    lines = f"L{start}" if start == end else f"L{start}-L{end}"
    return f"https://github.com/{owner}/{repo}/blob/{commit}/{quote(path)}#{lines}"


def source_url(path: str, start: int, end: int) -> str:
    return "/v1/source?" + urlencode({"path": path, "start": start, "end": end})


class Served:
    """What conversion needs from the served index: its graph, chunks and identity."""

    def __init__(
        self,
        *,
        store: Any,
        chunks: Any,
        repo: str,
        repo_url: str,
        commit: str,
        release: str | None,
    ) -> None:
        self.store, self.chunks = store, chunks
        self.repo, self.repo_url, self.commit, self.release = repo, repo_url, commit, release

    def permalink(self, path: str, start: int, end: int) -> str | None:
        return github_permalink(self.repo_url, self.commit, path, start, end)

    def index_ref(self) -> IndexRef:
        return IndexRef(repo=self.repo, release=self.release, commit=self.commit)


def slice_lines(
    file: Path, served: Served, path: str, start: int, end: int, context: int
) -> SourceSlice:
    """Lines ``start`` to ``end`` of ``file`` with ``context`` lines around them. Raises
    ``ValueError`` when the file is shorter than ``start``."""
    lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
    if start > len(lines):
        raise ValueError(f"the file has {len(lines)} lines")
    end = min(end, len(lines))
    first, last = max(1, start - context), min(len(lines), end + context)
    return SourceSlice(
        file_path=path,
        commit=served.commit,
        start_line=first,
        end_line=last,
        highlight=(start, end),
        lines=[SourceLine(number=n, text=lines[n - 1]) for n in range(first, last + 1)],
        permalink=served.permalink(path, start, end),
    )


def _graph_node(node: Node, role: str) -> GraphNode:
    return GraphNode(
        id=node.id,
        kind=node.kind,
        file_path=node.file_path,
        start_line=node.start_line,
        end_line=node.end_line,
        role=role,
    )


def _graph_edge(edge: Edge) -> GraphEdge:
    return GraphEdge(
        source=edge.source, target=edge.target, type=edge.type, confidence=edge.confidence
    )


def build_subgraph(
    served: Served,
    roles: Iterable[tuple[str, str]],
    *,
    max_nodes: int = MAX_NODES,
    neighbors: bool = True,
) -> Subgraph:
    """The nodes named in ``roles`` (node id, role; the first role a node gets wins), the
    edges among them, and their neighbors one hop out while there is room."""
    store = served.store
    chosen: dict[str, str] = {}
    truncated = False
    for node_id, role in roles:
        if node_id in chosen or not store.has_node(node_id):
            continue
        if len(chosen) >= max_nodes:
            truncated = True
            break
        chosen[node_id] = role
    if neighbors:
        for node_id in list(chosen):
            hops = store.out_edges(node_id, NEIGHBOR_EDGES, MIN_CONFIDENCE) + store.in_edges(
                node_id, NEIGHBOR_EDGES, MIN_CONFIDENCE
            )
            for edge in hops:
                other = edge.target if edge.source == node_id else edge.source
                if other in chosen:
                    continue
                if len(chosen) >= max_nodes:
                    truncated = True
                    break
                chosen[other] = "neighbor"
    edges: dict[tuple[str, str, str], GraphEdge] = {}
    for node_id in chosen:
        for edge in store.out_edges(node_id, None, MIN_CONFIDENCE):
            if edge.target in chosen:
                edges[(edge.source, edge.target, edge.type)] = _graph_edge(edge)
    return Subgraph(
        nodes=[_graph_node(store.node(n), role) for n, role in chosen.items()],
        edges=[edges[k] for k in sorted(edges)],
        truncated=truncated,
    )


def neighbors_subgraph(
    served: Served,
    node_id: str,
    *,
    edge_types: Iterable[str] | None,
    direction: str,
    min_confidence: str,
    limit: int,
) -> Subgraph:
    """``node_id`` and up to ``limit`` neighbors along the given edges, with the edges
    among them."""
    store = served.store
    hops: list[Edge] = []
    if direction in ("out", "both"):
        hops += store.out_edges(node_id, edge_types, min_confidence)
    if direction in ("in", "both"):
        hops += store.in_edges(node_id, edge_types, min_confidence)
    chosen: dict[str, str] = {node_id: "center"}
    truncated = False
    for edge in hops:
        other = edge.target if edge.source == node_id else edge.source
        if other in chosen:
            continue
        if len(chosen) > limit:
            truncated = True
            break
        chosen[other] = "neighbor"
    wanted = None if edge_types is None else set(edge_types)
    edges: dict[tuple[str, str, str], GraphEdge] = {}
    for source in chosen:
        for edge in store.out_edges(source, wanted, min_confidence):
            if edge.target in chosen:
                edges[(edge.source, edge.target, edge.type)] = _graph_edge(edge)
    return Subgraph(
        nodes=[_graph_node(store.node(n), role) for n, role in chosen.items()],
        edges=[edges[k] for k in sorted(edges)],
        truncated=truncated,
    )


def _qualified_name(served: Served, chunk_id: str | None) -> str | None:
    if chunk_id is None:
        return None
    chunk = served.chunks.get(chunk_id)
    return chunk.qualified_name if chunk is not None else None


def answer_out(
    answer: AgentAnswer,
    served: Served,
    *,
    request_id: str,
    trace_link: bool,
    debug: bool = False,
    interpreted_as: str | None = None,
) -> Answer:
    citations = [
        Citation(
            text=c.text,
            file_path=c.file_path,
            start_line=c.start_line,
            end_line=c.end_line,
            chunk_id=c.chunk_id,
            qualified_name=_qualified_name(served, c.chunk_id),
            in_context=c.chunk_id is not None,
            source_url=source_url(c.file_path, c.start_line, c.end_line),
            permalink=served.permalink(c.file_path, c.start_line, c.end_line),
        )
        for c in answer.citations
    ]
    roles = [(c.qualified_name, "cited") for c in citations if c.qualified_name]
    for call in answer.tool_calls:
        names = (_qualified_name(served, chunk_id) for chunk_id in call.chunk_ids)
        roles += [(name, "tool") for name in names if name]
    return Answer(
        id=answer.trace_id or request_id,
        question=answer.question,
        interpreted_as=interpreted_as,
        answer=answer.answer,
        status=answer.status,
        grounded=answer.grounded,
        unsupported=list(answer.unsupported),
        route=RouteInfo(
            route=answer.route,
            reason=answer.route_reason,
            confidence=answer.route_confidence,
            rewrites=answer.rewrites,
            queries=list(answer.queries),
        ),
        citations=citations,
        tool_calls=[
            ToolCall(tool=c.tool, arguments=dict(c.arguments), error=c.error)
            for c in answer.tool_calls
        ],
        graph=build_subgraph(served, roles),
        index=served.index_ref(),
        trace=TraceRef(id=answer.trace_id, url=answer.trace_url if trace_link else None),
        usage=Usage(elapsed_ms=answer.elapsed_ms, cost_usd=answer.cost_usd),
        debug=DebugInfo(
            nodes=list(answer.nodes),
            steps=[s.model_dump(mode="json") for s in answer.steps],
            grades=[dict(g) for g in answer.grades],
            chunk_ids=list(answer.chunk_ids),
            context_tokens=answer.context_tokens,
        )
        if debug
        else None,
    )


def progress_out(event: NodeEvent) -> ProgressEvent:
    return ProgressEvent(
        node=event.node, round=event.round, elapsed_ms=event.elapsed_ms, summary=event.summary
    )


def chunk_out(chunk: Any) -> ChunkOut:
    return ChunkOut(
        chunk_id=chunk.chunk_id,
        qualified_name=chunk.qualified_name,
        kind=chunk.kind,
        source_kind=chunk.source_kind,
        file_path=chunk.file_path,
        start_line=chunk.start_line,
        end_line=chunk.end_line,
        signature=chunk.signature,
        docstring=chunk.docstring,
        source=chunk.source,
    )
