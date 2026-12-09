"""The ``GraphStore`` interface and its NetworkX implementation.

The store is deliberately small: look nodes up, read a node's edges filtered by
type and confidence, map nodes back to chunks. Traversals (callers, impact,
paths) and entity resolution are built on top of it in Stage 5.

``NetworkXGraphStore`` keeps a ``MultiDiGraph`` keyed by edge type, so there is
at most one edge per (source, target, type). Node attributes hold the ``Node``
model under ``"node"`` and edge attributes hold the tuple of ``Site`` models
under ``"sites"``.

On disk the graph is NetworkX's node-link JSON (``nx.node_link_graph(data,
edges="edges")`` reads it), with nodes sorted by ID and edges by (source,
target, type), so building the same graph twice writes the same bytes. The
graph's metadata holds a ``GraphFingerprint``; loading refuses a graph built
from a different chunks file or with another schema version.
"""

import json
import os
from collections import defaultdict
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any, Protocol

import networkx as nx

from codegraph.graph.schema import (
    SCHEMA_VERSION,
    Edge,
    GraphFingerprint,
    Node,
    Site,
    at_least,
)

FORMAT = "codegraph-node-link"


class GraphMismatchError(RuntimeError):
    """The graph file was built from other chunks or with another schema."""


def graph_paths(graph_dir: Path, repo: str, commit: str) -> tuple[Path, Path, Path]:
    """The graph, its stats and its unresolved calls: ``fastapi-0124309.graph.json`` ..."""
    stem = f"{repo}-{commit[:7]}"
    return (
        graph_dir / f"{stem}.graph.json",
        graph_dir / f"{stem}.stats.json",
        graph_dir / f"{stem}.unresolved.jsonl",
    )


class GraphStore(Protocol):
    """Read access to the code graph."""

    @property
    def fingerprint(self) -> GraphFingerprint: ...

    def has_node(self, node_id: str) -> bool: ...

    def node(self, node_id: str) -> Node | None: ...

    def find_nodes(self, name: str) -> list[Node]:
        """The node with this ID, or else every node whose short name is ``name``."""
        ...

    def nodes(self, kind: str | None = None) -> Iterator[Node]: ...

    def edges(self, edge_type: str | None = None) -> Iterator[Edge]: ...

    def out_edges(
        self,
        node_id: str,
        types: Iterable[str] | None = None,
        min_confidence: str = "low",
    ) -> list[Edge]: ...

    def in_edges(
        self,
        node_id: str,
        types: Iterable[str] | None = None,
        min_confidence: str = "low",
    ) -> list[Edge]: ...

    def chunk_ids(self, node_id: str) -> tuple[str, ...]: ...


class NetworkXGraphStore:
    """A ``GraphStore`` over a NetworkX ``MultiDiGraph``, with building methods."""

    def __init__(self, fingerprint: GraphFingerprint) -> None:
        self._fingerprint = fingerprint
        self.graph: nx.MultiDiGraph = nx.MultiDiGraph()
        self._by_name: dict[str, set[str]] = defaultdict(set)

    # --- building --------------------------------------------------------------

    def add_node(self, node: Node) -> None:
        """Add a node; adding the same node again is a no-op, a different one an error."""
        existing = self.node(node.id)
        if existing is not None:
            if existing != node:
                raise ValueError(f"node {node.id!r} already exists with other attributes")
            return
        self.graph.add_node(node.id, node=node)
        self._by_name[node.name].add(node.id)

    def add_site(self, source: str, target: str, edge_type: str, site: Site) -> None:
        """Add one site, creating the edge or merging into it (duplicates are dropped)."""
        self.add_edge(Edge(source=source, target=target, type=edge_type, sites=(site,)))

    def add_edge(self, edge: Edge) -> None:
        """Add an edge, merging its sites into an existing edge of the same type."""
        for end in (edge.source, edge.target):
            if not self.has_node(end):
                raise KeyError(f"edge {edge.source!r} -> {edge.target!r}: no node {end!r}")
        data = self.graph.get_edge_data(edge.source, edge.target, key=edge.type)
        if data is None:
            self.graph.add_edge(edge.source, edge.target, key=edge.type, sites=edge.sites)
            return
        merged = sorted(set(data["sites"]) | set(edge.sites), key=Site.sort_key)
        # Validate the merged edge before storing it.
        merged_edge = Edge(source=edge.source, target=edge.target, type=edge.type, sites=merged)
        data["sites"] = merged_edge.sites

    # --- GraphStore ------------------------------------------------------------

    @property
    def fingerprint(self) -> GraphFingerprint:
        return self._fingerprint

    def has_node(self, node_id: str) -> bool:
        return node_id in self.graph

    def node(self, node_id: str) -> Node | None:
        if node_id not in self.graph:
            return None
        return self.graph.nodes[node_id]["node"]

    def find_nodes(self, name: str) -> list[Node]:
        exact = self.node(name)
        if exact is not None:
            return [exact]
        return [self.graph.nodes[n]["node"] for n in sorted(self._by_name.get(name, ()))]

    def nodes(self, kind: str | None = None) -> Iterator[Node]:
        for node_id in sorted(self.graph):
            node: Node = self.graph.nodes[node_id]["node"]
            if kind is None or node.kind == kind:
                yield node

    def edges(self, edge_type: str | None = None) -> Iterator[Edge]:
        keys = sorted(self.graph.edges(keys=True))
        for source, target, key in keys:
            if edge_type is None or key == edge_type:
                yield self._edge(source, target, key)

    def out_edges(
        self,
        node_id: str,
        types: Iterable[str] | None = None,
        min_confidence: str = "low",
    ) -> list[Edge]:
        if node_id not in self.graph:
            return []
        triples = self.graph.out_edges(node_id, keys=True)
        return self._filtered(triples, types, min_confidence)

    def in_edges(
        self,
        node_id: str,
        types: Iterable[str] | None = None,
        min_confidence: str = "low",
    ) -> list[Edge]:
        if node_id not in self.graph:
            return []
        triples = self.graph.in_edges(node_id, keys=True)
        return self._filtered(triples, types, min_confidence)

    def chunk_ids(self, node_id: str) -> tuple[str, ...]:
        node = self.node(node_id)
        return node.chunk_ids if node is not None else ()

    def __len__(self) -> int:
        return self.graph.number_of_nodes()

    def edge_count(self) -> int:
        return self.graph.number_of_edges()

    def _edge(self, source: str, target: str, key: str) -> Edge:
        sites = self.graph.edges[source, target, key]["sites"]
        return Edge.model_construct(source=source, target=target, type=key, sites=sites)

    def _filtered(
        self,
        triples: Iterable[tuple[str, str, str]],
        types: Iterable[str] | None,
        min_confidence: str,
    ) -> list[Edge]:
        wanted = None if types is None else set(types)
        edges = [
            self._edge(source, target, key)
            for source, target, key in sorted(triples)
            if wanted is None or key in wanted
        ]
        return [e for e in edges if at_least(e.confidence, min_confidence)]

    # --- files -----------------------------------------------------------------

    def to_node_link(self) -> dict[str, Any]:
        """The graph as node-link data, sorted, ready for JSON."""
        return {
            "directed": True,
            "multigraph": True,
            "graph": {"format": FORMAT, "fingerprint": self._fingerprint.model_dump()},
            "nodes": [n.model_dump(mode="json", exclude_defaults=True) for n in self.nodes()],
            "edges": [
                {
                    "source": e.source,
                    "target": e.target,
                    "key": e.type,
                    "sites": [s.model_dump(mode="json", exclude_none=True) for s in e.sites],
                }
                for e in self.edges()
            ],
        }

    def save(self, path: Path) -> None:
        """Write the graph as sorted node-link JSON, atomically."""
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(self.to_node_link(), sort_keys=True, ensure_ascii=False, indent=1)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text + "\n", encoding="utf-8", newline="\n")
        os.replace(tmp, path)

    @classmethod
    def from_node_link(
        cls, data: dict[str, Any], *, expected_chunks_sha256: str | None = None
    ) -> "NetworkXGraphStore":
        meta = data.get("graph", {})
        if meta.get("format") != FORMAT or "fingerprint" not in meta:
            raise GraphMismatchError("not a code graph file (no format or fingerprint)")
        if meta["fingerprint"].get("schema_version") != SCHEMA_VERSION:
            raise GraphMismatchError(
                f"graph schema version {meta['fingerprint'].get('schema_version')} "
                f"is not {SCHEMA_VERSION}; rebuild it with 'codegraph graph build'"
            )
        fingerprint = GraphFingerprint.model_validate(meta["fingerprint"])
        if (
            expected_chunks_sha256 is not None
            and fingerprint.chunks_sha256 != expected_chunks_sha256
        ):
            raise GraphMismatchError(
                "the graph was built from a different chunks file; "
                "rebuild it with 'codegraph graph build'"
            )
        store = cls(fingerprint)
        for raw in data["nodes"]:
            store.add_node(Node.model_validate(raw))
        for raw in data["edges"]:
            sites = tuple(Site.model_validate(s) for s in raw["sites"])
            store.add_edge(
                Edge(source=raw["source"], target=raw["target"], type=raw["key"], sites=sites)
            )
        return store

    @classmethod
    def load(cls, path: Path, *, expected_chunks_sha256: str | None = None) -> "NetworkXGraphStore":
        """Read a graph file, refusing one built from other chunks or another schema."""
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls.from_node_link(data, expected_chunks_sha256=expected_chunks_sha256)
