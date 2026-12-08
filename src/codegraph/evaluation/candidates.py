"""LLM-written candidate questions and their review files (Stage 2.4 and 2.6).

``CandidateDraft`` is the structured output the model returns for one seed.
``EvalCandidate`` wraps a draft with where it came from and what happened to it, and
is what ``candidates/<kind>.yaml`` holds. Every candidate stays in its file, whatever
its status, so the acceptance rate can be reported honestly:

``pending``   the draft passed every check and waits for review (2.6)
``invalid``   problems remained after the repair turn; review may still fix it
``unusable``  the model judged the seed unable to support a real developer question
``accepted``  reviewed and copied into ``questions.yaml`` as ``accepted_as``
``rejected``  reviewed and dropped, with the reason in ``review_note``
"""

import re
from collections.abc import Iterable
from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from codegraph.evaluation.dataset import (
    DEFAULT_ROUTE,
    DatasetError,
    EvalQuestion,
    atomic_write,
    dump_yaml,
)
from codegraph.evaluation.seeds import SeedKind

CandidateStatus = Literal["pending", "invalid", "unusable", "accepted", "rejected"]
_CANDIDATE_ID = re.compile(r"(lookup|explanation|test)-g(\d{3})\Z")


class DraftGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["essential", "supporting"] = Field(
        description="essential: the answer is incomplete without it. supporting: helps, not needed."
    )
    any_of: list[str] = Field(
        description="Chunk ids from the user message that hold the same evidence; any one counts."
    )


class CandidateDraft(BaseModel):
    """What the model returns for one seed (the structured output schema)."""

    model_config = ConfigDict(extra="forbid")

    usable: bool = Field(
        description="False when the seed cannot support a question a developer would ask."
    )
    skip_reason: str = Field(description="Why the seed is unusable; empty when usable.")
    question: str = Field(description="The question, in a developer's own words.")
    category: Literal["lookup", "explanation"]
    about_tests: bool = Field(description="True when the question asks about FastAPI's own tests.")
    entities: list[str] = Field(
        description="Fully qualified names of repo symbols the question names; may be empty."
    )
    gold: list[DraftGroup]
    reference_answer: str = Field(
        description="2-6 sentences; every claim cited as path:start-end inside a gold chunk."
    )
    notes: str = Field(description="One or two sentences on why a developer would ask this.")


class EvalCandidate(BaseModel):
    """One generated candidate and its history."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    kind: SeedKind
    area: str
    status: CandidateStatus
    seed_chunks: tuple[str, ...] = Field(min_length=1)  # the primary chunk first
    generator_model: str
    effort: str
    attempts: int = Field(ge=0)
    problems: tuple[str, ...] = ()
    flags: tuple[str, ...] = ()
    draft: CandidateDraft | None = None
    review_note: str = ""
    accepted_as: str | None = None
    trace_id: str | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        match = _CANDIDATE_ID.match(self.id)
        if match is None or match.group(1) != self.kind:
            raise ValueError(f"candidate id {self.id!r} must look like '{self.kind}-g001'")
        if (self.status == "accepted") != (self.accepted_as is not None):
            raise ValueError(f"{self.id}: accepted_as is set exactly when accepted")
        if self.status == "rejected" and not self.review_note:
            raise ValueError(f"{self.id}: a rejected candidate needs a review_note")
        if self.status == "pending" and (self.problems or self.draft is None):
            raise ValueError(f"{self.id}: a pending candidate has a draft and no problems")
        return self

    @property
    def primary(self) -> str:
        return self.seed_chunks[0]

    @property
    def number(self) -> int:
        match = _CANDIDATE_ID.match(self.id)
        assert match is not None
        return int(match.group(2))


def draft_to_question(
    draft: CandidateDraft, question_id: str, generator_model: str, *, verified_by: str | None = None
) -> EvalQuestion:
    """The draft as an evaluation question (raises ``ValidationError`` if it breaks a rule)."""
    return EvalQuestion.model_validate(
        {
            "id": question_id,
            "question": draft.question,
            "category": draft.category,
            "gold_route": DEFAULT_ROUTE[draft.category],
            "answerable": True,
            "about_tests": draft.about_tests,
            "entities": draft.entities,
            "gold": [group.model_dump() for group in draft.gold],
            "reference_answer": draft.reference_answer,
            "provenance": "llm",
            "generator_model": generator_model,
            "verified_by": verified_by,
            "notes": draft.notes,
        }
    )


def candidates_path(root: Path, kind: SeedKind) -> Path:
    return root / "candidates" / f"{kind}.yaml"


def read_candidates(path: Path) -> list[EvalCandidate]:
    if not path.exists():
        return []
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as err:
        raise DatasetError(f"{path}: not valid YAML: {err}") from err
    if data is None:
        return []
    if not isinstance(data, list):
        raise DatasetError(f"{path}: the top level must be a list of candidates")
    candidates = []
    for index, entry in enumerate(data, start=1):
        label = entry.get("id", f"#{index}") if isinstance(entry, dict) else f"#{index}"
        try:
            candidates.append(EvalCandidate.model_validate(entry))
        except ValidationError as err:
            raise DatasetError(f"{path}: candidate {label}: {err}") from err
    ids = [c.id for c in candidates]
    if len(set(ids)) != len(ids):
        raise DatasetError(f"{path}: duplicate candidate ids")
    return candidates


def write_candidates(path: Path, candidates: Iterable[EvalCandidate]) -> int:
    candidates = list(candidates)
    atomic_write(path, dump_yaml([c.model_dump(mode="json") for c in candidates]))
    return len(candidates)


def next_candidate_id(kind: SeedKind, existing: Iterable[EvalCandidate]) -> str:
    numbers = [c.number for c in existing if c.kind == kind]
    return f"{kind}-g{max(numbers, default=0) + 1:03d}"
