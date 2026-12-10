"""The decision layer's interfaces (Stage 6.3).

``DeciderProtocol`` is what the agent calls: four decisions both backends can make.
``QueryWriterProtocol`` produces text (entities, a rewritten query), so it is always an LLM
and shared by both deciders. ``DeciderBackend`` is what a backend (Jev, Haiku, a test's
fake) implements; the frame (``codegraph.decider.frame.DecisionFrame``) wraps one or more
backends with the state budget, the cache, tracing, cost and the fallback, so every backend
gets them the same way.
"""

from collections.abc import Sequence
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from langchain_core.documents import Document

from codegraph.decider.models import (
    ContextGrade,
    EntityExtraction,
    GradeAnswer,
    GroundingAnswer,
    GroundingResult,
    PlanAnswer,
    RetrievalPlan,
    RewrittenQuery,
)

if TYPE_CHECKING:
    from codegraph.decider.frame import CallLog
    from codegraph.decider.state import ContextState


@runtime_checkable
class DeciderProtocol(Protocol):
    def plan(self, question: str) -> RetrievalPlan: ...

    def grade_context(self, question: str, documents: Sequence[Document]) -> ContextGrade: ...

    def check_grounding(
        self, question: str, answer: str, documents: Sequence[Document]
    ) -> GroundingResult: ...


@runtime_checkable
class QueryWriterProtocol(Protocol):
    def extract_entities(self, question: str) -> EntityExtraction: ...

    def rewrite_query(
        self, question: str, grade: ContextGrade, previous_queries: Sequence[str] = ()
    ) -> RewrittenQuery: ...


class DeciderBackend(Protocol):
    """One model's way of making the decisions. Raise ``DeciderError`` on any failure."""

    name: str  # "jev", "llm", ...
    model: str  # the configured model (an alias is fine; calls report the concrete one)

    def plan(self, question: str, calls: "CallLog") -> PlanAnswer: ...

    def grade_context(
        self, question: str, state: "ContextState", calls: "CallLog"
    ) -> GradeAnswer: ...

    def check_grounding(
        self,
        question: str,
        sentences: Sequence[str],
        state: "ContextState",
        calls: "CallLog",
    ) -> GroundingAnswer: ...
