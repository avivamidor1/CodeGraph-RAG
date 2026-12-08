"""Build the evaluation items from the questions, the chunks file and the repo.

``build_items`` resolves every gold reference and entity in the chunks, assigns the
reference answer's citations to gold groups, derives each essential group's
equivalent chunks, and fills the other derived fields of :class:`EvalItem`. It
collects every problem it finds and raises them together in a :class:`BuildError`.

Equivalent chunks: nested functions also appear inside their parent's text, so a
chunk counts as finding an essential group when it shows, as they are in the file,
every line the reference answer cites for that group in that chunk's file. Function,
method and doc chunks show their whole line range; a class or module skeleton shows
only its own verbatim lines, not its ``def ...: ...`` stubs. This needs the repo's
file text, because a skeleton's line numbers are not stored per line.
"""

import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from codegraph.evaluation.dataset import (
    Citation,
    DatasetError,
    EvalItem,
    EvalQuestion,
    GoldChunk,
    ResolvedGroup,
    dump_items_jsonl,
    read_questions,
    write_items,
)
from codegraph.ingestion.chunk import Chunk, split_chunk_id
from codegraph.ingestion.lines import split_lines

DATASET_VERSION = "v1"
QUESTIONS_FILE = "questions.yaml"
MIN_LEAK_NAME_LENGTH = 4  # shorter names ("app", "run") are ordinary words


@dataclass(frozen=True)
class DatasetPaths:
    """Where one dataset's files live: ``<eval_dir>/<repo>-<commit7>/``."""

    root: Path

    @classmethod
    def for_repo(cls, eval_dir: Path, repo: str, commit: str) -> "DatasetPaths":
        return cls(eval_dir / f"{repo}-{commit[:7]}")

    @property
    def name(self) -> str:
        return self.root.name

    @property
    def questions(self) -> Path:
        return self.root / QUESTIONS_FILE

    @property
    def items(self) -> Path:
        return self.root / f"{DATASET_VERSION}.jsonl"

    @property
    def manifest(self) -> Path:
        """Present once the version is frozen (``codegraph eval freeze``)."""
        return self.root / f"{DATASET_VERSION}.manifest.json"


class BuildError(ValueError):
    def __init__(self, problems: Sequence[str]) -> None:
        self.problems = list(problems)
        super().__init__(f"{len(problems)} problem(s):\n" + "\n".join(self.problems))


@dataclass
class ChunkIndex:
    """The chunks file, indexed for gold resolution."""

    chunks: Sequence[Chunk]
    by_id: dict[str, Chunk] = field(init=False)
    by_name: dict[str, list[Chunk]] = field(init=False)
    by_file: dict[str, list[Chunk]] = field(init=False)
    _children: dict[str, list[tuple[int, int]]] = field(init=False)

    def __post_init__(self) -> None:
        self.by_id = {chunk.chunk_id: chunk for chunk in self.chunks}
        self.by_name = defaultdict(list)
        self.by_file = defaultdict(list)
        for chunk in self.chunks:
            self.by_name[chunk.qualified_name].append(chunk)
            self.by_file[chunk.file_path].append(chunk)
        # The whole line range of every definition, grouped under its parent, so a
        # skeleton's stubs can be matched to the bodies they stand for.
        children: dict[str, set[tuple[int, int]]] = defaultdict(set)
        for parts in self.by_name.values():
            first = parts[0]
            if first.kind not in ("function", "method", "class") or first.parent_name is None:
                continue
            start = min(part.start_line for part in parts)
            end = max(part.end_line for part in parts)
            children[first.parent_name].add((start, end))
        self._children = {parent: sorted(ranges) for parent, ranges in children.items()}

    def stub_ranges(self, chunk: Chunk) -> list[tuple[int, int]]:
        """The line ranges of the definitions a skeleton chunk shows as stubs, in order."""
        return [
            (start, end)
            for start, end in self._children.get(chunk.qualified_name, [])
            if chunk.start_line <= start <= chunk.end_line
        ]

    def resolve(self, ref: str) -> list[Chunk]:
        """A ``chunk_id`` resolves to that chunk; a qualified name to all its parts."""
        if ref in self.by_id:
            return [self.by_id[ref]]
        return list(self.by_name.get(ref, []))

    def has_name(self, name: str) -> bool:
        return name in self.by_name


def line_numbers(
    chunk: Chunk, file_lines: Sequence[str], stub_ranges: Sequence[tuple[int, int]] = ()
) -> list[int | None]:
    """The file line number of each line of ``chunk.source``, or None for a stub line.

    Function, method and doc chunks are their file lines ``start_line..end_line``. A
    skeleton's lines are matched to the file in order, as Stage 1.9's skeleton check
    does. Each stub line (``def ...: ...``) stands for the next definition in
    ``stub_ranges`` (``ChunkIndex.stub_ranges``), so matching resumes after that
    definition's last line; otherwise a blank line after a stub would be matched to a
    blank line inside the body it replaces. A one-line definition whose real line is
    the stub (``class Empty: ...``) keeps its number. A stub's decorator lines that are
    not in the file get None.
    """
    source_lines = chunk.source.splitlines(keepends=True)
    if chunk.kind not in ("class", "module"):
        return [chunk.start_line + offset for offset in range(len(source_lines))]
    window = list(file_lines[chunk.start_line - 1 : chunk.end_line])
    stubs = list(stub_ranges)
    numbers: list[int | None] = []
    cursor = 0
    for line in source_lines:
        if line.rstrip("\n").endswith(": ...") and stubs:
            start, end = stubs.pop(0)
            one_liner = start == end and window[start - chunk.start_line] == line
            numbers.append(start if one_liner else None)
            cursor = max(cursor, end - chunk.start_line + 1)
            continue
        try:
            index = window.index(line, cursor)
        except ValueError:
            numbers.append(None)  # a stub's decorator line
            continue
        numbers.append(chunk.start_line + index)
        cursor = index + 1
    return numbers


def shown_lines(
    chunk: Chunk, file_lines: Sequence[str], stub_ranges: Sequence[tuple[int, int]] = ()
) -> frozenset[int]:
    """The file line numbers that ``chunk`` shows verbatim (see ``line_numbers``)."""
    if chunk.kind not in ("class", "module"):
        return frozenset(range(chunk.start_line, chunk.end_line + 1))
    return frozenset(n for n in line_numbers(chunk, file_lines, stub_ranges) if n is not None)


FileLines = Callable[[str], Sequence[str]]


class _ShownLines:
    """Caches ``shown_lines`` per chunk; reads a file's lines only when needed."""

    def __init__(self, file_lines: FileLines, index: ChunkIndex) -> None:
        self._file_lines = file_lines
        self._index = index
        self._cache: dict[str, frozenset[int]] = {}

    def __call__(self, chunk: Chunk) -> frozenset[int]:
        if chunk.chunk_id not in self._cache:
            if chunk.kind in ("class", "module"):
                lines = shown_lines(
                    chunk, self._file_lines(chunk.file_path), self._index.stub_ranges(chunk)
                )
            else:
                lines = shown_lines(chunk, ())
            self._cache[chunk.chunk_id] = lines
        return self._cache[chunk.chunk_id]


def _inside(citation: Citation, chunk: GoldChunk | Chunk) -> bool:
    return (
        citation.file_path == chunk.file_path
        and chunk.start_line <= citation.start_line
        and citation.end_line <= chunk.end_line
    )


def _gold_chunk(chunk: Chunk) -> GoldChunk:
    return GoldChunk(
        chunk_id=chunk.chunk_id,
        file_path=chunk.file_path,
        start_line=chunk.start_line,
        end_line=chunk.end_line,
        source_kind=chunk.source_kind,
    )


def bare_name(ref: str) -> str | None:
    """The last name of a code reference, or None for a doc section."""
    if ref.startswith("docs/") or ".md#" in ref:
        return None
    qualified_name, _ = split_chunk_id(ref)
    return qualified_name.rsplit(".", 1)[-1].split("@", 1)[0]


def name_leak(question: EvalQuestion) -> bool:
    """Whether the question contains the bare name of one of its essential gold chunks."""
    for group in question.essential_groups:
        for ref in group.any_of:
            name = bare_name(ref)
            if not name or len(name) < MIN_LEAK_NAME_LENGTH:
                continue
            if name.startswith("__") and name.endswith("__"):
                continue
            if re.search(rf"(?<![\w.]){re.escape(name)}(?!\w)", question.question):
                return True
    return False


def _subject(groups: Sequence[ResolvedGroup], index: ChunkIndex) -> str | None:
    """The first essential chunk's module, or its file path for a doc section."""
    for group in groups:
        if group.role == "essential":
            chunk = index.by_id[group.chunks[0].chunk_id]
            return chunk.module or chunk.file_path
    return None


def _answer_source(groups: Sequence[ResolvedGroup]) -> str:
    kinds = {
        chunk.source_kind for group in groups if group.role == "essential" for chunk in group.chunks
    }
    return kinds.pop() if len(kinds) == 1 else "mixed"


def build_item(
    question: EvalQuestion, index: ChunkIndex, shown: _ShownLines, problems: list[str]
) -> EvalItem | None:
    """Build one item, appending any problem to ``problems`` (None if there is one)."""
    start = len(problems)
    for entity in question.entities:
        if not index.has_name(entity):
            problems.append(f"{question.id}: unknown entity {entity!r}")

    resolved: list[list[Chunk]] = []
    for group in question.gold:
        chunks: list[Chunk] = []
        for ref in group.any_of:
            found = index.resolve(ref)
            if not found:
                problems.append(f"{question.id}: unknown gold reference {ref!r}")
            chunks.extend(found)
        resolved.append(chunks)
    if len(problems) > start:
        return None

    citations = question.citations
    cited_by_group: list[list[Citation]] = [[] for _ in question.gold]
    for citation in citations:
        homes = [
            number
            for number, chunks in enumerate(resolved)
            if any(_inside(citation, chunk) for chunk in chunks)
        ]
        if not homes:
            problems.append(f"{question.id}: citation {citation} is not inside any gold chunk")
        for number in homes:
            cited_by_group[number].append(citation)

    groups: list[ResolvedGroup] = []
    for group, chunks, cited in zip(question.gold, resolved, cited_by_group, strict=True):
        equivalents: tuple[str, ...] = ()
        if group.role == "essential":
            if not cited:
                problems.append(
                    f"{question.id}: essential group {list(group.any_of)} is not cited "
                    "in the reference answer"
                )
            else:
                equivalents = _equivalents(chunks, cited, index, shown)
        groups.append(
            ResolvedGroup(
                role=group.role,
                any_of=group.any_of,
                chunks=tuple(_gold_chunk(chunk) for chunk in chunks),
                citations=tuple(cited),
                equivalents=equivalents,
            )
        )
    if len(problems) > start:
        return None

    return EvalItem.model_validate(
        {
            **question.model_dump(),
            "resolved_gold": [group.model_dump() for group in groups],
            "answer_source": _answer_source(groups) if question.answerable else None,
            "subject": _subject(groups, index),
            "name_leak": name_leak(question),
        }
    )


def _equivalents(
    chunks: Sequence[Chunk],
    citations: Sequence[Citation],
    index: ChunkIndex,
    shown: _ShownLines,
) -> tuple[str, ...]:
    """Chunks outside the group that show every line the group's citations name in their file."""
    own = {chunk.chunk_id for chunk in chunks}
    cited_lines: dict[str, set[int]] = defaultdict(set)
    for citation in citations:
        cited_lines[citation.file_path].update(range(citation.start_line, citation.end_line + 1))
    found = []
    for file_path, lines in sorted(cited_lines.items()):
        for chunk in index.by_file.get(file_path, []):
            if chunk.chunk_id in own:
                continue
            if not (chunk.start_line <= min(lines) and max(lines) <= chunk.end_line):
                continue
            if lines <= shown(chunk):
                found.append(chunk.chunk_id)
    return tuple(found)


def build_items(
    questions: Iterable[EvalQuestion],
    chunks: Sequence[Chunk],
    file_lines: FileLines,
) -> list[EvalItem]:
    """Build every item, or raise a :class:`BuildError` listing every problem.

    ``file_lines(path)`` gives a repo file's lines (only skeletons need it).
    """
    index = ChunkIndex(chunks)
    shown = _ShownLines(file_lines, index)
    problems: list[str] = []
    items = []
    for question in questions:
        item = build_item(question, index, shown, problems)
        if item is not None:
            items.append(item)
    if problems:
        raise BuildError(problems)
    return items


def build_dataset(paths: DatasetPaths, chunks: Sequence[Chunk], file_lines: FileLines) -> int:
    """Read the questions, build the items and write the items file. Returns the count.

    Raises DatasetError, writing nothing, if the version is frozen and the items would
    change."""
    from codegraph.evaluation.freeze import frozen_change

    items = build_items(read_questions(paths.questions), chunks, file_lines)
    if reason := frozen_change(paths.manifest, dump_items_jsonl(items)):
        raise DatasetError(reason)
    return write_items(paths.items, items)


def repo_file_lines(repo_root: Path) -> FileLines:
    """A ``file_lines`` that reads files from the repo checkout, each once."""
    cache: dict[str, list[str]] = {}

    def file_lines(path: str) -> list[str]:
        if path not in cache:
            cache[path] = split_lines((repo_root / path).read_bytes())
        return cache[path]

    return file_lines
