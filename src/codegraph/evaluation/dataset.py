"""The evaluation question schema and its file formats.

The rules follow the labeling guide in ``evals/README.md``:

``questions.yaml``
    The hand-edited source: a YAML list of :class:`EvalQuestion`. It holds no YAML
    comments, because writing it back (the split command, Stage 2.8) drops them;
    anything worth saying goes in a question's ``notes``.

``v1.jsonl``
    The built file: one :class:`EvalItem` per line, the question plus the fields
    derived from the chunks file (``uv run codegraph eval build``). Later stages, CI
    and the Langfuse upload read this file.

A gold reference is a chunk's ``qualified_name`` (any part of a split definition
matches), a ``chunk_id`` with ``#partN`` (only that part matches), or a doc
section's ID (``docs/en/docs/tutorial/body.md#request-body``).
"""

import os
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from codegraph.ingestion.files import SourceKind

# v1's categories, then the verified set's (Fix 1: ``codegraph.evaluation.verified``)
Category = Literal[
    "lookup",
    "explanation",
    "structural",
    "multi_hop",
    "end_to_end_flow",
    "cross_file_flow",
    "error_handling",
]
Route = Literal["lookup", "structural", "both"]
Role = Literal["essential", "supporting"]
Split = Literal["dev", "test"]
Provenance = Literal["hand", "llm", "external"]  # external: a verified set written elsewhere
AnswerSource = Literal["library", "test", "example", "doc", "mixed"]

CATEGORIES: tuple[Category, ...] = ("lookup", "explanation", "structural", "multi_hop")  # v1's
DEFAULT_ROUTE: dict[Category, Route] = {
    "lookup": "lookup",
    "explanation": "lookup",
    "structural": "structural",
    "multi_hop": "both",
    # The verified set's categories, routed by the work they name (Fix 1, D7).
    "end_to_end_flow": "both",
    "cross_file_flow": "both",
    "error_handling": "lookup",
}

_ID_RE = re.compile(r"(lookup|explanation|structural|multi_hop)-(\d{3})\Z")
_EXTERNAL_ID_RE = re.compile(r"[A-Z]+\d{2,}\Z")  # an external set keeps its own ids ("F01")
# A citation: a repo-relative .py or .md path, a colon, and a line or a line range.
_CITATION_RE = re.compile(r"(?<![\w./-])([\w.-][\w./-]*\.(?:py|md)):(\d+)(?:-(\d+))?(?!\d)")


class DatasetError(ValueError):
    """A questions or items file that cannot be read or breaks a dataset rule."""


class Citation(BaseModel):
    """A ``path:start-end`` (or ``path:line``) citation in a reference answer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    file_path: str
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)

    @model_validator(mode="after")
    def _check_range(self) -> Self:
        if self.end_line < self.start_line:
            raise ValueError(f"citation {self} ends before it starts")
        return self

    def __str__(self) -> str:
        if self.start_line == self.end_line:
            return f"{self.file_path}:{self.start_line}"
        return f"{self.file_path}:{self.start_line}-{self.end_line}"


def parse_citations(text: str) -> list[Citation]:
    """Every ``path:start-end`` citation in ``text``, in order.

    Raises ``ValueError`` for a range that ends before it starts.
    """
    citations = []
    for path, start, end in _CITATION_RE.findall(text):
        citations.append(
            Citation(file_path=path, start_line=int(start), end_line=int(end or start))
        )
    return citations


def _check_ref(ref: str) -> str:
    if not ref or ref != ref.strip() or any(ch.isspace() for ch in ref):
        raise ValueError(f"a gold reference or entity must be a name without spaces: {ref!r}")
    return ref


class GoldGroup(BaseModel):
    """One piece of evidence the answer needs; finding any chunk in ``any_of`` finds it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: Role
    any_of: tuple[str, ...] = Field(min_length=1)

    @field_validator("any_of")
    @classmethod
    def _check_refs(cls, refs: tuple[str, ...]) -> tuple[str, ...]:
        for ref in refs:
            _check_ref(ref)
        if len(set(refs)) != len(refs):
            raise ValueError(f"a chunk is listed twice in one group: {list(refs)}")
        return refs


class EvalQuestion(BaseModel):
    """One question as written and reviewed, following ``evals/README.md``."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    id: str
    question: str = Field(min_length=1)
    category: Category
    gold_route: Route
    answerable: bool = True
    about_tests: bool = False
    entities: tuple[str, ...] = ()
    gold: tuple[GoldGroup, ...] = ()
    reference_answer: str = Field(min_length=1)
    provenance: Provenance
    generator_model: str | None = None
    verified_by: str | None = None
    split: Split | None = None
    notes: str = ""

    @field_validator("entities")
    @classmethod
    def _check_entities(cls, entities: tuple[str, ...]) -> tuple[str, ...]:
        for entity in entities:
            _check_ref(entity)
        if len(set(entities)) != len(entities):
            raise ValueError(f"an entity is listed twice: {list(entities)}")
        return entities

    @model_validator(mode="after")
    def _check_rules(self) -> Self:
        if self.provenance == "external":
            if _EXTERNAL_ID_RE.match(self.id) is None:
                raise ValueError(f"id {self.id!r} of an external set must look like 'F01'")
        else:
            match = _ID_RE.match(self.id)
            if match is None:
                raise ValueError(f"id {self.id!r} must look like 'lookup-001'")
            if match.group(1) != self.category:
                raise ValueError(f"id {self.id!r} does not match category {self.category!r}")

        citations = parse_citations(self.reference_answer)
        if self.answerable:
            if not self.essential_groups:
                raise ValueError(f"{self.id}: an answerable question needs an essential group")
        else:
            if self.gold:
                raise ValueError(f"{self.id}: an unanswerable question has no gold")
            if citations:
                raise ValueError(f"{self.id}: an unanswerable question cites nothing")

        refs = [ref for group in self.gold for ref in group.any_of]
        repeated = sorted({ref for ref in refs if refs.count(ref) > 1})
        if repeated:
            raise ValueError(f"{self.id}: a chunk is in more than one gold group: {repeated}")

        if (self.provenance == "llm") != (self.generator_model is not None):
            raise ValueError(f"{self.id}: generator_model is set exactly when provenance is llm")

        if self.gold_route != DEFAULT_ROUTE[self.category] and not self.notes:
            raise ValueError(
                f"{self.id}: route {self.gold_route!r} differs from the {self.category} "
                f"default {DEFAULT_ROUTE[self.category]!r}; say why in notes"
            )
        return self

    @property
    def essential_groups(self) -> tuple[GoldGroup, ...]:
        return tuple(group for group in self.gold if group.role == "essential")

    @property
    def citations(self) -> list[Citation]:
        return parse_citations(self.reference_answer)


# --- The built item ---------------------------------------------------------------


class GoldChunk(BaseModel):
    """A chunk a gold reference resolved to in the chunks file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    chunk_id: str
    file_path: str
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    source_kind: SourceKind


class ResolvedGroup(BaseModel):
    """A gold group with what the build step derived for it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: Role
    any_of: tuple[str, ...]
    chunks: tuple[GoldChunk, ...] = Field(min_length=1)  # what ``any_of`` resolved to
    citations: tuple[Citation, ...] = ()  # the reference answer's citations into this group
    equivalents: tuple[str, ...] = ()  # other chunk IDs that show every cited line

    @property
    def match_ids(self) -> frozenset[str]:
        """Every ``chunk_id`` that counts as finding this group."""
        return frozenset(chunk.chunk_id for chunk in self.chunks) | frozenset(self.equivalents)


class EvalItem(EvalQuestion):
    """A question plus the fields derived from the chunks file; one line of ``v1.jsonl``."""

    resolved_gold: tuple[ResolvedGroup, ...] = ()
    answer_source: AnswerSource | None = None  # where the essential evidence lives
    subject: str | None = None  # the main library module or doc page, for coverage
    name_leak: bool = False  # the question contains the bare name of its own gold

    @model_validator(mode="after")
    def _check_resolved(self) -> Self:
        if [(g.role, g.any_of) for g in self.resolved_gold] != [
            (g.role, g.any_of) for g in self.gold
        ]:
            raise ValueError(f"{self.id}: resolved_gold must follow gold group by group")
        if self.answerable != (self.answer_source is not None):
            raise ValueError(f"{self.id}: answer_source is set exactly when answerable")
        return self

    def question_only(self) -> EvalQuestion:
        return EvalQuestion.model_validate(self.model_dump(include=set(EvalQuestion.model_fields)))


# --- Dataset-level rules -----------------------------------------------------------


def check_unique_ids(questions: Iterable[EvalQuestion]) -> None:
    seen: set[str] = set()
    for question in questions:
        if question.id in seen:
            raise DatasetError(f"duplicate question id {question.id!r}")
        seen.add(question.id)


# --- YAML: the hand-edited questions file -----------------------------------------


class _Dumper(yaml.SafeDumper):
    """Keeps field order, writes multi-line text as literal blocks, and indents lists."""

    def increase_indent(self, flow: bool = False, indentless: bool = False) -> None:
        super().increase_indent(flow, False)


def _represent_str(dumper: yaml.SafeDumper, value: str) -> yaml.ScalarNode:
    style = "|" if "\n" in value else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_Dumper.add_representer(str, _represent_str)


def dump_yaml(data: object) -> str:
    """YAML in the dataset's house style: field order kept, multi-line text as blocks."""
    return yaml.dump(data, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=100)


def dump_questions_yaml(questions: Iterable[EvalQuestion]) -> str:
    """The questions as YAML, every field in schema order."""
    return dump_yaml(
        [
            question.model_dump(mode="json", include=set(EvalQuestion.model_fields))
            for question in questions
        ]
    )


def write_questions(path: Path, questions: Iterable[EvalQuestion]) -> int:
    """Write a questions file. Checks ids are unique first. Returns the count."""
    questions = list(questions)
    check_unique_ids(questions)
    atomic_write(path, dump_questions_yaml(questions))
    return len(questions)


def parse_questions_yaml(text: str, source: str = "<questions>") -> list[EvalQuestion]:
    """Parse and validate a questions file's text. Errors name the question."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as err:
        raise DatasetError(f"{source}: not valid YAML: {err}") from err
    if data is None:
        return []
    if not isinstance(data, list):
        raise DatasetError(f"{source}: the top level must be a list of questions")
    questions = []
    for index, entry in enumerate(data, start=1):
        label = entry.get("id", f"#{index}") if isinstance(entry, dict) else f"#{index}"
        try:
            questions.append(EvalQuestion.model_validate(entry))
        except ValidationError as err:
            raise DatasetError(f"{source}: question {label}: {err}") from err
    check_unique_ids(questions)
    return questions


def read_questions(path: Path) -> list[EvalQuestion]:
    return parse_questions_yaml(path.read_text(encoding="utf-8"), source=str(path))


# --- JSON Lines: the built items file ---------------------------------------------


def dump_items_jsonl(items: Iterable[EvalItem]) -> str:
    """Built items as JSON Lines text, one item per line, in the order given."""
    return "".join(item.model_dump_json() + "\n" for item in items)


def write_items(path: Path, items: Iterable[EvalItem]) -> int:
    """Write built items as JSON Lines, in the order given. Returns the count."""
    items = list(items)
    check_unique_ids(items)
    atomic_write(path, dump_items_jsonl(items))
    return len(items)


def iter_items(path: Path) -> Iterator[EvalItem]:
    """Read built items back, validating each one; errors name the line."""
    with path.open(encoding="utf-8") as lines:
        for number, line in enumerate(lines, start=1):
            if not line.strip():
                continue
            try:
                yield EvalItem.model_validate_json(line)
            except ValidationError as err:
                raise DatasetError(f"{path}:{number}: invalid item: {err}") from err


def read_items(path: Path) -> list[EvalItem]:
    items = list(iter_items(path))
    check_unique_ids(items)
    return items


def atomic_write(path: Path, text: str) -> None:
    """Write to a temporary file, then rename it, so a failed run leaves no half file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)
