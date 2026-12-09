from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError
from qdrant_client import QdrantClient, models

from codegraph.config import Settings
from codegraph.ingestion.chunk import Chunk
from codegraph.ingestion.files import discover_files
from codegraph.ingestion.pipeline import chunk_files
from codegraph.retrieval.embeddings import VoyageEmbeddings
from codegraph.retrieval.filters import SearchFilter
from codegraph.retrieval.index import IndexFingerprint, build_index
from codegraph.retrieval.retriever import HybridRetriever, RetrievalConfig, rrf_fuse

pytestmark = pytest.mark.filterwarnings("ignore:Payload indexes have no effect")

REPO = Path(__file__).parent / "fixtures" / "eval_repo"
COMMIT = "0124309edd2a59c8413716739e267c4f4e6e2d14"
COLLECTION = "chunks"
KEYWORDS = ("work", "describe", "run", "test")


class KeywordVoyage:
    """A fake Voyage whose vectors count a few keywords, so dense search means something."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def embed(self, texts: list[str], **kwargs: Any) -> SimpleNamespace:
        self.calls.append({"texts": list(texts), **kwargs})
        vectors = [[text.lower().count(word) + 0.01 for word in KEYWORDS] for text in texts]
        return SimpleNamespace(embeddings=vectors, total_tokens=sum(len(t) for t in texts))


def keyword_embedder() -> VoyageEmbeddings:
    return VoyageEmbeddings(
        KeywordVoyage(), "voyage-code-4", len(KEYWORDS), count_tokens=lambda t: [1] * len(t)
    )


@pytest.fixture(scope="module")
def chunks() -> list[Chunk]:
    files = discover_files(REPO, include=["pkg/**/*.py", "tests/**/*.py", "docs/en/**/*.md"])
    return chunk_files(files, repo="pkg", commit=COMMIT, max_tokens=1500).chunks


@pytest.fixture(scope="module")
def client(chunks: list[Chunk]) -> QdrantClient:
    client = QdrantClient(":memory:")
    fingerprint = IndexFingerprint(
        repo="pkg",
        commit=COMMIT,
        chunks_sha256="a" * 64,
        embedding_model="voyage-code-4",
        embedding_dimension=len(KEYWORDS),
        bm25_k1=1.2,
        bm25_b=0.75,
    )
    build_index(client, COLLECTION, chunks, keyword_embedder(), fingerprint)
    return client


def retriever(client: QdrantClient, **kwargs: Any) -> HybridRetriever:
    return HybridRetriever.from_collection(client, COLLECTION, keyword_embedder(), **kwargs)


# --- Fusion --------------------------------------------------------------------------------


def test_rrf_adds_reciprocal_ranks() -> None:
    fused = dict(rrf_fuse({"dense": ["a", "b", "c"], "sparse": ["b", "d"]}, k=60))
    assert fused["b"] == pytest.approx(1 / 62 + 1 / 61)
    assert fused["a"] == pytest.approx(1 / 61)
    assert fused["d"] == pytest.approx(1 / 62)
    assert list(dict(rrf_fuse({"x": ["a", "b"], "y": ["b", "a"]}, k=60))) == ["a", "b"]


def test_rrf_breaks_ties_by_best_rank_then_id() -> None:
    # a and c both score 1/61 + nothing; "a" and "c" tie on best rank too, so ids decide.
    order = [item for item, _ in rrf_fuse({"x": ["c", "b"], "y": ["a"]}, k=60)]
    assert order == ["a", "c", "b"]


def test_rrf_weights_scale_scores() -> None:
    fused = rrf_fuse({"x": ["test_a", "lib_b"]}, k=60, weight=lambda i: 0.5 if "test" in i else 1)
    assert [item for item, _ in fused] == ["lib_b", "test_a"]
    assert dict(fused)["test_a"] == pytest.approx(0.5 / 61)


# --- Configuration and filters ----------------------------------------------------------------


def test_config_lists_and_vector_names() -> None:
    assert RetrievalConfig().lists == ("dense", "sparse")
    assert RetrievalConfig(mode="dense").lists == ("dense",)
    assert RetrievalConfig(header=False).vector_name("dense") == "dense_source"
    assert RetrievalConfig().vector_name("sparse") == "bm25_header"
    with pytest.raises(ValidationError, match="top_k"):
        RetrievalConfig(prefetch_limit=10, top_k=20)
    with pytest.raises(ValidationError):
        RetrievalConfig(mode="vector")  # type: ignore[arg-type]


def test_filters_turn_into_qdrant_filters() -> None:
    assert SearchFilter().to_qdrant() is None and SearchFilter().is_empty
    f = SearchFilter(exclude_source_kinds=("test",), kinds=("function", "method"), is_test=False)
    qdrant = f.to_qdrant()
    assert qdrant is not None and qdrant.must is not None and qdrant.must_not is not None
    assert [c.key for c in qdrant.must] == ["kind", "is_test"]
    assert qdrant.must_not[0].match == models.MatchAny(any=["test"])
    assert f.describe() == {
        "exclude_source_kinds": ["test"],
        "kinds": ["function", "method"],
        "is_test": False,
    }
    with pytest.raises(ValidationError, match="both included and excluded"):
        SearchFilter(source_kinds=("test",), exclude_source_kinds=("test",))


# --- Searching ------------------------------------------------------------------------------


def test_sparse_search_finds_a_name(client: QdrantClient) -> None:
    result = retriever(client).search("describe", RetrievalConfig(mode="sparse", top_k=5))
    assert result.chunk_ids[0] in {"pkg.core.describe", "docs/en/docs/guide.md#describe"}
    assert "pkg.core.describe" in result.chunk_ids
    assert all(set(c.ranks) == {"sparse"} for c in result.chunks)
    assert result.candidates["sparse"] >= len(result.chunks)


def test_dense_search_uses_the_query_input_type(client: QdrantClient) -> None:
    r = retriever(client)
    result = r.search("run run run", RetrievalConfig(mode="dense", top_k=3))
    assert r.embedder.client.calls[-1]["input_type"] == "query"  # type: ignore[attr-defined]
    assert {"pkg.core.Base.run", "pkg.core.Child.run"} <= set(result.chunk_ids[:3])
    assert all(set(c.ranks) == {"dense"} for c in result.chunks)


def test_hybrid_fuses_both_lists(client: QdrantClient) -> None:
    result = retriever(client).search("describe work", RetrievalConfig(top_k=10))
    assert set(result.candidates) == {"dense", "sparse"}
    for chunk in result.chunks:
        expected = sum(1 / (60 + rank) for rank in chunk.ranks.values())
        assert chunk.score == pytest.approx(expected)
    assert [c.rank for c in result.chunks] == list(range(1, len(result.chunks) + 1))
    assert result.chunks == sorted(result.chunks, key=lambda c: -c.score)
    assert result.elapsed_ms > 0


def test_the_header_switch_picks_the_vectors(client: QdrantClient) -> None:
    seen: list[str] = []
    real = client.query_batch_points

    def spy(collection: str, requests: list[models.QueryRequest], **kw: Any) -> Any:
        seen.extend(str(r.using) for r in requests)
        return real(collection, requests, **kw)

    r = retriever(client)
    client.query_batch_points = spy  # type: ignore[method-assign]
    try:
        r.search("work", RetrievalConfig(header=False))
        r.search("work", RetrievalConfig(header=True))
    finally:
        del client.query_batch_points
    assert seen == ["dense_source", "bm25_source", "dense_header", "bm25_header"]


def test_filters_apply_inside_the_search(client: QdrantClient) -> None:
    r = retriever(client)
    no_tests = r.search("work", search_filter=SearchFilter(exclude_source_kinds=("test",)))
    assert no_tests.chunks and all(c.chunk.source_kind != "test" for c in no_tests.chunks)
    only_tests = r.search("work", search_filter=SearchFilter(source_kinds=("test",)))
    assert only_tests.chunks and all(c.chunk.source_kind == "test" for c in only_tests.chunks)
    # The retriever's own filter is the default; an explicit one replaces it.
    docs = retriever(client, search_filter=SearchFilter(source_kinds=("doc",)))
    assert all(c.chunk.source_kind == "doc" for c in docs.search("describe").chunks)


def test_a_query_of_stop_words_skips_bm25(client: QdrantClient) -> None:
    result = retriever(client).search("what is the", RetrievalConfig(mode="sparse"))
    assert result.chunks == [] and result.candidates == {}
    hybrid = retriever(client).search("what is the")
    assert set(hybrid.candidates) == {"dense"}


def test_invoke_returns_documents(client: QdrantClient, chunks: list[Chunk]) -> None:
    r = retriever(client, config=RetrievalConfig(top_k=3, header=False))
    documents = r.invoke("describe")
    assert len(documents) == 3
    first = documents[0]
    chunk = next(c for c in chunks if c.chunk_id == first.metadata["chunk_id"])
    assert first.id == chunk.chunk_id and first.page_content == chunk.source
    assert first.metadata["location"] == chunk.location and first.metadata["rank"] == 1
    with_header = retriever(client, config=RetrievalConfig(top_k=1)).invoke("describe")[0]
    chunk = next(c for c in chunks if c.chunk_id == with_header.metadata["chunk_id"])
    assert with_header.page_content == f"{chunk.header}\n{chunk.source}"


def test_from_collection_needs_an_index() -> None:
    with pytest.raises(RuntimeError, match="codegraph index"):
        HybridRetriever.from_collection(QdrantClient(":memory:"), "absent", keyword_embedder())


def test_every_step_is_traced(client: QdrantClient) -> None:
    opened: list[tuple[str, str]] = []
    outputs: dict[str, Any] = {}

    class Span:
        def __init__(self, name: str) -> None:
            self.name = name

        def update(self, **fields: Any) -> None:
            outputs.setdefault(self.name, fields.get("output"))

        def __enter__(self) -> "Span":
            return self

        def __exit__(self, *_: Any) -> None:
            pass

    class FakeLangfuse:
        def start_as_current_observation(self, *, name: str, as_type: str, **_: Any) -> Span:
            opened.append((as_type, name))
            return Span(name)

    langfuse = FakeLangfuse()
    embedder = keyword_embedder()
    embedder.langfuse = langfuse
    r = HybridRetriever.from_collection(client, COLLECTION, embedder, langfuse=langfuse)
    r.search("describe", RetrievalConfig(top_k=2))
    assert opened == [
        ("retriever", "retrieve"),
        ("span", "embed-query"),
        ("embedding", "voyage-embed"),
        ("span", "search"),
        ("span", "fuse"),
    ]
    assert len(outputs["retrieve"]["chunks"]) == 2
    assert set(outputs["search"]) == {"dense", "sparse"}
    assert outputs["embed-query"] == {"dimension": len(KEYWORDS), "cached": False}


# --- Against the real index ------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.parametrize(
    "query",
    [
        "Which functions call solve_dependencies?",
        "How do I return a custom status code from a path operation?",
        "test that dependency overrides work with sub-dependencies",
    ],
)
def test_our_rrf_matches_qdrant_server_rrf(query: str) -> None:
    settings = Settings()
    if settings.voyage_api_key is None:
        pytest.skip("VOYAGE_API_KEY is not set")
    client = QdrantClient(url=settings.qdrant_url)
    if not client.collection_exists(settings.qdrant_collection):
        pytest.skip("no index: run 'codegraph index'")
    r = HybridRetriever.from_collection(
        client, settings.qdrant_collection, VoyageEmbeddings.from_settings(settings)
    )
    config = RetrievalConfig(prefetch_limit=100, top_k=100)
    ours = r.search(query, config)
    requests = r._requests(query, config, SearchFilter())
    server = client.query_points(
        settings.qdrant_collection,
        prefetch=[
            models.Prefetch(query=req.query, using=req.using, limit=req.limit)
            for req in requests.values()
        ],
        # Qdrant counts ranks from 0: its k = 61 is our k = 60.
        query=models.RrfQuery(rrf=models.Rrf(k=config.rrf_k + 1)),
        limit=200,
        with_payload=["chunk_id"],
    ).points
    server_scores = {p.payload["chunk_id"]: p.score for p in server}
    for chunk in ours.chunks:
        assert server_scores[chunk.chunk.chunk_id] == pytest.approx(chunk.score, rel=1e-5)
    assert len(server_scores) == len(set(ours.chunk_ids) | set(server_scores))


def test_a_cached_query_vector_is_marked(client: QdrantClient, tmp_path: Path) -> None:
    from codegraph.retrieval.cache import BytesCache

    embedder = keyword_embedder()
    embedder.cache = BytesCache(tmp_path / "e.sqlite")
    r = HybridRetriever.from_collection(client, COLLECTION, embedder)
    r.search("work")
    calls = len(embedder.client.calls)  # type: ignore[attr-defined]
    r.search("work")
    assert len(embedder.client.calls) == calls  # type: ignore[attr-defined]
    assert embedder.usage.cache_hits == 1
