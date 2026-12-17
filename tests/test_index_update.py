"""The index update (Stage 9.3), on Qdrant's local mode with a deterministic fake embedder.

The chunks come from the fixture repo of ``test_ingestion_update`` (one commit per
kind of change). After each update the collection must equal a full build of the
same chunks into a fresh collection, encoded with the same BM25 pivot: the same
points, payloads, sparse vectors, dense vectors (within one float32 step: local mode
normalizes a re-written vector again) and metadata.
"""

import hashlib
import itertools
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from qdrant_client import QdrantClient

from codegraph.ingestion.chunk import Chunk
from codegraph.ingestion.header import embedding_text
from codegraph.ingestion.pipeline import run_chunking
from codegraph.retrieval.bm25 import BM25Encoder
from codegraph.retrieval.embeddings import VoyageEmbeddings
from codegraph.retrieval.index import (
    DENSE_VECTORS,
    SPARSE_VECTORS,
    IndexFingerprint,
    IndexMismatchError,
    UpdateInProgressError,
    bm25_totals_for,
    build_index,
    read_index_info,
)
from codegraph.retrieval.retriever import HybridRetriever
from codegraph.retrieval.update import UpdateError, apply_update, plan_update
from tests.test_ingestion_update import INCLUDE, MAX_TOKENS, REPO, build_history, checkout

pytestmark = pytest.mark.filterwarnings("ignore:Payload indexes have no effect")

DIM = 8
LIVE = "live"


class HashVoyage:
    """A Voyage stand-in: each text gets its own vector, the same every time."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    def embed(self, texts: list[str], **kwargs: Any) -> SimpleNamespace:
        self.sent.extend(texts)
        vectors = []
        for text in texts:
            digest = hashlib.sha256(text.encode()).digest()
            vectors.append([b / 255 - 0.5 for b in digest[: kwargs["output_dimension"]]])
        return SimpleNamespace(embeddings=vectors, total_tokens=sum(len(t) for t in texts))


def make_embedder() -> tuple[VoyageEmbeddings, HashVoyage]:
    fake = HashVoyage()
    embedder = VoyageEmbeddings(
        fake,
        "voyage-code-4",
        DIM,
        cache=None,
        count_tokens=lambda texts: [len(t) for t in texts],
        price_per_mtok=0.12,
    )
    return embedder, fake


@pytest.fixture(scope="module")
def versions(tmp_path_factory: pytest.TempPathFactory) -> list[tuple[str, list[Chunk]]]:
    """(commit, chunks) at every commit of the fixture repo."""
    root, commits = build_history(tmp_path_factory.mktemp("index-history") / "repo")
    out_dir = tmp_path_factory.mktemp("chunks")
    out = []
    for commit in commits:
        checkout(root, commit)
        output = run_chunking(
            root,
            repo=REPO,
            commit=commit,
            include=INCLUDE,
            exclude=[],
            max_tokens=MAX_TOKENS,
            chunks_dir=out_dir,
        )
        from codegraph.ingestion.chunk import read_chunks

        out.append((commit, read_chunks(output.chunks_path)))
    return out


def fingerprint(commit: str) -> IndexFingerprint:
    return IndexFingerprint(
        repo=REPO,
        commit=commit,
        chunks_sha256=hashlib.sha256(commit.encode()).hexdigest(),
        embedding_model="voyage-code-4",
        embedding_dimension=DIM,
        bm25_k1=1.2,
        bm25_b=0.75,
    )


def full_build(client: QdrantClient, name: str, commit: str, chunks: list[Chunk], **kwargs: Any):
    embedder, _ = make_embedder()
    return build_index(client, name, chunks, embedder, fingerprint(commit), recreate=True, **kwargs)


def update(client: QdrantClient, commit: str, chunks: list[Chunk], embedder=None, **kwargs: Any):
    embedder = embedder or make_embedder()[0]
    plan = plan_update(client, LIVE, chunks, fingerprint(commit), embedder, **kwargs)
    return plan, apply_update(client, plan, embedder)


def snapshot(client: QdrantClient, name: str) -> dict[str, Any]:
    points = {}
    offset = None
    while True:
        records, offset = client.scroll(
            name, limit=1000, offset=offset, with_payload=True, with_vectors=True
        )
        for r in records:
            vectors = {}
            for key, value in (r.vector or {}).items():
                if key in SPARSE_VECTORS.values():
                    vectors[key] = dict(zip(value.indices, value.values, strict=True))
                else:
                    vectors[key] = np.asarray(value, dtype=np.float32)
            points[str(r.id)] = (r.payload, vectors)
        if offset is None:
            break
    info = read_index_info(client, name)
    assert info is not None
    return {"points": points, "info": info}


def assert_equal_collections(client: QdrantClient, a: str, b: str) -> None:
    left, right = snapshot(client, a), snapshot(client, b)
    assert left["points"].keys() == right["points"].keys()
    for pid, (payload, vectors) in left["points"].items():
        other_payload, other_vectors = right["points"][pid]
        assert payload == other_payload, payload["chunk_id"]
        assert vectors.keys() == other_vectors.keys()
        for name in SPARSE_VECTORS.values():
            assert vectors[name] == other_vectors[name], (payload["chunk_id"], name)
        for name in DENSE_VECTORS.values():
            diff = np.max(np.abs(vectors[name] - other_vectors[name]))
            assert diff <= 1e-6, (payload["chunk_id"], name, diff)
    li, ri = left["info"], right["info"]
    assert li.fingerprint == ri.fingerprint
    assert li.bm25 == ri.bm25
    assert li.bm25_current == ri.bm25_current
    assert li.update_in_progress is None and ri.update_in_progress is None


def reference(client: QdrantClient, commit: str, chunks: list[Chunk]) -> None:
    """A full build of the target chunks with the live collection's BM25 pivot."""
    info = read_index_info(client, LIVE)
    assert info is not None
    full_build(client, "reference", commit, chunks, bm25_pivot=info.bm25)


@pytest.mark.parametrize("threshold", [1.0, 0.01])
def test_each_update_equals_a_full_build(versions, threshold: float) -> None:
    client = QdrantClient(":memory:")
    commit, chunks = versions[0]
    full_build(client, LIVE, commit, chunks)
    refreshed = 0
    for (_, _), (commit, chunks) in itertools.pairwise(versions):
        plan, report = update(client, commit, chunks, drift_threshold=threshold)
        refreshed += plan.refresh
        assert report.points == len(chunks)
        assert plan.bm25_current == bm25_totals_for(chunks)  # the deltas are exact
        reference(client, commit, chunks)
        assert_equal_collections(client, LIVE, "reference")
        if plan.refresh:  # a refreshed pivot is the corpus' own: a plain full build
            full_build(client, "plain", commit, chunks)
            assert_equal_collections(client, LIVE, "plain")
    # A small repo drifts a lot: 1% refreshes, 100% never does.
    assert (refreshed > 0) == (threshold < 1.0)


def test_one_jump_equals_a_full_build(versions) -> None:
    client = QdrantClient(":memory:")
    full_build(client, LIVE, *versions[0])
    update(client, *versions[-1], drift_threshold=1.0)
    reference(client, *versions[-1])
    assert_equal_collections(client, LIVE, "reference")


def test_a_shifted_chunk_embeds_only_its_header_text(versions) -> None:
    client = QdrantClient(":memory:")
    full_build(client, LIVE, *versions[1])
    embedder, fake = make_embedder()
    commit, chunks = versions[2]  # a comment line added on top of pkg/a.py
    plan, _ = update(client, commit, chunks, embedder=embedder, drift_threshold=1.0)
    before = {c.chunk_id: c for c in versions[1][1]}
    shifted = [c for c in chunks if c.file_path == "pkg/a.py" and c.kind != "module"]
    assert shifted and all(before[c.chunk_id].source == c.source for c in shifted)
    expected = {embedding_text(c, True) for c in shifted}
    module = next(c for c in chunks if c.chunk_id == "pkg.a")  # its source has the new line
    expected |= {embedding_text(module, True), embedding_text(module, False)}
    assert set(fake.sent) == expected
    assert not plan.add and not plan.delete
    changed = {c.chunk.chunk_id: c.vectors for c in plan.change}
    assert changed[shifted[0].chunk_id] == ("dense_header", "bm25_header")


def test_a_moved_function_reuses_its_stored_vector(versions) -> None:
    client = QdrantClient(":memory:")
    full_build(client, LIVE, *versions[3])
    embedder, fake = make_embedder()
    commit, chunks = versions[4]  # g moved from pkg/a.py to pkg/c.py
    plan, _ = update(client, commit, chunks, embedder=embedder, drift_threshold=1.0)
    g = next(c for c in chunks if c.chunk_id == "pkg.c.g")
    assert g in plan.add
    assert embedding_text(g, False) not in fake.sent  # the source, reused from pkg.a.g
    assert embedding_text(g, True) in fake.sent  # the header names the new file
    reference(client, commit, chunks)
    assert_equal_collections(client, LIVE, "reference")


def test_a_crash_before_the_deletes_resumes_without_embedding_again(versions, monkeypatch) -> None:
    client = QdrantClient(":memory:")
    full_build(client, LIVE, *versions[2])
    commit, chunks = versions[3]  # files added, deleted and renamed
    embedder, fake = make_embedder()
    plan = plan_update(client, LIVE, chunks, fingerprint(commit), embedder, refresh_bm25=True)
    assert plan.delete and plan.add and plan.refresh

    def crash(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("killed")

    monkeypatch.setattr(client, "delete", crash)
    with pytest.raises(RuntimeError, match="killed"):
        apply_update(client, plan, embedder)
    monkeypatch.undo()
    info = read_index_info(client, LIVE)
    assert info is not None and info.update_in_progress["to"] == commit
    with pytest.raises(RuntimeError, match="unfinished update"):
        HybridRetriever.from_collection(client, LIVE, embedder)
    with pytest.raises(UpdateInProgressError):
        build_index(client, LIVE, chunks, embedder, fingerprint(commit))

    sent_before = len(fake.sent)
    again = plan_update(client, LIVE, chunks, fingerprint(commit), embedder)
    assert again.resumed and again.base_commit == versions[2][0]
    assert again.to_embed == [] and not again.add  # every new point is already there
    assert again.delete == plan.delete
    assert again.bm25_pivot == plan.bm25_pivot and again.refresh
    apply_update(client, again, embedder)
    assert len(fake.sent) == sent_before
    reference(client, commit, chunks)
    assert_equal_collections(client, LIVE, "reference")


def test_a_refresh_encodes_each_point_once(versions, monkeypatch) -> None:
    client = QdrantClient(":memory:")
    full_build(client, LIVE, *versions[0])
    calls = []
    original = BM25Encoder.encode_document

    def counting(self: BM25Encoder, text: str) -> Any:
        calls.append(text)
        return original(self, text)

    monkeypatch.setattr(BM25Encoder, "encode_document", counting)
    commit, chunks = versions[1]
    plan, _ = update(client, commit, chunks, refresh_bm25=True)
    assert plan.refresh and plan.refresh_reason == "--refresh-bm25"
    assert len(calls) == 2 * len(chunks)
    full_build(client, "plain", commit, chunks)
    assert_equal_collections(client, LIVE, "plain")


def test_an_index_built_before_stage_9_gets_its_totals_from_its_points(versions) -> None:
    client = QdrantClient(":memory:")
    full_build(client, LIVE, *versions[0])
    info = read_index_info(client, LIVE)
    assert info is not None
    legacy = {name: stats.model_dump(exclude={"total_length"}) for name, stats in info.bm25.items()}
    client.update_collection(LIVE, metadata={"bm25": legacy, "bm25_current": None})
    old = read_index_info(client, LIVE)
    assert old is not None and old.bm25_current is None
    assert all(s.total_length is None for s in old.bm25.values())
    plan, _ = update(client, *versions[1], drift_threshold=1.0)
    assert plan.bm25_pivot == info.bm25  # the exact pivot it was built with
    reference(client, *versions[1])
    assert_equal_collections(client, LIVE, "reference")


def test_an_update_to_the_same_chunks_does_nothing(versions) -> None:
    client = QdrantClient(":memory:")
    full_build(client, LIVE, *versions[0])
    embedder, fake = make_embedder()
    plan, report = update(client, *versions[0], embedder=embedder)
    assert plan.nothing_to_do and plan.unchanged == len(versions[0][1])
    assert fake.sent == [] and report.embedding["sent"] == 0


def test_another_model_or_dimension_needs_a_full_build(versions) -> None:
    client = QdrantClient(":memory:")
    full_build(client, LIVE, *versions[0])
    commit, chunks = versions[1]
    other = fingerprint(commit).model_copy(update={"bm25_k1": 1.5})
    with pytest.raises(IndexMismatchError, match="bm25_k1"):
        plan_update(client, LIVE, chunks, other, make_embedder()[0])


def test_an_unfinished_update_to_another_commit_is_refused(versions) -> None:
    client = QdrantClient(":memory:")
    full_build(client, LIVE, *versions[0])
    client.update_collection(LIVE, metadata={"update_in_progress": {"from": "x", "to": "y"}})
    with pytest.raises(UpdateError, match="unfinished update to y"):
        plan_update(client, LIVE, versions[1][1], fingerprint(versions[1][0]), make_embedder()[0])


def test_no_index_to_update(versions) -> None:
    with pytest.raises(UpdateError, match="no usable index"):
        plan_update(
            QdrantClient(":memory:"),
            LIVE,
            versions[0][1],
            fingerprint(versions[0][0]),
            make_embedder()[0],
        )


def test_the_plan_reports_costs_before_embedding(versions) -> None:
    client = QdrantClient(":memory:")
    full_build(client, LIVE, *versions[0])
    embedder, fake = make_embedder()
    commit, chunks = versions[1]
    plan = plan_update(client, LIVE, chunks, fingerprint(commit), embedder)
    assert fake.sent == []
    assert plan.tokens_to_embed == sum(len(t) for t in plan.to_embed)
    assert plan.cost_usd == pytest.approx(plan.tokens_to_embed * 0.12e-6)
    summary = plan.summary()
    assert summary["to_embed"] == len(plan.to_embed) and summary["base"] == versions[0][0]
