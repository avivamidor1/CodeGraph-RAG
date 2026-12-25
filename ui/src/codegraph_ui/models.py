"""The parts of the API's contract (``contracts/openapi-v1.json``) this UI reads.

Written by hand against the contract, not imported from the API: the UI must work with any
server that keeps the contract. Unknown fields are ignored, so an additive contract change
does not break the UI; ``tests/test_contract.py`` checks these models' fixtures against the
committed contract.
"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

_IN = ConfigDict(extra="ignore", frozen=True)


class Citation(BaseModel):
    model_config = _IN

    text: str
    file_path: str
    start_line: int
    end_line: int
    qualified_name: str | None = None
    in_context: bool = True
    permalink: str | None = None


class RouteInfo(BaseModel):
    model_config = _IN

    route: str
    reason: str
    confidence: float | None = None
    rewrites: int = 0
    queries: list[str] = []


class ToolCall(BaseModel):
    model_config = _IN

    tool: str
    arguments: dict[str, Any] = {}
    error: str | None = None


class GraphNode(BaseModel):
    model_config = _IN

    id: str
    kind: str
    file_path: str | None = None
    start_line: int | None = None
    end_line: int | None = None
    role: str


class GraphEdge(BaseModel):
    model_config = _IN

    source: str
    target: str
    type: str
    confidence: str


class Subgraph(BaseModel):
    model_config = _IN

    nodes: list[GraphNode] = []
    edges: list[GraphEdge] = []
    truncated: bool = False


class IndexRef(BaseModel):
    model_config = _IN

    repo: str
    release: str | None = None
    commit: str


class TraceRef(BaseModel):
    model_config = _IN

    id: str | None = None
    url: str | None = None


class Usage(BaseModel):
    model_config = _IN

    elapsed_ms: float
    cost_usd: float | None = None


class Answer(BaseModel):
    model_config = _IN

    id: str
    question: str
    interpreted_as: str | None = None
    answer: str
    status: Literal["answered", "partial", "refused"]
    grounded: bool | None = None
    unsupported: list[str] = []
    route: RouteInfo
    citations: list[Citation] = []
    tool_calls: list[ToolCall] = []
    graph: Subgraph = Subgraph()
    index: IndexRef
    trace: TraceRef = TraceRef()
    usage: Usage


class Progress(BaseModel):
    model_config = _IN

    node: str
    round: int = 0
    elapsed_ms: float = 0.0
    summary: dict[str, Any] = {}


class Condensed(BaseModel):
    model_config = _IN

    interpreted_as: str
    standalone: bool


class SourceLine(BaseModel):
    model_config = _IN

    number: int
    text: str


class SourceSlice(BaseModel):
    model_config = _IN

    file_path: str
    commit: str
    start_line: int
    end_line: int
    highlight: tuple[int, int]
    lines: list[SourceLine]
    permalink: str | None = None


class Example(BaseModel):
    """A recorded answer for visitors, with its cited lines (12.8)."""

    model_config = _IN

    case: str
    about: str
    answer: Answer
    sources: list[SourceSlice] = []


class Headline(BaseModel):
    model_config = _IN

    questions: int
    answer_score: float  # 0 to 100
    no_wrong_claim: float  # 0 to 1
    missing_features: int
    invented: int
    answered_by: str
    judged_by: str
    measured_on: str


class Examples(BaseModel):
    model_config = _IN

    recorded_at: str
    questions: int
    runs: int
    fully_correct: float
    headline: Headline | None = None  # an API from before the headline has none
    examples: list[Example] = []


class IndexInfo(BaseModel):
    model_config = _IN

    repo: str | None = None
    release: str | None = None
    commit: str | None = None
    chunks: int | None = None
    evaluated: IndexRef | None = None
    state: Literal["ready", "updating", "unavailable"]
    detail: str | None = None
    sign_in_required: bool = False

    def served(self) -> str:
        return f"{self.repo} {self.release or ''} @ {(self.commit or '')[:7]}".strip()

    def not_measured(self) -> str:
        """What to say when the answers come from another release than the measured one."""
        if self.evaluated is None or self.commit in (None, self.evaluated.commit):
            return ""
        return f"answer quality was measured on {self.evaluated.release or 'an older release'}"


class Conversation(BaseModel):
    model_config = _IN

    id: str
    turns: list[dict[str, Any]] = []


class Me(BaseModel):
    """The signed-in person, as the API knows them (12.7)."""

    model_config = _IN

    email: str
    role: Literal["user", "admin"]
    status: str
    budget_usd: float
    spent_usd: float
    remaining_usd: float


class SessionOut(BaseModel):
    model_config = _IN

    session_token: str
    me: Me


class AdminUser(Me):
    id: int
    created_at: str
    decided_at: str | None = None
    last_seen_at: str | None = None
    email_error: str | None = None


class AdminUsers(BaseModel):
    model_config = _IN

    users: list[AdminUser]
    places_taken: int
    places: int


class LedgerEntry(BaseModel):
    model_config = _IN

    kind: str
    usd: float
    at: str
    actor: str


class Problem(BaseModel):
    model_config = _IN

    type: str = "about:blank"
    title: str = "Error"
    status: int = 500
    detail: str | None = None
    request_id: str | None = None
    retry_after: int | None = None
    remaining_usd: float | None = None

    @property
    def kind(self) -> str:
        return self.type.rsplit("/", 1)[-1]
