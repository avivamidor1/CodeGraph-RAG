import copy
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from codegraph.cli import build_parser
from codegraph.evaluation.dataset import DatasetError, EvalItem, read_items
from codegraph.evaluation.freeze import read_manifest
from codegraph.evaluation.upload import (
    RemoteItem,
    dataset_name,
    format_upload,
    item_id,
    item_payload,
    upload_dataset,
)

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "evals" / "fastapi-0124309"


class FakeStore:
    """An in-memory Langfuse: JSON round trip on the way in, like the real API."""

    def __init__(self) -> None:
        self.datasets: dict[str, Any] = {}
        self.items: dict[str, dict[str, RemoteItem]] = {}
        self.upserts = 0

    def get_dataset_metadata(self, name: str) -> Any | None:
        return copy.deepcopy(self.datasets.get(name))

    def create_dataset(self, name: str, description: str, metadata: Mapping[str, Any]) -> None:
        self.datasets[name] = dict(metadata)
        self.items.setdefault(name, {})

    def list_items(self, name: str) -> list[RemoteItem]:
        return [copy.deepcopy(item) for item in self.items.get(name, {}).values()]

    def upsert_item(
        self, name: str, item_id: str, input: Any, expected_output: Any, metadata: Any
    ) -> None:
        self.upserts += 1
        self.items[name][item_id] = RemoteItem(
            id=item_id,
            input=copy.deepcopy(input),
            expected_output=copy.deepcopy(expected_output),
            metadata=copy.deepcopy(metadata),
            status="ACTIVE",
        )


@pytest.fixture(scope="module")
def manifest() -> dict[str, Any]:
    data = read_manifest(DATASET / "v1.manifest.json")
    assert data is not None
    return data


@pytest.fixture(scope="module")
def items() -> list[EvalItem]:
    return read_items(DATASET / "v1.jsonl")


def test_names_follow_the_dataset_and_version(manifest: dict[str, Any]) -> None:
    assert dataset_name(manifest) == "fastapi-0124309-v1"
    assert item_id("fastapi-0124309-v1", "lookup-001") == "fastapi-0124309-v1:lookup-001"


def test_item_payload(items: list[EvalItem]) -> None:
    item = next(i for i in items if i.id == "lookup-001")
    payload = item_payload(item)
    assert payload["input"] == {"question": item.question}
    expected = payload["expected_output"]
    assert expected["answerable"] is True and expected["gold_route"] == "lookup"
    assert expected["reference_answer"] == item.reference_answer
    essential = expected["gold"][0]
    assert essential["role"] == "essential"
    assert essential["any_of"] == [
        "fastapi.exception_handlers.request_validation_exception_handler"
    ]
    assert essential["chunks"][0]["range"] == "fastapi/exception_handlers.py:20-26"
    assert essential["citations"] == ["fastapi/exception_handlers.py:20-26"]
    assert payload["metadata"] == {
        "question_id": "lookup-001",
        "category": "lookup",
        "split": "test",
        "about_tests": False,
        "answer_source": item.answer_source,
        "subject": item.subject,
        "provenance": "hand",
        "entities": [],
    }


def test_upload_creates_everything_then_changes_nothing(
    manifest: dict[str, Any], items: list[EvalItem]
) -> None:
    store = FakeStore()
    first = upload_dataset(store, manifest, items, description="v1")
    assert first.created_dataset and first.passed
    assert len(first.created) == 70 and not first.updated
    assert store.datasets["fastapi-0124309-v1"]["sha256"] == manifest["sha256"]

    second = upload_dataset(store, manifest, items)
    assert not second.created_dataset and second.passed
    assert (second.created, second.updated, second.unchanged) == ([], [], 70)
    assert store.upserts == 70  # nothing sent the second time
    assert "70 unchanged" in format_upload(second)


def test_upload_repairs_a_changed_item_and_reports_strays(
    manifest: dict[str, Any], items: list[EvalItem]
) -> None:
    store = FakeStore()
    upload_dataset(store, manifest, items)
    name = "fastapi-0124309-v1"
    key = item_id(name, "lookup-001")
    store.items[name][key] = RemoteItem(key, {"question": "edited"}, None, None, "ACTIVE")
    stray = item_id(name, "lookup-999")
    store.items[name][stray] = RemoteItem(stray, {}, None, None, "ACTIVE")

    report = upload_dataset(store, manifest, items)
    assert report.updated == [key] and report.unchanged == 69
    assert report.problems == [f"{stray}: in Langfuse but not in the items file"]
    assert "read-back problems" in format_upload(report)


def test_upload_refuses_a_dataset_with_other_metadata(
    manifest: dict[str, Any], items: list[EvalItem]
) -> None:
    store = FakeStore()
    store.create_dataset("fastapi-0124309-v1", "", {**manifest, "sha256": "other"})
    with pytest.raises(DatasetError, match="different metadata"):
        upload_dataset(store, manifest, items)
    with pytest.raises(DatasetError, match="lists 70 items"):
        upload_dataset(FakeStore(), manifest, items[:-1])


def test_cli_parses_upload() -> None:
    args = build_parser().parse_args(["eval", "upload", "--no-trace"])
    assert (args.eval_command, args.no_trace) == ("upload", True)


@pytest.mark.integration
def test_the_real_dataset_matches_v1(manifest: dict[str, Any], items: list[EvalItem]) -> None:
    """Reads the real Langfuse dataset; after 'codegraph eval upload' this sends nothing."""
    from codegraph.config import get_settings
    from codegraph.evaluation.upload import LangfuseDatasetStore
    from codegraph.tracing import get_langfuse

    settings = get_settings()
    if settings.langfuse_public_key is None or settings.langfuse_secret_key is None:
        pytest.skip("needs the Langfuse keys")
    store = LangfuseDatasetStore(get_langfuse(settings))
    if store.get_dataset_metadata(dataset_name(manifest)) is None:
        pytest.skip("run 'codegraph eval upload' first")
    report = upload_dataset(store, manifest, items)
    assert report.passed, report.problems
    assert (report.created, report.updated, report.unchanged) == ([], [], 70)
