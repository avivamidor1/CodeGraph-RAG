"""Split the questions into dev and test, and freeze a dataset version (Stage 2.8).

``assign_splits`` gives every question without a split one, stratified by category:
the dev share of each category is its share of the whole set (largest remainder), and
which questions go to dev is a seeded shuffle of their ids. A question that already
has a split keeps it, so running it again changes nothing.

A frozen version has a manifest (``v1.manifest.json``) holding the content hash of
its items file. While the manifest exists, building may not change the items file
and the check fails if the file no longer matches the hash: a fix goes into the next
version, never into a frozen one.
"""

import hashlib
import json
import random
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from codegraph.evaluation.dataset import CATEGORIES, DatasetError, EvalQuestion, atomic_write

SPLIT_SEED = 2
DEV_SIZE = 20


def allocate(counts: Mapping[str, int], total: int) -> dict[str, int]:
    """Split ``total`` over the categories in proportion to ``counts`` (largest remainder;
    ties go to the earlier category in CATEGORIES)."""
    size = sum(counts.values())
    if not 0 <= total <= size:
        raise ValueError(f"cannot take {total} of {size} questions")
    exact = {c: counts.get(c, 0) * total / size if size else 0.0 for c in CATEGORIES}
    shares = {c: int(exact[c]) for c in CATEGORIES}
    by_remainder = sorted(CATEGORIES, key=lambda c: (-(exact[c] - shares[c]), CATEGORIES.index(c)))
    for category in by_remainder[: total - sum(shares.values())]:
        shares[category] += 1
    return shares


def assign_splits(
    questions: Sequence[EvalQuestion], *, dev_size: int = DEV_SIZE, seed: int = SPLIT_SEED
) -> list[EvalQuestion]:
    """The questions with every missing split filled in, in the same order."""
    targets = allocate(Counter(q.category for q in questions), dev_size)
    chosen: dict[str, str] = {}
    for category in CATEGORIES:
        mine = [q for q in questions if q.category == category]
        have_dev = sum(q.split == "dev" for q in mine)
        open_ids = sorted(q.id for q in mine if q.split is None)
        random.Random(f"{seed}:{category}").shuffle(open_ids)
        need = max(0, targets[category] - have_dev)
        for index, question_id in enumerate(open_ids):
            chosen[question_id] = "dev" if index < need else "test"
    return [
        q if q.split is not None else q.model_copy(update={"split": chosen[q.id]})
        for q in questions
    ]


def split_counts(questions: Iterable[EvalQuestion]) -> dict[str, dict[str, int]]:
    """``{category: {"dev": n, "test": n}}``, unassigned questions left out."""
    counts: dict[str, dict[str, int]] = {c: {"dev": 0, "test": 0} for c in CATEGORIES}
    for q in questions:
        if q.split is not None:
            counts[q.category][q.split] += 1
    return counts


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_manifest(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as err:
        raise DatasetError(f"{path}: not valid JSON: {err}") from err
    if not isinstance(data, dict) or not isinstance(data.get("sha256"), str):
        raise DatasetError(f"{path}: a manifest needs a sha256 field")
    return data


def write_manifest(path: Path, manifest: Mapping[str, Any]) -> None:
    atomic_write(path, json.dumps(dict(manifest), indent=2) + "\n")


def frozen_change(manifest_path: Path, items_text: str) -> str | None:
    """Why writing ``items_text`` would break a frozen version, or None if it would not."""
    manifest = read_manifest(manifest_path)
    if manifest is None or content_hash(items_text) == manifest["sha256"]:
        return None
    return (
        f"version {manifest.get('version', '?')} is frozen ({manifest_path.name}) and this "
        "change would alter its items; put the change into the next version instead"
    )
