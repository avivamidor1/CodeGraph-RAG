"""Voyage reranking as a LangChain ``BaseDocumentCompressor``, with a cache and fallback.

The reranker reads the question and each candidate together (a cross-encoder) and
gives each candidate a relevance score. Voyage scores each document on its own:
the same document gets the same score (within about 0.0003) whatever else is in
the request, which was checked on the real API. So scores are cached per
(model, question, document), and reranking the top 25, 50 or 100 of the same
list only pays for documents not scored before.

``RERANKER_MODEL`` (``rerank-3``) is tried first. If Voyage refuses it as an
invalid request (the account cannot use it), ``RERANKER_FALLBACK_MODEL`` is used
for the rest of the run, and the model actually used is recorded with every
result and in the trace.

Each request is a Langfuse ``generation`` observation (``voyage-rerank``), since
that is the observation type that carries tokens and cost. Voyage counts tokens
as "query tokens x documents + all document tokens".
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from langchain_core.callbacks import Callbacks
from langchain_core.documents import BaseDocumentCompressor, Document
from pydantic import ConfigDict, Field, PrivateAttr

from codegraph.config import Settings, get_settings
from codegraph.retrieval.cache import BytesCache, cache_key
from codegraph.retrieval.meter import record_request
from codegraph.tracing import traced_span

MAX_DOCUMENTS = 1000  # Voyage's limit per request


@dataclass
class RerankUsage:
    """What a run of rerank calls did and cost."""

    calls: int = 0  # rerank() calls
    documents: int = 0  # documents asked for
    cache_hits: int = 0
    requests: int = 0  # requests sent to Voyage
    tokens: int = 0
    cost_usd: float = 0.0
    models: set[str] = field(default_factory=set)

    def as_dict(self) -> dict[str, Any]:
        return {
            **{k: v for k, v in self.__dict__.items() if k != "models"},
            "cost_usd": round(self.cost_usd, 8),
            "models": sorted(self.models),
        }


@dataclass(frozen=True)
class RerankScores:
    """Scores for the documents of one call, in their input order, and the model used."""

    scores: list[float]
    model: str

    def order(self) -> list[int]:
        """Input positions, best first; ties keep the input order."""
        return sorted(range(len(self.scores)), key=lambda i: (-self.scores[i], i))


class VoyageReranker(BaseDocumentCompressor):
    """Reranks documents with Voyage; ``compress_documents`` keeps the best ``top_k``."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    client: Any
    model: str
    fallback_model: str | None = None
    cache: BytesCache | None = None
    prices_per_mtok: dict[str, float] = Field(default_factory=dict)
    top_k: int | None = None
    langfuse: Any = None

    _active_model: str | None = PrivateAttr(default=None)
    _usage: RerankUsage = PrivateAttr(default_factory=RerankUsage)

    @classmethod
    def from_settings(
        cls, settings: Settings | None = None, *, use_cache: bool = True, langfuse: Any = None
    ) -> "VoyageReranker":
        import voyageai

        settings = settings or get_settings()
        client = voyageai.Client(
            api_key=settings.require_secret("voyage_api_key"), max_retries=4, timeout=120
        )
        return cls(
            client=client,
            model=settings.reranker_model,
            fallback_model=settings.reranker_fallback_model,
            cache=BytesCache(settings.cache_dir / "rerank.sqlite") if use_cache else None,
            prices_per_mtok=settings.voyage_prices_per_mtok,
            langfuse=langfuse,
        )

    @property
    def usage(self) -> RerankUsage:
        return self._usage

    @property
    def active_model(self) -> str:
        """The model in use: ``model``, or the fallback once ``model`` was refused."""
        return self._active_model or self.model

    # --- LangChain's interface ---

    def compress_documents(
        self, documents: Sequence[Document], query: str, callbacks: Callbacks | None = None
    ) -> Sequence[Document]:
        texts = [doc.page_content for doc in documents]
        result = self.rerank(query, texts)
        order = result.order()[: self.top_k] if self.top_k else result.order()
        return [
            documents[i].model_copy(
                update={
                    "metadata": {
                        **documents[i].metadata,
                        "rerank_score": result.scores[i],
                        "rerank_model": result.model,
                    }
                }
            )
            for i in order
        ]

    # --- The work ---

    def rerank(self, query: str, texts: Sequence[str]) -> RerankScores:
        """A relevance score for each text, from the cache or from Voyage."""
        if len(texts) > MAX_DOCUMENTS:
            raise ValueError(f"at most {MAX_DOCUMENTS} documents per call, got {len(texts)}")
        self._usage.calls += 1
        self._usage.documents += len(texts)
        model = self.active_model
        scores = self._cached(model, query, texts)
        missing = [i for i, score in enumerate(scores) if score is None]
        self._usage.cache_hits += len(texts) - len(missing)
        if missing:
            used, fetched = self._fetch(query, [texts[i] for i in missing])
            if self.cache is not None:
                self.cache.put_many(
                    {
                        self._key(used, query, texts[i]): json.dumps(score).encode()
                        for i, score in zip(missing, fetched, strict=True)
                    }
                )
            if used != model and len(missing) < len(texts):
                # The fallback took over in this call, and some scores came from the main
                # model's cache: two models' scores must not be mixed, so score the whole
                # list again with the fallback (the part just fetched is now cached).
                self._usage.calls -= 1
                self._usage.documents -= len(texts)
                self._usage.cache_hits -= len(texts) - len(missing)
                return self.rerank(query, texts)
            for i, score in zip(missing, fetched, strict=True):
                scores[i] = score
            model = used
        self._usage.models.add(model)
        return RerankScores(scores=[float(s) for s in scores], model=model)  # type: ignore[arg-type]

    def _key(self, model: str, query: str, text: str) -> str:
        return cache_key("rerank", model, query, text)

    def _cached(self, model: str, query: str, texts: Sequence[str]) -> list[float | None]:
        if self.cache is None:
            return [None] * len(texts)
        keys = [self._key(model, query, text) for text in texts]
        found = self.cache.get_many(keys)
        return [json.loads(found[key]) if key in found else None for key in keys]

    def _fetch(self, query: str, texts: list[str]) -> tuple[str, list[float]]:
        import voyageai

        try:
            return self.active_model, self._request(self.active_model, query, texts)
        except voyageai.error.InvalidRequestError:
            if self.fallback_model is None or self._active_model is not None:
                raise
        # The account cannot use the main model: switch for the rest of the run.
        self._active_model = self.fallback_model
        return self.active_model, self._request(self.active_model, query, texts)

    def _request(self, model: str, query: str, texts: list[str]) -> list[float]:
        with traced_span(
            self.langfuse,
            "voyage-rerank",
            as_type="generation",
            model=model,
            input={"query": query, "documents": len(texts)},
        ) as span:
            result = self.client.rerank(query, texts, model=model)
            scores: list[float | None] = [None] * len(texts)
            for item in result.results:
                scores[item.index] = float(item.relevance_score)
            if any(score is None for score in scores):
                raise RuntimeError(f"Voyage scored {len(result.results)} of {len(texts)} documents")
            tokens = int(result.total_tokens)
            cost = self.cost(model, tokens)
            span.update(
                output={"scored": len(texts), "top_score": max(scores)},  # type: ignore[type-var]
                usage_details={"input": tokens},
                cost_details=None if cost is None else {"input": cost, "total": cost},
            )
        self._usage.requests += 1
        self._usage.tokens += tokens
        self._usage.cost_usd += cost or 0.0
        record_request(model, tokens, cost)
        return scores  # type: ignore[return-value]

    def cost(self, model: str, tokens: int) -> float | None:
        price = self.prices_per_mtok.get(model)
        return None if price is None else tokens * price / 1_000_000
