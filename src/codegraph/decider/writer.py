"""The query writer: entity extraction and query rewriting, always an LLM (Stage 6.6).

Jev does not produce text, so these two steps are Haiku's whatever ``DECIDER_BACKEND`` says.
They run in the same frame as the decisions (``DecisionFrame``): the cache, cost, fallback
and tracing, with spans named ``write.extract_entities`` and ``write.rewrite_query``.

- ``extract_entities(question)``: the code names the question writes (and descriptions of
  code it does not name). A name whose parts are not all words of the question is dropped:
  the model knew it, the question did not write it (seen on dev in 6.6). With a resolver
  (the code graph's ``EntityResolver``, built without search), each name is looked up after
  the model call: resolved to one node, a tie between several, or not found. ``app.x`` and
  ``router.x``, as questions write them, are also tried as ``FastAPI.x`` and ``APIRouter.x``.
  The lookup is deterministic and not cached; the model's answer is.
- ``rewrite_query(question, grade, previous_queries)``: a new search query for what the
  grader found missing, from the question, the queries tried and each chunk's grade (its id,
  which is its qualified name or doc path, and its label; not the code), and, for a
  structural question, the code name to start graph tools from when one is clear.
"""

import re
from collections.abc import Sequence
from typing import Any

from codegraph.decider.frame import DecisionFrame
from codegraph.decider.models import (
    ContextGrade,
    EntitiesAnswer,
    EntityExtraction,
    QueryAnswer,
    ResolvedEntity,
    RewrittenQuery,
)

MAX_TIE_CANDIDATES = 5

# How questions write an app or router method; tried when the name as written is not found.
INSTANCE_ALIASES = {"app.": "FastAPI.", "router.": "APIRouter."}
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def written_in(name: str, question: str) -> bool:
    """Every identifier part of ``name`` is a word of the question (case-insensitive)."""
    words = {w.lower() for w in _WORD.findall(question)}
    parts = [p.lower() for p in _WORD.findall(name)]
    return bool(parts) and all(p in words for p in parts)


class QueryWriter(DecisionFrame):
    span_prefix = "write"

    def __init__(self, backends: Sequence[Any], *, resolver: Any = None, **frame: Any) -> None:
        super().__init__(backends, **frame)
        self.resolver = resolver

    def extract_entities(self, question: str) -> EntityExtraction:
        result = self._decide(
            "extract_entities",
            inputs={"question": question},
            trace_input={"question": question},
            run=lambda backend, log: backend.extract_entities(question, log),
            answer_type=EntitiesAnswer,
            result_type=EntityExtraction,
            check=lambda answer: None,
            summary=lambda r: {"entities": [[e.text, e.kind] for e in r.entities]},
        )
        # A name the question does not write is the model's knowledge, not an entity.
        kept = tuple(e for e in result.entities if e.kind != "name" or written_in(e.text, question))
        if self.resolver is not None:
            kept = tuple(self._resolve(e) for e in kept)
        return result.model_copy(update={"entities": kept})

    def rewrite_query(
        self,
        question: str,
        grade: ContextGrade,
        previous_queries: Sequence[str] = (),
    ) -> RewrittenQuery:
        tried = list(previous_queries) or [question]
        context = {
            "question": question,
            "tried_queries": tried,
            "chunks": [{"id": c.chunk_id, "label": c.label} for c in grade.chunks],
            "sufficient": grade.sufficient.sufficient,
        }
        return self._decide(
            "rewrite_query",
            inputs=context,
            trace_input=context,
            run=lambda backend, log: backend.rewrite_query(context, log),
            answer_type=QueryAnswer,
            result_type=RewrittenQuery,
            check=lambda answer: None,
            summary=lambda r: {"query": r.query, "entity": r.entity},
        )

    def _resolve(self, entity: ResolvedEntity) -> ResolvedEntity:
        if entity.kind != "name":
            return entity
        resolution = self.resolver.resolve(entity.text)
        for prefix, owner in INSTANCE_ALIASES.items():
            if resolution.status != "resolved" and entity.text.startswith(prefix):
                aliased = self.resolver.resolve(owner + entity.text[len(prefix) :])
                if aliased.status in ("resolved", "tie"):
                    resolution = aliased
        if resolution.status == "resolved":
            return entity.model_copy(
                update={"status": "resolved", "resolved_to": resolution.candidates[0].node.id}
            )
        if resolution.status == "tie":
            ids = tuple(c.node.id for c in resolution.candidates[: max(resolution.tied, 2)])
            return entity.model_copy(
                update={"status": "tie", "candidates": ids[:MAX_TIE_CANDIDATES]}
            )
        return entity.model_copy(update={"status": "not_found"})
