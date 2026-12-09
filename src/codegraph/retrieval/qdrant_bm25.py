"""A reference row for 3.7: Qdrant's own server-side BM25 (``qdrant/bm25``).

It tokenizes on word boundaries, removes English stop words and stems English
words, so ``solve_dependencies`` becomes ``solve`` and ``depend``. It lives in a
collection of its own (``<collection>_qdrant_bm25``), with one sparse vector built
by Qdrant from the header plus the source, and the payload fields filters use. It
exists only to measure our code-aware tokenizer against it, not to serve answers.

Qdrant's BM25 needs the corpus's average length in its own tokens (its default,
256, suits long documents). It is estimated as the mean count of word tokens
(``\\w+``) that are not English stop words, which is close to how Qdrant counts
them; the exact value only shifts the length normalization slightly.
"""

import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from qdrant_client import QdrantClient, models

from codegraph.ingestion.chunk import Chunk
from codegraph.ingestion.header import embedding_text
from codegraph.retrieval.bm25 import STOP_WORDS
from codegraph.retrieval.filters import SearchFilter
from codegraph.retrieval.index import point_id
from codegraph.tracing import traced_span

MODEL = "qdrant/bm25"
VECTOR = "bm25"
SUFFIX = "_qdrant_bm25"
BATCH = 256
PAYLOAD_FIELDS = ("chunk_id", "source_kind", "kind", "module", "file_path", "is_test")
_WORD = re.compile(r"\w+")


def reference_collection(collection: str) -> str:
    return collection + SUFFIX


def estimate_avg_len(texts: Sequence[str]) -> float:
    counts = [
        sum(1 for w in _WORD.findall(t.lower()) if w not in STOP_WORDS and w != "a") for t in texts
    ]
    return max(sum(counts) / max(len(counts), 1), 1.0)


def build_reference_index(
    client: QdrantClient,
    collection: str,
    chunks: Sequence[Chunk],
    *,
    progress: Callable[[int, int], None] | None = None,
) -> float:
    """(Re)create the reference collection; returns the average length used."""
    name = reference_collection(collection)
    texts = [embedding_text(c, True) for c in chunks]
    avg_len = estimate_avg_len(texts)
    if client.collection_exists(name):
        client.delete_collection(name)
    client.create_collection(
        name,
        vectors_config={},
        sparse_vectors_config={VECTOR: models.SparseVectorParams(modifier=models.Modifier.IDF)},
        metadata={"model": MODEL, "avg_len": avg_len, "chunks": len(chunks)},
    )
    for start in range(0, len(chunks), BATCH):
        batch = chunks[start : start + BATCH]
        client.upsert(
            name,
            [
                models.PointStruct(
                    id=point_id(c.chunk_id),
                    vector={
                        VECTOR: models.Document(
                            text=text, model=MODEL, options={"avg_len": avg_len}
                        )
                    },
                    payload={k: getattr(c, k) for k in PAYLOAD_FIELDS},
                )
                for c, text in zip(batch, texts[start : start + BATCH], strict=True)
            ],
            wait=True,
        )
        if progress is not None:
            progress(start + len(batch), len(chunks))
    return avg_len


@dataclass
class ReferenceResult:
    """The part of a ``RetrievalResult`` the evaluation harness reads."""

    query: str
    chunk_ids: list[str]
    elapsed_ms: float
    rerank_model: str | None = None
    candidates: dict[str, int] = field(default_factory=dict)


class QdrantBM25Searcher:
    """Searches the reference collection; follows the retriever's ``search`` signature."""

    def __init__(self, client: QdrantClient, collection: str, langfuse: Any = None) -> None:
        self.client = client
        self.name = reference_collection(collection)
        if not client.collection_exists(self.name):
            raise RuntimeError(
                f"no collection {self.name!r}: run 'codegraph index --reference-bm25'"
            )
        metadata = client.get_collection(self.name).config.metadata or {}
        self.avg_len = float(metadata["avg_len"])
        self.langfuse = langfuse

    def search(self, query: str, config: Any, search_filter: SearchFilter) -> ReferenceResult:
        started = time.perf_counter()
        with traced_span(
            self.langfuse,
            "retrieve",
            as_type="retriever",
            input={"query": query, "searcher": MODEL, "filter": search_filter.describe()},
        ) as span:
            points = self.client.query_points(
                self.name,
                query=models.Document(text=query, model=MODEL, options={"avg_len": self.avg_len}),
                using=VECTOR,
                query_filter=search_filter.to_qdrant(),
                limit=config.top_k,
                with_payload=["chunk_id"],
            ).points
            ids = [p.payload["chunk_id"] for p in points]
            span.update(output={"chunk_ids": ids})
        return ReferenceResult(
            query=query,
            chunk_ids=ids,
            elapsed_ms=(time.perf_counter() - started) * 1000,
            candidates={"sparse": len(ids)},
        )
