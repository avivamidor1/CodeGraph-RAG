"""Labeled sets for the context grader and the grounding check (Stage 6.2).

Three files in ``<dataset>/decider/``, all fixed before any decider runs:

- ``contexts-unanswerable-v1.json``: configuration C's ranking for the unanswerable questions,
  which Stage 3's run files leave out (they score answerable questions only). Fetched once
  (``codegraph eval decider-sets --fetch``) and committed, so nothing below needs a service.
- ``grader-labels-v1.yaml``: C's top 5 per question, each chunk labeled ``relevant``,
  ``partial`` or ``irrelevant``. Gold chunks (essential or supporting, with their equivalents)
  are ``relevant`` by rule (``by: gold``); the rest are labeled by hand with a reason.
- ``sufficiency-v1.yaml``: context sets of 10 chunks derived from gold. ``retrieved`` is C's
  top 10, sufficient exactly when it holds every essential group. ``removed`` (only when the
  top 10 holds some essential group) drops the matches of the best-ranked essential group
  found, and every chunk hand-labeled ``relevant`` (it may hold the same evidence), then
  backfills from ranks 11-20, so the set keeps its size and is insufficient by construction.
  Unanswerable questions get ``retrieved`` only, insufficient. An insufficient set that still
  holds a hand-``relevant`` chunk is flagged (``hand_relevant``): the missing evidence may be
  there in another form, so results are reported with and without those sets.
- ``grounding-v1.yaml``: one hand-written variant per answerable question's reference answer,
  with one claim made false: a span of the answer and the text that replaces it. The sentence
  holding the changed text is the one the grounding check should flag.

What "relevant" means here: the chunk holds evidence for a claim the reference answer makes
(the same evidence as a gold group counts, such as a near-identical test). ``partial``: the
same mechanism or subject, useful background, but no claim of the answer rests on it.
``irrelevant``: no help in answering.
"""

import json
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from codegraph.evaluation.build import DatasetPaths
from codegraph.evaluation.dataset import DatasetError, EvalItem, Split, atomic_write

SETS_VERSION = "v1"
GRADER_DEPTH = 5  # C's top 5 per question are labeled
CONTEXT_SIZE = 10  # a sufficiency set holds 10 chunks
RUN_CONFIG = "c-rerank50"  # Stage 3's default configuration, whose run files give the rankings

Relevance = Literal["relevant", "partial", "irrelevant"]
LabelSource = Literal["gold", "hand"]
SetKind = Literal["retrieved", "removed"]
FalseClaim = Literal["wrong_value", "wrong_name", "wrong_behavior"]


def decider_dir(paths: DatasetPaths) -> Path:
    return paths.root / "decider"


def unanswerable_contexts_path(paths: DatasetPaths) -> Path:
    return decider_dir(paths) / f"contexts-unanswerable-{SETS_VERSION}.json"


def grader_labels_path(paths: DatasetPaths) -> Path:
    return decider_dir(paths) / f"grader-labels-{SETS_VERSION}.yaml"


def sufficiency_path(paths: DatasetPaths) -> Path:
    return decider_dir(paths) / f"sufficiency-{SETS_VERSION}.yaml"


def grounding_path(paths: DatasetPaths) -> Path:
    return decider_dir(paths) / f"grounding-{SETS_VERSION}.yaml"


def run_file(paths: DatasetPaths, split: str) -> Path:
    return paths.root / "results" / "retrieval" / f"{RUN_CONFIG}-{split}.json"


# --- Rankings ----------------------------------------------------------------------------


def read_contexts(paths: DatasetPaths, items: Sequence[EvalItem]) -> dict[str, list[str]]:
    """C's ranked chunk ids (20) for every question: Stage 3's run files for the answerable
    ones, the committed file for the unanswerable ones."""
    contexts: dict[str, list[str]] = {}
    for split in ("dev", "test"):
        run = json.loads(run_file(paths, split).read_text(encoding="utf-8"))
        for question in run["questions"]:
            contexts[question["id"]] = list(question["retrieved"])
    path = unanswerable_contexts_path(paths)
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        contexts.update({qid: list(ids) for qid, ids in data["questions"].items()})
    missing = [i.id for i in items if i.id not in contexts]
    if missing:
        raise DatasetError(f"no ranking for {missing}: run 'codegraph eval decider-sets --fetch'")
    return contexts


def unanswerable_contexts_record(
    rankings: Mapping[str, Sequence[str]], config: Mapping[str, Any], index: Mapping[str, Any]
) -> str:
    body = {
        "version": SETS_VERSION,
        "description": f"configuration {RUN_CONFIG}'s top 20 for the unanswerable questions",
        "config": dict(config),
        "index": dict(index),
        "questions": {qid: list(ids) for qid, ids in sorted(rankings.items())},
    }
    return json.dumps(body, indent=1) + "\n"


def gold_role(item: EvalItem, chunk_id: str) -> str | None:
    """``essential`` or ``supporting`` when the chunk matches a gold group (essential wins)."""
    roles = {g.role for g in item.resolved_gold if chunk_id in g.match_ids}
    if "essential" in roles:
        return "essential"
    return "supporting" if roles else None


# --- Grader labels -----------------------------------------------------------------------


class GraderLabel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    rank: int = Field(ge=1)
    chunk_id: str
    label: Relevance | None  # None only in a skeleton not yet labeled
    by: LabelSource
    reason: str = ""

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.by == "gold" and self.label != "relevant":
            raise ValueError(f"{self.chunk_id}: a gold chunk is relevant by rule")
        if self.by == "hand" and self.label is not None and not self.reason.strip():
            raise ValueError(f"{self.chunk_id}: a hand label needs a reason")
        return self


class GraderQuestion(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    split: Split
    chunks: tuple[GraderLabel, ...]


def grader_skeleton(
    items: Sequence[EvalItem], contexts: Mapping[str, Sequence[str]]
) -> list[GraderQuestion]:
    """C's top 5 per question, gold chunks labeled by rule, the rest left for hand labels."""
    out = []
    for item in items:
        chunks = []
        for rank, chunk_id in enumerate(contexts[item.id][:GRADER_DEPTH], start=1):
            gold = gold_role(item, chunk_id) is not None
            chunks.append(
                GraderLabel(
                    rank=rank,
                    chunk_id=chunk_id,
                    label="relevant" if gold else None,
                    by="gold" if gold else "hand",
                )
            )
        out.append(GraderQuestion(id=item.id, split=item.split or "dev", chunks=tuple(chunks)))
    return out


def check_grader_labels(
    labels: Sequence[GraderQuestion], skeleton: Sequence[GraderQuestion], *, complete: bool = True
) -> list[str]:
    """Problems: pairs that differ from the derived ones, or (``complete``) unlabeled pairs."""
    problems = []
    by_id = {q.id: q for q in labels}
    for expected in skeleton:
        got = by_id.get(expected.id)
        if got is None:
            problems.append(f"{expected.id}: missing")
            continue
        want = [(c.rank, c.chunk_id, c.by) for c in expected.chunks]
        have = [(c.rank, c.chunk_id, c.by) for c in got.chunks]
        if want != have or got.split != expected.split:
            problems.append(f"{expected.id}: pairs differ from C's top {GRADER_DEPTH}")
        if complete:
            problems += [
                f"{expected.id}: {c.chunk_id} is not labeled" for c in got.chunks if c.label is None
            ]
    extra = sorted(set(by_id) - {q.id for q in skeleton})
    problems += [f"{qid}: not a dataset question" for qid in extra]
    return problems


# --- Sufficiency sets --------------------------------------------------------------------


class SufficiencySet(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str  # <question id>:<kind>
    question_id: str
    split: Split
    kind: SetKind
    sufficient: bool
    removed_group: int | None = None  # index in the question's gold, for ``removed``
    chunk_ids: tuple[str, ...]
    # Chunks of an insufficient set that a hand label calls relevant: they may hold the
    # missing evidence in another place, so the label may be wrong. Reported apart.
    hand_relevant: tuple[str, ...] = ()

    @property
    def clean(self) -> bool:
        return self.sufficient or not self.hand_relevant


def hand_relevant_ids(labels: Iterable[GraderQuestion]) -> dict[str, frozenset[str]]:
    """Per question, the chunks a hand label (not the gold rule) calls relevant."""
    return {
        q.id: frozenset(c.chunk_id for c in q.chunks if c.by == "hand" and c.label == "relevant")
        for q in labels
    }


def sufficiency_sets(
    items: Sequence[EvalItem],
    contexts: Mapping[str, Sequence[str]],
    hand_relevant: Mapping[str, frozenset[str]] | None = None,
) -> list[SufficiencySet]:
    """``hand_relevant`` (from the grader labels) is dropped from ``removed`` sets too, and
    flagged where it stays in an insufficient set."""
    hand_relevant = hand_relevant or {}
    out = []
    for item in items:
        extra = hand_relevant.get(item.id, frozenset())
        ranking = list(contexts[item.id])
        top = ranking[:CONTEXT_SIZE]
        split = item.split or "dev"
        essential = [(i, g) for i, g in enumerate(item.resolved_gold) if g.role == "essential"]
        found = {
            i: min(top.index(c) for c in g.match_ids if c in top)
            for i, g in essential
            if any(c in top for c in g.match_ids)
        }
        out.append(
            SufficiencySet(
                id=f"{item.id}:retrieved",
                question_id=item.id,
                split=split,
                kind="retrieved",
                sufficient=(sufficient := bool(essential) and len(found) == len(essential)),
                chunk_ids=tuple(top),
                hand_relevant=() if sufficient else tuple(c for c in top if c in extra),
            )
        )
        if not found:
            continue
        group_index = min(found, key=lambda i: found[i])
        drop = item.resolved_gold[group_index].match_ids | extra
        kept = [c for c in ranking if c not in drop][:CONTEXT_SIZE]
        out.append(
            SufficiencySet(
                id=f"{item.id}:removed",
                question_id=item.id,
                split=split,
                kind="removed",
                sufficient=False,
                removed_group=group_index,
                chunk_ids=tuple(kept),
            )
        )
    return out


# --- Grounding variants ------------------------------------------------------------------


class GroundingVariant(BaseModel):
    """A reference answer with one claim made false."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    id: str  # the question id
    kind: FalseClaim
    original_text: str = Field(min_length=1)  # a span of the reference answer, there once
    changed_text: str = Field(min_length=1)  # what replaces it; its sentence is the false one
    why_false: str = Field(min_length=1)  # what the gold chunks show instead

    def variant(self, reference_answer: str) -> str:
        return reference_answer.replace(self.original_text, self.changed_text, 1)


def check_grounding(variants: Sequence[GroundingVariant], items: Sequence[EvalItem]) -> list[str]:
    problems = []
    answerable = {i.id: i for i in items if i.answerable}
    seen = set()
    for v in variants:
        if v.id in seen:
            problems.append(f"{v.id}: more than one variant")
        seen.add(v.id)
        item = answerable.get(v.id)
        if item is None:
            problems.append(f"{v.id}: not an answerable dataset question")
            continue
        if item.reference_answer.count(v.original_text) != 1:
            problems.append(f"{v.id}: the original text is not in the reference answer once")
        if v.original_text == v.changed_text:
            problems.append(f"{v.id}: the text is unchanged")
    problems += [f"{qid}: no variant" for qid in sorted(set(answerable) - seen)]
    return problems


# --- Files -------------------------------------------------------------------------------


def _dump(header: str, body: Mapping[str, Any]) -> str:
    return header + yaml.safe_dump(
        dict(body), sort_keys=False, default_flow_style=False, width=100, allow_unicode=True
    )


def dump_grader_labels(questions: Iterable[GraderQuestion], dataset: str) -> str:
    header = (
        "# Context-grader labels (Stage 6.2): configuration C's top 5 per question.\n"
        "# by: gold = a gold chunk, relevant by rule; by: hand = labeled by reading the\n"
        "# question, its reference answer and the chunk. relevant: evidence for a claim of the\n"
        "# answer; partial: same subject, background only; irrelevant: no help.\n"
    )
    body = {
        "version": SETS_VERSION,
        "dataset": dataset,
        "config": RUN_CONFIG,
        "questions": [
            {
                "id": q.id,
                "split": q.split,
                "chunks": [
                    c.model_dump(exclude_defaults=True) | {"label": c.label} for c in q.chunks
                ],
            }
            for q in questions
        ],
    }
    return _dump(header, body)


def read_grader_labels(path: Path) -> list[GraderQuestion]:
    data = _read(path)
    return [GraderQuestion.model_validate(q) for q in data["questions"]]


def dump_sufficiency(sets: Iterable[SufficiencySet], dataset: str) -> str:
    header = (
        "# Sufficiency sets for the context grader (Stage 6.2), derived from gold by\n"
        "# 'uv run codegraph eval decider-sets'; never edited by hand. See\n"
        "# codegraph.evaluation.decider_sets for how each set is built.\n"
    )
    body = {
        "version": SETS_VERSION,
        "dataset": dataset,
        "config": RUN_CONFIG,
        "sets": [s.model_dump(exclude_defaults=True) for s in sets],
    }
    return _dump(header, body)


def read_sufficiency(path: Path) -> list[SufficiencySet]:
    return [SufficiencySet.model_validate(s) for s in _read(path)["sets"]]


def read_grounding(path: Path) -> list[GroundingVariant]:
    return [GroundingVariant.model_validate(v) for v in _read(path)["variants"]]


def _read(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("version") != SETS_VERSION:
        raise DatasetError(f"{path}: not a version {SETS_VERSION} file")
    return data


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, text)
