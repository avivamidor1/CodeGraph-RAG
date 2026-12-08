"""Metadata filters for retrieval, turned into Qdrant filters.

Stage 3 builds the mechanism; Stage 6's decision layer chooses the values (for
example, whether to leave test chunks out). Every field narrows the search; a field
left empty does not filter. Qdrant applies the filter inside each search, so the
candidate lists are full-length lists of matching chunks, not trimmed afterwards.
"""

from typing import Any, Self

from pydantic import BaseModel, ConfigDict, model_validator
from qdrant_client import models

from codegraph.ingestion.chunk import ChunkKind
from codegraph.ingestion.files import SourceKind


class SearchFilter(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_kinds: tuple[SourceKind, ...] = ()  # only these (library, test, example, doc)
    exclude_source_kinds: tuple[SourceKind, ...] = ()  # never these
    kinds: tuple[ChunkKind, ...] = ()  # only these (function, method, class, module, doc_section)
    modules: tuple[str, ...] = ()  # only chunks of these dotted modules
    file_paths: tuple[str, ...] = ()  # only chunks of these files (repo-relative)
    is_test: bool | None = None

    @model_validator(mode="after")
    def _no_contradiction(self) -> Self:
        both = set(self.source_kinds) & set(self.exclude_source_kinds)
        if both:
            raise ValueError(f"source kinds both included and excluded: {sorted(both)}")
        return self

    @property
    def is_empty(self) -> bool:
        return self == SearchFilter()

    def describe(self) -> dict[str, Any]:
        """The fields that filter, for traces and run files."""
        return self.model_dump(mode="json", exclude_defaults=True)

    def to_qdrant(self) -> models.Filter | None:
        must: list[models.Condition] = []
        for key, values in (
            ("source_kind", self.source_kinds),
            ("kind", self.kinds),
            ("module", self.modules),
            ("file_path", self.file_paths),
        ):
            if values:
                must.append(models.FieldCondition(key=key, match=models.MatchAny(any=list(values))))
        if self.is_test is not None:
            must.append(
                models.FieldCondition(key="is_test", match=models.MatchValue(value=self.is_test))
            )
        must_not: list[models.Condition] = []
        if self.exclude_source_kinds:
            must_not.append(
                models.FieldCondition(
                    key="source_kind", match=models.MatchAny(any=list(self.exclude_source_kinds))
                )
            )
        if not must and not must_not:
            return None
        return models.Filter(must=must or None, must_not=must_not or None)
