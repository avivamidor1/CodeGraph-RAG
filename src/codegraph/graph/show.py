"""Load the saved graph and print a node's edges, for hand checks and debugging.

``codegraph graph show APIRouter.get`` prints the node, then its out-edges and
in-edges by type, each with its confidence and its sites: line, rule, context or
``Depends`` form, and the source line itself, read from the cloned repo.
"""

from collections.abc import Iterable
from pathlib import Path

from codegraph.config import Settings
from codegraph.graph.schema import EDGE_TYPES, Node, Site
from codegraph.graph.store import NetworkXGraphStore, graph_paths
from codegraph.ingestion.pipeline import output_paths
from codegraph.ingestion.repo import repo_name
from codegraph.retrieval.index import file_sha256

MAX_SITES = 5
MAX_LINE_CHARS = 100


def load_graph(settings: Settings) -> NetworkXGraphStore:
    """The saved graph, refused if it was built from another chunks file."""
    repo = repo_name(settings.target_repo_url)
    graph_path, _, _ = graph_paths(settings.graph_dir, repo, settings.target_repo_commit)
    if not graph_path.exists():
        raise FileNotFoundError(f"{graph_path} is missing: run 'codegraph graph build'")
    chunks_path, _ = output_paths(settings.chunks_dir, repo, settings.target_repo_commit)
    expected = file_sha256(chunks_path) if chunks_path.exists() else None
    return NetworkXGraphStore.load(graph_path, expected_chunks_sha256=expected)


def format_node(
    store: NetworkXGraphStore,
    node: Node,
    *,
    types: Iterable[str] | None = None,
    min_confidence: str = "low",
    repo_root: Path | None = None,
) -> str:
    wanted = list(types) if types else list(EDGE_TYPES)
    lines = [f"{node.id}  [{node.kind}]  {node.location or f'external ({node.package})'}"]
    if node.chunk_ids:
        lines.append(f"  chunks: {', '.join(node.chunk_ids)}")
    reader = _LineReader(repo_root)
    for direction, edges, other in (
        ("out", store.out_edges(node.id, wanted, min_confidence), lambda e: e.target),
        ("in", store.in_edges(node.id, wanted, min_confidence), lambda e: e.source),
    ):
        for edge_type in wanted:
            typed = [e for e in edges if e.type == edge_type]
            if not typed:
                continue
            arrow = "->" if direction == "out" else "<-"
            lines.append(f"  {edge_type} {direction} ({len(typed)})")
            for edge in typed:
                lines.append(f"    {arrow} {other(edge)}  [{edge.confidence}]")
                source = store.node(edge.source)
                for site in edge.sites[:MAX_SITES]:
                    text = reader.line(source.file_path if source else None, site.line)
                    lines.append(f"         {_site(site)}{'  | ' + text if text else ''}")
                if len(edge.sites) > MAX_SITES:
                    lines.append(f"         ... and {len(edge.sites) - MAX_SITES} more sites")
    return "\n".join(lines)


def _site(site: Site) -> str:
    detail = site.context or site.form or ""
    extras = [f"via {site.via}"] if site.via else []
    if site.alias:
        extras.append(f"as {site.alias}")
    for flag in ("type_checking", "guarded", "star"):
        if getattr(site, flag):
            extras.append(flag)
    if site.scopes:
        extras.append(f"scopes {list(site.scopes)}")
    if site.use_cache is False:
        extras.append("use_cache=False")
    parts = [f"L{site.line}", site.rule, detail, *extras]
    return " ".join(p for p in parts if p)


class _LineReader:
    def __init__(self, repo_root: Path | None) -> None:
        self.repo_root = repo_root
        self._files: dict[str, list[str]] = {}

    def line(self, file_path: str | None, line: int) -> str:
        if self.repo_root is None or file_path is None:
            return ""
        if file_path not in self._files:
            path = self.repo_root / file_path
            self._files[file_path] = (
                path.read_text(encoding="utf-8").splitlines() if path.exists() else []
            )
        lines = self._files[file_path]
        return lines[line - 1].strip()[:MAX_LINE_CHARS] if 0 < line <= len(lines) else ""
