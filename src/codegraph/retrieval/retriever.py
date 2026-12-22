"""Hybrid retrieval: dense and BM25 candidate lists, fused with reciprocal rank fusion.

One question goes through these steps, each traced in Langfuse under a
``retrieve`` observation of type ``retriever``:

1. **Embed** the question with ``input_type="query"`` (dense and hybrid modes; an
   ``embed-query`` span, holding the Voyage ``embedding`` observation when the vector
   is not cached) and encode it for BM25 with the statistics stored in the collection.
2. **Search**: both candidate lists (``prefetch_limit`` each, 100 by default) come
   back from one ``query_batch_points`` call, with the metadata filter applied
   inside each search.
3. **Fuse** with reciprocal rank fusion on our side,
   ``score(d) = w(d) * sum over lists of 1 / (k + rank)``, ranks counted from 1 and
   ``k = 60`` (Cormack et al.). ``w(d)`` is ``test_weight`` for test chunks and 1
   otherwise (3.8), which Qdrant's own fusion cannot do. With a ``test_quota``, test
   chunks and the rest are searched and fused apart, and the rerank pool takes a fixed
   number from each. Qdrant
   counts ranks from 0, so its ``Rrf(k=61)`` gives the same scores as ours with
   ``k = 60``; an integration test checks that.

4. **Rerank** (``rerank=True``): the top ``rerank_depth`` fused candidates (50 by
   default) are scored by the Voyage reranker on the same text the dense vector saw,
   and reordered by that score (times ``test_weight`` for test chunks). Candidates
   below the depth are dropped.

The context header is a query-time switch: ``header=True`` searches the
``dense_header`` and ``bm25_header`` vectors, ``False`` the ``*_source`` ones.
"""

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Self

from langchain_core.callbacks import CallbackManagerForRetrieverRun
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_core.retrievers import BaseRetriever
from pydantic import BaseModel, ConfigDict, Field, model_validator
from qdrant_client import QdrantClient, models

from codegraph.config import Settings, get_settings
from codegraph.ingestion.chunk import Chunk
from codegraph.ingestion.header import embedding_text
from codegraph.qdrant import connect_qdrant
from codegraph.retrieval.bm25 import BM25Encoder, BM25Stats
from codegraph.retrieval.embeddings import VoyageEmbeddings
from codegraph.retrieval.filters import SearchFilter
from codegraph.retrieval.index import (
    DENSE_VECTORS,
    SPARSE_VECTORS,
    chunk_from_payload,
    read_index_info,
)
from codegraph.retrieval.rerank import VoyageReranker
from codegraph.tracing import traced_span

Mode = Literal["dense", "sparse", "hybrid"]
ListName = Literal["dense", "sparse"]
TRACE_IDS = 20  # chunk ids per candidate list shown in a trace


class RetrievalConfig(BaseModel):
    """How one search runs. Frozen, so a run file can record it exactly."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    mode: Mode = "hybrid"
    header: bool = True  # search the vectors built with the context header
    prefetch_limit: int = Field(default=100, ge=1, le=1000)  # candidates per list
    rrf_k: int = Field(default=60, ge=1)
    top_k: int = Field(default=20, ge=1)
    rerank: bool = False
    rerank_depth: int = Field(default=50, ge=1, le=1000)  # fused candidates sent to the reranker
    # Test-chunk handling (3.8). Strategy 4: test chunks' scores are multiplied by this
    # at every step that orders candidates (fusion, and reranking when on).
    test_weight: float = Field(default=1.0, gt=0, le=1)
    # Strategy 3: the rerank candidates are this many test chunks plus
    # rerank_depth - test_quota other chunks, each group searched and fused on its own.
    test_quota: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _top_k_fits(self) -> Self:
        if self.top_k > self.prefetch_limit:
            raise ValueError("top_k cannot exceed prefetch_limit")
        if self.rerank and self.top_k > self.rerank_depth:
            raise ValueError("top_k cannot exceed rerank_depth")
        if self.test_quota is not None:
            if not self.rerank:
                raise ValueError("test_quota needs rerank: the reranker orders the mixed pool")
            if self.test_quota >= self.rerank_depth:
                raise ValueError("test_quota must leave room for other chunks in rerank_depth")
        return self

    @property
    def lists(self) -> tuple[ListName, ...]:
        return {"dense": ("dense",), "sparse": ("sparse",), "hybrid": ("dense", "sparse")}[
            self.mode
        ]

    def vector_name(self, which: ListName) -> str:
        return (DENSE_VECTORS if which == "dense" else SPARSE_VECTORS)[self.header]

    def weight_of(self, source_kind: str) -> float:
        return self.test_weight if source_kind == "test" else 1.0


TEST_GROUP = ":test"  # suffix of the candidate lists searched among test chunks only


# Configuration C, the default chosen in Stage 3: hybrid, rerank-3 over the top 50 fused,
# the context header on, test chunks unweighted.
DEFAULT_CONFIG = RetrievalConfig(mode="hybrid", rerank=True, rerank_depth=50)


def quota_filters(search_filter: SearchFilter) -> tuple[SearchFilter, SearchFilter]:
    """The filter for everything but test chunks, and the one for test chunks only."""
    if search_filter.source_kinds or "test" in search_filter.exclude_source_kinds:
        raise ValueError("a test quota needs a filter that admits both test and other chunks")
    if search_filter.is_test is not None:
        raise ValueError("a test quota cannot be combined with an is_test filter")
    others = search_filter.model_copy(
        update={"exclude_source_kinds": (*search_filter.exclude_source_kinds, "test")}
    )
    tests = search_filter.model_copy(update={"source_kinds": ("test",)})
    return others, tests


@dataclass(frozen=True)
class RetrievedChunk:
    chunk: Chunk
    rank: int  # final position, from 1
    score: float  # what the final order follows: the rerank score, or else the fused score
    ranks: dict[str, int]  # position in each candidate list it appeared in, from 1
    scores: dict[str, float]  # the raw score in each of those lists
    fused_rank: int  # position after fusion, from 1 (with a test quota: others first, then tests)
    fused_score: float
    rerank_score: float | None = None

    def to_document(self, header: bool) -> Document:
        chunk = self.chunk
        return Document(
            id=chunk.chunk_id,
            page_content=embedding_text(chunk, header),
            metadata={
                "chunk_id": chunk.chunk_id,
                "qualified_name": chunk.qualified_name,
                "kind": chunk.kind,
                "source_kind": chunk.source_kind,
                "location": chunk.location,
                "file_path": chunk.file_path,
                "start_line": chunk.start_line,
                "end_line": chunk.end_line,
                "rank": self.rank,
                "score": self.score,
                "ranks": self.ranks,
                "scores": self.scores,
                "fused_rank": self.fused_rank,
                "rerank_score": self.rerank_score,
            },
        )

    def trace_view(self) -> dict[str, Any]:
        return {
            "chunk_id": self.chunk.chunk_id,
            "location": self.chunk.location,
            "score": round(self.score, 6),
            "ranks": self.ranks,
            "fused_rank": self.fused_rank,
        }


@dataclass
class RetrievalResult:
    query: str
    config: RetrievalConfig
    search_filter: SearchFilter
    chunks: list[RetrievedChunk]
    candidates: dict[str, int] = field(default_factory=dict)  # list name -> how many came back
    rerank_model: str | None = None  # the model that reranked, when one did
    elapsed_ms: float = 0.0

    @property
    def chunk_ids(self) -> list[str]:
        return [c.chunk.chunk_id for c in self.chunks]


def rrf_fuse(
    lists: Mapping[str, Sequence[str]],
    k: int,
    weight: Callable[[str], float] | None = None,
) -> list[tuple[str, float]]:
    """Reciprocal rank fusion of ranked id lists, best first.

    Ties are broken by the best rank the id had in any list, then by the id, so the
    order never depends on dict or set ordering.
    """
    scores: dict[str, float] = {}
    best_rank: dict[str, int] = {}
    for ids in lists.values():
        for rank, item in enumerate(ids, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
            best_rank[item] = min(best_rank.get(item, rank), rank)
    if weight is not None:
        scores = {item: score * weight(item) for item, score in scores.items()}
    return sorted(scores.items(), key=lambda pair: (-pair[1], best_rank[pair[0]], pair[0]))


class HybridRetriever(BaseRetriever):
    """A LangChain retriever over the Qdrant index built by ``codegraph index``."""

    client: QdrantClient
    collection: str
    embedder: Embeddings
    bm25: dict[str, BM25Stats]
    config: RetrievalConfig = RetrievalConfig()
    search_filter: SearchFilter = SearchFilter()
    reranker: VoyageReranker | None = None  # needed by configurations with rerank=True
    langfuse: Any = None

    @classmethod
    def from_collection(
        cls, client: QdrantClient, collection: str, embedder: Embeddings, **kwargs: Any
    ) -> "HybridRetriever":
        """Read the BM25 statistics the collection was built with."""
        info = read_index_info(client, collection)
        if info is None or info.fingerprint is None:
            raise RuntimeError(f"no usable index in {collection!r}: run 'codegraph index'")
        if info.update_in_progress:
            raise RuntimeError(
                f"{collection!r} has an unfinished update ({info.update_in_progress}): "
                "finish it with 'codegraph index --update' before searching it"
            )
        missing = set(SPARSE_VECTORS.values()) - set(info.bm25)
        if missing:
            raise RuntimeError(f"{collection!r} has no BM25 statistics for {sorted(missing)}")
        return cls(
            client=client, collection=collection, embedder=embedder, bm25=info.bm25, **kwargs
        )

    @classmethod
    def from_settings(
        cls,
        settings: Settings | None = None,
        *,
        langfuse: Any = None,
        use_cache: bool = True,
        collection: str | None = None,
        **kwargs: Any,
    ) -> "HybridRetriever":
        """The retriever over ``collection`` (``QDRANT_COLLECTION`` unless named) with Voyage
        embeddings and reranker.

        The reranker makes no call until a configuration with ``rerank=True`` uses it.
        """
        settings = settings or get_settings()
        return cls.from_collection(
            connect_qdrant(settings, timeout=60),
            collection or settings.qdrant_collection,
            VoyageEmbeddings.from_settings(settings, use_cache=use_cache, langfuse=langfuse),
            reranker=VoyageReranker.from_settings(settings, use_cache=use_cache, langfuse=langfuse),
            langfuse=langfuse,
            **kwargs,
        )

    # --- LangChain's interface ---

    def _get_relevant_documents(
        self, query: str, *, run_manager: CallbackManagerForRetrieverRun
    ) -> list[Document]:
        result = self.search(query)
        return [chunk.to_document(result.config.header) for chunk in result.chunks]

    # --- The work ---

    def search(
        self,
        query: str,
        config: RetrievalConfig | None = None,
        search_filter: SearchFilter | None = None,
    ) -> RetrievalResult:
        """Run one search; ``config`` and ``search_filter`` override the retriever's own."""
        config = config or self.config
        search_filter = search_filter if search_filter is not None else self.search_filter
        if config.rerank and self.reranker is None:
            raise ValueError("this configuration reranks, but the retriever has no reranker")
        started = time.perf_counter()
        with traced_span(
            self.langfuse,
            "retrieve",
            as_type="retriever",
            input={
                "query": query,
                "config": config.model_dump(),
                "filter": search_filter.describe(),
            },
        ) as span:
            requests = self._requests(query, config, search_filter)
            lists = self._run_searches(requests, config)
            result = self._fuse(query, config, search_filter, lists)
            if config.rerank:
                self._rerank(result)
            result.elapsed_ms = (time.perf_counter() - started) * 1000
            span.update(
                output={
                    "chunks": [c.trace_view() for c in result.chunks],
                    "candidates": result.candidates,
                }
            )
        return result

    def _requests(
        self, query: str, config: RetrievalConfig, search_filter: SearchFilter
    ) -> dict[str, models.QueryRequest]:
        if config.test_quota is not None:
            others, tests = quota_filters(search_filter)
            groups = {"": others.to_qdrant(), TEST_GROUP: tests.to_qdrant()}
        else:
            groups = {"": search_filter.to_qdrant()}
        requests: dict[str, models.QueryRequest] = {}
        for which in config.lists:
            name = config.vector_name(which)
            if which == "dense":
                vector: Any = self._embed_query(query)
            else:
                vector = BM25Encoder(self.bm25[name]).encode_query(query)
                if not vector.indices:
                    continue  # nothing but stop words: BM25 has nothing to match
            for suffix, qdrant_filter in groups.items():
                requests[which + suffix] = models.QueryRequest(
                    query=vector,
                    using=name,
                    filter=qdrant_filter,
                    limit=config.prefetch_limit,
                    with_payload=True,
                )
        return requests

    def _embed_query(self, query: str) -> list[float]:
        """The query vector, in a span of its own: a cached vector makes no Voyage call,
        so without this span the trace would not show the step at all."""
        usage = getattr(self.embedder, "usage", None)
        hits_before = usage.cache_hits if usage is not None else 0
        with traced_span(
            self.langfuse,
            "embed-query",
            input={"model": getattr(self.embedder, "model", None)},
        ) as span:
            vector = self.embedder.embed_query(query)
            cached = usage is not None and usage.cache_hits > hits_before
            span.update(output={"dimension": len(vector), "cached": cached})
        return vector

    def _run_searches(
        self, requests: dict[str, models.QueryRequest], config: RetrievalConfig
    ) -> dict[str, list[models.ScoredPoint]]:
        with traced_span(
            self.langfuse,
            "search",
            input={
                "collection": self.collection,
                "vectors": {which: r.using for which, r in requests.items()},
                "limit": config.prefetch_limit,
            },
        ) as span:
            responses = (
                self.client.query_batch_points(self.collection, list(requests.values()))
                if requests
                else []
            )
            lists = {
                which: response.points for which, response in zip(requests, responses, strict=True)
            }
            span.update(
                output={
                    which: {
                        "count": len(points),
                        "top": [p.payload["chunk_id"] for p in points[:TRACE_IDS]],
                    }
                    for which, points in lists.items()
                }
            )
        return lists

    def _fuse(
        self,
        query: str,
        config: RetrievalConfig,
        search_filter: SearchFilter,
        lists: dict[str, list[models.ScoredPoint]],
    ) -> RetrievalResult:
        with traced_span(self.langfuse, "fuse", input={"method": "rrf", "k": config.rrf_k}) as span:
            payloads: dict[str, dict[str, Any]] = {}
            ranks: dict[str, dict[str, int]] = {}
            raw: dict[str, dict[str, float]] = {}
            for which, points in lists.items():
                for rank, point in enumerate(points, start=1):
                    chunk_id = point.payload["chunk_id"]
                    payloads.setdefault(chunk_id, point.payload)
                    ranks.setdefault(chunk_id, {})[which] = rank
                    raw.setdefault(chunk_id, {})[which] = point.score

            def weight(chunk_id: str) -> float:
                return config.weight_of(payloads[chunk_id]["source_kind"])

            def fuse(names: list[str], limit: int) -> list[tuple[str, float]]:
                id_lists = {n: [p.payload["chunk_id"] for p in lists[n]] for n in names}
                return rrf_fuse(id_lists, config.rrf_k, weight)[:limit]

            keep = config.rerank_depth if config.rerank else config.top_k
            if config.test_quota is None:
                fused = fuse(list(lists), keep)
            else:
                # Each group fused on its own; the pool is the others' top, then the tests'.
                test_lists = [n for n in lists if n.endswith(TEST_GROUP)]
                other_lists = [n for n in lists if not n.endswith(TEST_GROUP)]
                fused = fuse(other_lists, keep - config.test_quota) + fuse(
                    test_lists, config.test_quota
                )
            chunks = [
                RetrievedChunk(
                    chunk=chunk_from_payload(payloads[chunk_id]),
                    rank=position,
                    score=score,
                    ranks=ranks[chunk_id],
                    scores=raw[chunk_id],
                    fused_rank=position,
                    fused_score=score,
                )
                for position, (chunk_id, score) in enumerate(fused, start=1)
            ]
            result = RetrievalResult(
                query=query,
                config=config,
                search_filter=search_filter,
                chunks=chunks,
                candidates={which: len(points) for which, points in lists.items()},
            )
            span.update(
                output={"fused": len(fused), "top": [c.chunk.chunk_id for c in chunks[:TRACE_IDS]]}
            )
        return result

    def _rerank(self, result: RetrievalResult) -> None:
        """Reorder the fused candidates by the reranker's score and keep ``top_k``."""
        assert self.reranker is not None
        config = result.config
        with traced_span(
            self.langfuse,
            "rerank",
            input={"candidates": len(result.chunks), "depth": config.rerank_depth},
        ) as span:
            texts = [embedding_text(c.chunk, config.header) for c in result.chunks]
            scored = self.reranker.rerank(result.query, texts) if texts else None
            if scored is None:
                span.update(output={"top": []})
                return
            weighted = [
                score * config.weight_of(c.chunk.source_kind)
                for score, c in zip(scored.scores, result.chunks, strict=True)
            ]
            order = sorted(range(len(weighted)), key=lambda i: (-weighted[i], i))
            result.chunks = [
                replace(
                    result.chunks[i],
                    rank=position,
                    score=weighted[i],
                    rerank_score=scored.scores[i],
                )
                for position, i in enumerate(order[: config.top_k], start=1)
            ]
            result.rerank_model = scored.model
            span.update(
                output={
                    "model": scored.model,
                    "top": [
                        {
                            "chunk_id": c.chunk.chunk_id,
                            "score": round(c.score, 4),
                            "fused_rank": c.fused_rank,
                        }
                        for c in result.chunks[:TRACE_IDS]
                    ],
                }
            )
