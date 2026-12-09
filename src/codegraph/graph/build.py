"""Build the code graph: the three passes, the files, the stats and the trace.

``build_graph`` runs the passes in memory (definitions, imports, references:
INHERITS, CALLS, then REFERENCES for ``Depends``). ``run_graph_build`` wraps it
for ``codegraph graph build``: it reads the chunks file, writes the graph, its
stats and its unresolved calls to ``GRAPH_DIR``, and traces the run in Langfuse
as one ``graph-build`` trace with a span per pass (no model calls, so no cost).
"""

import hashlib
import json
import os
import time
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

from langfuse import Langfuse

from codegraph.graph.definitions import DefinitionsResult, build_definitions
from codegraph.graph.depends import DependsResult, build_depends
from codegraph.graph.imports import ImportsResult, Resolver, build_imports
from codegraph.graph.references import ReferenceBuilder, ReferencesResult, build_references
from codegraph.graph.schema import CONFIDENCES, EDGE_TYPES, GraphFingerprint
from codegraph.graph.store import NetworkXGraphStore, graph_paths
from codegraph.ingestion.chunk import Chunk, read_chunks
from codegraph.ingestion.files import SourceFile, discover_files
from codegraph.retrieval.index import file_sha256
from codegraph.tracing import traced_span

# Bump when a change to the builder changes the graph it writes. 2 (Stage 4.7): Any,
# ModuleType and Callable give no type; no name fallback on builtin types' method names.
# 3 (Stage 4.8): a use sees only bindings from earlier lines; x += y keeps x's type.
BUILDER_VERSION = 3
TOP_UNRESOLVED = 20


@dataclass
class GraphBuild:
    """Everything one in-memory build produced."""

    store: NetworkXGraphStore
    files: list[SourceFile]
    definitions: DefinitionsResult
    imports: ImportsResult
    resolver: Resolver
    references: ReferenceBuilder
    depends: DependsResult
    timings: dict[str, float] = field(default_factory=dict)  # seconds per pass

    @property
    def calls(self) -> ReferencesResult:
        return self.references.result

    @cached_property
    def source_kinds(self) -> dict[str, str]:
        """File path -> source kind."""
        return {f.path: f.source_kind for f in self.files}


@dataclass(frozen=True)
class GraphOutput:
    graph_path: Path
    stats_path: Path
    unresolved_path: Path
    stats: dict[str, Any]
    build: GraphBuild
    trace_url: str | None


def build_graph(
    files: Sequence[SourceFile],
    chunks: Sequence[Chunk],
    fingerprint: GraphFingerprint,
    langfuse: Langfuse | None = None,
) -> GraphBuild:
    """Run the three passes over the Python files, each in its own span."""
    python = [f for f in files if f.language == "python"]
    timings: dict[str, float] = {}
    store = NetworkXGraphStore(fingerprint)
    with _pass(langfuse, timings, "definitions") as span:
        definitions = build_definitions(python, chunks, store)
        span.update(
            output={
                "files": len(python),
                "nodes": len(store),
                "contains_edges": _count(store, "CONTAINS"),
                "chunks_without_node": len(definitions.chunks_without_node),
                "definitions_without_chunk": len(definitions.definitions_without_chunk),
            }
        )
    with _pass(langfuse, timings, "imports") as span:
        imports, resolver = build_imports(definitions)
        span.update(
            output={
                "imported_names": len(imports.records),
                "imports_edges": _count(store, "IMPORTS"),
                "problems": len(imports.problems),
            }
        )
    with _pass(langfuse, timings, "references") as span:
        references = build_references(definitions, resolver)
        result = references.result
        span.update(
            output={
                "calls": dict(result.calls),
                "calls_edges": _count(store, "CALLS"),
                "bases": result.bases,
                "inherits_edges": _count(store, "INHERITS"),
            }
        )
    with _pass(langfuse, timings, "depends") as span:
        depends = build_depends(references)
        span.update(
            output={
                "depends_calls": depends.calls,
                "referenced": depends.referenced,
                "references_edges": _count(store, "REFERENCES"),
            }
        )
    return GraphBuild(
        store, list(python), definitions, imports, resolver, references, depends, timings
    )


def run_graph_build(
    repo_root: Path,
    *,
    repo: str,
    commit: str,
    include: Sequence[str],
    exclude: Sequence[str],
    chunks_path: Path,
    graph_dir: Path,
    langfuse: Langfuse | None = None,
) -> GraphOutput:
    """Build the graph from the chunks file and write it, traced as ``graph-build``."""
    graph_path, stats_path, unresolved_path = graph_paths(graph_dir, repo, commit)
    fingerprint = GraphFingerprint(
        builder_version=BUILDER_VERSION,
        repo=repo,
        commit=commit,
        chunks_sha256=file_sha256(chunks_path),
    )
    trace_url = None
    run_input = {**fingerprint.model_dump(), "include": list(include), "exclude": list(exclude)}
    with traced_span(langfuse, "graph-build", input=run_input, metadata={"stage": "4.6"}) as root:
        if langfuse is not None:
            trace_url = langfuse.get_trace_url(trace_id=langfuse.get_current_trace_id())
        files = discover_files(repo_root, include, exclude)
        build = build_graph(files, read_chunks(chunks_path), fingerprint, langfuse)
        stats = compute_stats(build)
        with _pass(langfuse, build.timings, "write") as span:
            build.store.save(graph_path)
            write_unresolved(unresolved_path, build)
            span.update(output={"graph_path": str(graph_path), "bytes": graph_path.stat().st_size})
        stats["seconds"] = {k: round(v, 3) for k, v in build.timings.items()}
        stats_path.write_text(json.dumps(stats, indent=2) + "\n", encoding="utf-8")
        root.update(output=stats)
    if langfuse is not None:
        langfuse.flush()
    return GraphOutput(graph_path, stats_path, unresolved_path, stats, build, trace_url)


def write_unresolved(path: Path, build: GraphBuild) -> None:
    """The unresolved calls as JSON Lines, in file and line order."""
    path.parent.mkdir(parents=True, exist_ok=True)
    calls = sorted(build.calls.unresolved, key=lambda u: (u.file_path, u.line, u.callee))
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as out:
        for call in calls:
            out.write(call.model_dump_json())
            out.write("\n")
    os.replace(tmp, path)


def graph_sha256(store: NetworkXGraphStore) -> str:
    """The hash of the graph as it would be saved (for determinism checks)."""
    text = json.dumps(store.to_node_link(), sort_keys=True, ensure_ascii=False, indent=1)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def compute_stats(build: GraphBuild) -> dict[str, Any]:
    """Counts for the stats file, the trace and the console summary."""
    store, calls = build.store, build.calls
    fingerprint = store.fingerprint
    nodes = list(store.nodes())
    kind_of = {n.id: n.source_kind for n in nodes}
    edges: dict[str, Any] = {}
    for edge_type in EDGE_TYPES:
        typed = list(store.edges(edge_type))
        edges[edge_type] = {
            "edges": len(typed),
            "sites": sum(len(e.sites) for e in typed),
            "by_confidence": {
                c: n for c in CONFIDENCES if (n := sum(e.confidence == c for e in typed))
            },
            "sites_by_rule": _sorted(Counter(s.rule for e in typed for s in e.sites)),
            "sites_by_source_kind": _sorted(
                Counter(str(kind_of[e.source]) for e in typed for s in e.sites)
            ),
        }
    unresolved_by = Counter(
        f"{_source_kind(build, u.file_path)}/{u.reason}" for u in calls.unresolved
    )
    library_unresolved = Counter(
        u.callee for u in calls.unresolved if _source_kind(build, u.file_path) == "library"
    )
    externals = [n for n in nodes if n.kind == "external"]
    return {
        **fingerprint.model_dump(),
        "nodes": {
            "total": len(nodes),
            "by_kind": _sorted(Counter(n.kind for n in nodes)),
            "by_source_kind": _sorted(Counter(n.source_kind for n in nodes if n.source_kind)),
            "external_packages": len({n.package for n in externals}),
            "external_stdlib": sum(bool(n.stdlib) for n in externals),
        },
        "edges": edges,
        "definitions": {
            "chunks_without_node": len(build.definitions.chunks_without_node),
            "definitions_without_chunk": len(build.definitions.definitions_without_chunk),
        },
        "imports": {
            "imported_names": len(build.imports.records),
            "problems": _sorted(Counter(p.reason for p in build.imports.problems)),
        },
        "calls": {
            "total": sum(calls.calls.values()),
            **{k: calls.calls[k] for k in ("resolved", "builtin", "unresolved")},
            "by_source_kind": {
                f"{kind}/{outcome}": n for (kind, outcome), n in sorted(calls.calls_by_kind.items())
            },
            "resolved_by_rule": _sorted(calls.calls_by_rule),
            "unresolved_by_source_kind_and_reason": _sorted(unresolved_by),
            "library_top_unresolved": dict(library_unresolved.most_common(TOP_UNRESOLVED)),
        },
        "bases": {
            "total": calls.bases,
            "resolved": calls.resolved_bases,
            "builtin": calls.builtin_bases,
            "unresolved": _sorted(Counter(b.reason for b in calls.unresolved_bases)),
        },
        "depends": {
            "calls": build.depends.calls,
            "referenced": build.depends.referenced,
            "other": build.depends.other,
            "sites_by_form": _sorted(build.depends.sites_by_form),
            "unresolved": _sorted(Counter(u.reason for u in build.depends.unresolved)),
        },
        "seconds": {k: round(v, 3) for k, v in build.timings.items()},
    }


def format_summary(output: GraphOutput) -> str:
    """A short console report of a graph build."""
    s = output.stats
    nodes, edges, calls = s["nodes"], s["edges"], s["calls"]
    total_seconds = sum(s["seconds"].values())
    edge_text = ", ".join(f"{t} {edges[t]['edges']:,}" for t in EDGE_TYPES)
    lib = {
        k.split("/", 1)[1]: v
        for k, v in calls["by_source_kind"].items()
        if k.startswith("library/")
    }
    lib_considered = lib.get("resolved", 0) + lib.get("unresolved", 0)
    lib_share = 100 * lib.get("unresolved", 0) / lib_considered if lib_considered else 0.0
    lines = [
        f"Built the code graph of {s['repo']}@{s['commit'][:7]} in {total_seconds:.1f}s: "
        f"{nodes['total']:,} nodes, {sum(e['edges'] for e in edges.values()):,} edges",
        "  nodes: " + _inline(nodes["by_kind"]),
        "  edges: " + edge_text,
        f"  calls: {calls['total']:,} ({calls['resolved']:,} resolved, {calls['builtin']:,} "
        f"builtin, {calls['unresolved']:,} unresolved); library unresolved {lib_share:.1f}% "
        "of non-builtin calls",
        "  CALLS edges by confidence: " + _inline(edges["CALLS"]["by_confidence"]),
        f"  bases: {s['bases']['total']} ({s['bases']['resolved']} resolved, "
        f"{s['bases']['builtin']} builtin); Depends calls: {s['depends']['calls']} "
        f"({s['depends']['referenced']} referenced)",
        f"  wrote {output.graph_path}, {output.stats_path.name} and {output.unresolved_path.name}",
    ]
    if output.trace_url:
        lines.append(f"  trace: {output.trace_url}")
    return "\n".join(lines)


@contextmanager
def _pass(langfuse: Langfuse | None, timings: dict[str, float], name: str) -> Iterator[Any]:
    start = time.perf_counter()
    with traced_span(langfuse, f"graph-{name}") as span:
        yield span
    timings[name] = time.perf_counter() - start


def _count(store: NetworkXGraphStore, edge_type: str) -> int:
    return sum(1 for _ in store.edges(edge_type))


def _source_kind(build: GraphBuild, file_path: str) -> str:
    return build.source_kinds.get(file_path, "unknown")


def _sorted(counter: Counter[Any]) -> dict[str, int]:
    return {str(k): v for k, v in sorted(counter.items(), key=lambda kv: str(kv[0]))}


def _inline(counts: dict[str, int]) -> str:
    return ", ".join(f"{k} {v:,}" for k, v in counts.items())
