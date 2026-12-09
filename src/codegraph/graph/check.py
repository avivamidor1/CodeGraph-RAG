"""Check a graph build against Python's own ``ast`` and against itself.

The graph is built with tree-sitter; these checks parse every file again with
``ast``, an independent parser, and compare counts file by file:

``definitions``
    Every ``def``, ``async def`` and ``class`` ``ast`` finds is a node in that file,
    and every code chunk has a node (pass 1's own report).
``calls``
    Each ``ast.Call`` was seen once by pass 3: an edge site, a builtin, or an
    unresolved call.
``bases``
    Each base-class expression (not keywords, not ``*bases``) was seen once.
``imports``
    Each imported name (a star counting as one; ``__future__`` left out) became a
    record, or a relative import past the top package.
``edges``
    Every edge's ends are nodes, every site's line is inside its source's file, and
    every CONTAINS target has exactly one parent.
``deterministic``
    A second build from the same input saves to the same bytes.
"""

import ast
from collections import Counter
from collections.abc import Callable

from codegraph.graph.build import GraphBuild, graph_sha256
from codegraph.ingestion.check import CheckResult, format_report

__all__ = ["CheckResult", "check_build", "format_report"]


def check_build(
    build: GraphBuild, rebuild: Callable[[], GraphBuild] | None = None
) -> list[CheckResult]:
    """Run every check; ``rebuild`` makes a second build for the determinism check."""
    trees = {f.path: ast.parse(f.read_bytes(), filename=f.path) for f in build.files}
    results = [
        check_definitions(build, trees),
        check_calls(build, trees),
        check_bases(build, trees),
        check_imports(build, trees),
        check_edges(build),
    ]
    if rebuild is not None:
        results.append(check_deterministic(build, rebuild()))
    return results


def check_definitions(build: GraphBuild, trees: dict[str, ast.Module]) -> CheckResult:
    result = CheckResult("definitions")
    nodes_per_file = Counter(
        n.file_path for n in build.store.nodes() if n.kind in ("class", "function", "method")
    )
    for path, tree in trees.items():
        expected = sum(
            isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            for n in ast.walk(tree)
        )
        result.checked += 1
        if nodes_per_file[path] != expected:
            result.failures.append(
                f"{path}: ast finds {expected} definitions, graph has {nodes_per_file[path]}"
            )
    for chunk_id in build.definitions.chunks_without_node:
        result.failures.append(f"chunk {chunk_id} has no node")
    for node_id in build.definitions.definitions_without_chunk:
        result.failures.append(f"node {node_id} has no chunk")
    return result


def check_calls(build: GraphBuild, trees: dict[str, ast.Module]) -> CheckResult:
    seen = build.calls.calls_by_file
    return _per_file(
        "calls", trees, lambda tree: sum(isinstance(n, ast.Call) for n in ast.walk(tree)), seen
    )


def check_bases(build: GraphBuild, trees: dict[str, ast.Module]) -> CheckResult:
    def count(tree: ast.Module) -> int:
        return sum(
            sum(not isinstance(b, ast.Starred) for b in n.bases)
            for n in ast.walk(tree)
            if isinstance(n, ast.ClassDef)
        )

    return _per_file("bases", trees, count, build.calls.bases_by_file)


def check_imports(build: GraphBuild, trees: dict[str, ast.Module]) -> CheckResult:
    scopes = build.definitions.scopes
    seen: Counter[str] = Counter(scopes[r.scope].file_path for r in build.imports.records)
    seen.update(p.file_path for p in build.imports.problems if p.reason == "relative_beyond_top")

    def count(tree: ast.Module) -> int:
        return sum(
            len(n.names)
            for n in ast.walk(tree)
            if isinstance(n, ast.Import)
            or (isinstance(n, ast.ImportFrom) and n.module != "__future__")
        )

    return _per_file("imports", trees, count, seen)


def check_edges(build: GraphBuild) -> CheckResult:
    result = CheckResult("edges")
    store = build.store
    lengths = {
        n.id: n.end_line for n in store.nodes() if n.kind == "module" and n.end_line is not None
    }
    for edge in store.edges():
        result.checked += 1
        source, target = store.node(edge.source), store.node(edge.target)
        if source is None or target is None:
            result.failures.append(f"{edge.source} -> {edge.target}: a missing end")
            continue
        last_line = lengths.get(source.module or "", 0)
        bad = [s.line for s in edge.sites if s.line > last_line]
        if bad:
            result.failures.append(
                f"{edge.type} {edge.source} -> {edge.target}: lines {bad} past the file"
            )
    for node in store.nodes():
        if node.kind in ("class", "function", "method"):
            parents = store.in_edges(node.id, types=["CONTAINS"])
            if len(parents) != 1:
                result.failures.append(f"{node.id}: {len(parents)} CONTAINS parents")
    return result


def check_deterministic(first: GraphBuild, second: GraphBuild) -> CheckResult:
    result = CheckResult("deterministic", checked=1)
    a, b = graph_sha256(first.store), graph_sha256(second.store)
    if a != b:
        result.failures.append(f"two builds differ: {a[:12]} != {b[:12]}")
    return result


def _per_file(
    name: str,
    trees: dict[str, ast.Module],
    count: Callable[[ast.Module], int],
    seen: Counter[str],
) -> CheckResult:
    result = CheckResult(name)
    for path, tree in trees.items():
        expected = count(tree)
        result.checked += expected
        if seen[path] != expected:
            result.failures.append(f"{path}: ast finds {expected}, the graph saw {seen[path]}")
    return result
