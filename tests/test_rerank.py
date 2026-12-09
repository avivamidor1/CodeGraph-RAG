from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import voyageai
from langchain_core.documents import Document
from pydantic import ValidationError
from qdrant_client import QdrantClient

from codegraph.config import Settings
from codegraph.retrieval.cache import BytesCache
from codegraph.retrieval.rerank import RerankScores, VoyageReranker
from codegraph.retrieval.retriever import HybridRetriever, RetrievalConfig
from tests.test_retriever import COLLECTION, chunks, client, keyword_embedder  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore:Payload indexes have no effect")


class FakeRerankClient:
    """Scores a document by how many of the query's words it contains."""

    def __init__(self, refuse: set[str] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.refuse = refuse or set()

    def rerank(self, query: str, documents: list[str], model: str) -> SimpleNamespace:
        self.calls.append({"query": query, "documents": list(documents), "model": model})
        if model in self.refuse:
            raise voyageai.error.InvalidRequestError(f"Model {model} is not supported")
        words = query.lower().split()
        bonus = 0.5 if model == "rerank-2.5" else 0.0
        results = [
            SimpleNamespace(index=i, relevance_score=sum(w in d.lower() for w in words) + bonus)
            for i, d in enumerate(documents)
        ]
        results.sort(key=lambda r: -r.relevance_score)
        tokens = len(query) * len(documents) + sum(len(d) for d in documents)
        return SimpleNamespace(results=results, total_tokens=tokens)


def reranker(tmp_path: Path | None = None, **kwargs: Any) -> VoyageReranker:
    fields: dict[str, Any] = {
        "client": FakeRerankClient(),
        "model": "rerank-3",
        "fallback_model": "rerank-2.5",
        "cache": BytesCache(tmp_path / "r.sqlite") if tmp_path else None,
        "prices_per_mtok": {"rerank-3": 0.05, "rerank-2.5": 0.05},
    }
    return VoyageReranker(**{**fields, **kwargs})


DOCS = ["def add(a, b)", "route dependency solver", "dependency cache per request", "unrelated"]


# --- Scores and order -----------------------------------------------------------------------


def test_scores_follow_input_order_and_order_ranks_them() -> None:
    result = reranker().rerank("dependency cache", DOCS)
    assert result.scores == [0.0, 1.0, 2.0, 0.0]
    assert result.order() == [2, 1, 0, 3]  # ties keep the input order
    assert result.model == "rerank-3"
    assert RerankScores(scores=[], model="m").order() == []


def test_compress_documents_keeps_top_k_with_scores() -> None:
    docs = [Document(page_content=text, metadata={"n": i}) for i, text in enumerate(DOCS)]
    out = reranker(top_k=2).compress_documents(docs, "dependency cache")
    assert [d.metadata["n"] for d in out] == [2, 1]
    assert out[0].metadata["rerank_score"] == 2.0 and out[0].metadata["rerank_model"] == "rerank-3"
    assert "rerank_score" not in docs[2].metadata  # the input documents are not changed


def test_too_many_documents_is_an_error() -> None:
    with pytest.raises(ValueError, match="at most 1000"):
        reranker().rerank("q", ["d"] * 1001)


def test_a_missing_score_is_an_error() -> None:
    class Partial(FakeRerankClient):
        def rerank(self, query: str, documents: list[str], model: str) -> SimpleNamespace:
            response = super().rerank(query, documents, model)
            response.results = response.results[:-1]
            return response

    with pytest.raises(RuntimeError, match="scored 3 of 4"):
        reranker(client=Partial()).rerank("q", DOCS)


# --- Cache ----------------------------------------------------------------------------------------


def test_scores_are_cached_per_document(tmp_path: Path) -> None:
    r = reranker(tmp_path)
    r.rerank("dependency", DOCS[:2])
    r.rerank("dependency", DOCS)  # a deeper list: only the two new documents are sent
    r.rerank("dependency", DOCS[1:3])  # all cached
    sent = [call["documents"] for call in r.client.calls]
    assert sent == [DOCS[:2], DOCS[2:]]
    assert r.usage.as_dict() | {"cost_usd": 0} == {
        "calls": 3,
        "documents": 8,
        "cache_hits": 4,
        "requests": 2,
        "tokens": r.usage.tokens,
        "cost_usd": 0,
        "models": ["rerank-3"],
    }


def test_the_cache_separates_queries_and_models(tmp_path: Path) -> None:
    cache = BytesCache(tmp_path / "r.sqlite")
    first = reranker(cache=cache)
    first.rerank("dependency", DOCS)
    first.rerank("cache", DOCS)
    assert len(first.client.calls) == 2
    other_model = reranker(cache=cache, model="rerank-3-lite")
    other_model.rerank("dependency", DOCS)
    assert len(other_model.client.calls) == 1
    again = reranker(cache=cache)
    assert again.rerank("dependency", DOCS).scores == first.rerank("dependency", DOCS).scores
    assert again.client.calls == []


# --- Fallback ----------------------------------------------------------------------------------


def test_falls_back_once_and_stays_on_the_fallback() -> None:
    r = reranker(client=FakeRerankClient(refuse={"rerank-3"}))
    result = r.rerank("dependency", DOCS)
    assert result.model == "rerank-2.5" and r.active_model == "rerank-2.5"
    assert result.scores == [0.5, 1.5, 1.5, 0.5]
    r.rerank("cache", DOCS)
    assert [c["model"] for c in r.client.calls] == ["rerank-3", "rerank-2.5", "rerank-2.5"]
    assert r.usage.models == {"rerank-2.5"} and r.usage.calls == 2


def test_a_fallback_never_mixes_two_models_scores(tmp_path: Path) -> None:
    cache = BytesCache(tmp_path / "r.sqlite")
    reranker(cache=cache).rerank("dependency", DOCS[:2])  # rerank-3 scores now cached
    r = reranker(cache=cache, client=FakeRerankClient(refuse={"rerank-3"}))
    result = r.rerank("dependency", DOCS)  # 2 cached rerank-3 scores, 2 new ones refused
    assert result.model == "rerank-2.5"
    assert result.scores == [0.5, 1.5, 1.5, 0.5]  # all four from the fallback
    assert r.usage.calls == 1 and r.usage.documents == 4


def test_without_a_fallback_the_refusal_is_raised() -> None:
    r = reranker(client=FakeRerankClient(refuse={"rerank-3"}), fallback_model=None)
    with pytest.raises(voyageai.error.InvalidRequestError):
        r.rerank("q", DOCS)


def test_other_errors_do_not_trigger_the_fallback() -> None:
    class Down(FakeRerankClient):
        def rerank(self, *args: Any, **kwargs: Any) -> SimpleNamespace:
            raise voyageai.error.ServiceUnavailableError("down")

    r = reranker(client=Down())
    with pytest.raises(voyageai.error.ServiceUnavailableError):
        r.rerank("q", DOCS)
    assert r.active_model == "rerank-3"


# --- Tracing and cost --------------------------------------------------------------------------


def test_each_request_is_a_generation_with_cost() -> None:
    observations: list[dict[str, Any]] = []

    class Span:
        def __init__(self, fields: dict[str, Any]) -> None:
            self.fields = fields

        def update(self, **fields: Any) -> None:
            self.fields.update(fields)

        def __enter__(self) -> "Span":
            return self

        def __exit__(self, *_: Any) -> None:
            observations.append(self.fields)

    class FakeLangfuse:
        def start_as_current_observation(self, **fields: Any) -> Span:
            return Span(fields)

    r = reranker(langfuse=FakeLangfuse())
    r.rerank("dependency", DOCS)
    (obs,) = observations
    assert (obs["as_type"], obs["name"], obs["model"]) == (
        "generation",
        "voyage-rerank",
        "rerank-3",
    )
    tokens = r.usage.tokens
    assert obs["usage_details"] == {"input": tokens}
    assert obs["cost_details"]["total"] == pytest.approx(tokens * 0.05 / 1_000_000)
    assert r.usage.cost_usd == pytest.approx(tokens * 0.05 / 1_000_000)


def test_settings_build_the_reranker(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, voyage_api_key="k", data_dir=tmp_path)
    r = VoyageReranker.from_settings(settings)
    assert (r.model, r.fallback_model) == ("rerank-3", "rerank-2.5")
    assert r.cache is not None and r.cache.path == tmp_path / "cache" / "rerank.sqlite"
    assert r.prices_per_mtok["rerank-2.5"] == 0.05


# --- In the retriever ----------------------------------------------------------------------------


def test_config_checks_rerank_depth() -> None:
    with pytest.raises(ValidationError, match="rerank_depth"):
        RetrievalConfig(rerank=True, rerank_depth=10, top_k=20)
    assert RetrievalConfig(rerank=False, rerank_depth=10, top_k=20).top_k == 20


def test_reranking_needs_a_reranker(client: QdrantClient) -> None:  # noqa: F811
    r = HybridRetriever.from_collection(client, COLLECTION, keyword_embedder())
    with pytest.raises(ValueError, match="no reranker"):
        r.search("work", RetrievalConfig(rerank=True))


def test_the_retriever_reranks_the_fused_top(client: QdrantClient) -> None:  # noqa: F811
    rr = reranker()
    r = HybridRetriever.from_collection(client, COLLECTION, keyword_embedder(), reranker=rr)
    plain = r.search("describe a number", RetrievalConfig(top_k=10))
    result = r.search("describe a number", RetrievalConfig(top_k=3, rerank=True, rerank_depth=6))
    (call,) = rr.client.calls
    assert len(call["documents"]) == min(6, len(plain.chunks))
    assert result.rerank_model == "rerank-3" and len(result.chunks) == 3
    assert [c.rank for c in result.chunks] == [1, 2, 3]
    scores = [c.rerank_score for c in result.chunks]
    assert scores == sorted(scores, reverse=True) and all(
        c.score == c.rerank_score for c in result.chunks
    )
    fused = {c.chunk.chunk_id: c.fused_rank for c in plain.chunks}
    assert all(fused[c.chunk.chunk_id] == c.fused_rank <= 6 for c in result.chunks)
    assert plain.rerank_model is None and all(c.rerank_score is None for c in plain.chunks)


# --- Against Voyage ------------------------------------------------------------------------------


@pytest.mark.integration
def test_real_rerank_scores_and_cache(tmp_path: Path) -> None:
    settings = Settings()
    if settings.voyage_api_key is None:
        pytest.skip("VOYAGE_API_KEY is not set")
    r = VoyageReranker.from_settings(settings.model_copy(update={"data_dir": tmp_path}))
    query = "Where are a route's dependencies resolved for each request?"
    docs = [
        "def add(a: int, b: int) -> int:\n    return a + b",
        "async def solve_dependencies(*, request, dependant, ...):\n    # resolve sub-dependencies",
        "# Testing\n\nUse TestClient to call your app.",
    ]
    result = r.rerank(query, docs)
    assert result.model == settings.reranker_model and result.order()[0] == 1
    # A document's score does not depend on the others in the request (checked on the API).
    alone = VoyageReranker.from_settings(settings.model_copy(update={"data_dir": tmp_path / "b"}))
    assert alone.rerank(query, docs[1:2]).scores[0] == pytest.approx(result.scores[1], abs=1e-3)
    r.rerank(query, docs)
    assert r.usage.requests == 1 and r.usage.cache_hits == 3


# --- 3.8: test-chunk strategies in the retriever ---------------------------------------------


def test_strategy_settings_are_checked() -> None:
    with pytest.raises(ValidationError, match="needs rerank"):
        RetrievalConfig(test_quota=5)
    with pytest.raises(ValidationError, match="leave room"):
        RetrievalConfig(rerank=True, rerank_depth=20, test_quota=20)
    with pytest.raises(ValidationError):
        RetrievalConfig(test_weight=0)
    with pytest.raises(ValidationError):
        RetrievalConfig(test_weight=1.5)
    assert RetrievalConfig(test_weight=0.5).weight_of("test") == 0.5
    assert RetrievalConfig(test_weight=0.5).weight_of("library") == 1.0


def test_quota_filters_split_tests_from_the_rest() -> None:
    from codegraph.retrieval.filters import SearchFilter
    from codegraph.retrieval.retriever import quota_filters

    others, tests = quota_filters(SearchFilter(kinds=("function",)))
    assert others.exclude_source_kinds == ("test",) and others.kinds == ("function",)
    assert tests.source_kinds == ("test",) and tests.kinds == ("function",)
    for bad in (
        SearchFilter(source_kinds=("library",)),
        SearchFilter(exclude_source_kinds=("test",)),
        SearchFilter(is_test=False),
    ):
        with pytest.raises(ValueError, match="test quota"):
            quota_filters(bad)


def test_a_test_weight_lowers_test_chunks_in_fusion(client: QdrantClient) -> None:  # noqa: F811
    r = HybridRetriever.from_collection(client, COLLECTION, keyword_embedder())
    plain = r.search("work", RetrievalConfig(top_k=10))
    weighted = r.search("work", RetrievalConfig(top_k=10, test_weight=0.5))
    for c in weighted.chunks:
        expected = sum(1 / (60 + rank) for rank in c.ranks.values())
        factor = 0.5 if c.chunk.source_kind == "test" else 1.0
        assert c.score == pytest.approx(expected * factor)

    def first_test(result: Any) -> int:
        return next(c.rank for c in result.chunks if c.chunk.source_kind == "test")

    assert first_test(weighted) > first_test(plain)


def test_a_test_weight_scales_rerank_scores(client: QdrantClient) -> None:  # noqa: F811
    rr = reranker()
    r = HybridRetriever.from_collection(client, COLLECTION, keyword_embedder(), reranker=rr)
    config = RetrievalConfig(top_k=5, rerank=True, rerank_depth=10, test_weight=0.25)
    result = r.search("work adds one", config)
    for c in result.chunks:
        factor = 0.25 if c.chunk.source_kind == "test" else 1.0
        assert c.score == pytest.approx(c.rerank_score * factor)
    assert [c.score for c in result.chunks] == sorted(
        (c.score for c in result.chunks), reverse=True
    )


def test_a_test_quota_fixes_the_rerank_pool(client: QdrantClient) -> None:  # noqa: F811
    rr = reranker()
    r = HybridRetriever.from_collection(client, COLLECTION, keyword_embedder(), reranker=rr)
    config = RetrievalConfig(top_k=5, rerank=True, rerank_depth=6, test_quota=2)
    result = r.search("work", config)
    (call,) = rr.client.calls
    assert len(call["documents"]) == 6
    pool_tests = sum("test code" in doc for doc in call["documents"])  # the test header line
    assert pool_tests == 2
    assert set(result.candidates) == {"dense", "sparse", "dense:test", "sparse:test"}
    tests = [c for c in result.chunks if c.chunk.source_kind == "test"]
    assert all(c.fused_rank > 4 for c in tests)  # the pool lists the others first
    assert all(set(c.ranks) <= {"dense:test", "sparse:test"} for c in tests)
