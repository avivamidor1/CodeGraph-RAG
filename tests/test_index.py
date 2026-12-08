from pathlib import Path
from typing import Any

import pytest
import qdrant_client
from qdrant_client import QdrantClient, models

from codegraph.cli import build_parser
from codegraph.config import Settings
from codegraph.doctor import check_qdrant_index
from codegraph.ingestion.chunk import Chunk, write_chunks
from codegraph.ingestion.files import discover_files
from codegraph.ingestion.header import embedding_text
from codegraph.ingestion.pipeline import chunk_files, output_paths
from codegraph.retrieval.bm25 import BM25Encoder
from codegraph.retrieval.cache import BytesCache
from codegraph.retrieval.embeddings import VoyageEmbeddings
from codegraph.retrieval.index import (
    DENSE_VECTORS,
    PAYLOAD_INDEXES,
    SPARSE_VECTORS,
    IndexFingerprint,
    IndexMismatchError,
    build_index,
    chunk_from_payload,
    file_sha256,
    plan_index,
    point_id,
    read_index_info,
    verify_index,
)
from tests.test_embeddings import FakeVoyage

pytestmark = pytest.mark.filterwarnings("ignore:Payload indexes have no effect")

REPO = Path(__file__).parent / "fixtures" / "eval_repo"
COMMIT = "0124309edd2a59c8413716739e267c4f4e6e2d14"
DIM = 4
COLLECTION = "chunks"


@pytest.fixture(scope="module")
def chunks() -> list[Chunk]:
    files = discover_files(REPO, include=["pkg/**/*.py", "tests/**/*.py", "docs/en/**/*.md"])
    return chunk_files(files, repo="pkg", commit=COMMIT, max_tokens=1500).chunks


def embedder(cache: BytesCache | None = None) -> tuple[VoyageEmbeddings, FakeVoyage]:
    client = FakeVoyage()
    return (
        VoyageEmbeddings(
            client,
            "voyage-code-4",
            DIM,
            cache=cache,
            count_tokens=lambda texts: [len(t) for t in texts],
            price_per_mtok=0.12,
        ),
        client,
    )


def fingerprint(**overrides: Any) -> IndexFingerprint:
    fields = {
        "repo": "pkg",
        "commit": COMMIT,
        "chunks_sha256": "a" * 64,
        "embedding_model": "voyage-code-4",
        "embedding_dimension": DIM,
        "bm25_k1": 1.2,
        "bm25_b": 0.75,
    }
    return IndexFingerprint(**{**fields, **overrides})


def build(client: QdrantClient, chunks: list[Chunk], **kwargs: Any) -> Any:
    emb = kwargs.pop("embedder", None) or embedder()[0]
    return build_index(
        client,
        COLLECTION,
        chunks,
        emb,
        kwargs.pop("fingerprint", None) or fingerprint(),
        **kwargs,
    )


def test_point_ids_are_stable_uuids() -> None:
    assert point_id("pkg.mod.f") == point_id("pkg.mod.f")
    assert point_id("pkg.mod.f") != point_id("pkg.mod.f#part2")
    assert len(point_id("x")) == 36


def test_build_creates_the_collection_and_payload(chunks: list[Chunk]) -> None:
    client = QdrantClient(":memory:")
    progress: list[tuple[int, int]] = []
    report = build(client, chunks, progress=lambda done, total: progress.append((done, total)))
    assert report.points == len(chunks) and report.recreated
    assert progress[-1] == (len(chunks), len(chunks))
    assert len(report.checked_ids) == min(5, len(chunks))

    config = client.get_collection(COLLECTION).config
    assert set(config.params.vectors) == set(DENSE_VECTORS.values())
    assert set(config.params.sparse_vectors) == set(SPARSE_VECTORS.values())
    assert all(p.modifier == models.Modifier.IDF for p in config.params.sparse_vectors.values())
    info = read_index_info(client, COLLECTION)
    assert info is not None and info.fingerprint == fingerprint()
    assert set(info.bm25) == set(SPARSE_VECTORS.values())
    assert info.bm25["bm25_header"].avg_length > info.bm25["bm25_source"].avg_length
    assert info.bm25["bm25_header"].doc_count == len(chunks)

    chunk = chunks[0]
    (record,) = client.retrieve(COLLECTION, [point_id(chunk.chunk_id)], with_payload=True)
    assert chunk_from_payload(record.payload) == chunk
    assert record.payload["location"] == chunk.location
    assert set(PAYLOAD_INDEXES) <= set(record.payload)


def test_vectors_follow_the_header_switch(chunks: list[Chunk]) -> None:
    client = QdrantClient(":memory:")
    build(client, chunks)
    chunk = next(c for c in chunks if c.header)
    (record,) = client.retrieve(COLLECTION, [point_id(chunk.chunk_id)], with_vectors=True)
    # FakeVoyage puts the text length first (vectors are normalized for cosine, so compare ratios).
    with_header, without = record.vector["dense_header"], record.vector["dense_source"]
    assert with_header != without
    info = read_index_info(client, COLLECTION)
    assert info is not None
    encoder = BM25Encoder(info.bm25["bm25_source"])
    assert record.vector["bm25_source"].indices == encoder.encode_document(chunk.source).indices
    header_encoder = BM25Encoder(info.bm25["bm25_header"])
    expected = header_encoder.encode_document(embedding_text(chunk, True))
    assert record.vector["bm25_header"].indices == expected.indices


def test_sparse_search_finds_a_chunk_by_name(chunks: list[Chunk]) -> None:
    client = QdrantClient(":memory:")
    build(client, chunks)
    info = read_index_info(client, COLLECTION)
    assert info is not None
    target = next(c for c in chunks if c.kind == "function" and not c.is_test)
    name = target.qualified_name.rsplit(".", 1)[-1]
    query = BM25Encoder(info.bm25["bm25_header"]).encode_query(name)
    hits = client.query_points(COLLECTION, query=query, using="bm25_header", limit=3).points
    assert target.chunk_id in [h.payload["chunk_id"] for h in hits]


def test_rebuilding_is_idempotent_and_free_with_the_cache(
    chunks: list[Chunk], tmp_path: Path
) -> None:
    client = QdrantClient(":memory:")
    cache = BytesCache(tmp_path / "e.sqlite")
    first, fake = embedder(cache)
    build(client, chunks, embedder=first)
    sent = sum(len(call["texts"]) for call in fake.calls)
    second, fake2 = embedder(cache)
    report = build(client, chunks, embedder=second)
    assert report.points == len(chunks) and not report.recreated
    assert fake2.calls == [] and report.embedding["cache_hits"] == report.embedding["texts"]
    assert sent == first.usage.sent


def test_another_fingerprint_needs_recreate(chunks: list[Chunk]) -> None:
    client = QdrantClient(":memory:")
    build(client, chunks)
    with pytest.raises(IndexMismatchError, match="--recreate"):
        build(client, chunks[:3], fingerprint=fingerprint(chunks_sha256="b" * 64))
    report = build(
        client, chunks[:3], fingerprint=fingerprint(chunks_sha256="b" * 64), recreate=True
    )
    assert report.points == 3
    # Other BM25 settings count as a mismatch too.
    with pytest.raises(IndexMismatchError):
        build(client, chunks[:3], fingerprint=fingerprint(chunks_sha256="b" * 64, bm25_k1=1.5))


def test_a_rebuild_reuses_the_stored_bm25_statistics(chunks: list[Chunk]) -> None:
    """Qdrant may hand a float back with its last digit changed; that is not a mismatch."""
    client = QdrantClient(":memory:")
    build(client, chunks)
    info = read_index_info(client, COLLECTION)
    assert info is not None
    stored = info.bm25["bm25_header"]
    nudged = stored.model_copy(update={"avg_length": stored.avg_length * (1 + 1e-15)})
    metadata = {
        "fingerprint": fingerprint().model_dump(),
        "bm25": {
            **{k: v.model_dump() for k, v in info.bm25.items()},
            "bm25_header": nudged.model_dump(),
        },
    }
    client.update_collection(COLLECTION, metadata=metadata)
    report = build(client, chunks)
    assert not report.recreated
    after = read_index_info(client, COLLECTION)
    assert after is not None and after.bm25["bm25_header"] == nudged


def test_the_embedder_must_match_the_fingerprint(chunks: list[Chunk]) -> None:
    with pytest.raises(ValueError, match="model"):
        build(
            QdrantClient(":memory:"),
            chunks,
            fingerprint=fingerprint(embedding_model="voyage-4"),
        )


def test_verify_catches_a_missing_point(chunks: list[Chunk]) -> None:
    client = QdrantClient(":memory:")
    build(client, chunks)
    with pytest.raises(RuntimeError, match="points for"):
        verify_index(client, COLLECTION, chunks, len(chunks) - 1)
    client.delete(COLLECTION, [point_id(chunks[0].chunk_id)])
    with pytest.raises(RuntimeError, match="did not read back"):
        verify_index(client, COLLECTION, chunks, len(chunks))


def test_plan_counts_what_is_not_cached(chunks: list[Chunk], tmp_path: Path) -> None:
    emb, _ = embedder(BytesCache(tmp_path / "e.sqlite"))
    plan = plan_index(chunks, emb)
    texts = {embedding_text(c, h) for c in chunks for h in (True, False)}
    assert (plan.chunks, plan.texts, plan.cached) == (len(chunks), len(texts), 0)
    assert plan.tokens_to_send == sum(len(t) for t in texts)
    emb.embed_documents([embedding_text(chunks[0], True)])
    assert plan_index(chunks, emb).cached == 1


def test_cli_parses_index() -> None:
    args = build_parser().parse_args(["index", "--dry-run"])
    assert (args.dry_run, args.recreate, args.no_trace) == (True, False, False)


# --- doctor -------------------------------------------------------------------------------


def doctor_setup(
    tmp_path: Path, chunks: list[Chunk], monkeypatch: pytest.MonkeyPatch
) -> tuple[Settings, QdrantClient, Path]:
    settings = Settings(_env_file=None, data_dir=tmp_path, qdrant_collection=COLLECTION)
    chunks_path, _ = output_paths(settings.chunks_dir, "fastapi", settings.target_repo_commit)
    chunks_path.parent.mkdir(parents=True)
    write_chunks(chunks_path, chunks)
    client = QdrantClient(":memory:")
    client.close = lambda: None  # type: ignore[method-assign]
    monkeypatch.setattr(qdrant_client, "QdrantClient", lambda **_: client)
    return settings, client, chunks_path


def test_doctor_warns_before_the_first_build(
    tmp_path: Path, chunks: list[Chunk], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _, _ = doctor_setup(tmp_path, chunks, monkeypatch)
    result = check_qdrant_index(settings)
    assert result.status == "warn" and "codegraph index" in result.detail


def test_doctor_passes_then_fails_when_the_chunks_change(
    tmp_path: Path, chunks: list[Chunk], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, client, chunks_path = doctor_setup(tmp_path, chunks, monkeypatch)
    fp = fingerprint(
        chunks_sha256=file_sha256(chunks_path),
        embedding_dimension=settings.embedding_dimension,
    )
    emb, _ = embedder()
    emb.dimension = settings.embedding_dimension
    build(client, chunks, embedder=emb, fingerprint=fp)
    assert check_qdrant_index(settings).status == "pass"
    write_chunks(chunks_path, chunks[:-1])
    result = check_qdrant_index(settings)
    assert result.status == "fail"
    assert "chunks file changed" in result.detail and "points for" in result.detail


def test_an_unreadable_fingerprint_needs_recreate(chunks: list[Chunk]) -> None:
    client = QdrantClient(":memory:")
    build(client, chunks)
    old = {k: v for k, v in fingerprint().model_dump().items() if k != "bm25_k1"}
    client.update_collection(COLLECTION, metadata={"fingerprint": old})
    info = read_index_info(client, COLLECTION)
    assert info is not None and info.fingerprint is None
    with pytest.raises(IndexMismatchError):
        build(client, chunks)
    assert build(client, chunks, recreate=True).recreated
