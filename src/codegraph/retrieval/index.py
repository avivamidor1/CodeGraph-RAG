"""The Qdrant index: one point per chunk, four named vectors, the chunk as payload.

Vectors (Stage 3 decision: the context header on or off is a query-time switch):
    dense_header   voyage-code-4 of the header plus the source
    dense_source   voyage-code-4 of the source alone
    bm25_header    code-aware BM25 of the header plus the source (Qdrant applies IDF)
    bm25_source    code-aware BM25 of the source alone

The payload is the whole chunk (its metadata, header and source), with keyword
indexes on the fields filters and lookups use. Point ids are UUID5 of the
``chunk_id``, so building again overwrites points in place.

The collection's metadata records a fingerprint (repo, commit, chunks file hash,
embedding model and dimension, BM25 k1 and b, tokenizer version) and the BM25 statistics of each
sparse vector, which queries need. Building into a collection with a different
fingerprint is refused unless it is recreated, so an index never mixes chunks or
models.

From Stage 9 the metadata also holds, per sparse vector, ``bm25`` (the pivot that
documents are encoded with, with its integer token total) and ``bm25_current`` (the
corpus' own totals, which ``codegraph.retrieval.update`` keeps up to date), and,
while an update runs, an ``update_in_progress`` marker. A marked collection may hold
old and new points side by side: searches and plain builds refuse it.
"""

import hashlib
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError
from qdrant_client import QdrantClient, models

from codegraph.ingestion.chunk import Chunk
from codegraph.ingestion.header import embedding_text
from codegraph.retrieval.bm25 import BM25Encoder, BM25Stats, BM25Totals
from codegraph.retrieval.embeddings import VoyageEmbeddings
from codegraph.tracing import traced_span

SCHEMA_VERSION = 1
# Bump when tokenize() changes: stored sparse vectors would no longer match queries.
BM25_TOKENIZER_VERSION = 1
POINT_NAMESPACE = uuid.UUID("8a4f1d2e-6c3b-5e7a-9d10-c0de9a7a0001")
UPSERT_BATCH = 256

DENSE_VECTORS = {True: "dense_header", False: "dense_source"}
SPARSE_VECTORS = {True: "bm25_header", False: "bm25_source"}

PAYLOAD_INDEXES: dict[str, models.PayloadSchemaType] = {
    "chunk_id": models.PayloadSchemaType.KEYWORD,
    "qualified_name": models.PayloadSchemaType.KEYWORD,
    "source_kind": models.PayloadSchemaType.KEYWORD,
    "kind": models.PayloadSchemaType.KEYWORD,
    "module": models.PayloadSchemaType.KEYWORD,
    "file_path": models.PayloadSchemaType.KEYWORD,
    "language": models.PayloadSchemaType.KEYWORD,
    "is_test": models.PayloadSchemaType.BOOL,
}


class IndexMismatchError(RuntimeError):
    """The collection holds an index built from other chunks or another model."""


class UpdateInProgressError(RuntimeError):
    """The collection carries an ``update_in_progress`` marker: an update did not finish."""


class IndexFingerprint(BaseModel):
    model_config = ConfigDict(frozen=True)

    schema_version: int = SCHEMA_VERSION
    repo: str
    commit: str
    chunks_sha256: str
    embedding_model: str
    embedding_dimension: int
    bm25_k1: float
    bm25_b: float
    bm25_tokenizer_version: int = BM25_TOKENIZER_VERSION


@dataclass
class IndexInfo:
    """What a collection says about itself."""

    fingerprint: IndexFingerprint | None
    bm25: dict[str, BM25Stats]
    points: int
    bm25_current: dict[str, BM25Totals] | None = None  # absent before Stage 9
    update_in_progress: dict[str, Any] | None = None


@dataclass
class IndexReport:
    collection: str
    points: int
    recreated: bool
    embedding: dict[str, Any] = field(default_factory=dict)
    checked_ids: list[str] = field(default_factory=list)


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def point_id(chunk_id: str) -> str:
    return str(uuid.uuid5(POINT_NAMESPACE, chunk_id))


def chunk_payload(chunk: Chunk) -> dict[str, Any]:
    return {**chunk.model_dump(mode="json"), "location": chunk.location}


def chunk_from_payload(payload: dict[str, Any]) -> Chunk:
    return Chunk.model_validate({k: v for k, v in payload.items() if k != "location"})


def bm25_totals_for(chunks: Sequence[Chunk]) -> dict[str, BM25Totals]:
    """The token total and chunk count of each sparse vector's texts."""
    return {
        name: BM25Totals.from_texts(embedding_text(c, header) for c in chunks)
        for header, name in SPARSE_VECTORS.items()
    }


def bm25_stats_for(chunks: Sequence[Chunk], k1: float, b: float) -> dict[str, BM25Stats]:
    """One set of statistics per sparse vector (with and without the header)."""
    return {
        name: BM25Stats.from_totals(totals, k1=k1, b=b)
        for name, totals in bm25_totals_for(chunks).items()
    }


def bm25_metadata(
    bm25: dict[str, BM25Stats], current: dict[str, BM25Totals] | None
) -> dict[str, Any]:
    out: dict[str, Any] = {"bm25": {name: stats.model_dump() for name, stats in bm25.items()}}
    if current is not None:
        out["bm25_current"] = {name: totals.model_dump() for name, totals in current.items()}
    return out


def read_index_info(client: QdrantClient, collection: str) -> IndexInfo | None:
    """The collection's fingerprint, BM25 statistics and point count; None if it is absent."""
    if not client.collection_exists(collection):
        return None
    metadata = client.get_collection(collection).config.metadata or {}
    try:
        fingerprint = IndexFingerprint.model_validate(metadata["fingerprint"])
    except (KeyError, ValidationError):
        fingerprint = None  # built by an older version, or not by us: it needs --recreate
    current = metadata.get("bm25_current")
    return IndexInfo(
        fingerprint=fingerprint,
        bm25={name: BM25Stats.model_validate(s) for name, s in metadata.get("bm25", {}).items()},
        points=client.count(collection, exact=True).count,
        bm25_current=(
            {name: BM25Totals.model_validate(t) for name, t in current.items()} if current else None
        ),
        update_in_progress=metadata.get("update_in_progress"),
    )


def create_collection(
    client: QdrantClient,
    collection: str,
    fingerprint: IndexFingerprint,
    bm25: dict[str, BM25Stats],
    bm25_current: dict[str, BM25Totals] | None = None,
) -> None:
    client.create_collection(
        collection,
        vectors_config={
            name: models.VectorParams(
                size=fingerprint.embedding_dimension, distance=models.Distance.COSINE
            )
            for name in DENSE_VECTORS.values()
        },
        sparse_vectors_config={
            name: models.SparseVectorParams(modifier=models.Modifier.IDF)
            for name in SPARSE_VECTORS.values()
        },
        metadata={"fingerprint": fingerprint.model_dump(), **bm25_metadata(bm25, bm25_current)},
    )
    for name, schema in PAYLOAD_INDEXES.items():
        client.create_payload_index(collection, name, schema, wait=True)


def build_index(
    client: QdrantClient,
    collection: str,
    chunks: Sequence[Chunk],
    embedder: VoyageEmbeddings,
    fingerprint: IndexFingerprint,
    *,
    recreate: bool = False,
    bm25_pivot: dict[str, BM25Stats] | None = None,
    langfuse: Any = None,
    progress: Callable[[int, int], None] | None = None,
) -> IndexReport:
    """Create (or refill) the collection from the chunks, then check it.

    ``bm25_pivot`` (with ``recreate``) encodes documents with another index's stored BM25
    averages instead of these chunks' own: the full rebuild an update is compared with.
    """
    if embedder.model != fingerprint.embedding_model:
        raise ValueError("the embedder's model differs from the fingerprint's")
    with traced_span(
        langfuse, "index", input={"collection": collection, **fingerprint.model_dump()}
    ) as span:
        existing = read_index_info(client, collection)
        recreated = existing is None or recreate
        if bm25_pivot is not None and not recreated:
            raise ValueError("bm25_pivot needs a new or recreated collection")
        if existing is not None and existing.update_in_progress and not recreate:
            raise UpdateInProgressError(
                f"collection {collection!r} has an unfinished update "
                f"({existing.update_in_progress}): finish it with 'index --update' or --recreate"
            )
        if existing is not None and existing.fingerprint != fingerprint and not recreate:
            raise IndexMismatchError(
                f"collection {collection!r} was built from other chunks or settings: "
                "rebuild it with --recreate"
            )
        if recreated:
            if existing is not None:
                client.delete_collection(collection)
            current = bm25_totals_for(chunks)
            bm25 = bm25_pivot or {
                name: BM25Stats.from_totals(totals, fingerprint.bm25_k1, fingerprint.bm25_b)
                for name, totals in current.items()
            }
            create_collection(client, collection, fingerprint, bm25, current)
        else:
            # The same fingerprint means the same chunks and BM25 settings, so the stored
            # statistics apply. They are reused rather than recomputed and compared,
            # since Qdrant may return a float's last digit changed.
            assert existing is not None
            bm25 = existing.bm25

        encoders = {name: BM25Encoder(stats) for name, stats in bm25.items()}
        done = 0
        for start in range(0, len(chunks), UPSERT_BATCH):
            batch = chunks[start : start + UPSERT_BATCH]
            client.upsert(collection, _points(batch, embedder, encoders), wait=True)
            done += len(batch)
            if progress is not None:
                progress(done, len(chunks))

        report = IndexReport(
            collection=collection,
            points=client.count(collection, exact=True).count,
            recreated=recreated,
            embedding=embedder.usage.as_dict(),
        )
        report.checked_ids = verify_index(client, collection, chunks, report.points)
        span.update(
            output={
                "points": report.points,
                "recreated": recreated,
                "embedding": report.embedding,
            }
        )
    return report


def _points(
    batch: Sequence[Chunk], embedder: VoyageEmbeddings, encoders: dict[str, BM25Encoder]
) -> list[models.PointStruct]:
    vectors: dict[str, list[Any]] = {}
    for header in (True, False):
        texts = [embedding_text(c, header) for c in batch]
        vectors[DENSE_VECTORS[header]] = embedder.embed_documents(texts)
        encoder = encoders[SPARSE_VECTORS[header]]
        vectors[SPARSE_VECTORS[header]] = [encoder.encode_document(t) for t in texts]
    return [
        models.PointStruct(
            id=point_id(chunk.chunk_id),
            vector={name: values[i] for name, values in vectors.items()},
            payload=chunk_payload(chunk),
        )
        for i, chunk in enumerate(batch)
    ]


def verify_index(
    client: QdrantClient, collection: str, chunks: Sequence[Chunk], points: int, samples: int = 5
) -> list[str]:
    """The point count equals the chunk count, and sampled chunks read back unchanged."""
    if points != len(chunks):
        raise RuntimeError(f"{collection!r} holds {points} points for {len(chunks)} chunks")
    step = max(len(chunks) // samples, 1)
    sample = list(chunks[::step])[:samples]
    records = client.retrieve(
        collection, [point_id(c.chunk_id) for c in sample], with_payload=True, with_vectors=True
    )
    by_id = {record.payload["chunk_id"]: record for record in records if record.payload}
    for chunk in sample:
        record = by_id.get(chunk.chunk_id)
        if record is None or chunk_from_payload(record.payload) != chunk:
            raise RuntimeError(f"chunk {chunk.chunk_id!r} did not read back unchanged")
        missing = set(DENSE_VECTORS.values()) | set(SPARSE_VECTORS.values())
        missing -= set(record.vector or {})
        if missing:
            raise RuntimeError(f"chunk {chunk.chunk_id!r} has no {sorted(missing)} vector")
    return [c.chunk_id for c in sample]


@dataclass(frozen=True)
class IndexPlan:
    """What building the index would send to Voyage, before anything is paid."""

    chunks: int
    texts: int
    cached: int
    tokens_to_send: int
    cost_usd: float | None


def plan_index(chunks: Sequence[Chunk], embedder: VoyageEmbeddings) -> IndexPlan:
    texts = list(
        dict.fromkeys(embedding_text(c, header) for c in chunks for header in (True, False))
    )
    keys = [embedder.key(text, "document") for text in texts]
    cached = set(embedder.cache.get_many(keys)) if embedder.cache is not None else set()
    to_send = [text for key, text in zip(keys, texts, strict=True) if key not in cached]
    tokens = sum(embedder.count_tokens(to_send)) if to_send else 0
    return IndexPlan(
        chunks=len(chunks),
        texts=len(texts),
        cached=len(texts) - len(to_send),
        tokens_to_send=tokens,
        cost_usd=embedder.cost(tokens),
    )
