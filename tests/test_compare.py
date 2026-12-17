"""Comparing two collections (Stage 9.6), on Qdrant's local mode."""

import pytest
from qdrant_client import QdrantClient, models

from codegraph.retrieval.compare import _same_ranking, compare_collections, format_diff
from codegraph.retrieval.index import point_id, read_index_info
from tests.test_index_update import full_build, make_embedder, versions  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore:Payload indexes have no effect")


@pytest.fixture
def two(versions) -> tuple[QdrantClient, list]:  # noqa: F811 (the imported fixture)
    client = QdrantClient(":memory:")
    commit, chunks = versions[0]
    full_build(client, "a", commit, chunks)
    full_build(client, "b", commit, chunks)
    return client, chunks


def test_two_builds_of_the_same_chunks_are_equal(two) -> None:
    client, chunks = two
    embedder, _ = make_embedder()
    queries = ["double x", "class K method"]
    diff = compare_collections(
        client, "a", "b", queries=queries, query_vectors=[embedder.embed_query(q) for q in queries]
    )
    assert diff.equal, format_diff(diff)
    assert diff.dense_bit_equal == diff.dense_vectors == 2 * len(chunks)
    assert diff.queries_checked == 2 * 4
    assert "EQUAL" in format_diff(diff)


def test_every_kind_of_difference_is_listed(two) -> None:
    client, chunks = two
    first, second, third = chunks[0], chunks[1], chunks[2]
    client.set_payload("b", {"commit": "other"}, points=[point_id(first.chunk_id)], wait=True)
    client.update_vectors(
        "b",
        [
            models.PointVectors(
                id=point_id(second.chunk_id),
                vector={"bm25_source": models.SparseVector(indices=[1], values=[1.0])},
            )
        ],
        wait=True,
    )
    record = client.retrieve("b", [point_id(third.chunk_id)], with_vectors=["dense_header"])[0]
    nudged = [x + 0.01 for x in record.vector["dense_header"]]
    client.update_vectors(
        "b",
        [models.PointVectors(id=point_id(third.chunk_id), vector={"dense_header": nudged})],
        wait=True,
    )
    client.delete("b", models.PointIdsList(points=[point_id(chunks[3].chunk_id)]), wait=True)
    client.update_collection("b", metadata={"update_in_progress": {"from": "x", "to": "y"}})
    diff = compare_collections(client, "a", "b")
    assert not diff.equal
    assert diff.payloads == [first.chunk_id]
    assert diff.sparse == [f"{second.chunk_id} bm25_source"]
    assert len(diff.dense) == 1 and diff.dense[0].startswith(f"{third.chunk_id} dense_header")
    assert diff.only_a == [chunks[3].chunk_id] and diff.only_b == []
    assert diff.metadata == ["b carries an update_in_progress marker"]
    assert "DIFFERENT" in format_diff(diff)


def test_a_dense_tolerance_allows_tiny_differences(two) -> None:
    client, chunks = two
    record = client.retrieve("b", [point_id(chunks[0].chunk_id)], with_vectors=["dense_source"])[0]
    nudged = list(record.vector["dense_source"])
    nudged[0] += 1e-7
    client.update_vectors(
        "b",
        [models.PointVectors(id=point_id(chunks[0].chunk_id), vector={"dense_source": nudged})],
        wait=True,
    )
    assert not compare_collections(client, "a", "b").equal
    tolerant = compare_collections(client, "a", "b", dense_tolerance=1e-6)
    assert tolerant.equal and tolerant.dense_bit_equal < tolerant.dense_vectors


def test_metadata_differences_are_named(two) -> None:
    client, _ = two
    info = read_index_info(client, "b")
    assert info is not None and info.fingerprint is not None
    other = info.fingerprint.model_copy(update={"commit": "c" * 40})
    client.update_collection(
        "b", metadata={"fingerprint": other.model_dump(), "bm25_current": None}
    )
    diff = compare_collections(client, "a", "b")
    assert diff.metadata == ["fingerprint: commit", "bm25_current"]


def test_a_missing_collection_is_an_error(two) -> None:
    client, _ = two
    with pytest.raises(ValueError, match="no collection named 'nope'"):
        compare_collections(client, "a", "nope")


def scored(*pairs: tuple[str, float]) -> list[models.ScoredPoint]:
    return [models.ScoredPoint(id=i, version=0, score=s) for i, s in pairs]


def test_ties_may_come_back_in_any_order() -> None:
    a = scored(("p1", 3.0), ("p2", 2.0), ("p3", 2.0), ("p4", 1.0))
    b = scored(("p1", 3.0), ("p3", 2.0), ("p2", 2.0), ("p5", 1.0))  # p4/p5 tie at the cut
    assert _same_ranking(a, b)
    assert not _same_ranking(a, scored(("p1", 3.0), ("p2", 2.0), ("p6", 2.0), ("p4", 1.0)))
    assert not _same_ranking(a, scored(("p1", 3.0), ("p2", 2.5), ("p3", 2.0), ("p4", 1.0)))
    assert _same_ranking([], [])


def test_scores_may_differ_in_their_last_bits() -> None:
    a = scored(("p1", 21.529005), ("p2", 21.0))
    b = scored(("p1", 21.529003), ("p2", 21.0))  # summed in another segment order
    assert _same_ranking(a, b)
    assert not _same_ranking(a, scored(("p1", 21.52), ("p2", 21.0)))  # an IDF shift
