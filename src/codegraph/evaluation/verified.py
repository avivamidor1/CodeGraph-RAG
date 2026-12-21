"""The verified FastAPI evaluation set (Fix 1, F1.2), in the evaluation workflow.

The set is a JSON file written and checked against the FastAPI source outside this project
(``evals/<dataset>/verified/fastapi_code_rag_dataset.json``). It is kept byte for byte: this
module reads it with a strict schema and **converts** it, never edits it. The conversion gives
the same files v1 has, so every later command works on it unchanged (``--dataset verified``):

- ``v1.jsonl``: one ``EvalItem`` per item. ``question``, ``category`` and the reference answer
  (the set's ``expected_answer``) are verbatim. Each ``sources`` entry ``path::Symbol`` is one
  essential gold group naming ``module.Symbol``, resolved in the chunks file and required to be
  library code (the set's scope: documentation and tests are not acceptable evidence).
- ``judge/key-points-v1.yaml``: the set's ``key_points``, verbatim and all ``essential`` (the
  set gives no roles; correctness is then the share covered, so a partial answer gets partial
  credit, as the set allows).
- ``v1.manifest.json``: written on the first build, the items file's sha256 and the source
  file's. Afterwards the build may not change either (a frozen version).

Derived, and documented as such (the design's D7): ``gold_route`` from the category
(``GOLD_ROUTES``), so route accuracy on this set is not a quality measure; ``entities`` are not
labeled; every item is in the ``test`` split (the set is never tuned on); a source's equivalent
chunks are its nested definitions (``get_request_handler.<locals>.app``), whose lines are the
symbol's own (v1 derives equivalents from the reference answer's line citations, which this
set does not have).
"""

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from codegraph.evaluation.build import (
    ChunkIndex,
    DatasetPaths,
    _answer_source,
    _gold_chunk,
    _subject,
    name_leak,
)
from codegraph.evaluation.dataset import (
    DEFAULT_ROUTE,
    DatasetError,
    EvalItem,
    EvalQuestion,
    ResolvedGroup,
    dump_items_jsonl,
    write_items,
)
from codegraph.ingestion.chunk import Chunk

SET_FOLDER = "verified"
SOURCE_FILE = "fastapi_code_rag_dataset.json"
SET_VERSION = "v1"
DATASETS = ("v1", SET_FOLDER)  # what ``--dataset`` names: v1, or this set
VERIFIED_BY = "dataset"  # the set was verified where it was written
POINTS_SOURCE = "the set's key_points, verbatim"
POINTS_REVIEWED_BY = "dataset (independently verified against the source)"
POINTS_HEADER = """\
# Key points for the answer judge's correctness score, on the verified set (Fix 1, F1.2).
# Written by 'codegraph eval build --dataset verified' from the set's key_points, verbatim:
# every point is essential (the set gives no roles). Do not edit by hand.
"""

VerifiedCategory = Literal["end_to_end_flow", "cross_file_flow", "lookup", "error_handling"]
GOLD_ROUTES: dict[str, str] = {c: DEFAULT_ROUTE[c] for c in VerifiedCategory.__args__}  # type: ignore[attr-defined]


# --- the file, as provided --------------------------------------------------------------------


class VerifiedItem(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    category: VerifiedCategory
    question: str = Field(min_length=1)
    expected_answer: str = Field(min_length=1)
    key_points: tuple[str, ...] = Field(min_length=1)
    sources: tuple[str, ...] = Field(min_length=1)

    @field_validator("sources")
    @classmethod
    def _check_sources(cls, sources: tuple[str, ...]) -> tuple[str, ...]:
        for source in sources:
            symbol_name(source)
        if len(set(sources)) != len(sources):
            raise ValueError(f"a source is listed twice: {list(sources)}")
        return sources


class VerifiedSet(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    version: int
    repository: str
    commit: str
    scope: str
    usage_note: str
    items: tuple[VerifiedItem, ...] = Field(min_length=1)


def source_path(root: Path) -> Path:
    return root / SOURCE_FILE


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_set(path: Path) -> VerifiedSet:
    try:
        data = VerifiedSet.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except (json.JSONDecodeError, ValidationError) as err:
        raise DatasetError(f"{path}: not a valid verified set: {err}") from err
    ids = [item.id for item in data.items]
    if len(set(ids)) != len(ids):
        raise DatasetError(f"{path}: duplicate item ids")
    return data


def symbol_name(source: str) -> str:
    """A source's qualified name: ``fastapi/_compat/v2.py::ModelField.validate`` is
    ``fastapi._compat.v2.ModelField.validate``."""
    path, sep, symbol = source.partition("::")
    if not sep or not path.endswith(".py") or not symbol or any(c.isspace() for c in source):
        raise ValueError(f"a source must look like 'pkg/module.py::Name': {source!r}")
    module = path.removesuffix(".py").replace("/", ".").removesuffix(".__init__")
    return f"{module}.{symbol}"


def set_paths(v1: DatasetPaths) -> DatasetPaths:
    """The verified set's folder, beside v1's files in its dataset folder."""
    return DatasetPaths(v1.root / SET_FOLDER)


def dataset_paths(v1: DatasetPaths, dataset: str) -> DatasetPaths:
    """``--dataset``: ``v1`` (the default) or ``verified``."""
    if dataset not in DATASETS:
        raise ValueError(f"unknown dataset {dataset!r} (known: {', '.join(DATASETS)})")
    return v1 if dataset == "v1" else set_paths(v1)


# --- the conversion ---------------------------------------------------------------------------


def to_question(item: VerifiedItem, data: VerifiedSet) -> EvalQuestion:
    return EvalQuestion(
        id=item.id,
        question=item.question,
        category=item.category,
        gold_route=GOLD_ROUTES[item.category],  # type: ignore[arg-type]
        gold=tuple(
            {"role": "essential", "any_of": (symbol_name(s),)}  # type: ignore[misc]
            for s in item.sources
        ),
        reference_answer=item.expected_answer,
        provenance="external",
        verified_by=VERIFIED_BY,
        split="test",
        notes=f"{data.name} v{data.version}, item {item.id}; sources: {', '.join(item.sources)}",
    )


def nested_chunks(name: str, index: ChunkIndex) -> list[Chunk]:
    """The library chunks of the definitions nested in ``name`` (its methods, its locals)."""
    prefix = name + "."
    return [
        chunk
        for qualified, parts in sorted(index.by_name.items())
        if qualified.startswith(prefix)
        for chunk in parts
        if chunk.source_kind == "library"
    ]


def build_items(data: VerifiedSet, chunks: Sequence[Chunk]) -> list[EvalItem]:
    """Every item as an ``EvalItem``, or a ``DatasetError`` listing every problem."""
    index = ChunkIndex(chunks)
    problems: list[str] = []
    items = []
    for verified in data.items:
        question = to_question(verified, data)
        groups = []
        for group in question.gold:
            (name,) = group.any_of
            found = index.resolve(name)
            if not found:
                problems.append(f"{question.id}: source {name!r} is not in the chunks file")
                continue
            outside = [c.chunk_id for c in found if c.source_kind != "library"]
            if outside:
                problems.append(f"{question.id}: source {name!r} is not library code: {outside}")
                continue
            groups.append(
                ResolvedGroup(
                    role="essential",
                    any_of=group.any_of,
                    chunks=tuple(_gold_chunk(c) for c in found),
                    equivalents=tuple(c.chunk_id for c in nested_chunks(name, index)),
                )
            )
        if len(groups) != len(question.gold):
            continue
        items.append(
            EvalItem.model_validate(
                {
                    **question.model_dump(),
                    "resolved_gold": [g.model_dump() for g in groups],
                    "answer_source": _answer_source(groups),
                    "subject": _subject(groups, index),
                    "name_leak": name_leak(question),
                }
            )
        )
    if problems:
        raise DatasetError("the verified set does not build:\n  " + "\n  ".join(problems))
    return items


def key_points(data: VerifiedSet) -> dict[str, Any]:
    """The judge's key points for every item: the set's, verbatim, all essential."""
    from codegraph.evaluation.judge import KeyPoint, KeyPoints

    return {
        item.id: KeyPoints(
            reference_sha256=hashlib.sha256(item.expected_answer.encode("utf-8")).hexdigest(),
            source=POINTS_SOURCE,
            reviewed_by=POINTS_REVIEWED_BY,
            points=tuple(KeyPoint(role="essential", text=text) for text in item.key_points),
        )
        for item in data.items
    }


def build(paths: DatasetPaths, chunks: Sequence[Chunk], *, repo: str, commit: str) -> dict:
    """Build the set's items and key points, and freeze them on the first build.

    ``paths`` is the set's folder. Raises ``DatasetError``, writing nothing, when the set is
    for another commit, or when it is frozen and the source file or the items would change."""
    from codegraph.evaluation import judge as jd
    from codegraph.evaluation.freeze import content_hash, read_manifest, write_manifest

    source = source_path(paths.root)
    data = read_set(source)
    if data.commit != commit:
        raise DatasetError(f"{source}: the set is for commit {data.commit}, not {commit}")
    items = build_items(data, chunks)
    text = dump_items_jsonl(items)
    manifest = {
        "dataset": f"{paths.root.parent.name}-{SET_FOLDER}",
        "version": SET_VERSION,
        "repo": repo,
        "commit": commit,
        "items_file": paths.items.name,
        "items": len(items),
        "split": {"test": len(items)},
        "sha256": content_hash(text),
        "source_file": SOURCE_FILE,
        "source_sha256": file_sha256(source),
        "source_name": data.name,
        "source_version": data.version,
    }
    existing = read_manifest(paths.manifest)
    if existing is not None:
        changed = [k for k in ("sha256", "source_sha256") if existing.get(k) != manifest[k]]
        if changed:
            raise DatasetError(
                f"the verified set is frozen ({paths.manifest.name}) and this build would change "
                f"{' and '.join(changed)}; put the change into a new version instead"
            )
        manifest = existing
    write_items(paths.items, items)
    jd.write_points(
        jd.points_path(paths.root),
        key_points(data),
        [i.id for i in items],
        header=POINTS_HEADER,
    )
    if existing is None:
        write_manifest(paths.manifest, manifest)
    return manifest
