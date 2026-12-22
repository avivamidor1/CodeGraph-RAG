"""Voyage embeddings as a LangChain ``Embeddings``, with a disk cache and cost reports.

Documents are embedded with ``input_type="document"`` and questions with
``input_type="query"`` (Voyage puts a short retrieval prompt in front of each).
Only texts missing from the cache are sent, each distinct text once, in requests
of at most 1,000 texts and ``max_batch_tokens`` tokens. Tokens are counted with
Voyage's own tokenizer for the model (downloaded once from Hugging Face); if it
cannot be loaded, a cautious estimate of 3 characters per token is used instead.

Every request is a Langfuse ``embedding`` observation when a client is given, with
the tokens Voyage reports and their cost. ``usage`` adds up the same numbers for
the whole run, so the index build and the experiments can report them.
"""

import math
import warnings
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
from langchain_core.embeddings import Embeddings

from codegraph.config import Settings, get_settings
from codegraph.retrieval.cache import BytesCache, cache_key
from codegraph.retrieval.meter import record_request
from codegraph.tracing import traced_span

InputType = Literal["document", "query"]
TokenCounter = Callable[[list[str]], list[int]]

MAX_BATCH_TEXTS = 1000  # Voyage's limit per request
# Voyage's per-request token limit is 120K for its large models; stay under it.
DEFAULT_MAX_BATCH_TOKENS = 100_000
# Room for the retrieval prompt Voyage adds to each text, which the tokenizer does not see.
PROMPT_TOKENS = 16
CHARS_PER_TOKEN_ESTIMATE = 3  # cautious for code, which has many short tokens


@dataclass
class EmbeddingUsage:
    """What a run of embedding calls did and cost."""

    texts: int = 0  # texts asked for, repeats included
    cache_hits: int = 0
    sent: int = 0  # distinct texts sent to Voyage
    requests: int = 0
    tokens: int = 0  # as Voyage reports them
    cost_usd: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {**self.__dict__, "cost_usd": round(self.cost_usd, 8)}


def estimate_token_counts(texts: list[str]) -> list[int]:
    return [math.ceil(len(text) / CHARS_PER_TOKEN_ESTIMATE) for text in texts]


def voyage_token_counter(client: Any, model: str) -> TokenCounter:
    """Exact counts from Voyage's tokenizer, or the estimate if it cannot be loaded."""
    try:
        tokenizer = client.tokenizer(model)
    except Exception as error:  # offline, or no tokenizer published for the model
        warnings.warn(
            f"Voyage tokenizer for {model} unavailable ({error}); estimating tokens",
            stacklevel=2,
        )
        return estimate_token_counts

    def count(texts: list[str]) -> list[int]:
        return [len(encoding.ids) for encoding in tokenizer.encode_batch(texts)]

    return count


def plan_batches(token_counts: Sequence[int], max_texts: int, max_tokens: int) -> list[list[int]]:
    """Group text positions, in order, into requests within both limits."""
    batches: list[list[int]] = []
    current: list[int] = []
    current_tokens = 0
    for position, count in enumerate(token_counts):
        cost = count + PROMPT_TOKENS
        if cost > max_tokens:
            raise ValueError(f"text {position} alone has about {count} tokens, over {max_tokens}")
        if current and (len(current) >= max_texts or current_tokens + cost > max_tokens):
            batches.append(current)
            current, current_tokens = [], 0
        current.append(position)
        current_tokens += cost
    if current:
        batches.append(current)
    return batches


class VoyageEmbeddings(Embeddings):
    """``Embeddings`` over ``voyageai.Client.embed`` with a cache."""

    def __init__(
        self,
        client: Any,
        model: str,
        dimension: int,
        *,
        cache: BytesCache | None = None,
        count_tokens: TokenCounter | None = None,
        price_per_mtok: float | None = None,
        max_batch_texts: int = MAX_BATCH_TEXTS,
        max_batch_tokens: int = DEFAULT_MAX_BATCH_TOKENS,
        langfuse: Any = None,
    ) -> None:
        self.client = client
        self.model = model
        self.dimension = dimension
        self.cache = cache
        self.count_tokens = count_tokens or voyage_token_counter(client, model)
        self.price_per_mtok = price_per_mtok
        self.max_batch_texts = max_batch_texts
        self.max_batch_tokens = max_batch_tokens
        self.langfuse = langfuse
        self.usage = EmbeddingUsage()

    @classmethod
    def from_settings(
        cls, settings: Settings | None = None, *, use_cache: bool = True, langfuse: Any = None
    ) -> "VoyageEmbeddings":
        import voyageai

        settings = settings or get_settings()
        client = voyageai.Client(
            api_key=settings.require_secret("voyage_api_key"), max_retries=4, timeout=120
        )
        cache = BytesCache(settings.cache_dir / "embeddings.sqlite") if use_cache else None
        return cls(
            client,
            settings.embedding_model,
            settings.embedding_dimension,
            cache=cache,
            price_per_mtok=settings.voyage_prices_per_mtok.get(settings.embedding_model),
            langfuse=langfuse,
        )

    # --- LangChain's interface ---

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self.embed(texts, "document")

    def embed_query(self, text: str) -> list[float]:
        return self.embed([text], "query")[0]

    # --- The work ---

    def key(self, text: str, input_type: InputType) -> str:
        return cache_key(self.model, self.dimension, input_type, text)

    def embed(self, texts: list[str], input_type: InputType) -> list[list[float]]:
        """One vector per text, in order: from the cache, or from Voyage."""
        keys = [self.key(text, input_type) for text in texts]
        vectors: dict[str, np.ndarray] = {}
        if self.cache is not None:
            for key, blob in self.cache.get_many(keys).items():
                vectors[key] = np.frombuffer(blob, dtype=np.float32)
        missing = {key: text for key, text in zip(keys, texts, strict=True) if key not in vectors}
        self.usage.texts += len(texts)
        self.usage.cache_hits += sum(key in vectors for key in keys)

        if missing:
            fetched = self._fetch(list(missing.values()), input_type)
            new = dict(zip(missing, fetched, strict=True))
            if self.cache is not None:
                self.cache.put_many({key: vector.tobytes() for key, vector in new.items()})
            vectors.update(new)
        return [vectors[key].astype(float).tolist() for key in keys]

    def _fetch(self, texts: list[str], input_type: InputType) -> list[np.ndarray]:
        counts = self.count_tokens(texts)
        out: list[np.ndarray] = []
        for batch in plan_batches(counts, self.max_batch_texts, self.max_batch_tokens):
            out.extend(self._request([texts[i] for i in batch], input_type))
        return out

    def _request(self, texts: list[str], input_type: InputType) -> list[np.ndarray]:
        with traced_span(
            self.langfuse,
            "voyage-embed",
            as_type="embedding",
            model=self.model,
            input={"texts": len(texts), "input_type": input_type},
            model_parameters={"output_dimension": self.dimension},
        ) as span:
            result = self.client.embed(
                texts,
                model=self.model,
                input_type=input_type,
                output_dimension=self.dimension,
            )
            vectors = [np.asarray(v, dtype=np.float32) for v in result.embeddings]
            if len(vectors) != len(texts) or any(v.shape != (self.dimension,) for v in vectors):
                raise RuntimeError(
                    f"Voyage returned {len(vectors)} vectors for {len(texts)} texts, "
                    f"expected {self.dimension} dimensions each"
                )
            tokens = int(result.total_tokens)
            cost = self.cost(tokens)
            span.update(
                output={"vectors": len(vectors), "dimension": self.dimension},
                usage_details={"input": tokens},
                cost_details=None if cost is None else {"input": cost, "total": cost},
            )
        self.usage.sent += len(texts)
        self.usage.requests += 1
        self.usage.tokens += tokens
        self.usage.cost_usd += cost or 0.0
        record_request(self.model, tokens, cost)
        return vectors

    def cost(self, tokens: int) -> float | None:
        if self.price_per_mtok is None:
            return None
        return tokens * self.price_per_mtok / 1_000_000
