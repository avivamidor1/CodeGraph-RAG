"""Chunk Markdown docs into sections.

A page is split at its H1-H3 headings; ``#`` lines inside code fences are not
headings. Each section runs from its heading to the line before the next H1-H3
heading, and text before the first heading is a section of its own. Then:

- a section under ``MIN_SECTION_TOKENS`` is merged into the section before it,
  so a heading with one include line does not become a chunk of its own;
- a section over the budget is split into ``#partN`` chunks, preferring cuts
  before an H4-H6 heading, then at blank lines between paragraphs, then at any
  line outside a code fence, and only then inside a fence.

A section's ID is its page path plus its anchor: the explicit MkDocs anchor when
the heading has one (``## Request Body { #request-body }``), otherwise the heading
slugified the way MkDocs does it. A repeated anchor on one page gets ``-2``, ``-3``.

MkDocs include lines, ``{* ../../docs_src/body/tutorial001.py hl[2] *}`` and the
older ``{!../../docs_src/x.py!}`` / ``{!> ...!}``, are resolved to repo paths and
stored in the chunk's ``references``, so a doc section can be linked to the
example code it shows.
"""

import posixpath
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from codegraph.ingestion.chunk import Chunk, doc_qualified_name, make_chunk_id, slugify
from codegraph.ingestion.files import SourceFile
from codegraph.ingestion.header import render_header
from codegraph.ingestion.lines import line_text, split_lines
from codegraph.ingestion.splitting import LineSizes, Piece, pack, split_range

MIN_SECTION_TOKENS = 50
SPLIT_LEVEL = 3  # headings at this level or above start a section

_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*?)[ \t]*$")
_CLOSING_HASHES_RE = re.compile(r"[ \t]+#+$")
_ANCHOR_RE = re.compile(r"[ \t]*\{[^}]*?#([^\s}]+)[^}]*\}$")
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_INCLUDE_RE = re.compile(r"\{\*\s*(\S+)[^}]*?\*\}|\{!>?\s*([^!}\s]+)\s*!\}")


@dataclass(frozen=True)
class Heading:
    line: int  # 1-based
    level: int  # 1-6
    text: str  # without the anchor and closing hashes
    anchor: str  # explicit anchor, or the slug of the text


@dataclass(frozen=True)
class Section:
    start: int
    end: int
    anchor: str  # "" for text before the first heading
    heading_path: tuple[str, ...]


def parse_headings(lines: Sequence[str]) -> tuple[list[Heading], set[int]]:
    """The ATX headings outside code fences, and the fenced lines: each fence's
    opening line and its content, but not its closing line, so the boundary
    after line ``k`` is inside a fence exactly when ``k`` is fenced."""
    headings: list[Heading] = []
    fenced: set[int] = set()
    fence: str | None = None
    for number, line in enumerate(lines, start=1):
        stripped = line.rstrip("\n").rstrip("\r")
        opening = _FENCE_RE.match(stripped)
        if fence is not None:
            marker = opening.group(1) if opening else ""
            closes = marker[:1] == fence[0] and len(marker) >= len(fence)
            if closes and not stripped.strip().lstrip(fence[0]):
                fence = None  # a closing fence has nothing after the marker
            else:
                fenced.add(number)
            continue
        if opening:
            fence = opening.group(1)
            fenced.add(number)
            continue
        match = _HEADING_RE.match(stripped)
        if match:
            level, text = len(match.group(1)), _CLOSING_HASHES_RE.sub("", match.group(2))
            anchor_match = _ANCHOR_RE.search(text)
            if anchor_match:
                text, anchor = text[: anchor_match.start()].strip(), anchor_match.group(1)
            else:
                anchor = slugify(text)
            headings.append(Heading(number, level, text, anchor))
    return headings, fenced


def sections(lines: Sequence[str], headings: Sequence[Heading]) -> list[Section]:
    """Sections at the H1-H3 headings, covering every line, with unique anchors."""
    splits = [h for h in headings if h.level <= SPLIT_LEVEL]
    out: list[Section] = []
    if not lines:
        return out
    first = splits[0].line if splits else len(lines) + 1
    if first > 1:
        out.append(Section(1, first - 1, "", ()))
    stack: list[Heading] = []
    seen: dict[str, int] = {}
    for index, heading in enumerate(splits):
        end = splits[index + 1].line - 1 if index + 1 < len(splits) else len(lines)
        while stack and stack[-1].level >= heading.level:
            stack.pop()
        stack.append(heading)
        count = seen[heading.anchor] = seen.get(heading.anchor, 0) + 1
        anchor = heading.anchor if count == 1 else f"{heading.anchor}-{count}"
        out.append(Section(heading.line, end, anchor, tuple(h.text for h in stack)))
    return out


def merge_small(found: Sequence[Section], sizes: LineSizes, minimum: int) -> list[Section]:
    """Merge each section under ``minimum`` tokens into the one before it."""
    merged: list[Section] = []
    for section in found:
        if merged and sizes.tokens(section.start, section.end) < minimum:
            previous = merged[-1]
            merged[-1] = Section(
                previous.start, section.end, previous.anchor, previous.heading_path
            )
        else:
            merged.append(section)
    return merged


def boundary_depths(
    start: int, end: int, lines: Sequence[str], headings: Sequence[Heading], fenced: set[int]
) -> dict[int, int]:
    """How bad a cut between line ``k`` and ``k + 1`` is: 0 before a sub-heading,
    1 at a blank line between paragraphs, 2 between other lines, 3 inside a fence."""
    heading_lines = {h.line for h in headings}
    depths: dict[int, int] = {}
    for k in range(start, end):
        if k + 1 in heading_lines:
            depths[k] = 0
        elif k in fenced:
            depths[k] = 3
        elif not lines[k - 1].strip():
            depths[k] = 1
        else:
            depths[k] = 2
    return depths


def include_candidates(text: str, page: str) -> list[list[str]]:
    """For each include line in ``text``, the repo paths it may mean, in the order tried.

    Include paths are relative to some folder above the page (for FastAPI, the
    ``docs/en`` folder that holds ``mkdocs.yml``), so each one is tried against
    the page's folder and then each folder above it. Paths that leave the repo
    are left out. Which candidate wins depends on which files exist, so a page's
    references can change when a file appears or disappears anywhere among them
    (``codegraph.ingestion.update`` re-chunks such pages).
    """
    folders = []
    folder = posixpath.dirname(page)
    while True:
        folders.append(folder)
        if not folder:
            break
        folder = posixpath.dirname(folder)
    out: list[list[str]] = []
    for match in _INCLUDE_RE.finditer(text):
        target = match.group(1) or match.group(2)
        candidates = []
        for base in folders:
            path = posixpath.normpath(posixpath.join(base, target))
            if path.startswith("../") or path == ".." or posixpath.isabs(path):
                continue
            candidates.append(path)
        out.append(candidates)
    return out


def resolve_references(text: str, page: str, repo_root: Path) -> list[str]:
    """Repo paths of the files that the include lines in ``text`` pull in.

    The first candidate of each include line that exists wins (``include_candidates``);
    lines with no existing candidate are dropped.
    """
    found: list[str] = []
    for candidates in include_candidates(text, page):
        for path in candidates:
            if (repo_root / path).is_file():
                if path not in found:
                    found.append(path)
                break
    return found


def chunk_markdown_file(
    file: SourceFile, source: bytes, *, repo: str, commit: str, max_tokens: int = 1500
) -> list[Chunk]:
    """Doc-section chunks for one Markdown page, in order."""
    lines = split_lines(source)
    sizes = LineSizes.from_lines(lines)
    headings, fenced = parse_headings(lines)
    repo_root = _repo_root(file)
    chunks: list[Chunk] = []
    for section in merge_small(sections(lines, headings), sizes, MIN_SECTION_TOKENS):
        if not "".join(lines[section.start - 1 : section.end]).strip():
            continue  # only blank lines
        depths = boundary_depths(section.start, section.end, lines, headings, fenced)
        pieces = [
            Piece(s, e, sizes.tokens(s, e) if line_text(lines, s, e).strip() else 0)
            for s, e in split_range(section.start, section.end, depths, sizes, max_tokens)
        ]
        groups = pack(pieces, max_tokens)
        qualified_name = doc_qualified_name(file.path, section.anchor)
        count = len(groups)
        for index, group in enumerate(groups, start=1):
            start, end = group[0].start, group[-1].end
            text = line_text(lines, start, end)
            chunks.append(
                _with_header(
                    Chunk(
                        chunk_id=make_chunk_id(qualified_name, index if count > 1 else None),
                        qualified_name=qualified_name,
                        kind="doc_section",
                        part=index if count > 1 else None,
                        part_count=count if count > 1 else None,
                        repo=repo,
                        commit=commit,
                        file_path=file.path,
                        start_line=start,
                        end_line=end,
                        language="markdown",
                        source_kind=file.source_kind,
                        heading_path=list(section.heading_path),
                        references=resolve_references(text, file.path, repo_root),
                        source=text,
                    )
                )
            )
    return chunks


def _with_header(chunk: Chunk) -> Chunk:
    return chunk.with_header(render_header(chunk))


def _repo_root(file: SourceFile) -> Path:
    root = file.abs_path
    for _ in Path(file.path).parts:
        root = root.parent
    return root
