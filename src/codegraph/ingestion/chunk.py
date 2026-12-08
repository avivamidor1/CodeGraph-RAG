"""The chunk schema, the ID rules and the JSON Lines format.

Two names identify a chunk:

``qualified_name``
    Names the definition or doc section. It follows Python's own ``__qualname__``
    rules under the module path (``fastapi.routing.APIRouter.add_api_route``); a
    definition inside a function goes under ``<locals>``
    (``fastapi.routing.get_request_handler.<locals>.app``); a name defined twice in
    one scope gets ``@2``, ``@3`` in source order. A doc section is its file path
    plus the section's anchor (``docs/en/docs/tutorial/body.md#request-body``).
    Every part of a split definition shares it. Gold answers (Stage 2) and the code
    graph (Stage 4) refer to it.

``chunk_id``
    Unique per chunk: the qualified name, plus ``#part2`` for the parts of a split
    definition. Qdrant stores it (Stage 3).

Line numbers are 1-based and inclusive, and a decorated definition starts at its
first decorator.
"""

import hashlib
import math
import os
import re
import unicodedata
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from codegraph.ingestion.files import Language, SourceKind

ChunkKind = Literal["module", "class", "function", "method", "doc_section"]
ScopeKind = Literal["module", "class", "function", "method"]

CHARS_PER_TOKEN = 4  # rough estimate, so no tokenizer download is needed
LOCALS = "<locals>"
_PART_RE = re.compile(r"#part(\d+)\Z")
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")


# --- ID rules -------------------------------------------------------------------


def child_qualified_name(parent: str, parent_kind: ScopeKind, name: str) -> str:
    """The qualified name of ``name`` defined directly inside ``parent``.

    Like Python's ``__qualname__``: inside a function or method the child goes
    under ``<locals>``; inside a module or class it does not.
    """
    if not name:
        raise ValueError("a definition needs a name")
    if parent_kind in ("function", "method"):
        return f"{parent}.{LOCALS}.{name}"
    return f"{parent}.{name}"


class NameDeduper:
    """Gives each name in one scope a unique form: ``x``, then ``x@2``, ``x@3``.

    Use one per scope (module body, class body, function body), and call
    ``assign`` in source order, so the suffixes stay stable while the file's
    definitions keep their order.
    """

    def __init__(self) -> None:
        self._seen: dict[str, int] = {}

    def assign(self, name: str) -> str:
        count = self._seen.get(name, 0) + 1
        self._seen[name] = count
        return name if count == 1 else f"{name}@{count}"


def make_chunk_id(qualified_name: str, part: int | None = None) -> str:
    """``qualified_name`` for a whole chunk, ``qualified_name#partN`` for a part."""
    if part is None:
        return qualified_name
    if part < 1:
        raise ValueError("parts are numbered from 1")
    return f"{qualified_name}#part{part}"


def split_chunk_id(chunk_id: str) -> tuple[str, int | None]:
    """The inverse of ``make_chunk_id``: ``(qualified_name, part)``."""
    match = _PART_RE.search(chunk_id)
    if match is None:
        return chunk_id, None
    return chunk_id[: match.start()], int(match.group(1))


def slugify(heading: str) -> str:
    """A heading's anchor, the way MkDocs (Python-Markdown's toc) makes one.

    ``"Create your data model"`` -> ``"create-your-data-model"``. Used when a
    heading has no explicit ``{ #anchor }``.
    """
    text = unicodedata.normalize("NFKD", heading).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^\w\s-]", "", text).strip().lower()
    return re.sub(r"[-\s]+", "-", text)


def doc_qualified_name(file_path: str, anchor: str) -> str:
    """``docs/en/docs/tutorial/body.md`` + ``request-body`` -> ``...body.md#request-body``.

    A section before the first heading (or a page with none) uses the bare path.
    """
    return f"{file_path}#{anchor}" if anchor else file_path


def content_hash(source: str) -> str:
    """SHA-256 of the chunk's source, used to detect changed chunks (Stage 9)."""
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN)


# --- The schema -----------------------------------------------------------------


class Chunk(BaseModel):
    """One indexed unit: a definition, a part of one, a module or a doc section."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # Identity
    chunk_id: str
    qualified_name: str
    kind: ChunkKind
    part: int | None = Field(default=None, ge=1)  # 1-based, set only on split chunks
    part_count: int | None = Field(default=None, ge=2)

    # Where it comes from
    repo: str
    commit: str
    file_path: str  # relative to the repo root, "/" separators
    start_line: int = Field(ge=1)  # 1-based, inclusive
    end_line: int = Field(ge=1)  # 1-based, inclusive
    language: Language
    source_kind: SourceKind

    # Structure
    module: str | None = None  # dotted module name, None for docs
    parent_name: str | None = None  # qualified name of the enclosing module, class or function
    parent_class: str | None = None  # qualified name of the class a method belongs to

    # Code metadata (empty for docs)
    signature: str | None = None
    short_signature: str | None = None  # parameter names only, used in the header
    decorators: list[str] = Field(default_factory=list)
    docstring: str | None = None
    is_async: bool = False
    is_test: bool = False
    is_private: bool = False

    # Doc metadata (empty for code)
    heading_path: list[str] = Field(default_factory=list)
    references: list[str] = Field(default_factory=list)  # repo paths a doc section includes

    # Content
    source: str  # the text that gets indexed (a skeleton for classes)
    header: str = ""  # the context header, rendered in 1.7 and kept apart from source
    content_hash: str  # derived from source when not given
    token_estimate: int  # derived from source when not given

    @property
    def location(self) -> str:
        """The citation form, ``fastapi/routing.py:2413-2470``."""
        if self.start_line == self.end_line:
            return f"{self.file_path}:{self.start_line}"
        return f"{self.file_path}:{self.start_line}-{self.end_line}"

    @property
    def is_part(self) -> bool:
        return self.part is not None

    def with_header(self, header: str) -> Self:
        """A copy with the context header set (the header does not affect the hash)."""
        return self.model_copy(update={"header": header})

    @model_validator(mode="before")
    @classmethod
    def _derive_from_source(cls, data: Any) -> Any:
        if isinstance(data, dict) and isinstance(data.get("source"), str):
            data = dict(data)
            data.setdefault("content_hash", content_hash(data["source"]))
            data.setdefault("token_estimate", estimate_tokens(data["source"]))
        return data

    @model_validator(mode="after")
    def _check_consistency(self) -> Self:
        if self.end_line < self.start_line:
            raise ValueError(f"end_line {self.end_line} is before start_line {self.start_line}")
        if (self.part is None) != (self.part_count is None):
            raise ValueError("part and part_count must be set together")
        if self.part is not None and self.part_count is not None and self.part > self.part_count:
            raise ValueError(f"part {self.part} is past part_count {self.part_count}")
        if self.chunk_id != make_chunk_id(self.qualified_name, self.part):
            raise ValueError(
                f"chunk_id {self.chunk_id!r} does not follow the ID rules; expected "
                f"{make_chunk_id(self.qualified_name, self.part)!r}"
            )
        if self.content_hash != content_hash(self.source):
            raise ValueError("content_hash does not match source")
        if not _SHA256_RE.match(self.content_hash):
            raise ValueError("content_hash must be a lowercase SHA-256 hex digest")
        if self.token_estimate != estimate_tokens(self.source):
            raise ValueError("token_estimate does not match source")
        self._check_kind()
        return self

    def _check_kind(self) -> None:
        is_doc = self.kind == "doc_section"
        if is_doc != (self.language == "markdown"):
            raise ValueError("doc_section chunks are markdown, and markdown is only doc_section")
        if is_doc:
            if (
                self.module is not None
                or self.signature is not None
                or self.short_signature is not None
                or self.decorators
            ):
                raise ValueError("doc sections have no module, signature or decorators")
            return
        if self.heading_path or self.references:
            raise ValueError("heading_path and references are only for doc sections")
        if self.module is None:
            raise ValueError("code chunks need a module")
        if self.kind == "module":
            if self.qualified_name != self.module or self.parent_name is not None:
                raise ValueError("a module chunk is named after its module and has no parent")
            return
        if self.parent_name is None:
            raise ValueError(f"a {self.kind} chunk needs a parent_name")
        if not self.qualified_name.startswith(f"{self.module}."):
            raise ValueError(f"{self.qualified_name!r} is not inside module {self.module!r}")
        if self.kind == "method" and self.parent_class is None:
            raise ValueError("a method chunk needs a parent_class")


# --- JSON Lines -----------------------------------------------------------------


def write_chunks(path: Path, chunks: Iterable[Chunk]) -> int:
    """Write chunks as JSON Lines, one per line, in the order given.

    Writes to a temporary file first and renames it, so a failed run never leaves
    a half-written file behind. Returns the number of chunks written.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    count = 0
    with tmp.open("w", encoding="utf-8", newline="\n") as out:
        for chunk in chunks:
            out.write(chunk.model_dump_json())
            out.write("\n")
            count += 1
    os.replace(tmp, path)
    return count


def iter_chunks(path: Path) -> Iterator[Chunk]:
    """Read chunks back from a JSON Lines file, validating each one."""
    with path.open(encoding="utf-8") as lines:
        for number, line in enumerate(lines, start=1):
            if not line.strip():
                continue
            try:
                yield Chunk.model_validate_json(line)
            except ValueError as err:
                raise ValueError(f"{path}:{number}: invalid chunk: {err}") from err


def read_chunks(path: Path) -> list[Chunk]:
    return list(iter_chunks(path))
