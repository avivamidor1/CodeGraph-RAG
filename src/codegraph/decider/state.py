"""What a decision sees: the chunks as state, cut to a budget, and an answer as sentences.

**State.** The grader and the grounding check send the chunks as JSON state (id, qualified
name, location, and the text: the context header and source, as retrieval gives it). Jev's
limit is per question (the state plus one question: 32k tokens), so the budget is per
request: ``DECIDER_STATE_BUDGET_TOKENS`` estimated tokens (characters / 4, the chunker's
estimate; Jev counted 0.83 to 1.10 times that in 6.1). Over budget, the longest texts are cut
from the end to a common length, each marked, until the state fits; the same cut state goes
to every backend, and the decision records what was cut. A chunk given twice (both routes
found it) is kept once, first place.

**Sentences.** The grounding check judges an answer one sentence at a time. A sentence ends
at ``.``, ``!`` or ``?`` followed by space (code names often start a sentence in lower
case, so any character may follow); not inside brackets (a citation such as
``(fastapi/routing.py:3172, ...)`` stays whole) and not after ``e.g.``-style abbreviations.
A sentence of fewer than four words ("No.", "Yes to both.", "Four.") carries no claim of its
own, so it joins the sentence after it (or the one before, at the end).
"""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from langchain_core.documents import Document

from codegraph.ingestion.chunk import CHARS_PER_TOKEN, estimate_tokens

CUT_MARKER = "\n[... cut to fit the budget]"
MIN_SENTENCE_WORDS = 4
_ABBREVIATIONS = ("e.g.", "i.e.", "etc.", "vs.", "cf.")
_BOUNDARY = re.compile(r"(?<=[.!?])\s+(?=\S)")


class StateError(ValueError):
    """The documents cannot be turned into state (no chunk id, or nothing at all)."""


@dataclass(frozen=True)
class StateChunk:
    chunk_id: str
    qualified_name: str
    location: str
    text: str
    cut: bool = False

    def payload(self) -> dict[str, str]:
        return {
            "id": self.chunk_id,
            "qualified_name": self.qualified_name,
            "location": self.location,
            "source": self.text,
        }


@dataclass(frozen=True)
class ContextState:
    question: str
    chunks: tuple[StateChunk, ...]
    budget_tokens: int

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(c.chunk_id for c in self.chunks)

    @property
    def cut_ids(self) -> tuple[str, ...]:
        return tuple(c.chunk_id for c in self.chunks if c.cut)

    def payload(self) -> dict[str, Any]:
        return {"question": self.question, "chunks": [c.payload() for c in self.chunks]}

    def as_text(self) -> str:
        """The state as one JSON text, as backends and the cache key see it."""
        return json.dumps(self.payload(), ensure_ascii=False)

    @property
    def estimated_tokens(self) -> int:
        return estimate_tokens(self.as_text())


def _chunk_from(document: Document) -> StateChunk:
    meta = document.metadata
    chunk_id = meta.get("chunk_id") or document.id
    if not chunk_id:
        raise StateError("a document has no chunk_id")
    return StateChunk(
        chunk_id=str(chunk_id),
        qualified_name=str(meta.get("qualified_name", "")),
        location=str(meta.get("location", "")),
        text=document.page_content,
    )


def _cap(lengths: Sequence[int], room: int) -> int:
    """The largest cap c with sum(min(length, c)) <= room (water-filling)."""
    ordered = sorted(lengths)
    used = 0
    for index, length in enumerate(ordered):
        remaining = len(ordered) - index
        if used + length * remaining > room:
            return max(0, (room - used) // remaining)
        used += length
    return ordered[-1] if ordered else 0


def build_state(question: str, documents: Sequence[Document], budget_tokens: int) -> ContextState:
    if not documents:
        raise StateError("no documents to decide on")
    chunks: list[StateChunk] = []
    seen: set[str] = set()
    for document in documents:
        chunk = _chunk_from(document)
        if chunk.chunk_id not in seen:
            seen.add(chunk.chunk_id)
            chunks.append(chunk)
    state = ContextState(question, tuple(chunks), budget_tokens)
    if state.estimated_tokens <= budget_tokens:
        return state
    # Room for text: the budget minus everything that is not a chunk's text, in characters.
    bare = ContextState(question, tuple(_with_text(c, "") for c in chunks), budget_tokens)
    escaped = [len(json.dumps(c.text, ensure_ascii=False)) - len(c.text) for c in chunks]
    room = budget_tokens * CHARS_PER_TOKEN - len(bare.as_text()) - sum(escaped)
    cap = _cap([len(c.text) for c in chunks], max(room, 0))
    while True:
        cut = tuple(_cut(c, cap) for c in chunks)
        state = ContextState(question, cut, budget_tokens)
        if state.estimated_tokens <= budget_tokens or cap == 0:
            return state
        cap = int(cap * 0.95)  # JSON escaping grew the text: shave a little more


def _with_text(chunk: StateChunk, text: str, cut: bool = False) -> StateChunk:
    return StateChunk(chunk.chunk_id, chunk.qualified_name, chunk.location, text, cut)


def _cut(chunk: StateChunk, cap: int) -> StateChunk:
    if len(chunk.text) <= cap:
        return chunk
    keep = max(cap - len(CUT_MARKER), 0)
    return _with_text(chunk, chunk.text[:keep] + CUT_MARKER, cut=True)


# --- Sentences ----------------------------------------------------------------------------


def _splits(text: str) -> list[str]:
    pieces: list[str] = []
    start = 0
    for match in _BOUNDARY.finditer(text):
        before = text[start : match.start()]
        whole_so_far = text[: match.start()]
        if whole_so_far.count("(") > whole_so_far.count(")"):
            continue  # inside a citation or an aside
        if whole_so_far.endswith(_ABBREVIATIONS):
            continue
        pieces.append(before.strip())
        start = match.end()
    pieces.append(text[start:].strip())
    return [p for p in pieces if p]


def split_sentences(answer: str) -> list[str]:
    """The answer's sentences, each with its citations; short ones joined to a neighbour."""
    pieces = _splits(" ".join(answer.split()))
    merged: list[str] = []
    carry = ""
    for piece in pieces:
        text = f"{carry} {piece}".strip() if carry else piece
        if len(text.split()) < MIN_SENTENCE_WORDS:
            carry = text
            continue
        merged.append(text)
        carry = ""
    if carry:
        if merged:
            merged[-1] = f"{merged[-1]} {carry}"
        else:
            merged.append(carry)
    return merged
