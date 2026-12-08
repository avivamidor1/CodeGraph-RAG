"""BM25 as Qdrant sparse vectors, with a tokenizer made for code.

Qdrant's built-in ``Qdrant/bm25`` stems English words and splits on punctuation,
so ``solve_dependencies`` or ``HTTPBearer`` can never match as a whole name. This
tokenizer keeps each name whole and adds its parts::

    "APIRouter.add_api_route"  ->  apirouter.add_api_route, apirouter, api, router,
                                   add_api_route, add, api, route

Plain words are lowercased, a small English stop list is dropped, and nothing is
stemmed. Tokens shorter than two characters are dropped (``x``, ``i``, the ``O``
of ``OAuth2``), but numbers of two or more digits are kept (``422``).

BM25 is split in two. The term-frequency part depends on the document alone, so it
is computed here and stored as the sparse vector's values. The IDF part depends on
the whole collection, so Qdrant applies it at query time (``Modifier.IDF``) and it
stays right as chunks are added or removed (Stage 9). Qdrant's IDF is
``ln((N - n + 0.5) / (n + 0.5) + 1)`` and the score is the dot product of the
query's and the document's values times that IDF; a query gives each distinct
token weight 1, so the score is exactly BM25.

Token ids are a stable 32-bit hash of the token (Qdrant's sparse indices are
32-bit unsigned integers), so no vocabulary has to be stored or kept in sync.
"""

import hashlib
import re
from collections import Counter
from collections.abc import Iterable

from pydantic import BaseModel, ConfigDict, Field
from qdrant_client import models

MIN_TOKEN_CHARS = 2

# An identifier, or a dotted chain of them (``fastapi.routing.APIRouter``); or a number.
_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*|[0-9]+")
# CamelCase pieces: an acronym before a capitalized word (HTTP|Bearer), a capitalized
# or lower word with trailing digits (Auth2, utf8), an all-caps run, or digits.
_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+[0-9]*|[A-Z]+[0-9]*|[0-9]+")

# Common English words in questions and docs. Short on purpose: Python keywords and
# frequent names (self, return, request) are left in, since IDF already makes them
# cheap, and some of them are what a question is about.
_STOP_WORDS_TEXT = """
    an and are as at be been but by can could did do does doing done for from had
    has have how if in into is it its me my no not of on or our should so
    such than that the their them then there these they this those to too us was
    we were what when where which while who whom why will with would you your
"""
STOP_WORDS = frozenset(_STOP_WORDS_TEXT.split())


def _subwords(identifier: str) -> list[str]:
    """The snake_case and CamelCase pieces of one identifier, lowercased.

    A lone capital letter joins the piece after it, so ``OAuth2Password`` gives
    ``oauth2`` and ``password`` (as a developer writes it), not ``o`` and ``auth2``.
    """
    pieces: list[str] = []
    for part in identifier.split("_"):
        camel = _CAMEL_RE.findall(part)
        merged: list[str] = []
        for piece in camel:
            if merged and len(merged[-1]) == 1 and merged[-1].isupper():
                merged[-1] += piece
            else:
                merged.append(piece)
        pieces.extend(piece.lower() for piece in merged)
    return pieces


def _identifier_tokens(identifier: str) -> list[str]:
    """The identifier whole, then its pieces if it has more than one."""
    whole = identifier.lower()
    pieces = _subwords(identifier)
    if len(pieces) <= 1 and (not pieces or pieces[0] == whole):
        return [whole]
    return [whole, *pieces]


def tokenize(text: str) -> list[str]:
    """The BM25 tokens of a text, in order and with repeats (they are counted)."""
    tokens: list[str] = []
    for match in _WORD_RE.finditer(text):
        word = match.group()
        if word.isdigit():
            tokens.append(word)
            continue
        parts = word.split(".")
        if len(parts) > 1 and all(len(part) >= MIN_TOKEN_CHARS for part in parts):
            tokens.append(word.lower())  # the dotted name whole: app.get, fastapi.routing
        for part in parts:
            tokens.extend(_identifier_tokens(part))
    return [t for t in tokens if len(t) >= MIN_TOKEN_CHARS and t not in STOP_WORDS]


def token_id(token: str) -> int:
    """A stable 32-bit id for a token (the first four bytes of its BLAKE2b hash)."""
    return int.from_bytes(hashlib.blake2b(token.encode("utf-8"), digest_size=4).digest(), "big")


class BM25Stats(BaseModel):
    """What the term-frequency part needs from the corpus: its average length.

    Stored with the index (one per named sparse vector, since texts with and without
    the context header differ in length), so queries and later updates use the same
    numbers.
    """

    model_config = ConfigDict(frozen=True)

    k1: float = Field(default=1.2, gt=0)
    b: float = Field(default=0.75, ge=0, le=1)
    doc_count: int = Field(ge=1)
    avg_length: float = Field(gt=0)

    @classmethod
    def from_texts(cls, texts: Iterable[str], k1: float = 1.2, b: float = 0.75) -> "BM25Stats":
        lengths = [len(tokenize(text)) for text in texts]
        if not lengths:
            raise ValueError("BM25 statistics need at least one text")
        return cls(
            k1=k1, b=b, doc_count=len(lengths), avg_length=max(sum(lengths), 1) / len(lengths)
        )


class BM25Encoder:
    """Turns documents and queries into Qdrant sparse vectors for BM25."""

    def __init__(self, stats: BM25Stats) -> None:
        self.stats = stats

    def document_weights(self, text: str) -> dict[int, float]:
        """Token id -> BM25 term-frequency weight, ``tf (k1 + 1) / (tf + k1 norm)``."""
        tokens = tokenize(text)
        k1, b = self.stats.k1, self.stats.b
        norm = 1 - b + b * len(tokens) / self.stats.avg_length
        weights: dict[int, float] = {}
        for token, tf in Counter(tokens).items():
            # Two tokens with the same id (a hash collision) add up, like one token.
            index = token_id(token)
            weights[index] = weights.get(index, 0.0) + tf * (k1 + 1) / (tf + k1 * norm)
        return weights

    def encode_document(self, text: str) -> models.SparseVector:
        return _sparse(self.document_weights(text))

    def encode_query(self, text: str) -> models.SparseVector:
        """Weight 1 for each distinct token; Qdrant's IDF does the rest."""
        return _sparse({token_id(token): 1.0 for token in set(tokenize(text))})


def _sparse(weights: dict[int, float]) -> models.SparseVector:
    indices = sorted(weights)
    return models.SparseVector(indices=indices, values=[weights[i] for i in indices])
