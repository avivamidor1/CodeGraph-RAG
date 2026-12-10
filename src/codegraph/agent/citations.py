"""Citations in an answer, parsed and checked against the context (Stage 7.5).

An answer cites every claim as ``path:start-end`` or ``path:line`` with repo-relative paths,
the dataset's format (evals/README.md), several to a bracket if needed. ``parse_citations``
finds each one; ``check_citations`` matches it to the context chunk whose lines contain it
(the smallest such chunk), or leaves ``chunk_id`` as None when no chunk given to the model
holds those lines. A citation outside the context is not proof of an error (the line may
exist and say what the answer claims), but the model was never shown it, so the agent treats
it as unsupported and asks for it to be fixed (7.6).
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from langchain_core.documents import Document

from codegraph.agent.models import Citation

# A repo-relative path ending in .py or .md, a colon, a line, and an optional "-end"
# (a hyphen or an en dash). Not preceded by a path character, so "x/a.py:3" is not read
# twice, and URLs (with "://") do not match.
CITATION_RE = re.compile(
    r"(?<![\w/.:-])((?:[\w.-]+/)*[\w.-]+\.(?:py|md)):(\d+)(?:\s*[-\u2013]\s*(\d+))?"
)


@dataclass(frozen=True)
class Span:
    chunk_id: str
    file_path: str
    start_line: int
    end_line: int

    @classmethod
    def of(cls, document: Document) -> "Span | None":
        meta = document.metadata
        try:
            return cls(
                str(meta.get("chunk_id") or document.id),
                str(meta["file_path"]),
                int(meta["start_line"]),
                int(meta["end_line"]),
            )
        except (KeyError, TypeError, ValueError):
            return None


def parse_citations(text: str) -> list[Citation]:
    """Every citation in ``text``, in order, each once (by path and lines)."""
    found: list[Citation] = []
    seen: set[tuple[str, int, int]] = set()
    for match in CITATION_RE.finditer(text):
        path, start = match.group(1), int(match.group(2))
        end = int(match.group(3)) if match.group(3) else start
        if start < 1 or end < 1:
            continue
        start, end = min(start, end), max(start, end)
        key = (path.removeprefix("./"), start, end)
        if key in seen:
            continue
        seen.add(key)
        found.append(
            Citation(text=match.group(0), file_path=key[0], start_line=start, end_line=end)
        )
    return found


def check_citations(citations: Iterable[Citation], documents: Sequence[Document]) -> list[Citation]:
    """Each citation with the context chunk that contains its lines, if any."""
    spans = [s for s in (Span.of(d) for d in documents) if s is not None]
    checked = []
    for citation in citations:
        holders = [
            s
            for s in spans
            if s.file_path == citation.file_path
            and s.start_line <= citation.start_line
            and citation.end_line <= s.end_line
        ]
        best = min(holders, key=lambda s: s.end_line - s.start_line, default=None)
        checked.append(citation.model_copy(update={"chunk_id": best.chunk_id if best else None}))
    return checked
