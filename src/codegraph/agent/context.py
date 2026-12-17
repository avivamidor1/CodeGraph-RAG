"""Trimming the answer's context (Stage 8.6, in the agent from 8.12).

Long test chunks are cut to windows of lines around the question's terms, and each graph
outline keeps its header and its first entries, the rest listed by name. Haiku replays on dev
(8.6) cut the context 14% this way with no loss, where dropping whole ``partial`` chunks lost
correctness. ``generate`` applies ``ContextTrim`` before rendering; the chunks keep their ids
and line ranges, so citations are checked as before, and ``SourceLines`` shows only a trimmed
chunk's windows (``line_windows`` in its metadata), each gap as one ``...`` line.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from langchain_core.documents import Document

from codegraph.agent.models import ToolCallRecord
from codegraph.agent.state import chunk_id
from codegraph.retrieval.bm25 import tokenize

LineWindows = tuple[tuple[int, int], ...]  # 0-based, inclusive ranges of a chunk's lines


@dataclass(frozen=True)
class ContextTrim:
    """``test_max_lines``: a test chunk longer than this is cut to windows of
    ``test_window`` lines around its lines holding one of the question's terms (its first
    lines, the test's name, always stay); with no such line, to its first ``test_max_lines``
    lines. ``outline_max_entries``: each graph outline keeps this many entries. None: off."""

    test_max_lines: int | None = None
    test_window: int = 3
    outline_max_entries: int | None = None

    @property
    def active(self) -> bool:
        return self.test_max_lines is not None or self.outline_max_entries is not None


def question_terms(question: str) -> frozenset[str]:
    """The question's BM25 tokens of five characters or more (short ones match everywhere)."""
    return frozenset(t for t in tokenize(question) if len(t) >= 5)


def line_windows(
    source: str, terms: frozenset[str], max_lines: int, window: int
) -> LineWindows | None:
    """The ranges to show of a long chunk, or None to show it all."""
    lines = source.splitlines()
    if len(lines) <= max_lines:
        return None
    hits = [i for i, line in enumerate(lines) if terms & set(tokenize(line))]
    if not hits:
        return ((0, max_lines - 1),)
    ranges = [(0, min(window, len(lines) - 1))]
    for i in hits:
        start, end = max(0, i - window), min(len(lines) - 1, i + window)
        if start <= ranges[-1][1] + 1:
            ranges[-1] = (ranges[-1][0], max(ranges[-1][1], end))
        else:
            ranges.append((start, end))
    return tuple(ranges)


def trim_outline(outline: str, max_entries: int) -> str:
    """An outline with its header lines and ``max_entries`` entries; the rest by name only.

    The header is the call, its start node and the depth line; entries are the lines after."""
    lines = outline.splitlines()
    head = [i for i, line in enumerate(lines) if line.startswith(("  depth", "  start"))]
    first = (max(head) + 1) if head else 1
    entries = lines[first:]
    if len(entries) <= max_entries:
        return outline
    rest = [e.split()[0] for e in entries[max_entries:] if e.strip()]
    return "\n".join(
        [*lines[:first], *entries[:max_entries], f"  ... {len(rest)} more: {', '.join(rest)}"]
    )


def show_windows(
    lines: list[tuple[int | None, str]], windows: LineWindows | None
) -> list[tuple[int | None, str]]:
    """Numbered lines kept to ``windows``; each gap becomes one ``...`` line."""
    if not windows:
        return lines
    keep: set[int] = set()
    for start, end in windows:
        keep.update(range(start, end + 1))
    shown: list[tuple[int | None, str]] = []
    gap = False
    for index, line in enumerate(lines):
        if index in keep:
            shown.append(line)
            gap = False
        elif not gap:
            shown.append((None, "    ..."))
            gap = True
    return shown


def windows_for_tests(
    question: str, chunk_ids: Sequence[str], chunks: Any, trim: ContextTrim
) -> dict[str, LineWindows]:
    """The line windows of the long test chunks among ``chunk_ids``."""
    if trim.test_max_lines is None or chunks is None:
        return {}
    terms = question_terms(question)
    found: dict[str, LineWindows] = {}
    for cid in chunk_ids:
        chunk = chunks.get(cid)
        if getattr(chunk, "source_kind", None) != "test":
            continue
        windows = line_windows(chunk.source, terms, trim.test_max_lines, trim.test_window)
        if windows is not None:
            found[cid] = windows
    return found


def trim_context(
    question: str,
    documents: Sequence[Document],
    tool_calls: Sequence[ToolCallRecord],
    chunks: Any,
    trim: ContextTrim,
) -> tuple[list[Document], list[ToolCallRecord]]:
    """The documents (long test chunks carrying ``line_windows``) and the tool calls (outlines
    capped) as the answer should see them; the inputs are not changed."""
    if not trim.active:
        return list(documents), list(tool_calls)
    windows = windows_for_tests(question, [chunk_id(d) for d in documents], chunks, trim)
    shown = []
    for d in documents:
        if chunk_id(d) in windows:
            d = Document(
                id=d.id,
                page_content=d.page_content,
                metadata={**d.metadata, "line_windows": windows[chunk_id(d)]},
            )
        shown.append(d)
    calls = list(tool_calls)
    if trim.outline_max_entries is not None:
        calls = [
            c.model_copy(update={"outline": trim_outline(c.outline, trim.outline_max_entries)})
            if c.outline
            else c
            for c in calls
        ]
    return shown, calls
