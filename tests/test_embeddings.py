import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from codegraph.config.settings import Settings
from codegraph.retrieval.cache import BytesCache, cache_key
from codegraph.retrieval.embeddings import (
    PROMPT_TOKENS,
    VoyageEmbeddings,
    estimate_token_counts,
    plan_batches,
    voyage_token_counter,
)

DIM = 4


class FakeVoyage:
    """Records every request and returns a vector derived from the text."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def embed(self, texts: list[str], **kwargs: Any) -> SimpleNamespace:
        self.calls.append({"texts": list(texts), **kwargs})
        dim = kwargs["output_dimension"]
        flag = 1.0 if kwargs["input_type"] == "query" else 0.0
        vectors = [[float(len(t)), flag, 0.5, *([0.25] * (dim - 3))] for t in texts]
        return SimpleNamespace(embeddings=vectors, total_tokens=sum(len(t) for t in texts))


def make(tmp_path: Path | None = None, **kwargs: Any) -> tuple[VoyageEmbeddings, FakeVoyage]:
    client = FakeVoyage()
    cache = BytesCache(tmp_path / "e.sqlite") if tmp_path else None
    embedder = VoyageEmbeddings(
        client,
        "voyage-code-4",
        DIM,
        cache=cache,
        count_tokens=lambda texts: [len(t) for t in texts],
        price_per_mtok=0.12,
        **kwargs,
    )
    return embedder, client


# --- Batching -------------------------------------------------------------------------


def test_batches_respect_both_limits_and_keep_order() -> None:
    assert plan_batches([1, 1, 1, 1, 1], max_texts=2, max_tokens=1000) == [[0, 1], [2, 3], [4]]
    per_text = 10 + PROMPT_TOKENS
    batches = plan_batches([10] * 5, max_texts=100, max_tokens=2 * per_text)
    assert batches == [[0, 1], [2, 3], [4]]
    assert plan_batches([], max_texts=10, max_tokens=100) == []


def test_a_text_over_the_token_limit_is_an_error() -> None:
    with pytest.raises(ValueError, match="text 1 alone"):
        plan_batches([5, 500], max_texts=10, max_tokens=100)


def test_requests_follow_the_batches() -> None:
    embedder, client = make(max_batch_texts=2, max_batch_tokens=10_000)
    vectors = embedder.embed_documents(["a", "bb", "ccc", "dddd", "eeeee"])
    assert [len(call["texts"]) for call in client.calls] == [2, 2, 1]
    assert [v[0] for v in vectors] == [1.0, 2.0, 3.0, 4.0, 5.0]


def test_token_estimate_and_fallback_counter() -> None:
    assert estimate_token_counts(["abcd", "", "abcdefg"]) == [2, 0, 3]

    class NoTokenizer:
        def tokenizer(self, model: str) -> Any:
            raise OSError("offline")

    with pytest.warns(UserWarning, match="estimating tokens"):
        counter = voyage_token_counter(NoTokenizer(), "voyage-code-4")
    assert counter(["abcdef"]) == [2]


def test_exact_counter_uses_the_tokenizer() -> None:
    class Tokenizer:
        def encode_batch(self, texts: list[str]) -> list[SimpleNamespace]:
            return [SimpleNamespace(ids=t.split()) for t in texts]

    client = SimpleNamespace(tokenizer=lambda model: Tokenizer())
    assert voyage_token_counter(client, "voyage-code-4")(["a b c", "d"]) == [3, 1]


# --- Requests, query versus document ------------------------------------------------------


def test_request_parameters_and_input_types() -> None:
    embedder, client = make()
    doc = embedder.embed_documents(["def f(): pass"])[0]
    query = embedder.embed_query("what is f?")
    assert client.calls[0]["input_type"] == "document"
    assert client.calls[1]["input_type"] == "query"
    assert all(c["model"] == "voyage-code-4" and c["output_dimension"] == DIM for c in client.calls)
    assert (doc[1], query[1]) == (0.0, 1.0)
    assert isinstance(query[0], float) and len(query) == DIM


def test_repeated_texts_are_sent_once() -> None:
    embedder, client = make()
    vectors = embedder.embed_documents(["same", "other", "same"])
    assert client.calls[0]["texts"] == ["same", "other"]
    assert vectors[0] == vectors[2]


def test_a_wrong_dimension_is_an_error() -> None:
    embedder, client = make()
    real_embed = client.embed
    client.embed = lambda texts, **kw: real_embed(texts, **{**kw, "output_dimension": 8})
    with pytest.raises(RuntimeError, match="expected 4 dimensions"):
        embedder.embed_documents(["x"])


# --- Cache -----------------------------------------------------------------------------


def test_cache_hits_and_misses(tmp_path: Path) -> None:
    embedder, client = make(tmp_path)
    first = embedder.embed_documents(["one", "two"])
    second = embedder.embed_documents(["two", "three", "one"])
    assert [c["texts"] for c in client.calls] == [["one", "two"], ["three"]]
    assert second[0] == first[1] and second[2] == first[0]
    assert (embedder.usage.texts, embedder.usage.cache_hits, embedder.usage.sent) == (5, 2, 3)


def test_cache_survives_a_new_process_and_separates_settings(tmp_path: Path) -> None:
    embedder, _ = make(tmp_path)
    embedder.embed_documents(["kept"])
    again, client = make(tmp_path)
    again.embed_documents(["kept"])
    assert client.calls == []
    # The same text as a query, or with another dimension, is a different entry.
    again.embed_query("kept")
    assert len(client.calls) == 1
    other_dim = VoyageEmbeddings(
        client, "voyage-code-4", 8, cache=again.cache, count_tokens=lambda t: [1] * len(t)
    )
    other_dim.embed_documents(["kept"])
    assert len(client.calls) == 2


def test_cache_store_round_trip(tmp_path: Path) -> None:
    cache = BytesCache(tmp_path / "sub" / "c.sqlite")
    keys = [cache_key("m", i) for i in range(1200)]  # more than one SQL batch
    cache.put_many({key: key.encode() for key in keys})
    found = cache.get_many([*keys, "missing"])
    assert len(found) == 1200 and found[keys[7]] == keys[7].encode()
    assert len(cache) == 1200
    assert cache_key("a", "b") != cache_key("ab") != cache_key("a", "b", "")


# --- Usage and cost --------------------------------------------------------------------------


def test_usage_and_cost() -> None:
    embedder, _ = make(max_batch_texts=1)
    embedder.embed_documents(["abc", "de"])
    usage = embedder.usage
    assert (usage.requests, usage.tokens) == (2, 5)
    assert math.isclose(usage.cost_usd, 5 * 0.12 / 1_000_000)
    assert usage.as_dict()["sent"] == 2


def test_traced_requests_record_tokens_and_cost() -> None:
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

    embedder, _ = make(langfuse=FakeLangfuse())
    embedder.embed_documents(["abcd"])
    (obs,) = observations
    assert (obs["as_type"], obs["name"], obs["model"]) == (
        "embedding",
        "voyage-embed",
        "voyage-code-4",
    )
    assert obs["usage_details"] == {"input": 4}
    assert obs["cost_details"]["total"] == pytest.approx(4 * 0.12 / 1_000_000)


def test_settings_defaults() -> None:
    settings = Settings(_env_file=None)
    assert settings.embedding_dimension == 1024
    assert settings.voyage_prices_per_mtok["voyage-code-4"] == 0.12
    assert settings.cache_dir == Path("data") / "cache"


# --- Against Voyage --------------------------------------------------------------------------


@pytest.mark.integration
def test_real_voyage_embeddings(tmp_path: Path) -> None:
    settings = Settings()
    if settings.voyage_api_key is None:
        pytest.skip("VOYAGE_API_KEY is not set")
    settings = settings.model_copy(update={"data_dir": tmp_path})
    embedder = VoyageEmbeddings.from_settings(settings)
    docs = embedder.embed_documents(
        [
            "def solve_dependencies(request, dependant):\n    ...",
            "# Request Body\n\nDeclare a body with a Pydantic model.",
        ]
    )
    query = embedder.embed_query("Where are a route's dependencies resolved?")
    assert len(docs) == 2 and all(len(v) == settings.embedding_dimension for v in [*docs, query])

    def cosine(a: list[float], b: list[float]) -> float:
        dot = sum(x * y for x, y in zip(a, b, strict=True))
        return dot / math.sqrt(sum(x * x for x in a) * sum(y * y for y in b))

    assert cosine(query, docs[0]) > cosine(query, docs[1])
    assert embedder.usage.requests == 2 and embedder.usage.tokens > 0
    embedder.embed_documents(["def solve_dependencies(request, dependant):\n    ..."])
    assert embedder.usage.requests == 2  # served from the cache


def test_dimension_setting_is_checked() -> None:
    assert Settings(_env_file=None, embedding_dimension="512").embedding_dimension == 512
    with pytest.raises(ValueError, match="must be one of"):
        Settings(_env_file=None, embedding_dimension=300)
