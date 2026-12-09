import math
from collections import Counter
from pathlib import Path

import pytest
from pydantic import ValidationError
from qdrant_client import QdrantClient, models

from codegraph.config.settings import Settings
from codegraph.ingestion.chunk import read_chunks
from codegraph.retrieval.bm25 import BM25Encoder, BM25Stats, token_id, tokenize

ROOT = Path(__file__).resolve().parents[1]

# --- Tokenizer ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("solve_dependencies", ["solve_dependencies", "solve", "dependencies"]),
        ("HTTPBearer", ["httpbearer", "http", "bearer"]),
        (
            "response_model_exclude_none",
            ["response_model_exclude_none", "response", "model", "exclude", "none"],
        ),
        (
            "OAuth2PasswordRequestFormStrict",
            ["oauth2passwordrequestformstrict", "oauth2", "password", "request", "form", "strict"],
        ),
        ("OAuth2", ["oauth2"]),
        ("__init__", ["__init__", "init"]),
        ("request", ["request"]),
        ("Request", ["request"]),
        ("IOBase", ["iobase", "io", "base"]),
    ],
)
def test_identifiers_are_kept_whole_and_split(text: str, expected: list[str]) -> None:
    assert tokenize(text) == expected


def test_dotted_names_are_kept_whole_and_split() -> None:
    assert tokenize("APIRouter.add_api_route") == [
        "apirouter.add_api_route",
        "apirouter",
        "api",
        "router",
        "add_api_route",
        "add",
        "api",
        "route",
    ]
    # A sentence's final dot is not part of the name; "e.g" is not a dotted name.
    assert tokenize("e.g. use fastapi.routing.") == ["use", "fastapi.routing", "fastapi", "routing"]


def test_a_question_in_plain_english() -> None:
    question = "What status code does FastAPI send when a request fails validation?"
    assert tokenize(question) == [
        "status",
        "code",
        "fastapi",
        "fast",
        "api",
        "send",
        "request",
        "fails",
        "validation",
    ]


def test_numbers_short_tokens_and_no_stemming() -> None:
    assert tokenize("returns 422 or 4, x = i") == ["returns", "422"]
    assert tokenize("dependencies dependency") == ["dependencies", "dependency"]


def test_a_markdown_section() -> None:
    text = (
        "## Declare `Query()` parameters { #declare-query }\n\n"
        "Use `Annotated[str | None, Query(max_length=50)]`, see "
        "[the docs](https://fastapi.tiangolo.com/tutorial/query-params/)."
    )
    tokens = tokenize(text)
    assert tokens[:4] == ["declare", "query", "parameters", "declare"]
    assert {"annotated", "str", "none", "max_length", "max", "length", "50"} <= set(tokens)
    assert {"fastapi.tiangolo.com", "query", "params"} <= set(tokens)
    assert "##" not in tokens and "the" not in tokens


def test_token_ids_are_stable_32_bit() -> None:
    assert token_id("solve_dependencies") == token_id("solve_dependencies")
    assert token_id("solve") != token_id("solve_dependencies")
    assert all(0 <= token_id(t) < 2**32 for t in ["a", "fastapi", "x" * 1000])
    # Fixed by the hash, not by the process: a changed value would break existing indexes.
    assert token_id("fastapi") == 0x73CE42E3


# --- Encoder -------------------------------------------------------------------------


def test_stats_from_texts() -> None:
    stats = BM25Stats.from_texts(["solve_dependencies", "request body", "the"], k1=1.5, b=0.5)
    assert (stats.doc_count, stats.k1, stats.b) == (3, 1.5, 0.5)
    assert stats.avg_length == pytest.approx((3 + 2 + 0) / 3)
    with pytest.raises(ValueError, match="at least one"):
        BM25Stats.from_texts([])
    with pytest.raises(ValidationError):
        BM25Stats(doc_count=1, avg_length=1.0, b=1.5)


def test_document_weights_follow_bm25() -> None:
    stats = BM25Stats(k1=1.2, b=0.75, doc_count=10, avg_length=4.0)
    weights = BM25Encoder(stats).document_weights("route route route body")  # 4 tokens
    norm = 1 - 0.75 + 0.75 * 4 / 4.0
    assert weights[token_id("route")] == pytest.approx(3 * 2.2 / (3 + 1.2 * norm))
    assert weights[token_id("body")] == pytest.approx(1 * 2.2 / (1 + 1.2 * norm))
    # A longer document lowers the weight of the same count.
    longer = BM25Encoder(stats).document_weights("route body extra words here now")
    assert longer[token_id("route")] < 2.2 / (1 + 1.2 * norm)


def test_sparse_vectors_are_sorted_and_queries_weigh_one() -> None:
    encoder = BM25Encoder(BM25Stats(doc_count=1, avg_length=3.0))
    doc = encoder.encode_document("APIRouter.add_api_route")
    assert doc.indices == sorted(doc.indices)
    assert len(doc.indices) == 7  # "api" appears twice and is one index
    query = encoder.encode_query("api api router")
    assert sorted(query.indices) == sorted({token_id("api"), token_id("router")})
    assert query.values == [1.0, 1.0]
    assert encoder.encode_query("the a of").indices == []


def test_scores_match_bm25_computed_by_hand() -> None:
    """Qdrant's IDF modifier plus our weights give exactly BM25."""
    texts = [
        "solve_dependencies calls solve_dependencies again",
        "get_request_handler calls solve_dependencies once",
        "the request body is read here",
    ]
    stats = BM25Stats.from_texts(texts)
    encoder = BM25Encoder(stats)
    client = QdrantClient(":memory:")
    client.create_collection(
        "bm25",
        vectors_config={},
        sparse_vectors_config={"bm25": models.SparseVectorParams(modifier=models.Modifier.IDF)},
    )
    client.upsert(
        "bm25",
        [
            models.PointStruct(id=i, vector={"bm25": encoder.encode_document(text)})
            for i, text in enumerate(texts)
        ],
    )
    query = "Which code calls solve_dependencies?"
    hits = client.query_points(
        "bm25", query=encoder.encode_query(query), using="bm25", limit=10
    ).points

    docs = [Counter(tokenize(text)) for text in texts]
    n_docs = len(texts)

    def idf(token: str) -> float:
        n = sum(token in doc for doc in docs)
        return math.log((n_docs - n + 0.5) / (n + 0.5) + 1)

    def bm25(doc: Counter[str]) -> float:
        length = sum(doc.values())
        norm = 1 - stats.b + stats.b * length / stats.avg_length
        return sum(
            idf(t) * doc[t] * (stats.k1 + 1) / (doc[t] + stats.k1 * norm)
            for t in set(tokenize(query))
            if t in doc
        )

    expected = {i: bm25(doc) for i, doc in enumerate(docs) if bm25(doc) > 0}
    assert {hit.id: pytest.approx(hit.score, rel=1e-5) for hit in hits} == expected
    assert [hit.id for hit in hits] == [0, 1]  # repeats rank the first text higher


def test_settings_defaults() -> None:
    settings = Settings(_env_file=None)
    assert (settings.bm25_k1, settings.bm25_b) == (1.2, 0.75)


# --- On the real repo --------------------------------------------------------------------


@pytest.mark.repo
def test_every_chunk_gets_a_vector_and_ids_barely_collide() -> None:
    chunks_path = ROOT / "data" / "chunks" / "fastapi-0124309.jsonl"
    if not chunks_path.exists():
        pytest.skip("needs 'codegraph repo clone' and 'codegraph chunk'")
    chunks = read_chunks(chunks_path)
    texts = [f"{c.header}\n{c.source}" for c in chunks]
    encoder = BM25Encoder(BM25Stats.from_texts(texts))
    assert all(encoder.encode_document(text).indices for text in texts)
    vocabulary = {token for text in texts for token in tokenize(text)}
    ids = Counter(token_id(token) for token in vocabulary)
    collisions = sum(count - 1 for count in ids.values() if count > 1)
    assert collisions <= 5, f"{collisions} token id collisions in {len(vocabulary)} tokens"
