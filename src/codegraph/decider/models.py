"""What the decision layer returns: the same models for every backend (Stage 6.3).

Each public result carries its decision and a ``DecisionMeta`` saying which backend made it,
the concrete model the response reported, tokens, cost and time. A backend returns only the
decision (``PlanAnswer``, ``GradeAnswer``, ``GroundingAnswer``); the frame in
``codegraph.decider.frame`` adds the rest, so a backend cannot get the bookkeeping wrong.

Confidence is each backend's own: Jev's ``Choice`` confidence is (p_max - 1/n) / (1 - 1/n),
a ``Noul``'s is |2p - 1| from its yes probability; Haiku reports one itself. The label
probabilities are kept when a backend has them, so a threshold can use either.
"""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

Route = Literal["lookup", "structural", "both"]
TestPolicy = Literal["include", "exclude", "only"]
Relevance = Literal["relevant", "partial", "irrelevant"]
BackendName = str  # "jev", "llm", or a test's fake

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class Scored(BaseModel):
    """A decision's confidence and, when the backend has them, its label probabilities."""

    model_config = _FROZEN

    confidence: float = Field(ge=0.0, le=1.0)
    probabilities: dict[str, float] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_probabilities(self) -> Self:
        if any(not 0.0 <= p <= 1.0 for p in self.probabilities.values()):
            raise ValueError("probabilities must lie in [0, 1]")
        return self


class RouteDecision(Scored):
    label: Route


class TestsDecision(Scored):
    __test__ = False  # not a pytest class
    label: TestPolicy


class ChunkGrade(Scored):
    chunk_id: str
    label: Relevance


class SufficiencyDecision(Scored):
    sufficient: bool
    probability: float | None = Field(default=None, ge=0.0, le=1.0)  # of "sufficient"


class SentenceVerdict(Scored):
    index: int = Field(ge=0)
    text: str
    supported: bool
    probability: float | None = Field(default=None, ge=0.0, le=1.0)  # of "supported"


# --- What a backend returns ---------------------------------------------------------------


class PlanAnswer(BaseModel):
    model_config = _FROZEN

    route: RouteDecision
    tests: TestsDecision


class GradeAnswer(BaseModel):
    model_config = _FROZEN

    chunks: tuple[ChunkGrade, ...]
    sufficient: SufficiencyDecision


class GroundingAnswer(BaseModel):
    model_config = _FROZEN

    sentences: tuple[SentenceVerdict, ...]


# --- The bookkeeping the frame adds -------------------------------------------------------


class ModelCall(BaseModel):
    """One request to a model, as the response reported it."""

    model_config = _FROZEN

    backend: BackendName
    model: str  # the concrete model reported (jev-1.14.0, claude-haiku-5-5)
    usage: dict[str, int] = Field(default_factory=dict)  # input, output, cache_* tokens
    cost_usd: float | None = None  # None when the model has no price in settings
    elapsed_ms: float = 0.0
    request_id: str | None = None


class DecisionMeta(BaseModel):
    model_config = _FROZEN

    backend: BackendName  # the backend whose answer this is
    model: str  # the model it reported (the last call's)
    calls: tuple[ModelCall, ...] = ()
    elapsed_ms: float = 0.0  # the decision's wall time when it was made (not a cache read)
    cached: bool = False
    fallback_from: tuple[BackendName, ...] = ()  # backends that failed before this one
    prompt_version: str = ""
    cut_chunks: tuple[str, ...] = ()  # chunks whose source was cut to fit the state budget

    @property
    def usage(self) -> dict[str, int]:
        total: dict[str, int] = {}
        for call in self.calls:
            for key, value in call.usage.items():
                total[key] = total.get(key, 0) + value
        return total

    @property
    def cost_usd(self) -> float | None:
        """The calls' cost; None when any call's model has no price."""
        costs = [call.cost_usd for call in self.calls]
        if any(cost is None for cost in costs):
            return None
        return sum(c for c in costs if c is not None)


# --- Public results -----------------------------------------------------------------------


class RetrievalPlan(PlanAnswer):
    """The route and the test policy, read from the question alone."""

    meta: DecisionMeta


class ContextGrade(GradeAnswer):
    """One grade per chunk, in the order given, and whether the chunks suffice."""

    meta: DecisionMeta

    @property
    def relevant_ids(self) -> tuple[str, ...]:
        return tuple(c.chunk_id for c in self.chunks if c.label == "relevant")


class GroundingResult(GroundingAnswer):
    """One verdict per sentence of the answer; grounded when every one is supported."""

    meta: DecisionMeta

    @property
    def grounded(self) -> bool:
        return all(s.supported for s in self.sentences)

    @property
    def unsupported(self) -> tuple[SentenceVerdict, ...]:
        return tuple(s for s in self.sentences if not s.supported)


# --- The query writer's results (Haiku only; Stage 6.6) -----------------------------------


class ExtractedEntity(BaseModel):
    model_config = _FROZEN

    text: str = Field(min_length=1)  # as the question writes it
    kind: Literal["name", "description"]  # a code name, or words describing one


class EntitiesAnswer(BaseModel):
    model_config = _FROZEN

    entities: tuple[ExtractedEntity, ...]


class ResolvedEntity(ExtractedEntity):
    """An extracted name as the code graph's resolver read it (no search, no model)."""

    status: Literal["resolved", "tie", "not_found", "unchecked"] = "unchecked"
    resolved_to: str | None = None  # the node, when resolved
    candidates: tuple[str, ...] = ()  # for a tie: the nodes that tie


class EntityExtraction(BaseModel):
    model_config = _FROZEN

    entities: tuple[ResolvedEntity, ...]
    meta: DecisionMeta

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(e.text for e in self.entities if e.kind == "name")

    @property
    def resolved(self) -> tuple[str, ...]:
        return tuple(e.resolved_to for e in self.entities if e.resolved_to)


class QueryAnswer(BaseModel):
    model_config = _FROZEN

    query: str = Field(min_length=1)  # a new search query for what is missing
    entity: str | None = None  # a code name to start graph tools from, if one is clear


class RewrittenQuery(QueryAnswer):
    meta: DecisionMeta
