"""Traversals over the code graph: callers, callees, subclasses, bases and impact (5.3, 5.4).

Each traversal is a breadth-first search from one node over a filtered set of edges,
limited in depth. Every node found keeps its distance, the node it was reached from,
and the edge's sites that survived the filters, so the outline (5.5) can show where
each call happens and how sure the graph is about it.

**Filters, shared by every traversal** (defaults in ``codegraph.graph.tool_spec``):

- ``min_confidence`` drops *sites* below it (medium by default); an edge with no site
  left is not followed.
- ``contexts`` keeps CALLS sites in these contexts only (a def's body, its decorators
  and module-level code by default; ``signature`` holds ``Depends(...)`` and
  ``Doc(...)`` calls, ``class_body`` a class's own statements).
- ``include_references`` counts REFERENCES (``Depends``/``Security``) with CALLS: a
  dependency is called by FastAPI on behalf of the function that declares it.
- ``source_kinds`` and ``within`` choose which nodes are *listed*; the search still
  passes through the others, so a library caller reached through a test helper at
  depth 2 is found. External nodes have no source kind and are kept by
  ``source_kinds``; ``within`` drops them unless it names them.
- ``limit`` caps the nodes listed, nearest first, then library before other code.

**Rules.** External nodes are leaves: what a Starlette class calls or inherits is not
in the graph. A node can be its own caller (recursion); it is listed once and not
expanded again. ``get_callers`` on ``C.__init__`` also starts from the class ``C``, so
``C(...)`` calls count as calls of its ``__init__`` (``super().__init__`` calls are
already CALLS edges to it). A call in a definition's signature or decorators (a
``Depends(...)``/``Security(...)`` declaration, ``@app.get(...)``) is credited to that
definition, not to the enclosing scope where Python runs it (``SiteOwners``; added in
5.7). Calls through an override (a call to ``HTTPBase.__call__``
reaching ``HTTPBearer.__call__``) are not inferred.

**Impact** (``get_impact``) follows CALLS, REFERENCES and INHERITS in-edges together,
two steps by default: what could break if the start changes. Its callers, the functions
that declare it as a dependency, its subclasses, and then the same for each of those (a
subclass's constructor calls, a caller's callers). For a class it counts the class
itself, not each of its methods: ask about the method that changes. Impact is mostly
tests, so a result also counts every listed node by distance and source kind, and the
tests by module, before the cap: the outline can then say "tests.test_x: 6 functions"
instead of naming them.

When the minimum confidence is above ``low``, the same search is run again at ``low``
and the result says how many more nodes it would list (``more_at_low``), so the agent
knows whether asking again is worth it.
"""

from collections import Counter, deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from codegraph.graph.entities import SOURCE_ORDER
from codegraph.graph.schema import Edge, Node, Site, at_least
from codegraph.graph.store import GraphStore
from codegraph.graph.tool_spec import (
    DEFAULT_CONTEXTS,
    DEFAULT_LIMIT,
    DEFAULT_MIN_CONFIDENCE,
    DEPTH,
    MAX_LIMIT,
    within_matches,
)

Relation = Literal["callers", "callees", "subclasses", "bases", "impact"]
Direction = Literal["in", "out"]

# relation -> (the tool it backs, the direction edges are followed)
RELATIONS: dict[str, tuple[str, Direction]] = {
    "callers": ("get_callers", "in"),
    "callees": ("get_callees", "out"),
    "subclasses": ("get_subclasses", "in"),
    "bases": ("get_bases", "out"),
    "impact": ("get_impact", "in"),
}


@dataclass(frozen=True)
class TraversalFilters:
    min_confidence: str = DEFAULT_MIN_CONFIDENCE
    contexts: tuple[str, ...] = DEFAULT_CONTEXTS
    include_references: bool = True
    source_kinds: tuple[str, ...] | None = None
    within: str | None = None
    limit: int = DEFAULT_LIMIT

    def __post_init__(self) -> None:
        if not 1 <= self.limit <= MAX_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_LIMIT}")

    def keeps_site(self, edge_type: str, site: Site) -> bool:
        if not at_least(site.confidence, self.min_confidence):
            return False
        return edge_type != "CALLS" or site.context in self.contexts

    def lists(self, node: Node) -> bool:
        """Whether a node found by the search is listed in the result."""
        if self.within is not None and not within_matches(node.id, self.within):
            return False
        if self.source_kinds is not None and node.source_kind is not None:
            return node.source_kind in self.source_kinds
        return True

    def describe(self) -> dict[str, Any]:
        """The filters that differ from the defaults, for outlines and traces."""
        view: dict[str, Any] = {"min_confidence": self.min_confidence}
        if self.contexts != DEFAULT_CONTEXTS:
            view["contexts"] = list(self.contexts)
        if not self.include_references:
            view["include_references"] = False
        if self.source_kinds is not None:
            view["source_kinds"] = list(self.source_kinds)
        if self.within is not None:
            view["within"] = self.within
        if self.limit != DEFAULT_LIMIT:
            view["limit"] = self.limit
        return view


@dataclass(frozen=True)
class Hit:
    """A node the search found, and how."""

    node: Node
    distance: int  # edges from the start, from 1
    parent: str  # the node it was reached from
    edge_type: str  # CALLS, REFERENCES or INHERITS
    edge_source: str  # the edge as stored: the caller, the subclass, the declaring function
    edge_target: str
    sites: tuple[Site, ...]  # the sites that passed the filters, in edge_source's file

    def trace_view(self) -> dict[str, Any]:
        return {
            "id": self.node.id,
            "distance": self.distance,
            "via": self.edge_type,
            "lines": [s.line for s in self.sites],
        }


@dataclass(frozen=True)
class Traversal:
    relation: str
    start: Node
    depth: int
    filters: TraversalFilters
    hits: tuple[Hit, ...]  # listed, nearest first, at most filters.limit
    total: int  # nodes that passed the filters, before the cap
    excluded: int  # nodes found but not listed because of source_kinds or within
    more_at_low: int | None = None  # extra listed nodes at min_confidence low
    # Every listed node before the cap: {distance: {source kind or "external": count}}
    counts: dict[int, dict[str, int]] = field(default_factory=dict)
    # Listed test nodes before the cap, by module
    test_modules: dict[str, int] = field(default_factory=dict)

    @property
    def truncated(self) -> int:
        return self.total - len(self.hits)

    def trace_view(self) -> dict[str, Any]:
        return {
            "relation": self.relation,
            "start": self.start.id,
            "depth": self.depth,
            "filters": self.filters.describe(),
            "hits": [h.trace_view() for h in self.hits],
            "total": self.total,
            "truncated": self.truncated,
            "excluded": self.excluded,
            "more_at_low": self.more_at_low,
            "counts": {str(d): kinds for d, kinds in self.counts.items()},
            "test_modules": self.test_modules,
        }


def edge_types(relation: str, include_references: bool) -> tuple[str, ...]:
    if relation == "impact":
        return ("CALLS", "REFERENCES", "INHERITS")
    if relation in ("callers", "callees"):
        return ("CALLS", "REFERENCES") if include_references else ("CALLS",)
    return ("INHERITS",)


DECLARATION_CONTEXTS = ("signature", "decorator")


class SiteOwners:
    """Credits a call in a definition's signature or decorators to that definition.

    Python evaluates decorators, defaults and annotations in the enclosing scope, and the
    graph records them there: ``Security(get_current_user)`` in a parameter of
    ``read_own_items`` is a call made by the module. A reader asking who declares
    ``Security`` means ``read_own_items``, and its chunk holds the line, while the
    module's skeleton chunk does not. So the tools credit such a site to the enclosing
    scope's direct child whose lines (decorators included) contain it; the graph itself
    keeps Python's scope. Other sites stay with the edge's source.
    """

    def __init__(self, store: GraphStore) -> None:
        self.store = store
        self._children: dict[str, list[Node]] = {}
        self._parent: dict[str, str | None] = {}

    def children(self, node_id: str) -> list[Node]:
        if node_id not in self._children:
            found = []
            for edge in self.store.out_edges(node_id, ["CONTAINS"]):
                child = self.store.node(edge.target)
                if child is not None and child.kind != "module":
                    found.append(child)
            self._children[node_id] = found
        return self._children[node_id]

    def parent(self, node_id: str) -> str | None:
        if node_id not in self._parent:
            edges = self.store.in_edges(node_id, ["CONTAINS"])
            self._parent[node_id] = edges[0].source if edges else None
        return self._parent[node_id]

    def owner(self, source: str, edge_type: str, site: Site) -> str:
        if edge_type != "CALLS" or site.context not in DECLARATION_CONTEXTS:
            return source
        for child in self.children(source):
            assert child.start_line is not None and child.end_line is not None
            if child.start_line <= site.line <= child.end_line:
                return child.id
        return source

    def out_sites(
        self, node_id: str, types: tuple[str, ...]
    ) -> list[tuple[Edge, tuple[Site, ...]]]:
        """The node's outgoing edges with the sites credited to it: its own, less those
        credited to a child, plus its parent's declaration sites credited to it."""
        found: list[tuple[Edge, tuple[Site, ...]]] = []
        for edge in self.store.out_edges(node_id, types):
            own = tuple(s for s in edge.sites if self.owner(node_id, edge.type, s) == node_id)
            if own:
                found.append((edge, own))
        parent = self.parent(node_id)
        if parent is not None and "CALLS" in types:
            for edge in self.store.out_edges(parent, ["CALLS"]):
                mine = tuple(s for s in edge.sites if self.owner(parent, edge.type, s) == node_id)
                if mine:
                    found.append((edge, mine))
        return found

    def in_sites(
        self, node_id: str, types: tuple[str, ...]
    ) -> list[tuple[Edge, str, tuple[Site, ...]]]:
        """The node's incoming edges, each split by the node its sites are credited to."""
        found: list[tuple[Edge, str, tuple[Site, ...]]] = []
        for edge in self.store.in_edges(node_id, types):
            groups: dict[str, list[Site]] = {}
            for site in edge.sites:
                groups.setdefault(self.owner(edge.source, edge.type, site), []).append(site)
            for owner, sites in groups.items():
                found.append((edge, owner, tuple(sites)))
        return found


def search(
    store: GraphStore,
    seeds: Sequence[str],
    direction: Direction,
    types: Iterable[str],
    depth: int,
    filters: TraversalFilters,
    owners: SiteOwners | None = None,
) -> dict[str, Hit]:
    """Breadth-first search from ``seeds``; every node found, listed or not, by id.

    A seed is found again only through an edge (recursion), and is never expanded twice.
    External nodes are not expanded. Declaration sites are credited as ``SiteOwners`` says.
    """
    wanted = tuple(types)
    owners = owners or SiteOwners(store)
    hits: dict[str, Hit] = {}
    expanded = set(seeds)
    frontier = deque((seed, 0) for seed in seeds)
    while frontier:
        current, distance = frontier.popleft()
        if distance == depth:
            continue
        if direction == "in":
            steps = [
                (owner, edge.type, owner, edge.target, sites)
                for edge, owner, sites in owners.in_sites(current, wanted)
            ]
        else:
            steps = [
                (edge.target, edge.type, current, edge.target, sites)
                for edge, sites in owners.out_sites(current, wanted)
            ]
        for neighbour, edge_type, edge_source, edge_target, all_sites in steps:
            sites = tuple(s for s in all_sites if filters.keeps_site(edge_type, s))
            if not sites or neighbour in hits:
                continue
            node = store.node(neighbour)
            assert node is not None
            hits[neighbour] = Hit(
                node, distance + 1, current, edge_type, edge_source, edge_target, sites
            )
            if neighbour not in expanded and node.kind != "external":
                expanded.add(neighbour)
                frontier.append((neighbour, distance + 1))
    return hits


def order_key(hit: Hit) -> tuple[int, int, str]:
    return (hit.distance, SOURCE_ORDER[hit.node.source_kind or "external"], hit.node.id)


def seeds_for(store: GraphStore, start: Node, relation: str) -> list[str]:
    """The start, plus its class when the callers (or impact) of an ``__init__`` are asked for."""
    seeds = [start.id]
    if relation in ("callers", "impact") and start.kind == "method" and start.name == "__init__":
        owner = store.node(start.id.rsplit(".", 1)[0])
        if owner is not None and owner.kind == "class":
            seeds.append(owner.id)
    return seeds


def traverse(
    store: GraphStore,
    start: str,
    relation: Relation,
    *,
    depth: int | None = None,
    filters: TraversalFilters | None = None,
) -> Traversal:
    """Callers, callees, subclasses, bases or impact of ``start`` (a node id), to ``depth``."""
    tool, direction = RELATIONS[relation]
    default_depth, max_depth = DEPTH[tool]
    depth = default_depth if depth is None else depth
    if not 1 <= depth <= max_depth:
        raise ValueError(f"{tool} depth must be between 1 and {max_depth}")
    filters = filters or TraversalFilters()
    node = store.node(start)
    if node is None:
        raise KeyError(f"no node {start!r} in the graph")
    seeds = seeds_for(store, node, relation)
    types = edge_types(relation, filters.include_references)
    owners = SiteOwners(store)
    found = search(store, seeds, direction, types, depth, filters, owners)
    listed = sorted((h for h in found.values() if filters.lists(h.node)), key=order_key)
    more_at_low = None
    if filters.min_confidence != "low":
        low = TraversalFilters(**{**filters.__dict__, "min_confidence": "low"})
        at_low = search(store, seeds, direction, types, depth, low, owners)
        more_at_low = sum(1 for h in at_low.values() if filters.lists(h.node)) - len(listed)
    counts: dict[int, Counter[str]] = {}
    for hit in listed:
        counts.setdefault(hit.distance, Counter())[hit.node.source_kind or "external"] += 1
    test_modules = Counter(h.node.module for h in listed if h.node.source_kind == "test")
    return Traversal(
        relation=relation,
        start=node,
        depth=depth,
        filters=filters,
        hits=tuple(listed[: filters.limit]),
        total=len(listed),
        excluded=len(found) - len(listed),
        more_at_low=more_at_low,
        counts={d: dict(sorted(c.items())) for d, c in sorted(counts.items())},
        test_modules=dict(sorted(test_modules.items(), key=lambda kv: (-kv[1], kv[0] or ""))),
    )
