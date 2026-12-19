"""What changed in the code graph between two commits (Stage 9.4).

An update rebuilds the code graph in full at the new commit (about 3-4 s for
FastAPI): resolution is global, so an edit in one file can change edges in files
that did not change (a method added anywhere can make a call elsewhere ambiguous).
``diff_graphs`` then reports what the rebuild changed, against the old graph:

- **nodes** added and removed; kept nodes that **changed** (any attribute but their
  lines) and kept nodes that only **shifted** (their lines moved);
- **edges**, keyed by (source, target, type), added and removed; kept edges whose
  sites **changed** (the multiset of (rule, confidence) or any site attribute but the
  line) and kept edges whose sites only **shifted**;
- counts by node kind, edge type, the rules of added and removed sites, and file;
- **edges outside the changed files**: edges added, removed or changed whose source
  is in a file ``git diff`` did not touch, the global effects a per-file rebuild
  would have missed.

``run_graph_update`` builds the target's graph (``run_graph_build``), diffs it with
the base's when that file exists, and writes ``<repo>-<target7>.from-<base7>.diff.json``
next to the graph.
"""

import json
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from langfuse import Langfuse

from codegraph.graph.build import GraphOutput, run_graph_build
from codegraph.graph.schema import Edge, Node, Site
from codegraph.graph.store import NetworkXGraphStore, graph_paths
from codegraph.tracing import traced_span

POSITION_FIELDS = {"start_line", "end_line"}
EdgeKey = tuple[str, str, str]


def diff_path(graph_dir: Path, repo: str, base: str, target: str) -> Path:
    return graph_dir / f"{repo}-{target[:7]}.from-{base[:7]}.diff.json"


def _site_shape(site: Site) -> str:
    """A site without its line, as a sortable string."""
    return json.dumps(site.model_dump(exclude={"line"}), sort_keys=True)


def _edges(store: NetworkXGraphStore) -> dict[EdgeKey, Edge]:
    return {(e.source, e.target, e.type): e for e in store.edges()}


def _node_file(key: str, *stores: NetworkXGraphStore) -> str | None:
    for store in stores:
        node = store.node(key)
        if node is not None and node.file_path:
            return node.file_path
    return None


def diff_graphs(
    base: NetworkXGraphStore,
    target: NetworkXGraphStore,
    *,
    changed_files: Iterable[str] | None = None,
) -> dict[str, Any]:
    """The differences from ``base`` to ``target`` (see the module docstring)."""
    old_nodes = {n.id: n for n in base.nodes()}
    new_nodes = {n.id: n for n in target.nodes()}
    added_nodes = sorted(new_nodes.keys() - old_nodes.keys())
    removed_nodes = sorted(old_nodes.keys() - new_nodes.keys())
    changed_nodes: list[str] = []
    shifted_nodes = 0
    for key in sorted(old_nodes.keys() & new_nodes.keys()):
        old, new = old_nodes[key], new_nodes[key]
        if old == new:
            continue
        if old.model_dump(exclude=POSITION_FIELDS) != new.model_dump(exclude=POSITION_FIELDS):
            changed_nodes.append(key)
        else:
            shifted_nodes += 1

    old_edges, new_edges = _edges(base), _edges(target)
    added_edges = sorted(new_edges.keys() - old_edges.keys())
    removed_edges = sorted(old_edges.keys() - new_edges.keys())
    changed_edges: list[EdgeKey] = []
    shifted_edges = 0
    for key in sorted(old_edges.keys() & new_edges.keys()):
        old_sites, new_sites = old_edges[key].sites, new_edges[key].sites
        if old_sites == new_sites:
            continue
        if sorted(map(_site_shape, old_sites)) != sorted(map(_site_shape, new_sites)):
            changed_edges.append(key)
        else:
            shifted_edges += 1

    def source_file(key: EdgeKey) -> str | None:
        return _node_file(key[0], target, base)

    def rules(keys: Sequence[EdgeKey], edges: dict[EdgeKey, Edge]) -> dict[str, int]:
        counts = Counter(f"{k[2]}/{s.rule}" for k in keys for s in edges[k].sites)
        return dict(sorted(counts.items()))

    edge_files = Counter(
        source_file(k) or "(external)" for k in (*added_edges, *removed_edges, *changed_edges)
    )
    node_files = Counter(
        _node_file(k, target, base) or "(external)"
        for k in (*added_nodes, *removed_nodes, *changed_nodes)
    )
    out: dict[str, Any] = {
        "base": base.fingerprint.model_dump(),
        "target": target.fingerprint.model_dump(),
        "builder_version_changed": (
            base.fingerprint.builder_version != target.fingerprint.builder_version
        ),
        "nodes": {
            "before": len(old_nodes),
            "after": len(new_nodes),
            "added": len(added_nodes),
            "removed": len(removed_nodes),
            "changed": len(changed_nodes),
            "shifted": shifted_nodes,
            "added_by_kind": _kinds(new_nodes[k] for k in added_nodes),
            "removed_by_kind": _kinds(old_nodes[k] for k in removed_nodes),
        },
        "edges": {
            "before": len(old_edges),
            "after": len(new_edges),
            "added": len(added_edges),
            "removed": len(removed_edges),
            "changed": len(changed_edges),
            "shifted": shifted_edges,
            "added_by_type": _types(added_edges),
            "removed_by_type": _types(removed_edges),
            "changed_by_type": _types(changed_edges),
            "added_sites_by_rule": rules(added_edges, new_edges),
            "removed_sites_by_rule": rules(removed_edges, old_edges),
        },
        "by_file": {
            "nodes": dict(sorted(node_files.items())),
            "edges": dict(sorted(edge_files.items())),
        },
        "added_nodes": added_nodes,
        "removed_nodes": removed_nodes,
        "changed_nodes": changed_nodes,
        "added_edges": [list(k) for k in added_edges],
        "removed_edges": [list(k) for k in removed_edges],
        "changed_edges": [list(k) for k in changed_edges],
    }
    if changed_files is not None:
        touched = set(changed_files)
        outside = [
            list(k)
            for k in (*added_edges, *removed_edges, *changed_edges)
            if (f := source_file(k)) is not None and f not in touched
        ]
        out["edges_outside_changed_files"] = sorted(outside)
    return out


def summary(diff: dict[str, Any]) -> dict[str, Any]:
    """The counts, without the lists of ids."""
    out = {
        "base": diff["base"]["commit"],
        "target": diff["target"]["commit"],
        "builder_version_changed": diff["builder_version_changed"],
        "nodes": diff["nodes"],
        "edges": diff["edges"],
    }
    if "edges_outside_changed_files" in diff:
        out["edges_outside_changed_files"] = len(diff["edges_outside_changed_files"])
    return out


def _kinds(nodes: Iterable[Node]) -> dict[str, int]:
    return dict(sorted(Counter(n.kind for n in nodes).items()))


def _types(keys: Iterable[EdgeKey]) -> dict[str, int]:
    return dict(sorted(Counter(k[2] for k in keys).items()))


@dataclass(frozen=True)
class GraphUpdateOutput:
    build: GraphOutput
    diff: dict[str, Any] | None
    diff_path: Path | None
    reason: str | None  # why there is no diff


def run_graph_update(
    target_root: Path,
    *,
    repo: str,
    base_commit: str,
    commit: str,
    include: Sequence[str],
    exclude: Sequence[str],
    chunks_path: Path,
    graph_dir: Path,
    changed_files: Iterable[str] | None = None,
    langfuse: Langfuse | None = None,
) -> GraphUpdateOutput:
    """Build the graph at ``commit`` in full, then diff it with the base commit's graph."""
    with traced_span(
        langfuse, "graph-update", input={"repo": repo, "base": base_commit, "target": commit}
    ) as span:
        output = run_graph_build(
            target_root,
            repo=repo,
            commit=commit,
            include=include,
            exclude=exclude,
            chunks_path=chunks_path,
            graph_dir=graph_dir,
            langfuse=langfuse,
        )
        base_path = graph_paths(graph_dir, repo, base_commit)[0]
        if not base_path.exists():
            reason = f"no graph for the base commit at {base_path}"
            span.update(output={"diff": None, "reason": reason})
            return GraphUpdateOutput(output, None, None, reason)
        with traced_span(langfuse, "graph-diff") as diff_span:
            diff = diff_graphs(
                NetworkXGraphStore.load(base_path),
                output.build.store,
                changed_files=changed_files,
            )
            path = diff_path(graph_dir, repo, base_commit, commit)
            path.write_text(json.dumps(diff, indent=2) + "\n", encoding="utf-8")
            diff_span.update(output=summary(diff))
        span.update(output={"diff": summary(diff), "diff_path": str(path)})
    return GraphUpdateOutput(output, diff, path, None)
