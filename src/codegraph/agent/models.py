"""The agent's records and its result (Stage 7.2).

The records are what nodes append to the state (``codegraph.agent.state``): each round's
grade, each answer draft, each tool call, each node visit with its usage and cost, each
error. ``AgentAnswer`` is what a run returns, built from the final state by
``AgentAnswer.from_state``; the CLI, the evaluation run file and Stage 10's API read it.
"""

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from codegraph.agent.usage import add_usage, sum_costs
from codegraph.decider.models import ContextGrade, GroundingResult, Route, TestPolicy

Status = Literal["answered", "partial", "refused"]
# forced: an ablation fixed the route (8.4); pipeline: a baseline without the route step (8.4).
RouteReason = Literal["decided", "fallback", "plan_failed", "forced", "pipeline"]

_FROZEN = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)


@dataclass(frozen=True)
class AgentOptions:
    """Per-run options, passed as LangGraph's ``Runtime`` context so a run can vary them
    without rebuilding the agent (Stage 8's experiments)."""

    max_rewrites: int = 1  # Stage 8.8
    apply_test_policy: bool = False
    route_fallback_confidence: float | None = None  # below this, search both routes
    # 8.9: on graph routes, ask Haiku for the question's entities first (about 2 s); off, the
    # graph planner gets the question alone and resolves names with its tools.
    extract_entities: bool = True
    # 8.10: hybrid search scores test chunks times this (Stage 3's soft weight); None, unweighted
    test_weight: float | None = None
    # 8.11: rerank only the top this many fused candidates (Stage 3's default is 50)
    rerank_depth: int | None = None
    # Ablations (8.4), all off by default: a fixed route (lookup: the agent without the
    # graph); no grading (every answer "answered", no loop); no grounding revision.
    force_route: Route | None = None
    grade: bool = True
    revise: bool = True

    @classmethod
    def from_settings(cls, settings: Any) -> "AgentOptions":
        return cls(
            max_rewrites=settings.agent_max_rewrites,
            apply_test_policy=settings.agent_apply_test_policy,
            route_fallback_confidence=settings.agent_route_fallback_confidence,
        )


class Citation(BaseModel):
    """One ``path:start-end`` (or ``path:line``) cited in an answer."""

    model_config = _FROZEN

    text: str  # as written in the answer
    file_path: str
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    chunk_id: str | None = None  # the context chunk it falls inside; None when outside all


class Gap(BaseModel):
    """Something the answer model says its context lacks (R1): not shown to the user."""

    model_config = ConfigDict(frozen=True, extra="ignore")  # a model writes these

    missing: str
    names: tuple[str, ...] = ()  # code names to look for, as the context or question writes them
    asked: bool = False  # the question asks for it, so the answer says it was not found


class Draft(BaseModel):
    """One answer written by ``generate``: the first, or the revision."""

    model_config = _FROZEN

    text: str
    status: Status
    citations: tuple[Citation, ...] = ()
    revision: bool = False
    stop_reason: str | None = None
    chunk_ids: tuple[str, ...] = ()  # the chunks it was given
    context_tokens: int | None = None  # the rendered context, estimated (characters / 4)
    gaps: tuple[Gap, ...] | None = None  # what the context lacks; None: not asked or unreadable
    lookup: tuple[str, ...] = ()  # what the name lookup did not find (R2), as the model saw it

    @property
    def outside_context(self) -> tuple[Citation, ...]:
        return tuple(c for c in self.citations if c.chunk_id is None)


class GradeRecord(BaseModel):
    """One round's grade, the threshold applied, and what it decided."""

    model_config = _FROZEN

    round: int = Field(ge=0)
    grade: ContextGrade | None  # None when the pool was empty or every backend failed
    pool: tuple[str, ...] = ()  # the chunk ids in the pool when it was graded (8.1)
    threshold: float | None = None
    p_sufficient: float | None = None  # the yes probability the threshold was applied to
    sufficient: bool = False
    pruned: tuple[str, ...] = ()  # chunks graded irrelevant, taken out of the pool
    empty: bool = False  # nothing to grade: the searches found no chunk
    next: Literal["generate", "rewrite_query"] = "generate"  # where the run goes from here

    @property
    def failed(self) -> bool:
        return self.grade is None and not self.empty


class GroundingRecord(BaseModel):
    model_config = _FROZEN

    result: GroundingResult | None  # None when every decider backend failed
    threshold: float
    grounded: bool | None  # None: unchecked
    unsupported: tuple[str, ...] = ()  # the sentences under the threshold
    outside_context: tuple[str, ...] = ()  # the draft's citations no context chunk holds
    revise: bool = False  # the draft goes back to generate once to be fixed


class ToolCallRecord(BaseModel):
    model_config = _FROZEN

    round: int = Field(ge=0)
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    chunk_ids: tuple[str, ...] = ()
    outline: str = ""  # what the tool returned for the model (the answer step sees it too)
    error: str | None = None  # an unknown tool, arguments its schema refused, or no budget left


class ErrorRecord(BaseModel):
    model_config = _FROZEN

    node: str
    round: int = 0
    type: str
    message: str


class StepRecord(BaseModel):
    """One node visit, as its span recorded it."""

    model_config = _FROZEN

    node: str
    round: int = 0
    elapsed_ms: float = 0.0
    usage: dict[str, int] = Field(default_factory=dict)
    cost_usd: float | None = 0.0
    calls: tuple[dict[str, Any], ...] = ()  # each model call: source, model, usage, cost
    error: bool = False


class NodeEvent(BaseModel):
    """One node visit as ``Agent.stream`` reports it while the run goes on (Stage 10.3): its
    step record's numbers and a short public summary of what it decided or found."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node: str
    round: int = 0
    elapsed_ms: float = 0.0
    cost_usd: float | None = None
    error: bool = False
    summary: dict[str, Any] = Field(default_factory=dict)


def grade_summary(record: GradeRecord) -> dict[str, Any]:
    """One grading round in a few numbers, so thresholds can be studied without new calls.

    ``pool`` and ``labels`` (from 8.1) say which chunks the round graded and how, so the
    context and the loop can be studied, and earlier rounds replayed, from the run file."""
    labels = [c.label for c in record.grade.chunks] if record.grade else []
    return {
        "round": record.round,
        "p_sufficient": record.p_sufficient,
        "threshold": record.threshold,
        "sufficient": record.sufficient,
        "backend": record.grade.meta.backend if record.grade else None,
        "chunks": len(labels),
        "relevant": labels.count("relevant"),
        "partial": labels.count("partial"),
        "irrelevant": labels.count("irrelevant"),
        "empty": record.empty,
        "failed": record.failed,
        "pool": list(record.pool),
        "labels": {c.chunk_id: c.label for c in record.grade.chunks} if record.grade else {},
    }


class AgentAnswer(BaseModel):
    """What one run of the agent returns."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    question: str
    answer: str
    status: Status
    citations: tuple[Citation, ...] = ()
    grounded: bool | None = None  # None: not checked (a refusal, or the check failed)
    unsupported: tuple[str, ...] = ()
    revised: bool = False
    route: Route
    route_reason: RouteReason = "decided"
    route_confidence: float | None = None
    test_policy: TestPolicy | None = None  # decided; applied only when the option is on
    nodes: tuple[str, ...] = ()  # node visits in order
    rewrites: int = 0
    queries: tuple[str, ...] = ()
    tool_calls: tuple[ToolCallRecord, ...] = ()
    chunk_ids: tuple[str, ...] = ()  # the chunks the final answer was given
    context_tokens: int | None = None  # the final answer's rendered context (characters / 4)
    gaps: tuple[Gap, ...] | None = None  # the answer model's own list (R1); the API leaves it out
    lookup: tuple[str, ...] = ()  # the question's names that were not found (R2); not in the API
    usage: dict[str, int] = Field(default_factory=dict)
    cost_usd: float | None = None
    elapsed_ms: float = 0.0
    errors: tuple[ErrorRecord, ...] = ()
    steps: tuple[StepRecord, ...] = ()  # each node visit with its time, calls and cost
    grades: tuple[dict[str, Any], ...] = ()  # each round: p, threshold, pool size, labels
    trace_id: str | None = None
    trace_url: str | None = None

    @property
    def outside_context(self) -> tuple[Citation, ...]:
        return tuple(c for c in self.citations if c.chunk_id is None)

    @classmethod
    def from_state(
        cls,
        state: dict[str, Any],
        *,
        elapsed_ms: float = 0.0,
        trace_id: str | None = None,
        trace_url: str | None = None,
    ) -> "AgentAnswer":
        drafts: list[Draft] = state.get("drafts") or []
        if not drafts:
            raise ValueError("the run ended without an answer")
        draft = drafts[-1]
        groundings: list[GroundingRecord] = state.get("groundings") or []
        # The check that applies is the one made on the final draft, if any.
        checked = len(groundings) >= len(drafts) and draft.status != "refused"
        grounding = groundings[-1] if checked else None
        steps: list[StepRecord] = state.get("steps") or []
        usage: dict[str, int] = {}
        for step in steps:
            add_usage(usage, step.usage)
        plan = state.get("plan")
        return cls(
            question=state["question"],
            answer=draft.text,
            status=draft.status,
            citations=draft.citations,
            grounded=grounding.grounded if grounding else None,
            unsupported=grounding.unsupported if grounding else (),
            revised=draft.revision,
            route=state["route"],
            route_reason=state.get("route_reason", "decided"),
            route_confidence=plan.route.confidence if plan else None,
            test_policy=plan.tests.label if plan else None,
            nodes=tuple(step.node for step in steps),
            rewrites=state.get("round", 0),
            queries=tuple(state.get("queries") or ()),
            tool_calls=tuple(state.get("tool_calls") or ()),
            chunk_ids=draft.chunk_ids,
            context_tokens=draft.context_tokens,
            gaps=draft.gaps,
            lookup=draft.lookup,
            usage=usage,
            cost_usd=sum_costs(step.cost_usd for step in steps),
            elapsed_ms=elapsed_ms,
            errors=tuple(state.get("errors") or ()),
            steps=tuple(steps),
            grades=tuple(grade_summary(g) for g in state.get("grades") or ()),
            trace_id=trace_id,
            trace_url=trace_url,
        )
