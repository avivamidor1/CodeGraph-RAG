"""The API's public models: contract v1 (Stage 10.1), served as the OpenAPI document.

These are the API's own models, not ``AgentAnswer`` dumped: the agent's records can change
without changing what clients read. Any change here changes ``contracts/openapi-v1.json``,
which CI compares with the app (a breaking change needs ``/v2``).
"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_OUT = ConfigDict(extra="forbid")

Status = Literal["answered", "partial", "refused"]
Route = Literal["lookup", "structural", "both"]
NodeKind = Literal["module", "class", "function", "method", "external"]
EdgeType = Literal["CONTAINS", "IMPORTS", "CALLS", "INHERITS", "REFERENCES"]
Confidence = Literal["low", "medium", "high"]
IndexState = Literal["ready", "updating", "unavailable"]
NodeName = Literal[
    "route",
    "hybrid_search",
    "graph_search",
    "merge",
    "grade_context",
    "rewrite_query",
    "generate",
    "grounding_check",
]

QUESTION_MIN, QUESTION_MAX = 3, 2000


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(description="The question, 3 to 2,000 characters after trimming.")
    debug: bool = Field(default=False, description="Add the run's steps, grades and chunks.")

    @field_validator("question")
    @classmethod
    def _clean(cls, value: str) -> str:
        cleaned = "".join(ch for ch in value if ch in "\n\t" or ch.isprintable()).strip()
        if not QUESTION_MIN <= len(cleaned) <= QUESTION_MAX:
            raise ValueError(f"must be {QUESTION_MIN} to {QUESTION_MAX} characters after trimming")
        return cleaned


class TurnRequest(AskRequest):
    standalone: bool = Field(
        default=False,
        description="Ask the question as written, without the conversation (no rewrite).",
    )


class Citation(BaseModel):
    model_config = _OUT

    text: str = Field(description="As written in the answer, `path:start-end`.")
    file_path: str
    start_line: int
    end_line: int
    chunk_id: str | None = None
    qualified_name: str | None = None
    in_context: bool = Field(description="Whether a chunk the answer was given holds it.")
    source_url: str = Field(description="The `/v1/source` request for the cited lines.")
    permalink: str | None = Field(
        default=None, description="The lines on GitHub at the served commit."
    )


class RouteInfo(BaseModel):
    model_config = _OUT

    route: Route
    reason: str
    confidence: float | None = None
    rewrites: int
    queries: list[str]


class ToolCall(BaseModel):
    model_config = _OUT

    tool: str
    arguments: dict[str, Any]
    error: str | None = None


class GraphNode(BaseModel):
    model_config = _OUT

    id: str = Field(description="The qualified name.")
    kind: NodeKind
    file_path: str | None = None
    start_line: int | None = None
    end_line: int | None = None
    role: Literal["center", "cited", "tool", "neighbor"] = Field(
        description="center: the node asked for (neighbors); cited or tool: used by an answer."
    )


class GraphEdge(BaseModel):
    model_config = _OUT

    source: str
    target: str
    type: EdgeType
    confidence: Confidence


class Subgraph(BaseModel):
    model_config = _OUT

    nodes: list[GraphNode]
    edges: list[GraphEdge]
    truncated: bool = Field(description="True when nodes were left out over the cap (40).")


class IndexRef(BaseModel):
    model_config = _OUT

    repo: str
    release: str | None = None
    commit: str


class TraceRef(BaseModel):
    model_config = _OUT

    id: str | None = None
    url: str | None = None


class Usage(BaseModel):
    model_config = _OUT

    elapsed_ms: float
    cost_usd: float | None = None


class DebugInfo(BaseModel):
    model_config = _OUT

    nodes: list[str]
    steps: list[dict[str, Any]]
    grades: list[dict[str, Any]]
    chunk_ids: list[str]
    context_tokens: int | None = None
    condense: dict[str, Any] | None = Field(
        default=None, description="In a conversation: how the question was made standalone."
    )


class Answer(BaseModel):
    model_config = _OUT

    id: str = Field(description="The trace id when traced, else the request id.")
    question: str
    interpreted_as: str | None = Field(
        default=None, description="In a conversation: the question the agent answered."
    )
    answer: str = Field(description="Markdown with `path:start-end` citations.")
    status: Status
    grounded: bool | None = None
    unsupported: list[str]
    route: RouteInfo
    citations: list[Citation]
    tool_calls: list[ToolCall]
    graph: Subgraph
    index: IndexRef
    trace: TraceRef
    usage: Usage
    debug: DebugInfo | None = None


class CondensedEvent(BaseModel):
    """The `condensed` SSE event (conversation turns, first): the question the agent answers."""

    model_config = _OUT

    interpreted_as: str
    standalone: bool = Field(description="True when the question went through as written.")


class TurnOut(BaseModel):
    model_config = _OUT

    question: str
    interpreted_as: str
    answer: Answer
    created_at: str


class ConversationOut(BaseModel):
    model_config = _OUT

    id: str
    created_at: str
    expires_at: str
    turns: list[TurnOut]


class ProgressEvent(BaseModel):
    """The `progress` SSE event: one node visit."""

    model_config = _OUT

    node: NodeName
    round: int
    elapsed_ms: float
    summary: dict[str, Any] = Field(description="Only the fields this node sets.")


class SourceLine(BaseModel):
    model_config = _OUT

    number: int
    text: str


class SourceSlice(BaseModel):
    model_config = _OUT

    file_path: str
    commit: str
    start_line: int
    end_line: int
    highlight: tuple[int, int]
    lines: list[SourceLine]
    permalink: str | None = None


class Example(BaseModel):
    """A recorded answer, for visitors who have not signed in (12.8)."""

    model_config = _OUT

    case: str = Field(description="Its id in the release evaluation.")
    about: str = Field(description="What it shows, in a few words.")
    answer: Answer = Field(
        description="As the API answers, without a trace or a cost. It was judged fully correct."
    )
    sources: list[SourceSlice] = Field(description="The cited lines, one per citation, in order.")


class Headline(BaseModel):
    """What the project says about its own answers: one run of 90 common developer questions."""

    model_config = _OUT

    questions: int
    answer_score: float = Field(
        description="0 to 100, the average over the questions: the share of the needed facts an "
        "answer states, halved if it has a wrong claim, 0 if it invents a feature."
    )
    no_wrong_claim: float = Field(description="Share of answers with no wrong claim found, 0 to 1.")
    missing_features: int = Field(description="Questions about a feature that does not exist.")
    invented: int = Field(description="Answers to those that treat the feature as real.")
    answered_by: str
    judged_by: str
    measured_on: str = Field(description="The FastAPI release.")


class Examples(BaseModel):
    model_config = _OUT

    recorded_at: str
    questions: int = Field(description="Questions in the evaluation run they come from.")
    runs: int = Field(description="How often all those questions were asked.")
    fully_correct: float = Field(
        description="The share of answers judged fully correct, 0 to 1: the average of the runs."
    )
    headline: Headline
    examples: list[Example]


class ChunkOut(BaseModel):
    model_config = _OUT

    chunk_id: str
    qualified_name: str
    kind: str
    source_kind: str
    file_path: str
    start_line: int
    end_line: int
    signature: str | None = None
    docstring: str | None = None
    source: str


class IndexInfoOut(BaseModel):
    model_config = _OUT

    repo: str | None = None
    release: str | None = None
    commit: str | None = None
    chunks: int | None = None
    built_at: str | None = None
    evaluated: IndexRef | None = Field(
        default=None,
        description="The index the quality measurements were made on: another one than is "
        "served after an update (12.13).",
    )
    state: IndexState
    detail: str | None = None
    sign_in_required: bool = Field(
        default=False,
        description="Whether a UI's visitor must sign in to ask (APP_USER_AUTH=on).",
    )


class Feedback(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trace_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    value: Literal[1, -1]
    comment: str | None = Field(default=None, max_length=1000)


class Readiness(BaseModel):
    model_config = _OUT

    status: IndexState
    checks: dict[str, str]
    commit: str | None = None


class Health(BaseModel):
    model_config = _OUT

    status: Literal["ok"] = "ok"


class Problem(BaseModel):
    """`application/problem+json` (RFC 9457)."""

    model_config = _OUT

    type: str
    title: str
    status: int
    detail: str | None = None
    request_id: str | None = None
    retry_after: int | None = None
    remaining_usd: float | None = None  # with user-budget-exhausted (12.4)


# --- People (12.3): access requests, magic links, sessions -------------------------------

UserStatus = Literal["pending", "approved", "rejected", "revoked"]
EMAIL_MAX = 254


class AccessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(max_length=EMAIL_MAX, description="The visitor's email address.")
    website: str | None = Field(
        default=None,
        max_length=200,
        description="Leave empty: a field people do not see (a bot that fills it is ignored).",
    )


class LinkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(max_length=EMAIL_MAX, description="The address to send a sign-in link to.")


class Accepted(BaseModel):
    model_config = _OUT

    status: Literal["received", "sent-if-allowed"] = Field(
        description="The same for every address: nothing here says whether it is known."
    )


class RedeemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(
        pattern=r"^[A-Za-z0-9_-]{20,100}$", description="The `t` parameter of the magic link."
    )


class Me(BaseModel):
    model_config = _OUT

    email: str
    role: Literal["user", "admin"]
    status: UserStatus
    budget_usd: float
    spent_usd: float
    reserved_usd: float
    remaining_usd: float


class SessionOut(BaseModel):
    model_config = _OUT

    session_token: str = Field(
        description="Send it as `X-User-Session`. Keep it server-side: it is the person's key."
    )
    expires_at: str
    me: Me


# --- The admin (12.6) --------------------------------------------------------------------

MAX_BUDGET_USD = 100.0  # a slip of the finger, not a policy


class AdminUser(Me):
    id: int
    created_at: str
    decided_at: str | None = None
    last_seen_at: str | None = None
    email_error: str | None = Field(
        default=None, description="Why the last email about this user was not sent."
    )


class AdminUsers(BaseModel):
    model_config = _OUT

    users: list[AdminUser]
    places_taken: int = Field(description="Approved users, the admin not counted.")
    places: int


class Invite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(max_length=EMAIL_MAX)
    budget_usd: float | None = Field(
        default=None, ge=0, le=MAX_BUDGET_USD, description="Left out: the default budget."
    )


class BudgetChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    op: Literal["add", "set", "reset-spent"]
    usd: float | None = Field(
        default=None, ge=0, le=MAX_BUDGET_USD, description="For `add` and `set`."
    )

    @model_validator(mode="after")
    def _amount(self) -> "BudgetChange":
        if (self.usd is None) != (self.op == "reset-spent"):
            raise ValueError("usd goes with add and set, and only with them")
        return self


class LedgerEntry(BaseModel):
    model_config = _OUT

    kind: Literal["run", "turn", "expired", "grant", "set", "reset"]
    usd: float = Field(
        description="run, turn, expired and reset change what is spent; grant and set the budget."
    )
    at: str
    actor: str
    trace_id: str | None = None
