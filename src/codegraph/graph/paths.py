"""``get_path``: the shortest call chains from one node to another (Stage 5.4).

A path follows these hops, each read from the graph with the traversal filters
(``min_confidence``, ``contexts``, ``include_references``) applied to its sites:

- **CALLS**: the source calls the target (a call in a definition's signature or
  decorators counts as that definition's, as in the traversals);
- **REFERENCES**: the source declares the target as a dependency (``Depends`` or
  ``Security``), so FastAPI calls it on the source's behalf;
- **CONTAINS** into the source's own ``<locals>``: a closure such as
  ``APIRouter.api_route``'s ``decorator`` is returned or registered, not called where
  it is defined, so without this hop a chain through it breaks;
- **CONSTRUCTS**: a class to its own ``__init__``: calling the class runs it. The graph
  has no edge for this; the hop has no sites.

Up to three shortest simple paths are returned (NetworkX ``shortest_simple_paths`` on a
plain directed graph of the hops that pass the filters), none longer than ``max_hops``.
When there is none, the result says whether one exists at ``low`` confidence, or with
more hops, so the agent knows what to ask next.

The hop graph is built once per filter setting and kept: 13,166 hops on FastAPI at the
default filters, built in about 0.05 s.
"""

from dataclasses import dataclass
from itertools import islice, pairwise
from typing import Any, Literal

import networkx as nx

from codegraph.graph.schema import Node, Site
from codegraph.graph.store import GraphStore
from codegraph.graph.tool_spec import MAX_HOPS
from codegraph.graph.traverse import SiteOwners, TraversalFilters

HopType = Literal["CALLS", "REFERENCES", "CONTAINS", "CONSTRUCTS"]
MAX_PATHS = 3

# When two hop types join the same pair, the first one here is kept.
_PRIORITY: tuple[HopType, ...] = ("CALLS", "REFERENCES", "CONSTRUCTS", "CONTAINS")


@dataclass(frozen=True)
class Hop:
    source: Node
    target: Node
    type: HopType
    sites: tuple[Site, ...]  # in the source's file; empty for CONSTRUCTS

    def trace_view(self) -> dict[str, Any]:
        return {
            "source": self.source.id,
            "target": self.target.id,
            "type": self.type,
            "lines": [s.line for s in self.sites],
        }


@dataclass(frozen=True)
class PathResult:
    source: Node
    target: Node
    max_hops: int
    filters: TraversalFilters
    paths: tuple[tuple[Hop, ...], ...]  # shortest first
    # When no path was found: the hops of the shortest one at low confidence, and of the
    # shortest one at these filters with no hop limit (None when there is none).
    shortest_at_low: int | None = None
    shortest_unlimited: int | None = None

    def trace_view(self) -> dict[str, Any]:
        return {
            "source": self.source.id,
            "target": self.target.id,
            "max_hops": self.max_hops,
            "filters": {k: v for k, v in self.filters.describe().items() if k not in ("limit",)},
            "paths": [[h.trace_view() for h in path] for path in self.paths],
            "shortest_at_low": self.shortest_at_low,
            "shortest_unlimited": self.shortest_unlimited,
        }


def _is_own_local(source: str, target: str) -> bool:
    """A CONTAINS edge from a def to a definition in its own body."""
    return target.startswith(source + ".<locals>.")


class PathFinder:
    """Builds the hop graph for each filter setting once, and finds paths on it."""

    def __init__(self, store: GraphStore) -> None:
        self.store = store
        self._graphs: dict[tuple[str, tuple[str, ...], bool], nx.DiGraph] = {}

    def hop_graph(self, filters: TraversalFilters) -> nx.DiGraph:
        key = (filters.min_confidence, tuple(filters.contexts), filters.include_references)
        if key not in self._graphs:
            self._graphs[key] = self._build(filters)
        return self._graphs[key]

    def _build(self, filters: TraversalFilters) -> nx.DiGraph:
        hops: dict[tuple[str, str], tuple[HopType, tuple[Site, ...]]] = {}

        def add(source: str, target: str, kind: HopType, sites: tuple[Site, ...]) -> None:
            current = hops.get((source, target))
            if current is None or _PRIORITY.index(kind) < _PRIORITY.index(current[0]):
                hops[(source, target)] = (kind, sites)

        owners = SiteOwners(self.store)
        for edge in self.store.edges():
            if edge.type == "CALLS" or (edge.type == "REFERENCES" and filters.include_references):
                groups: dict[str, list[Site]] = {}
                for site in edge.sites:
                    if filters.keeps_site(edge.type, site):
                        owner = owners.owner(edge.source, edge.type, site)
                        groups.setdefault(owner, []).append(site)
                for owner, sites in groups.items():
                    add(owner, edge.target, edge.type, tuple(sites))
            elif edge.type == "CONTAINS" and _is_own_local(edge.source, edge.target):
                add(edge.source, edge.target, "CONTAINS", edge.sites)
        for node in self.store.nodes("class"):
            init = f"{node.id}.__init__"
            if self.store.has_node(init):
                add(node.id, init, "CONSTRUCTS", ())

        graph = nx.DiGraph()
        for (source, target), (kind, sites) in hops.items():
            graph.add_edge(source, target, type=kind, sites=sites)
        return graph

    def find(
        self,
        source: str,
        target: str,
        *,
        max_hops: int | None = None,
        filters: TraversalFilters | None = None,
        max_paths: int = MAX_PATHS,
    ) -> PathResult:
        default, maximum = MAX_HOPS
        max_hops = default if max_hops is None else max_hops
        if not 1 <= max_hops <= maximum:
            raise ValueError(f"get_path max_hops must be between 1 and {maximum}")
        filters = filters or TraversalFilters()
        start, end = self.store.node(source), self.store.node(target)
        if start is None or end is None:
            raise KeyError(f"no node {source if start is None else target!r} in the graph")
        if source == target:
            raise ValueError("get_path needs two different nodes")

        graph = self.hop_graph(filters)
        paths = _shortest(graph, source, target, max_hops, max_paths)
        result_paths = tuple(tuple(self._hops(graph, path)) for path in paths)
        at_low = unlimited = None
        if not result_paths:
            unlimited = _length(graph, source, target)
            if filters.min_confidence != "low":
                low = TraversalFilters(**{**filters.__dict__, "min_confidence": "low"})
                at_low = _length(self.hop_graph(low), source, target)
        return PathResult(
            source=start,
            target=end,
            max_hops=max_hops,
            filters=filters,
            paths=result_paths,
            shortest_at_low=at_low,
            shortest_unlimited=unlimited,
        )

    def _hops(self, graph: nx.DiGraph, path: list[str]) -> list[Hop]:
        hops = []
        for source, target in pairwise(path):
            data = graph.edges[source, target]
            start, end = self.store.node(source), self.store.node(target)
            assert start is not None and end is not None
            hops.append(Hop(start, end, data["type"], data["sites"]))
        return hops


def _shortest(
    graph: nx.DiGraph, source: str, target: str, max_hops: int, max_paths: int
) -> list[list[str]]:
    if source not in graph or target not in graph:
        return []
    try:
        found = []
        for path in islice(nx.shortest_simple_paths(graph, source, target), max_paths):
            if len(path) - 1 > max_hops:
                break
            found.append(path)
        return found
    except nx.NetworkXNoPath:
        return []


def _length(graph: nx.DiGraph, source: str, target: str) -> int | None:
    if source not in graph or target not in graph:
        return None
    try:
        return nx.shortest_path_length(graph, source, target)
    except nx.NetworkXNoPath:
        return None
