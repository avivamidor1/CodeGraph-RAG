"""Graph results back to chunks, and the outline the LLM reads (Stage 5.5).

A graph tool returns two things (LangChain's ``content_and_artifact``):

- **the outline** (content): a short text for the LLM. A header line names the tool, the
  node the name resolved to and how, any runners-up, the filters, the counts, what was
  cut, and how many more there are at ``low`` confidence. Then one line per node (or per
  hop of a path): the relation, the qualified name, the ``file:line`` of the site, its
  confidence and rule, and the site's source line, trimmed. Tests in a large result are
  summed by module. The outline is capped at about 1,500 tokens (the chunker's estimate);
  lines past the cap are dropped and the outline says how many.
- **the chunks** (artifact): LangChain ``Document``s with the hybrid retriever's metadata
  keys (``chunk_id``, ``qualified_name``, ``location``, ...) plus ``retrieval="graph"``
  and the graph facts that brought each chunk in, so Stage 7 can merge both routes.

**Which chunk a node becomes.** A node reached through a site in its own code (a caller,
a ``Depends`` user, a subclass, a step on a path) becomes the part or parts of its chunk
that hold the site lines. A node reached as a target (a callee, a base, the end of a
path) becomes its first part: the signature, or the class skeleton. A module becomes its
module chunk, when it has one; an External node has no chunk. The start node comes first:
its first part, or for callees the parts that hold the calls.

**Source lines.** Function and method chunks hold their file's lines verbatim, so a site's
line is read from the chunk. Module and most class chunks are skeletons, so for those the
line is read from the cloned repo when ``repo_root`` is given, and left out otherwise.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from langchain_core.documents import Document

from codegraph.graph.entities import Candidate, Resolution
from codegraph.graph.paths import Hop, PathResult
from codegraph.graph.schema import Node, Site
from codegraph.graph.store import GraphStore
from codegraph.graph.traverse import Hit, Traversal
from codegraph.ingestion.chunk import Chunk, estimate_tokens, iter_chunks
from codegraph.ingestion.header import embedding_text

MAX_OUTLINE_TOKENS = 1500
MAX_CODE_CHARS = 100
TEST_GROUP_THRESHOLD = 5  # more listed tests than this are summed by module
MAX_CANDIDATES_SHOWN = 5

_STEP_WORDS = {
    "exact": "exact name",
    "reexport": "re-export",
    "suffix": "name suffix",
    "short_name": "short name",
    "search": "search",
}
_VERBATIM_KINDS = ("function", "method")


# --- chunks ---------------------------------------------------------------------------


class ChunkStore:
    """Chunks by id, and source lines read from them or from the cloned repo."""

    def __init__(self, chunks: Iterable[Chunk], repo_root: Path | None = None) -> None:
        self._chunks = {c.chunk_id: c for c in chunks}
        self.repo_root = repo_root
        self._files: dict[str, list[str]] = {}

    @classmethod
    def from_path(cls, path: Path, repo_root: Path | None = None) -> "ChunkStore":
        return cls(iter_chunks(path), repo_root)

    def __len__(self) -> int:
        return len(self._chunks)

    def get(self, chunk_id: str) -> Chunk | None:
        return self._chunks.get(chunk_id)

    def all(self) -> Iterable[Chunk]:
        return self._chunks.values()

    def chunks_of(self, node: Node) -> list[Chunk]:
        """The node's chunks, in part order."""
        found = [c for c in (self.get(i) for i in node.chunk_ids) if c is not None]
        return sorted(found, key=lambda c: c.part or 0)

    def first_part(self, node: Node) -> list[Chunk]:
        chunks = self.chunks_of(node)
        return chunks[:1]

    def parts_with(self, node: Node, lines: Iterable[int]) -> list[Chunk]:
        """The parts that hold any of ``lines``; the first part when none does (a decorator
        line above a split definition, say)."""
        chunks = self.chunks_of(node)
        wanted = set(lines)
        holding = [c for c in chunks if any(c.start_line <= n <= c.end_line for n in wanted)]
        return holding or chunks[:1]

    def line(self, node: Node, line: int) -> str:
        """The source line at ``line`` of the node's file, stripped and trimmed; "" when
        neither its chunk nor the repo has it."""
        for chunk in self.chunks_of(node):
            if chunk.kind in _VERBATIM_KINDS and chunk.start_line <= line <= chunk.end_line:
                return _trim(chunk.source.splitlines()[line - chunk.start_line])
        if self.repo_root is None or node.file_path is None:
            return ""
        if node.file_path not in self._files:
            path = self.repo_root / node.file_path
            self._files[node.file_path] = (
                path.read_text(encoding="utf-8").splitlines() if path.exists() else []
            )
        lines = self._files[node.file_path]
        return _trim(lines[line - 1]) if 0 < line <= len(lines) else ""


def _trim(text: str) -> str:
    text = text.strip()
    return text if len(text) <= MAX_CODE_CHARS else text[: MAX_CODE_CHARS - 1] + "…"


# --- what a tool returns --------------------------------------------------------------


@dataclass
class GraphContext:
    content: str  # the outline
    documents: list[Document] = field(default_factory=list)
    nodes: list[str] = field(default_factory=list)  # the result's nodes, start excluded
    trace: dict[str, Any] = field(default_factory=dict)  # what the tool call recorded

    @property
    def chunk_ids(self) -> list[str]:
        return [d.metadata["chunk_id"] for d in self.documents]


class _Documents:
    """Collects chunks in order, once each, with every graph fact that brought them in."""

    def __init__(self) -> None:
        self._order: list[str] = []
        self._chunks: dict[str, Chunk] = {}
        self._facts: dict[str, list[dict[str, Any]]] = {}

    def add(self, chunks: Sequence[Chunk], fact: dict[str, Any]) -> None:
        for chunk in chunks:
            if chunk.chunk_id not in self._chunks:
                self._order.append(chunk.chunk_id)
                self._chunks[chunk.chunk_id] = chunk
                self._facts[chunk.chunk_id] = []
            self._facts[chunk.chunk_id].append(fact)

    def build(self) -> list[Document]:
        documents = []
        for rank, chunk_id in enumerate(self._order, start=1):
            chunk = self._chunks[chunk_id]
            documents.append(
                Document(
                    id=chunk_id,
                    page_content=embedding_text(chunk, True),
                    metadata={
                        "chunk_id": chunk_id,
                        "qualified_name": chunk.qualified_name,
                        "kind": chunk.kind,
                        "source_kind": chunk.source_kind,
                        "location": chunk.location,
                        "file_path": chunk.file_path,
                        "start_line": chunk.start_line,
                        "end_line": chunk.end_line,
                        "rank": rank,
                        "retrieval": "graph",
                        "graph": self._facts[chunk_id],
                    },
                )
            )
        return documents


# --- the outline: shared pieces -------------------------------------------------------


def _where(node: Node, line: int | None = None) -> str:
    if node.file_path is None:
        return "(outside the repo)"
    if line is None:
        return node.location or node.file_path
    return f"{node.file_path}:{line}"


def _sites_text(node: Node, sites: Sequence[Site]) -> str:
    """``fastapi/routing.py:412, 530`` for the sites in ``node``'s file."""
    if not sites or node.file_path is None:
        return _where(node)
    lines = ", ".join(str(s.line) for s in sites[:3])
    more = f" (+{len(sites) - 3})" if len(sites) > 3 else ""
    return f"{node.file_path}:{lines}{more}"


def _confidence(sites: Sequence[Site]) -> str:
    best = max(sites, key=lambda s: ("low", "medium", "high").index(s.confidence))
    return f"[{best.confidence}, {best.rule}]"


def _depends(sites: Sequence[Site]) -> str:
    site = sites[0]
    text = f"depends on it ({site.via}"
    if site.scopes:
        text += ", scopes=[" + ", ".join(f'"{s}"' for s in site.scopes) + "]"
    if site.use_cache is False:
        text += ", use_cache=False"
    return text + ")"


def _candidate(candidate: Candidate) -> str:
    node = candidate.node
    return f"{node.id} ({node.kind}, {_where(node)})"


def resolution_header(label: str, resolution: Resolution) -> str:
    """``solve_dependencies → fastapi....solve_dependencies (function, file:lines), by
    short name; also matched: ...``"""
    top = resolution.top
    assert top is not None
    text = f"{label} → {_candidate(top)}, by {_STEP_WORDS[top.matched_by]}"
    if top.via:
        text += f" through {top.via}"
    others = resolution.runners_up[:3]
    if others:
        text += "; also matched: " + ", ".join(c.node.id for c in others)
        if resolution.total - 1 > len(others):
            text += f" and {resolution.total - 1 - len(others)} more"
    return text


def resolution_context(tool: str, resolution: Resolution, role: str = "name") -> GraphContext:
    """The outline for ``find_entity``, or for a tool whose name did not resolve."""
    query = resolution.query
    only_tied = resolution.status == "tie" and tool != "find_entity"
    # in a tie, only the equally ranked candidates are worth naming
    pool = resolution.candidates[: resolution.tied] if only_tied else resolution.candidates
    shown = pool[:MAX_CANDIDATES_SHOWN]
    listing = [f"  {i}. {_candidate(c)}" for i, c in enumerate(shown, start=1)]
    more = resolution.total - len(shown)
    if more > 0:
        lower = " ranked lower" if only_tied and len(shown) == len(pool) else ""
        listing.append(f"  and {more} more{lower}")
    if tool == "find_entity":
        if not resolution.candidates:
            head = f"find_entity({query!r}): nothing in the graph matches."
            return GraphContext(_with_error(head, resolution))
        verdict = {
            "resolved": "best match first",
            "tie": "several match equally; pass a qualified name or a kind",
            "suggestions": "not in the graph as written; closest by search",
        }[resolution.status]
        return GraphContext("\n".join([f"find_entity({query!r}): {verdict}.", *listing]))
    if resolution.status == "tie":
        head = (
            f"{tool}: {role} {query!r} matches several nodes equally; "
            "call again with one of these qualified names:"
        )
    elif resolution.status == "suggestions":
        head = (
            f"{tool}: {role} {query!r} is not in the graph. "
            "Closest by search (call again with one of these if it is meant):"
        )
    else:
        head = f"{tool}: {role} {query!r} is not in the graph, and search found nothing."
        return GraphContext(_with_error(head, resolution))
    return GraphContext("\n".join([head, *listing]))


def _with_error(text: str, resolution: Resolution) -> str:
    if resolution.search_error:
        return f"{text} (search failed: {resolution.search_error})"
    return text


def _cap(head: list[str], lines: list[str], tail: list[str]) -> str:
    """Join the outline, dropping body lines from the end until it fits the token cap."""
    kept = list(lines)
    while True:
        dropped = len(lines) - len(kept)
        note = [f"  ... {dropped} more lines not shown (outline cap)"] if dropped else []
        text = "\n".join([*head, *kept, *note, *tail])
        if estimate_tokens(text) <= MAX_OUTLINE_TOKENS or not kept:
            return text
        kept.pop()


# --- traversals -----------------------------------------------------------------------

_TOOLS = {
    "callers": "get_callers",
    "callees": "get_callees",
    "subclasses": "get_subclasses",
    "bases": "get_bases",
    "impact": "get_impact",
}
_NOUNS = {
    "callers": "callers",
    "callees": "callees",
    "subclasses": "subclasses",
    "bases": "bases",
    "impact": "affected nodes",
}


def _hit_phrase(hit: Hit) -> str:
    """What the hit is to the node it was reached from."""
    if hit.node.id == hit.parent:
        return "calls itself"
    reached_backwards = hit.node.id == hit.edge_source
    if hit.edge_type == "REFERENCES":
        return _depends(hit.sites) if reached_backwards else "dependency declared"
    if hit.edge_type == "INHERITS":
        return "subclass" if reached_backwards else "base"
    if reached_backwards:
        contexts = {s.context for s in hit.sites}
        if contexts == {"signature"}:
            return "calls it in its signature"
        if contexts == {"decorator"}:
            return "calls it in a decorator"
        return "calls it"
    return "called"


def _hit_line(hit: Hit, chunks: ChunkStore, store: GraphStore) -> str:
    source_node = store.node(hit.edge_source) or hit.node
    where = _sites_text(source_node, hit.sites)
    code = chunks.line(source_node, hit.sites[0].line) if hit.sites else ""
    indent = "  " * hit.distance
    via = f" (via {hit.parent})" if hit.distance > 1 else ""
    text = f"{indent}{hit.node.id}  {where}  {_hit_phrase(hit)} {_confidence(hit.sites)}{via}"
    if hit.node.kind == "external":
        text += "  (outside the repo)"
    return f"{text}: {code}" if code else text


def _chunks_for_hit(hit: Hit, chunks: ChunkStore) -> list[Chunk]:
    if hit.node.id == hit.edge_source:
        return chunks.parts_with(hit.node, [s.line for s in hit.sites])
    return chunks.first_part(hit.node)


def traversal_context(
    traversal: Traversal,
    chunks: ChunkStore,
    *,
    store: GraphStore,
    query: str,
    resolution: Resolution | None = None,
) -> GraphContext:
    relation = traversal.relation
    tool = _TOOLS[relation]
    start = traversal.start

    head = [
        f"{tool}({query!r})",
        resolution_header("  start", resolution)
        if resolution is not None and resolution.top is not None
        else f"  start: {_candidate(Candidate(start, 'exact'))}",
    ]
    filters = ", ".join(f"{k}={v}" for k, v in traversal.filters.describe().items())
    summary = f"  depth {traversal.depth}; {filters}. {traversal.total} {_NOUNS[relation]}"
    if traversal.truncated:
        summary += f", {len(traversal.hits)} shown (limit)"
    if traversal.excluded:
        summary += f"; {traversal.excluded} more found outside the filters"
    if traversal.more_at_low:
        summary += f"; {traversal.more_at_low} more at low confidence"
    head.append(summary + ".")

    documents = _Documents()
    start_fact = {"node": start.id, "relation": "start", "distance": 0}
    if relation == "callees":
        call_lines = [s.line for h in traversal.hits if h.edge_source == start.id for s in h.sites]
        documents.add(chunks.parts_with(start, call_lines), start_fact)
    else:
        documents.add(chunks.first_part(start), start_fact)

    lines: list[str] = []
    tests = [h for h in traversal.hits if h.node.source_kind == "test"]
    group_tests = len(tests) > TEST_GROUP_THRESHOLD
    for hit in traversal.hits:
        fact = {
            "node": hit.node.id,
            "relation": relation,
            "distance": hit.distance,
            "edge_type": hit.edge_type,
            "lines": [s.line for s in hit.sites],
            "confidence": max(
                (s.confidence for s in hit.sites), key=("low", "medium", "high").index
            ),
        }
        documents.add(_chunks_for_hit(hit, chunks), fact)
        if group_tests and hit.node.source_kind == "test":
            continue
        lines.append(_hit_line(hit, chunks, store))
    if not traversal.hits:
        lines.append("  none" + (" at this confidence" if traversal.more_at_low else ""))

    tail: list[str] = []
    if group_tests:
        tail.append(f"  tests, by module ({sum(traversal.test_modules.values())}):")
        for module, count in traversal.test_modules.items():
            tail.append(f"    {module}: {count}")
    return GraphContext(
        _cap(head, lines, tail), documents.build(), nodes=[h.node.id for h in traversal.hits]
    )


# --- paths ----------------------------------------------------------------------------

_HOP_WORDS = {
    "CALLS": "called at",
    "REFERENCES": "declared as a dependency at",
    "CONTAINS": "defined at",
}


def _hop_line(hop: Hop, chunks: ChunkStore) -> str:
    if hop.type == "CONSTRUCTS":
        return f"    → {hop.target.id}  {_where(hop.target)}  (calling the class runs its __init__)"
    where = _sites_text(hop.source, hop.sites)
    code = chunks.line(hop.source, hop.sites[0].line) if hop.sites else ""
    word = _HOP_WORDS[hop.type]
    if hop.type == "REFERENCES":
        word = _depends(hop.sites).replace("depends on it (", "declared with ").rstrip(")")
        word += " at"
    text = f"    → {hop.target.id}  ({word} {where} {_confidence(hop.sites)})"
    return f"{text}: {code}" if code else text


def path_context(
    result: PathResult,
    chunks: ChunkStore,
    *,
    source_query: str,
    target_query: str,
    resolutions: tuple[Resolution | None, Resolution | None] = (None, None),
) -> GraphContext:
    filters = ", ".join(
        f"{k}={v}" for k, v in result.filters.describe().items() if k not in ("limit",)
    )
    head = [f"get_path({source_query!r} → {target_query!r})"]
    for label, node, resolution in (
        ("  source", result.source, resolutions[0]),
        ("  target", result.target, resolutions[1]),
    ):
        if resolution is not None and resolution.top is not None:
            head.append(resolution_header(label, resolution))
        else:
            head.append(f"{label}: {_candidate(Candidate(node, 'exact'))}")
    count = len(result.paths)
    head.append(
        f"  at most {result.max_hops} hops; {filters}. "
        f"{count} shortest path{'s' if count != 1 else ''}."
    )

    documents = _Documents()
    lines: list[str] = []
    if not result.paths:
        lines.append(f"  No path within {result.max_hops} hops at these filters.")
        if result.shortest_unlimited is not None:
            lines.append(
                f"  The shortest at these filters has {result.shortest_unlimited} hops: "
                f"ask again with max_hops={result.shortest_unlimited} (at most 8)."
            )
        if result.shortest_at_low is not None:
            lines.append(
                f"  At low confidence the shortest has {result.shortest_at_low} hops: "
                "ask again with min_confidence=low."
            )
        if result.shortest_unlimited is None and result.shortest_at_low is None:
            lines.append("  None exists at any length or confidence in the code graph.")
    for number, path in enumerate(result.paths, start=1):
        lines.append(f"  path {number} ({len(path)} hops):")
        lines.append(f"    {result.source.id}  {_where(result.source)}")
        for position, hop in enumerate(path, start=1):
            lines.append(_hop_line(hop, chunks))
            fact = {
                "node": hop.source.id,
                "relation": "path",
                "path": number,
                "hop": position,
                "edge_type": hop.type,
                "lines": [s.line for s in hop.sites],
            }
            if hop.type == "CONSTRUCTS":
                documents.add(chunks.first_part(hop.source), fact)
            else:
                documents.add(chunks.parts_with(hop.source, [s.line for s in hop.sites]), fact)
        documents.add(
            chunks.first_part(result.target),
            {"node": result.target.id, "relation": "path", "path": number, "hop": len(path)},
        )
    on_paths = [hop.target.id for path in result.paths for hop in path]
    return GraphContext(
        _cap(head, lines, []), documents.build(), nodes=list(dict.fromkeys(on_paths))
    )
