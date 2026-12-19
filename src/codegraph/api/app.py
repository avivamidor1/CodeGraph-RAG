"""The API service (Stage 10.4): FastAPI over the agent, contract v1.

``create_app(settings)`` builds the app; its lifespan loads the ``ServingState`` (the served
collection, its bundle and the agent over them). If that fails the app still starts:
``/healthz`` answers, ``/readyz`` and every ``/v1`` route answer 503 ``index-unavailable``
with the reason, so an orchestrator sees a live but unready service instead of a crash
loop. Run it with ``uv run codegraph serve api`` (uvicorn, one worker).

Auth, rate limits, the budget, bounded run slots, deadlines and the index watcher come in
10.5; logs and metrics in 10.6; conversations in 10.7. Until 10.5 every caller is the key
id ``anonymous``.
"""

import asyncio
import logging
from collections.abc import AsyncIterable, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Path, Query, Request
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse, Response
from fastapi.sse import EventSourceResponse, ServerSentEvent

from codegraph.agent.models import AgentAnswer, NodeEvent
from codegraph.api.convert import answer_out, chunk_out, neighbors_subgraph, progress_out
from codegraph.api.errors import (
    ProblemError,
    RequestIdMiddleware,
    install_problem_handlers,
    problem_responses,
    request_id_var,
)
from codegraph.api.runs import RunExecutor
from codegraph.api.schemas import (
    Answer,
    AskRequest,
    ChunkOut,
    Confidence,
    EdgeType,
    Feedback,
    Health,
    IndexInfoOut,
    Problem,
    ProgressEvent,
    Readiness,
    SourceLine,
    SourceSlice,
    Subgraph,
)
from codegraph.api.state import ServingState, load_serving_state, probe
from codegraph.api.store import AppStore
from codegraph.config import Settings, get_settings

logger = logging.getLogger("codegraph.api")

API_VERSION = "1.0.0"
MAX_SOURCE_LINES = 400
ANONYMOUS = "anonymous"
SSE_EVENTS = {
    "progress": "#/components/schemas/ProgressEvent",
    "answer": "#/components/schemas/Answer",
    "error": "#/components/schemas/Problem",
}

Loader = Callable[[], ServingState]


class AppContext:
    """What the routes share: the serving state (swapped whole, never edited), the run
    executor, the store, Langfuse and the Qdrant client used for readiness."""

    def __init__(
        self,
        settings: Settings,
        *,
        loader: Loader,
        store: AppStore,
        client: Any = None,
        langfuse: Any = None,
    ) -> None:
        self.settings, self.loader, self.store = settings, loader, store
        self.client, self.langfuse = client, langfuse
        self.state: ServingState | None = None
        self.unavailable: str | None = "not loaded yet"
        self.executor: RunExecutor | None = None

    def load(self) -> None:
        try:
            self.state, self.unavailable = self.loader(), None
        except Exception as exc:  # the app stays up, unready, with the reason
            self.state, self.unavailable = None, f"{type(exc).__name__}: {exc}"
            logger.error("the served index could not be loaded: %s", self.unavailable)


def _context(request: Request) -> AppContext:
    return request.app.state.ctx


def ready_state(request: Request) -> ServingState:
    ctx = _context(request)
    if ctx.state is None:
        raise ProblemError("index-unavailable", ctx.unavailable, retry_after=30)
    return ctx.state


def caller_id(request: Request) -> str:
    return getattr(request.state, "key_id", ANONYMOUS)


def trace_attributes(key_id: str) -> dict[str, Any]:
    return {
        "user_id": key_id,
        "tags": ["source:api"],
        "metadata": {"request_id": request_id_var.get()},
    }


StateDep = Annotated[ServingState, Depends(ready_state)]


def create_app(
    settings: Settings | None = None,
    *,
    loader: Loader | None = None,
    store: AppStore | None = None,
    client: Any = None,
    langfuse: Any = None,
) -> FastAPI:
    settings = settings or get_settings()
    own_client = client is None and loader is None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        ctx = AppContext(
            settings,
            loader=loader or (lambda: load_serving_state(settings, ctx.client, ctx.langfuse)),
            store=store or AppStore(settings.cache_dir / "app.sqlite"),
            client=client,
            langfuse=langfuse,
        )
        if own_client:
            from qdrant_client import QdrantClient

            ctx.client = QdrantClient(url=settings.qdrant_url, timeout=30)
            ctx.langfuse = _optional_langfuse(settings)
        ctx.executor = RunExecutor(settings.app_max_concurrent_runs)
        app.state.ctx = ctx
        await asyncio.to_thread(ctx.load)
        try:
            yield
        finally:
            ctx.executor.shutdown(wait=True)
            if ctx.langfuse is not None:
                ctx.langfuse.flush()
            if own_client and ctx.client is not None:
                ctx.client.close()
            if store is None:
                ctx.store.close()

    app = FastAPI(
        title="CodeGraph RAG API",
        version=API_VERSION,
        summary="Questions about a Python codebase, answered with file:line citations.",
        lifespan=lifespan,
    )
    app.add_middleware(RequestIdMiddleware)
    install_problem_handlers(app)
    _routes(app)
    app.openapi = lambda: _openapi(app)  # type: ignore[method-assign]
    return app


def _optional_langfuse(settings: Settings) -> Any:
    from codegraph.config.settings import MissingSecretError
    from codegraph.tracing import get_langfuse

    try:
        return get_langfuse(settings)
    except MissingSecretError:
        logger.warning("Langfuse keys are not set: runs are not traced")
        return None


def _routes(app: FastAPI) -> None:
    run_problems = problem_responses(
        "invalid-request", "index-unavailable", "internal", "run-timeout"
    )

    @app.post("/v1/ask", tags=["ask"], responses=run_problems)
    async def ask(body: AskRequest, request: Request, state: StateDep) -> Answer:
        """Answer one question (the evaluated, stateless path)."""
        ctx = _context(request)
        key_id = caller_id(request)
        assert ctx.executor is not None
        handle = ctx.executor.start(
            state.agent, body.question, trace_attributes=trace_attributes(key_id)
        )
        try:
            answer = await handle.answer()
        except Exception as exc:
            logger.exception("run failed (request %s)", request_id_var.get())
            raise ProblemError("internal", f"request {request_id_var.get()}") from exc
        if answer.trace_id:
            ctx.store.record_trace(answer.trace_id, key_id)
        return answer_out(answer, state.served, request_id=request_id_var.get(), debug=body.debug)

    @app.post(
        "/v1/ask/stream",
        tags=["ask"],
        response_class=EventSourceResponse,
        responses=run_problems,
        openapi_extra={"x-sse-events": SSE_EVENTS},
    )
    async def ask_stream(
        body: AskRequest, request: Request, state: StateDep
    ) -> AsyncIterable[ServerSentEvent]:
        """Answer one question as Server-Sent Events: `progress` after each node, then
        `answer` (or `error`). FastAPI sends a `: ping` comment every 15 s while idle."""
        ctx = _context(request)
        key_id = caller_id(request)
        request_id = request_id_var.get()
        assert ctx.executor is not None
        handle = ctx.executor.start(
            state.agent, body.question, trace_attributes=trace_attributes(key_id)
        )
        number = 0
        try:
            async for item in handle.items():
                number += 1
                if isinstance(item, NodeEvent):
                    yield ServerSentEvent(event="progress", data=progress_out(item), id=str(number))
                elif isinstance(item, AgentAnswer):
                    if item.trace_id:
                        ctx.store.record_trace(item.trace_id, key_id)
                    out = answer_out(item, state.served, request_id=request_id, debug=body.debug)
                    yield ServerSentEvent(event="answer", data=out, id=str(number))
        except Exception:
            logger.exception("run failed (request %s)", request_id)
            problem = ProblemError("internal", f"request {request_id}").problem()
            problem = problem.model_copy(update={"request_id": request_id})
            yield ServerSentEvent(
                event="error", data=problem.model_dump(exclude_none=True), id=str(number + 1)
            )

    @app.get(
        "/v1/source", tags=["source"], responses=problem_responses("not-found", "invalid-request")
    )
    async def source(
        state: StateDep,
        path: Annotated[str, Query(min_length=1, max_length=500)],
        start: Annotated[int, Query(ge=1)],
        end: Annotated[int, Query(ge=1)],
        context: Annotated[int, Query(ge=0, le=50)] = 5,
    ) -> SourceSlice:
        """Lines of one served file at the served commit, with context around them."""
        if end < start:
            raise ProblemError("invalid-request", "end must not be before start")
        if end - start + 1 > MAX_SOURCE_LINES:
            raise ProblemError("invalid-request", f"at most {MAX_SOURCE_LINES} lines")
        file = state.bundle.source_file(path)
        if file is None:
            raise ProblemError("not-found", "no such file in the served index")
        lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
        if start > len(lines):
            raise ProblemError("invalid-request", f"the file has {len(lines)} lines")
        end = min(end, len(lines))
        first, last = max(1, start - context), min(len(lines), end + context)
        return SourceSlice(
            file_path=path,
            commit=state.served.commit,
            start_line=first,
            end_line=last,
            highlight=(start, end),
            lines=[SourceLine(number=n, text=lines[n - 1]) for n in range(first, last + 1)],
            permalink=state.served.permalink(path, start, end),
        )

    @app.get(
        "/v1/chunks/{chunk_id:path}", tags=["source"], responses=problem_responses("not-found")
    )
    async def chunk(state: StateDep, chunk_id: Annotated[str, Path()]) -> ChunkOut:
        """One indexed chunk of the served commit."""
        found = state.served.chunks.get(chunk_id)
        if found is None:
            raise ProblemError("not-found", "no such chunk in the served index")
        return chunk_out(found)

    @app.get(
        "/v1/graph/neighbors/{name:path}", tags=["graph"], responses=problem_responses("not-found")
    )
    async def neighbors(
        state: StateDep,
        name: Annotated[str, Path()],
        edge_types: Annotated[list[EdgeType] | None, Query()] = None,
        direction: Literal["in", "out", "both"] = "both",
        min_confidence: Confidence = "medium",
        limit: Annotated[int, Query(ge=1, le=40)] = 20,
    ) -> Subgraph:
        """A code-graph node (by qualified name, or a unique short name) and its neighbors."""
        found = state.served.store.find_nodes(name)
        if not found:
            raise ProblemError("not-found", "no such node in the code graph")
        if len(found) > 1:
            names = ", ".join(n.id for n in found[:10])
            raise ProblemError("not-found", f"{len(found)} nodes have that name: {names}")
        return neighbors_subgraph(
            state.served,
            found[0].id,
            edge_types=edge_types,
            direction=direction,
            min_confidence=min_confidence,
            limit=limit,
        )

    @app.get("/v1/index", tags=["service"])
    async def index(request: Request) -> IndexInfoOut:
        """What is served: repo, release, commit, and whether it is ready."""
        ctx = _context(request)
        if ctx.state is None:
            return IndexInfoOut(state="unavailable", detail=ctx.unavailable)
        m = ctx.state.bundle.manifest
        return IndexInfoOut(
            repo=m.repo,
            release=m.release,
            commit=m.commit,
            chunks=m.chunk_count,
            built_at=m.created_at,
            state="ready",
        )

    @app.post(
        "/v1/feedback",
        tags=["ask"],
        status_code=202,
        responses=problem_responses("not-found", "invalid-request"),
    )
    async def feedback(body: Feedback, request: Request) -> Response:
        """Thumbs up or down on an answer: the Langfuse score `user_feedback` on its trace."""
        ctx = _context(request)
        if ctx.store.trace_owner(body.trace_id) != caller_id(request):
            raise ProblemError("not-found", "no answer with that trace id was given to this key")
        if ctx.langfuse is not None:
            ctx.langfuse.create_score(
                name="user_feedback",
                value=float(body.value),
                trace_id=body.trace_id,
                data_type="NUMERIC",
                comment=body.comment,
            )
        return Response(status_code=202)

    @app.get("/healthz", tags=["service"])
    async def healthz() -> Health:
        """The process is alive."""
        return Health()

    @app.get("/readyz", tags=["service"], responses={503: {"model": Readiness}})
    async def readyz(request: Request) -> JSONResponse:
        """Ready to answer: Qdrant reachable, the collection matching the bundle, the graph
        loaded (503 otherwise, with the failing check)."""
        ctx = _context(request)
        readiness = await asyncio.to_thread(probe, ctx.client, ctx.state)
        code = 200 if readiness.status == "ready" else 503
        return JSONResponse(readiness.model_dump(), status_code=code)


def _openapi(app: FastAPI) -> dict[str, Any]:
    """The OpenAPI document, plus the schemas that only appear in SSE events or problem
    responses (FastAPI cannot see them from the routes)."""
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(
        title=app.title,
        version=app.version,
        summary=app.summary,
        routes=app.routes,
    )
    components = schema.setdefault("components", {}).setdefault("schemas", {})
    # Invalid requests are problems (install_problem_handlers), not FastAPI's default body.
    for operation in (op for path in schema["paths"].values() for op in path.values()):
        if "422" in operation.get("responses", {}):
            operation["responses"]["422"] = problem_responses("invalid-request")[422]
    components.pop("HTTPValidationError", None)
    components.pop("ValidationError", None)
    for model in (ProgressEvent, Problem, Answer, Readiness):
        extra = model.model_json_schema(ref_template="#/components/schemas/{model}")
        for name, definition in extra.pop("$defs", {}).items():
            components.setdefault(name, definition)
        components.setdefault(model.__name__, extra)
    app.openapi_schema = schema
    return schema


def app_factory() -> FastAPI:
    """For uvicorn: ``uvicorn codegraph.api.app:app_factory --factory``."""
    return create_app(get_settings())
