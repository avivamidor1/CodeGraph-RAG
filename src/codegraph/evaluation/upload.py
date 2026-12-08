"""Upload a frozen dataset version to Langfuse (Stage 2.9).

The Langfuse dataset is named ``<dataset>-<version>`` (``fastapi-0124309-v1``) and
carries the version's manifest, content hash included, as its metadata. Each item's
id is ``<dataset name>:<question id>``, so uploading again upserts instead of adding
duplicates. Items that already match are not sent again: Langfuse versions dataset
items, and a second upload of an unchanged file must change nothing.

After the upload the dataset is read back and compared with the items file item by
item; any difference is reported.

Only a frozen version is uploaded, and only while its items file still matches the
manifest's hash, so what is in Langfuse is always exactly what the repo committed.
"""

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from codegraph.evaluation.dataset import DatasetError, EvalItem

if TYPE_CHECKING:
    from langfuse import Langfuse


@dataclass(frozen=True)
class RemoteItem:
    id: str
    input: Any
    expected_output: Any
    metadata: Any
    status: str


class DatasetStore(Protocol):
    """The few Langfuse dataset operations the upload needs (a fake in unit tests)."""

    def get_dataset_metadata(self, name: str) -> Any | None:
        """The dataset's metadata, or None if there is no such dataset."""

    def create_dataset(self, name: str, description: str, metadata: Mapping[str, Any]) -> None: ...

    def list_items(self, name: str) -> list[RemoteItem]: ...

    def upsert_item(
        self,
        name: str,
        item_id: str,
        input: Any,
        expected_output: Any,
        metadata: Any,
    ) -> None: ...


class LangfuseDatasetStore:
    """``DatasetStore`` over the Langfuse Python SDK (v5)."""

    def __init__(self, client: "Langfuse") -> None:
        self._client = client

    def get_dataset_metadata(self, name: str) -> Any | None:
        from langfuse.api import NotFoundError

        try:
            return self._client.api.datasets.get(dataset_name=name).metadata
        except NotFoundError:
            return None

    def create_dataset(self, name: str, description: str, metadata: Mapping[str, Any]) -> None:
        self._client.create_dataset(name=name, description=description, metadata=dict(metadata))

    def list_items(self, name: str) -> list[RemoteItem]:
        dataset = self._client.get_dataset(name, fetch_items_page_size=100)
        return [
            RemoteItem(
                id=item.id,
                input=item.input,
                expected_output=item.expected_output,
                metadata=item.metadata,
                status=str(getattr(item.status, "value", item.status)),
            )
            for item in dataset.items
        ]

    def upsert_item(
        self, name: str, item_id: str, input: Any, expected_output: Any, metadata: Any
    ) -> None:
        self._client.create_dataset_item(
            dataset_name=name,
            id=item_id,
            input=input,
            expected_output=expected_output,
            metadata=metadata,
        )


def dataset_name(manifest: Mapping[str, Any]) -> str:
    return f"{manifest['dataset']}-{manifest['version']}"


def item_id(name: str, question_id: str) -> str:
    return f"{name}:{question_id}"


def _range(file_path: str, start: int, end: int) -> str:
    return f"{file_path}:{start}" if start == end else f"{file_path}:{start}-{end}"


def item_payload(item: EvalItem) -> dict[str, Any]:
    """``input``, ``expected_output`` and ``metadata`` of one Langfuse dataset item."""
    gold = [
        {
            "role": group.role,
            "any_of": list(group.any_of),
            "chunks": [
                {
                    "chunk_id": chunk.chunk_id,
                    "range": _range(chunk.file_path, chunk.start_line, chunk.end_line),
                    "source_kind": chunk.source_kind,
                }
                for chunk in group.chunks
            ],
            "citations": [_range(c.file_path, c.start_line, c.end_line) for c in group.citations],
            "equivalents": list(group.equivalents),
        }
        for group in item.resolved_gold
    ]
    return {
        "input": {"question": item.question},
        "expected_output": {
            "reference_answer": item.reference_answer,
            "answerable": item.answerable,
            "gold_route": item.gold_route,
            "gold": gold,
        },
        "metadata": {
            "question_id": item.id,
            "category": item.category,
            "split": item.split,
            "about_tests": item.about_tests,
            "answer_source": item.answer_source,
            "subject": item.subject,
            "provenance": item.provenance,
            "entities": list(item.entities),
        },
    }


def dataset_metadata(manifest: Mapping[str, Any]) -> dict[str, Any]:
    return {key: manifest[key] for key in sorted(manifest)}


def _json(value: Any) -> Any:
    """``value`` as it comes back from a JSON API (tuples become lists, and so on)."""
    return json.loads(json.dumps(value))


@dataclass
class UploadReport:
    dataset: str
    created_dataset: bool = False
    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    unchanged: int = 0
    problems: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.problems


def _differences(expected: Mapping[str, dict[str, Any]], remote: Iterable[RemoteItem]) -> list[str]:
    """What differs between the wanted items and the dataset's items."""
    problems: list[str] = []
    seen: set[str] = set()
    for item in remote:
        seen.add(item.id)
        want = expected.get(item.id)
        if want is None:
            if item.status == "ACTIVE":
                problems.append(f"{item.id}: in Langfuse but not in the items file")
            continue
        for part in ("input", "expected_output", "metadata"):
            if getattr(item, part) != want[part]:
                problems.append(f"{item.id}: {part} differs from the items file")
        if item.status != "ACTIVE":
            problems.append(f"{item.id}: status is {item.status}, not ACTIVE")
    problems += [f"{i}: missing from Langfuse" for i in expected if i not in seen]
    return problems


def upload_dataset(
    store: DatasetStore,
    manifest: Mapping[str, Any],
    items: Sequence[EvalItem],
    *,
    description: str = "",
) -> UploadReport:
    """Create the dataset if needed, upsert the items that differ, then read it all back."""
    name = dataset_name(manifest)
    report = UploadReport(dataset=name)
    if len(items) != manifest.get("items"):
        raise DatasetError(
            f"the manifest lists {manifest.get('items')} items, the file {len(items)}"
        )

    metadata = dataset_metadata(manifest)
    existing = store.get_dataset_metadata(name)
    if existing is None:
        store.create_dataset(name, description, metadata)
        report.created_dataset = True
    elif _json(existing) != _json(metadata):
        raise DatasetError(
            f"Langfuse dataset {name} exists with different metadata (another content hash?); "
            "a changed dataset goes into the next version"
        )

    wanted = {item_id(name, item.id): _json(item_payload(item)) for item in items}
    remote = {item.id: item for item in store.list_items(name)}
    for key, payload in wanted.items():
        have = remote.get(key)
        if (
            have is not None
            and have.status == "ACTIVE"
            and all(
                getattr(have, part) == payload[part]
                for part in ("input", "expected_output", "metadata")
            )
        ):
            report.unchanged += 1
            continue
        store.upsert_item(
            name, key, payload["input"], payload["expected_output"], payload["metadata"]
        )
        (report.updated if have is not None else report.created).append(key)

    report.problems = _differences(wanted, store.list_items(name))
    return report


def format_upload(report: UploadReport) -> str:
    lines = [
        f"Langfuse dataset {report.dataset}"
        + (" (created)" if report.created_dataset else " (already there)"),
        f"  items: {len(report.created)} created, {len(report.updated)} updated, "
        f"{report.unchanged} unchanged",
    ]
    if report.problems:
        lines.append("  read-back problems:")
        lines += [f"    - {p}" for p in report.problems]
    else:
        lines.append("  read back: every item matches the items file")
    return "\n".join(lines)
