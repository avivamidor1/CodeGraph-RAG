"""The decision layer: the agent's routing, filtering, grading and grounding decisions.

``make_decider(settings)`` builds a ``Decider`` over the configured backends (Jev through
TypeSafe, and Haiku with structured output as its fallback). Every backend returns the same
models (``codegraph.decider.models``), sees the same prompts (``codegraph.decider.prompts``)
and runs in the same frame (``codegraph.decider.frame``): state budget, cache, tracing, cost
and fallback. Stage 6.
"""

from codegraph.decider.factory import DeciderConfigError, make_decider, make_query_writer
from codegraph.decider.frame import CallLog, Decider, DeciderError, DecisionFrame, Prices
from codegraph.decider.models import (
    ChunkGrade,
    ContextGrade,
    DecisionMeta,
    EntityExtraction,
    GradeAnswer,
    GroundingAnswer,
    GroundingResult,
    ModelCall,
    PlanAnswer,
    ResolvedEntity,
    RetrievalPlan,
    RewrittenQuery,
    RouteDecision,
    SentenceVerdict,
    SufficiencyDecision,
    TestsDecision,
)
from codegraph.decider.protocols import DeciderBackend, DeciderProtocol, QueryWriterProtocol
from codegraph.decider.state import ContextState, StateError, build_state, split_sentences

__all__ = [
    "CallLog",
    "ChunkGrade",
    "ContextGrade",
    "ContextState",
    "Decider",
    "DeciderBackend",
    "DeciderConfigError",
    "DeciderError",
    "DeciderProtocol",
    "DecisionFrame",
    "DecisionMeta",
    "EntityExtraction",
    "GradeAnswer",
    "GroundingAnswer",
    "GroundingResult",
    "ModelCall",
    "PlanAnswer",
    "Prices",
    "QueryWriterProtocol",
    "ResolvedEntity",
    "RetrievalPlan",
    "RewrittenQuery",
    "RouteDecision",
    "SentenceVerdict",
    "StateError",
    "SufficiencyDecision",
    "TestsDecision",
    "build_state",
    "make_decider",
    "make_query_writer",
    "split_sentences",
]
