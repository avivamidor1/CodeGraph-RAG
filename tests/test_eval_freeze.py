import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from codegraph.cli import build_parser
from codegraph.evaluation.build import DatasetPaths, build_dataset, repo_file_lines
from codegraph.evaluation.check import check_dataset, format_report
from codegraph.evaluation.dataset import DatasetError, EvalQuestion, write_questions
from codegraph.evaluation.freeze import (
    allocate,
    assign_splits,
    content_hash,
    frozen_change,
    read_manifest,
    split_counts,
    write_manifest,
)
from codegraph.ingestion.chunk import Chunk
from tests.test_eval_build import COMMIT, REPO, fixture_chunks, question

ROOT = Path(__file__).resolve().parents[1]
CATEGORY_SIZES = {"lookup": 20, "explanation": 18, "structural": 16, "multi_hop": 16}


@pytest.fixture(scope="module")
def chunks() -> list[Chunk]:
    return fixture_chunks()


def stub(category: str, number: int, **overrides: Any) -> EvalQuestion:
    """A question that only needs to pass the schema (splits never build it)."""
    fields: dict[str, Any] = {
        "id": f"{category}-{number:03d}",
        "category": category,
        "gold_route": {"structural": "structural", "multi_hop": "both"}.get(category, "lookup"),
        **overrides,
    }
    return question(**fields)


def full_set() -> list[EvalQuestion]:
    return [
        stub(category, n) for category, size in CATEGORY_SIZES.items() for n in range(1, size + 1)
    ]


# --- Splits ------------------------------------------------------------------------


def test_allocate_is_proportional_with_largest_remainder() -> None:
    # Exact shares 5.71, 5.14, 4.57, 4.57: the two largest remainders round up, and the
    # tie between structural and multi_hop goes to the earlier category.
    assert allocate(CATEGORY_SIZES, 20) == {
        "lookup": 6,
        "explanation": 5,
        "structural": 5,
        "multi_hop": 4,
    }
    assert sum(allocate({"lookup": 3, "explanation": 3}, 2).values()) == 2
    assert allocate(CATEGORY_SIZES, 0) == dict.fromkeys(CATEGORY_SIZES, 0)
    with pytest.raises(ValueError, match="cannot take 71 of 70"):
        allocate(CATEGORY_SIZES, 71)


def test_assign_splits_is_stratified_and_seeded() -> None:
    questions = full_set()
    split = assign_splits(questions, dev_size=20, seed=2)
    assert [q.id for q in split] == [q.id for q in questions]  # order kept
    counts = split_counts(split)
    assert {c: row["dev"] for c, row in counts.items()} == allocate(CATEGORY_SIZES, 20)
    assert sum(row["test"] for row in counts.values()) == 50
    assert assign_splits(questions, dev_size=20, seed=2) == split  # same seed, same split
    other = assign_splits(questions, dev_size=20, seed=3)
    assert {q.id for q in other if q.split == "dev"} != {q.id for q in split if q.split == "dev"}


def test_existing_splits_are_kept_and_count_toward_the_target() -> None:
    questions = full_set()
    questions[0] = questions[0].model_copy(update={"split": "test"})
    questions[1] = questions[1].model_copy(update={"split": "dev"})
    split = assign_splits(questions, dev_size=20, seed=2)
    assert split[0].split == "test" and split[1].split == "dev"
    lookup = Counter(q.split for q in split if q.category == "lookup")
    assert lookup == {"dev": 6, "test": 14}
    assert assign_splits(split, dev_size=20, seed=99) == split  # nothing left to assign


# --- Freezing ----------------------------------------------------------------------


@pytest.fixture
def paths(tmp_path: Path) -> DatasetPaths:
    return DatasetPaths.for_repo(tmp_path / "evals", "pkg", COMMIT)


def freeze(paths: DatasetPaths) -> None:
    text = paths.items.read_text(encoding="utf-8")
    write_manifest(paths.manifest, {"version": "v1", "sha256": content_hash(text)})


def test_manifest_round_trip_and_errors(tmp_path: Path) -> None:
    path = tmp_path / "v1.manifest.json"
    assert read_manifest(path) is None
    write_manifest(path, {"version": "v1", "sha256": "abc"})
    assert read_manifest(path) == {"version": "v1", "sha256": "abc"}
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(DatasetError, match="not valid JSON"):
        read_manifest(path)
    path.write_text(json.dumps({"version": "v1"}), encoding="utf-8")
    with pytest.raises(DatasetError, match="needs a sha256"):
        read_manifest(path)


def test_frozen_change(tmp_path: Path) -> None:
    path = tmp_path / "v1.manifest.json"
    assert frozen_change(path, "anything") is None  # not frozen
    write_manifest(path, {"version": "v1", "sha256": content_hash("same")})
    assert frozen_change(path, "same") is None
    assert "version v1 is frozen" in (frozen_change(path, "different") or "")


def test_a_frozen_version_cannot_be_rebuilt_differently(
    paths: DatasetPaths, chunks: list[Chunk]
) -> None:
    file_lines = repo_file_lines(REPO)
    write_questions(paths.questions, [question()])
    build_dataset(paths, chunks, file_lines)
    freeze(paths)
    before = paths.items.read_text(encoding="utf-8")
    assert build_dataset(paths, chunks, file_lines) == 1  # an identical rebuild is fine

    write_questions(paths.questions, [question(question="What does the adder return?")])
    with pytest.raises(DatasetError, match="frozen"):
        build_dataset(paths, chunks, file_lines)
    assert paths.items.read_text(encoding="utf-8") == before  # nothing written


def test_check_verifies_the_frozen_hash(paths: DatasetPaths, chunks: list[Chunk]) -> None:
    file_lines = repo_file_lines(REPO)
    write_questions(paths.questions, [question()])
    build_dataset(paths, chunks, file_lines)
    freeze(paths)
    report = check_dataset(paths, chunks, file_lines)
    assert report.passed and report.frozen
    assert "frozen: the items file matches" in format_report(report)

    paths.items.write_text(paths.items.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    report = check_dataset(paths, chunks, file_lines)
    assert any("does not match the hash frozen" in p for p in report.problems)


def test_cli_parses_split_and_freeze() -> None:
    args = build_parser().parse_args(["eval", "split", "--seed", "5", "--dev", "10"])
    assert (args.eval_command, args.seed, args.dev) == ("split", 5, 10)
    args = build_parser().parse_args(["eval", "split"])
    assert (args.seed, args.dev) == (2, 20)
    args = build_parser().parse_args(["eval", "freeze", "--no-trace"])
    assert (args.eval_command, args.no_trace) == ("freeze", True)


# --- The committed dataset ---------------------------------------------------------


def test_the_committed_v1_is_frozen() -> None:
    root = ROOT / "evals" / "fastapi-0124309"
    manifest = read_manifest(root / "v1.manifest.json")
    assert manifest is not None
    assert content_hash((root / "v1.jsonl").read_text(encoding="utf-8")) == manifest["sha256"]
    assert manifest["items"] == 70
    assert manifest["split"] == {"dev": 20, "test": 50}
