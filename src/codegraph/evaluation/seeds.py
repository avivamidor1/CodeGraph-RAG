"""Seed areas and seed selection for the candidate generator (Stage 2.4).

A **seed** is what the generator shows the model for one candidate question: a
primary chunk, plus a few context chunks that help it write a grounded question.

``lookup``
    A library definition (function, method, or a class with a docstring), plus a
    docs section that names it, if an area's docs have one.
``explanation``
    A docs section, plus the library definitions it names in backticks (the
    behaviour behind the prose) and a small example function it includes.
``test``
    A test function from FastAPI's own suite, plus the helpers it uses from the same
    file and the file's module chunk (which shows how its app and client are set up).

Seeds come from **areas** (``evals/<dataset>/areas.yaml``): the parts of the library a
developer asks about, each with its library files, docs pages and test files. The
order is fixed by a random seed and rotates across areas, so every area is covered
before any area gets a second seed. Chunks that are mostly ``Doc()`` parameter
descriptions, snapshot tests and trivial definitions are not used as seeds.
"""

import ast
import random
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from codegraph.evaluation.build import ChunkIndex
from codegraph.ingestion.chunk import Chunk
from codegraph.ingestion.files import matches_any

SeedKind = Literal["lookup", "explanation", "test"]
SEED_KINDS: tuple[SeedKind, ...] = ("lookup", "explanation", "test")

MIN_SEED_TOKENS = 50  # smaller definitions rarely hold a question worth asking
MIN_DOC_SECTION_TOKENS = 120
MAX_TEST_TOKENS = 1200
MAX_MODULE_CONTEXT_TOKENS = 1200
MAX_EXAMPLE_TOKENS = 600
MAX_LINKED_TOKENS = 1500  # one chunk at most; MAX_SEED_TOKENS bounds the total
MAX_SEED_TOKENS = 6000  # the primary chunk plus its context
MAX_LINKED_CODE = 3
MAX_EXAMPLES = 2
MAX_TEST_HELPERS = 3
DOC_HEAVY_COUNT = 3  # a chunk with this many Doc(...) calls is a parameter-docs signature
KEPT_DUNDERS = {"__init__", "__call__", "__post_init__"}

_BACKTICK_NAME = re.compile(r"`\.?([A-Za-z_][\w]*(?:\.[A-Za-z_]\w*)*)(?:\(\))?`")
_IDENTIFIER = re.compile(r"\b[A-Za-z_]\w*\b")


class AreaError(ValueError):
    """An areas file that cannot be read, or a pattern in it that matches nothing."""


class LibrarySelector(BaseModel):
    """Library files, optionally narrowed to definitions whose local name matches."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    names: tuple[str, ...] = ()


class SeedArea(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    name: str = Field(pattern=r"^[a-z][a-z0-9-]*$")
    description: str = Field(min_length=1)
    library: tuple[str | LibrarySelector, ...] = ()
    docs: tuple[str, ...] = ()
    tests: tuple[str, ...] = ()

    @property
    def selectors(self) -> tuple[LibrarySelector, ...]:
        return tuple(
            entry if isinstance(entry, LibrarySelector) else LibrarySelector(path=entry)
            for entry in self.library
        )


def load_areas(path: Path) -> list[SeedArea]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as err:
        raise AreaError(f"{path}: {err}") from err
    if not isinstance(data, list) or not data:
        raise AreaError(f"{path}: expected a non-empty list of areas")
    areas = []
    for index, entry in enumerate(data, start=1):
        try:
            areas.append(SeedArea.model_validate(entry))
        except ValidationError as err:
            raise AreaError(f"{path}: area #{index}: {err}") from err
    names = [area.name for area in areas]
    if len(set(names)) != len(names):
        raise AreaError(f"{path}: area names must be unique: {names}")
    return areas


@dataclass(frozen=True)
class Seed:
    kind: SeedKind
    area: str
    primary: str  # chunk_id of the chunk the question is about
    context: tuple[str, ...] = ()  # chunk_ids shown alongside it

    @property
    def chunk_ids(self) -> tuple[str, ...]:
        return (self.primary, *self.context)


def local_name(chunk: Chunk) -> str:
    """The definition's name inside its module: ``APIRouter.include_router``."""
    if chunk.module and chunk.qualified_name.startswith(chunk.module + "."):
        return chunk.qualified_name[len(chunk.module) + 1 :]
    return chunk.qualified_name


def bare(chunk: Chunk) -> str:
    return chunk.qualified_name.rsplit(".", 1)[-1].split("@", 1)[0]


def is_doc_heavy(chunk: Chunk) -> bool:
    """Mostly ``Annotated[..., Doc("...")]`` parameter descriptions, not behaviour."""
    return chunk.source.count("Doc(") >= DOC_HEAVY_COUNT


def public_api(chunks: Iterable[Chunk]) -> dict[str, str]:
    """Names re-exported by the library's packages, mapped to where they are defined.

    Read from the ``from .x import Y`` lines of each ``__init__`` module chunk, keeping
    only names defined in the repo (``fastapi.Request`` comes from Starlette).
    """
    chunks = list(chunks)
    known = {chunk.qualified_name for chunk in chunks}
    exported: dict[str, str] = {}
    for chunk in chunks:
        if chunk.kind != "module" or chunk.source_kind != "library":
            continue
        if not chunk.file_path.endswith("__init__.py") or (chunk.part or 1) > 1:
            continue
        if any(part.startswith("_") for part in chunk.qualified_name.split(".")):
            continue  # a private package such as fastapi._compat
        try:
            tree = ast.parse(chunk.source)
        except SyntaxError:
            continue
        for node in tree.body:
            if not isinstance(node, ast.ImportFrom) or node.level == 0:
                continue
            package = chunk.qualified_name.split(".")
            base = package[: len(package) - (node.level - 1)]
            if node.module:
                base = [*base, *node.module.split(".")]
            for alias in node.names:
                target = ".".join([*base, alias.name])
                if target in known:
                    exported.setdefault(alias.asname or alias.name, target)
    return dict(sorted(exported.items()))


class SeedPicker:
    """Builds the seeds for each kind from the chunks and the areas."""

    def __init__(self, chunks: Sequence[Chunk], areas: Sequence[SeedArea]) -> None:
        self.chunks = list(chunks)
        self.areas = list(areas)
        self.index = ChunkIndex(self.chunks)
        self.by_id = self.index.by_id
        self.order = {chunk.chunk_id: number for number, chunk in enumerate(self.chunks)}
        self.public = public_api(self.chunks)
        self._by_file: dict[str, list[Chunk]] = {}
        self._by_bare: dict[str, list[Chunk]] = {}
        for chunk in self.chunks:
            self._by_file.setdefault(chunk.file_path, []).append(chunk)
            if chunk.kind != "module" and chunk.kind != "doc_section":
                self._by_bare.setdefault(bare(chunk), []).append(chunk)
        self.library: dict[str, list[Chunk]] = {}
        self.docs: dict[str, list[Chunk]] = {}
        self.tests: dict[str, list[Chunk]] = {}
        problems: list[str] = []
        for area in self.areas:
            self.library[area.name] = self._select_library(area, problems)
            self.docs[area.name] = self._select_files(area, area.docs, "doc", problems)
            self.tests[area.name] = self._select_files(area, area.tests, "test", problems)
        if problems:
            raise AreaError("patterns that match nothing:\n" + "\n".join(problems))

    # --- Area membership ----------------------------------------------------------

    def _select_library(self, area: SeedArea, problems: list[str]) -> list[Chunk]:
        found: dict[str, Chunk] = {}
        for selector in area.selectors:
            in_files = [
                c
                for c in self.chunks
                if c.source_kind == "library"
                and c.kind != "module"
                and matches_any(c.file_path, [selector.path])
            ]
            if not in_files:
                problems.append(f"{area.name}: library {selector.path!r}")
                continue
            if not selector.names:
                found.update((c.chunk_id, c) for c in in_files)
                continue
            for pattern in selector.names:
                matched = [c for c in in_files if re.fullmatch(pattern, local_name(c))]
                if not matched:
                    problems.append(f"{area.name}: name {pattern!r} in {selector.path}")
                found.update((c.chunk_id, c) for c in matched)
        return sorted(found.values(), key=lambda c: self.order[c.chunk_id])

    def _select_files(
        self, area: SeedArea, globs: Sequence[str], kind: str, problems: list[str]
    ) -> list[Chunk]:
        found = []
        for glob in globs:
            matched = [c for c in self.chunks if matches_any(c.file_path, [glob])]
            if kind == "doc":
                matched = [c for c in matched if c.kind == "doc_section"]
            else:
                matched = [c for c in matched if c.source_kind == "test"]
            if not matched:
                problems.append(f"{area.name}: {kind}s {glob!r}")
            found.extend(matched)
        unique = {c.chunk_id: c for c in found}
        return sorted(unique.values(), key=lambda c: self.order[c.chunk_id])

    # --- Eligibility --------------------------------------------------------------

    def lookup_primaries(self, area: str) -> list[Chunk]:
        return [c for c in self.library[area] if _lookup_eligible(c)]

    def explanation_primaries(self, area: str) -> list[Chunk]:
        """Docs sections that name library code, then sections with only an example."""
        sections = [c for c in self.docs[area] if c.token_estimate >= MIN_DOC_SECTION_TOKENS]
        linked = [c for c in sections if self._linked_code(c, area)]
        examples_only = [c for c in sections if c not in linked and self._examples(c)]
        return linked + examples_only

    def test_primaries(self, area: str) -> list[Chunk]:
        return [c for c in self.tests[area] if _test_eligible(c)]

    # --- Context ------------------------------------------------------------------

    def _linked_code(self, section: Chunk, area: str) -> list[Chunk]:
        """Library definitions a docs section names in backticks, area files first."""
        in_area = {c.chunk_id for c in self.library[area]}
        linked: list[Chunk] = []
        for match in _BACKTICK_NAME.finditer(section.source):
            name = match.group(1).rsplit(".", 1)[-1]
            options = [
                c
                for c in self._by_bare.get(name, [])
                if c.source_kind == "library"
                and not _is_private(c)
                and not (c.kind == "class" and c.part is not None)  # a slice of stubs
                and c.token_estimate <= MAX_LINKED_TOKENS
                and not is_doc_heavy(c)  # a signature part of a split function
            ]
            if not options:
                continue
            area_options = [c for c in options if c.chunk_id in in_area]
            public = self.public.get(name)
            public_options = [c for c in options if c.qualified_name == public]
            for chunk in area_options or public_options:
                if chunk not in linked:
                    linked.append(chunk)
            if len(linked) >= MAX_LINKED_CODE:
                break
        return linked[:MAX_LINKED_CODE]

    def _examples(self, section: Chunk) -> list[Chunk]:
        for path in section.references:
            functions = [
                c
                for c in self._by_file.get(path, [])
                if c.kind in ("function", "class") and c.token_estimate <= MAX_EXAMPLE_TOKENS
            ]
            if functions:
                return functions[:MAX_EXAMPLES]
        return []

    def _related_docs(self, chunk: Chunk, area: str) -> list[Chunk]:
        names = []
        name = bare(chunk)
        if not name.startswith("_"):
            names.append(name)
        if chunk.parent_class:
            names.append(chunk.parent_class.rsplit(".", 1)[-1])
        names = [n for n in names if not n.startswith("_")]
        for section in self.docs[area]:
            mentioned = {
                m.group(1).rsplit(".", 1)[-1] for m in _BACKTICK_NAME.finditer(section.source)
            }
            if any(n in mentioned for n in names):
                return [section]
        return []

    def _test_helpers(self, test: Chunk) -> list[Chunk]:
        used = set(_IDENTIFIER.findall(test.source))
        helpers = [
            c
            for c in self._by_file.get(test.file_path, [])
            if c.chunk_id != test.chunk_id
            and c.kind in ("function", "class")
            and c.parent_name == c.module  # module level; nested ones are in their test
            and not bare(c).startswith("test")
            and bare(c) in used
        ]
        modules = [
            c
            for c in self._by_file.get(test.file_path, [])
            if c.kind == "module"
            and c.part is None
            and c.token_estimate <= MAX_MODULE_CONTEXT_TOKENS
        ]
        return modules + helpers[:MAX_TEST_HELPERS]

    def seed_for(self, kind: SeedKind, area: str, primary: Chunk) -> Seed:
        if kind == "lookup":
            context = self._related_docs(primary, area)
        elif kind == "explanation":
            context = self._linked_code(primary, area) + self._examples(primary)
        else:
            context = self._test_helpers(primary)
        kept: list[str] = []
        budget = MAX_SEED_TOKENS - primary.token_estimate
        for chunk in context:
            if chunk.chunk_id != primary.chunk_id and chunk.token_estimate <= budget:
                kept.append(chunk.chunk_id)
                budget -= chunk.token_estimate
        return Seed(kind=kind, area=area, primary=primary.chunk_id, context=tuple(kept))

    # --- Order --------------------------------------------------------------------

    def primaries(self, kind: SeedKind, area: str) -> list[Chunk]:
        if kind == "lookup":
            return self.lookup_primaries(area)
        if kind == "explanation":
            return self.explanation_primaries(area)
        return self.test_primaries(area)

    def iter_seeds(
        self,
        kind: SeedKind,
        *,
        seed: int,
        exclude: Iterable[str] = (),
        areas: Sequence[str] | None = None,
    ) -> Iterator[Seed]:
        """Seeds in a fixed order: areas shuffled, each area's chunks shuffled, then
        taken round-robin. Chunk IDs in ``exclude`` (already used) are skipped."""
        names = [a.name for a in self.areas if areas is None or a.name in areas]
        unknown = set(areas or ()) - {a.name for a in self.areas}
        if unknown:
            raise AreaError(f"unknown area(s): {sorted(unknown)}")
        random.Random(f"{seed}:{kind}").shuffle(names)
        queues: dict[str, list[Chunk]] = {}
        for name in names:
            rng = random.Random(f"{seed}:{kind}:{name}")
            if kind == "explanation":
                # Sections that name library code come first, each group shuffled.
                linked = [c for c in self.explanation_primaries(name) if self._linked_code(c, name)]
                rest = [c for c in self.explanation_primaries(name) if c not in linked]
                rng.shuffle(linked)
                rng.shuffle(rest)
                queues[name] = linked + rest
            else:
                queue = list(self.primaries(kind, name))
                rng.shuffle(queue)
                queues[name] = queue
        seen = set(exclude)
        while any(queues.values()):
            for name in names:
                queue = queues[name]
                while queue:
                    chunk = queue.pop(0)
                    if chunk.chunk_id in seen:
                        continue
                    seen.add(chunk.chunk_id)
                    yield self.seed_for(kind, name, chunk)
                    break

    def area_summary(self) -> list[dict[str, int | str]]:
        rows = []
        for area in self.areas:
            rows.append(
                {
                    "area": area.name,
                    "library": len(self.library[area.name]),
                    "docs": len(self.docs[area.name]),
                    "tests": len(self.tests[area.name]),
                    "lookup": len(self.lookup_primaries(area.name)),
                    "explanation": len(self.explanation_primaries(area.name)),
                    "test": len(self.test_primaries(area.name)),
                }
            )
        return rows


def _is_private(chunk: Chunk) -> bool:
    """Any part of the local name is private (``_UjsonModule.dumps``); dunders are not."""
    return any(
        part.startswith("_") and not (part.startswith("__") and part.endswith("__"))
        for part in local_name(chunk).split(".")
    )


def _lookup_eligible(chunk: Chunk) -> bool:
    if chunk.kind not in ("function", "method", "class") or is_doc_heavy(chunk):
        return False
    if chunk.token_estimate < MIN_SEED_TOKENS:
        return False
    name = bare(chunk)
    if name.startswith("__") and name.endswith("__") and name not in KEPT_DUNDERS:
        return False
    if chunk.kind == "class":
        return bool(chunk.docstring) and chunk.part is None
    return True


def _test_eligible(chunk: Chunk) -> bool:
    name = bare(chunk)
    return (
        chunk.kind in ("function", "method")
        and name.startswith("test")
        and "openapi" not in name
        and chunk.part is None
        and MIN_SEED_TOKENS <= chunk.token_estimate <= MAX_TEST_TOKENS
        and not is_doc_heavy(chunk)
    )
