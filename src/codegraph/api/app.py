"""The API service (Stages 10.4 and 10.5): FastAPI over the agent, contract v1.

``create_app(settings)`` builds the app. Its lifespan refuses an unsafe configuration
(``check_auth_settings``, ``serve_collection``), then the index watcher loads the
``ServingState`` (the served collection, its bundle and the agent over them) and keeps it
current: every ``APP_INDEX_POLL_S`` it reads the collection's metadata; with an update in
progress the API answers 503 ``index-updating``; when the fingerprint names a new commit it
loads that commit's bundle in a thread and swaps the state in whole (runs in flight finish on
the old one). If nothing can be loaded the app still starts: ``/healthz`` answers,
``/readyz`` and the ``/v1`` routes answer 503 with the reason, so an orchestrator sees a live
but unready service instead of a crash loop.

Every ``/v1`` route needs an API key (``codegraph.api.auth``). A question is admitted only
past the caller's rate limit, the daily budget, the signed-in user's own budget
(``codegraph.api.budget``, 12.4) and a free run slot (``codegraph.api.limits``), and must
answer within ``APP_RUN_TIMEOUT_S``. At shutdown, new runs are refused and running ones get
``APP_SHUTDOWN_GRACE_S`` to finish before Langfuse is flushed. Run it with ``uv run codegraph
serve api`` (uvicorn, one worker).
"""

import asyncio
import logging
import secrets
from collections.abc import AsyncIterable, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Path, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse, Response
from fastapi.sse import EventSourceResponse, ServerSentEvent
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from codegraph.agent.models import AgentAnswer, NodeEvent
from codegraph.api import admin
from codegraph.api.accounts import Accounts, normalize_email
from codegraph.api.auth import (
    Caller,
    asker,
    check_auth_settings,
    metrics_reader,
    reader,
    signed_in,
)
from codegraph.api.budget import Admission, check_prices, stale_after_s, usd
from codegraph.api.convert import (
    answer_out,
    chunk_out,
    neighbors_subgraph,
    progress_out,
    slice_lines,
)
from codegraph.api.errors import (
    ProblemError,
    RequestIdMiddleware,
    install_problem_handlers,
    problem_responses,
    request_id_var,
)
from codegraph.api.examples import load_examples
from codegraph.api.limits import RateLimiter, RunSlots, seconds_to_midnight
from codegraph.api.mail import Email, LogMailer, Mailer, deliver, make_mailer
from codegraph.api.middleware import BodyLimitMiddleware, SecurityHeadersMiddleware
from codegraph.api.observability import (
    AccessLogMiddleware,
    Metrics,
    TelemetryLogHandler,
    configure_logging,
)
from codegraph.api.runs import RunExecutor, RunHandle, RunTimeout
from codegraph.api.schemas import (
    Accepted,
    AccessRequest,
    Answer,
    AskRequest,
    ChunkOut,
    CondensedEvent,
    Confidence,
    ConversationOut,
    EdgeType,
    Examples,
    Feedback,
    Health,
    IndexInfoOut,
    LinkRequest,
    Me,
    Problem,
    ProgressEvent,
    Readiness,
    RedeemRequest,
    SessionOut,
    SourceSlice,
    Subgraph,
    TurnRequest,
)
from codegraph.api.state import ServingState, load_serving_state, probe
from codegraph.api.store import MICROS, AppStore, UserRow, open_store, to_micros
from codegraph.api.turns import conversation_out, history_of, iso, start_turn
from codegraph.config import Settings, get_settings
from codegraph.retrieval.index import UpdateInProgressError, read_index_info
from codegraph.serving.bundle import BundleError
from codegraph.target import ServeConfigError, serve_collection

logger = logging.getLogger("codegraph.api")

API_VERSION = "1.0.0"
MAX_SOURCE_LINES = 400
TURN_EVENTS = {"condensed": "#/components/schemas/CondensedEvent"}
SSE_EVENTS = {
    "progress": "#/components/schemas/ProgressEvent",
    "answer": "#/components/schemas/Answer",
    "error": "#/components/schemas/Problem",
}

Loader = Callable[[], ServingState]


# Errors whose messages we write for operators ("no serving bundle for fastapi-0124309"):
# shown to callers with a key. Any other exception's text could carry anything (a URL, a
# path, a library's internals), so callers see its kind only and the log keeps the rest.
_OPERATOR_ERRORS = (BundleError, ServeConfigError, UpdateInProgressError)


def _public_reason(exc: Exception) -> str:
    if isinstance(exc, _OPERATOR_ERRORS):
        return str(exc)
    return f"the index could not be loaded ({type(exc).__name__}; see the API's log)"


ALERT_EVERY_S = 86_400.0
PUBLIC_ANSWER_S = 1.0  # the public routes' least time to an answer: well past their slowest


@asynccontextmanager
async def _even_time():
    """End no sooner than ``PUBLIC_ANSWER_S`` after the start, however little there was to do:
    on the live demo a link for a known address took 0.44 s and an unknown one 0.07 s, which
    says who has access (12.12). A refusal (an exception) is not held back."""
    loop = asyncio.get_running_loop()
    ends = loop.time() + PUBLIC_ANSWER_S
    yield
    await asyncio.sleep(max(0.0, ends - loop.time()))


class AppContext:
    """What the routes share: the serving state (swapped whole, never edited) and the index's
    state, the run executor and slots, the rate limiter, the store, Langfuse and Qdrant."""

    def __init__(
        self,
        settings: Settings,
        *,
        loader: Loader,
        store: AppStore,
        client: Any = None,
        langfuse: Any = None,
        condenser: Any = None,
        mailer: Mailer | None = None,
    ) -> None:
        self.settings, self.loader, self.store = settings, loader, store
        self.accounts = Accounts(settings, store)
        self.mailer: Mailer = mailer or LogMailer()
        # Threads of its own: a slow email service must not hold up the store's calls.
        self.mail_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="mail")
        self.client, self.langfuse = client, langfuse
        self._condenser = condenser
        self._alerted: dict[str, float] = {}  # when each alert last went out
        self.tasks: set[asyncio.Task] = set()  # conversation turns running in the background
        self.loop = asyncio.get_running_loop()
        self.collection = serve_collection(settings)
        self.state: ServingState | None = None
        # (ready | updating | unavailable, detail), replaced as one tuple by the watcher
        self.status: tuple[str, str | None] = ("unavailable", "not loaded yet")
        self.executor = RunExecutor(settings.app_max_concurrent_runs)
        self.slots = RunSlots(
            settings.app_max_concurrent_runs,
            max_queued=settings.app_max_queued_runs,
            timeout_s=settings.app_queue_timeout_s,
        )
        self.limiter = RateLimiter(settings.app_rate_limit_per_minute)
        self.metrics = Metrics()
        self.metrics.bind(self)

    def condenser(self) -> Any:
        """The conversation condenser, built on first use (it needs the Anthropic key)."""
        if self._condenser is None:
            from codegraph.conversation.condenser import Condenser

            self._condenser = Condenser.from_settings(self.settings, langfuse=self.langfuse)
        return self._condenser

    def refresh(self) -> None:
        """Bring the state in line with the collection (run in a thread: it reads Qdrant and
        may load a bundle and build an agent)."""
        try:
            info = read_index_info(self.client, self.collection)
        except Exception as exc:
            self._set("unavailable", f"Qdrant is not reachable ({type(exc).__name__})")
            return
        if info is None or info.fingerprint is None:
            self._set("unavailable", f"no usable index in {self.collection!r}")
            return
        if info.update_in_progress:
            self._set("updating", "the index is being updated")
            return
        current = self.state
        if current is None or current.bundle.manifest.index != info.fingerprint:
            try:
                new = self.loader()
            except Exception as exc:  # the app stays up, unready, with the reason
                logger.error(
                    "the served index could not be loaded: %s: %s", type(exc).__name__, exc
                )
                self._set("unavailable", _public_reason(exc))
                return
            self.state = new
            self.metrics.served(new.served.commit, new.served.release)
            logger.info(
                "serving %s at %s",
                self.collection,
                new.served.commit[:7] if new.served.commit else "?",
            )
        self._set("ready", None)

    def _set(self, name: str, detail: str | None) -> None:
        if self.status != (name, detail):
            if name != "ready":
                logger.warning("index %s: %s", name, detail)
            self.status = (name, detail)

    async def watch(self) -> None:
        while True:
            await asyncio.sleep(self.settings.app_index_poll_s)
            try:
                await asyncio.to_thread(self.refresh)
            except Exception:
                logger.exception("the index watcher failed; it goes on")

    async def admit(self, caller: Caller, kind: Literal["run", "turn"] = "run") -> Admission:
        """Admit one agent run, or raise the problem that refuses it. The run's end must call
        the ``Admission`` (on the event loop) to give the slot back and count the cost."""
        self.limiter.take(caller.limit_key)
        budget = self.settings.app_daily_budget_usd
        spent = await asyncio.to_thread(self.store.spent_today)
        if spent + self.settings.app_run_cost_reserve_usd > budget:
            raise ProblemError(
                "budget-exhausted",
                f"today's limit of ${budget:.2f} is spent; it resets at 00:00 UTC",
                retry_after=seconds_to_midnight(),
            )
        reservation = await self._reserve(caller.user) if caller.user is not None else None
        try:
            await self.slots.acquire()
        except BaseException:  # nothing ran: the money goes back
            if reservation is not None:
                self.background(self.store.release, reservation)
            raise
        return Admission(self, reservation, kind)

    async def _reserve(self, user: UserRow) -> str:
        """Hold the reserve from the user's budget (12.4): the reservation's id, or the
        problem that refuses the run."""
        reservation_id = secrets.token_hex(16)
        micros = to_micros(self.settings.app_run_reserve_usd)

        def reserve():
            found = self.store.reserve(reservation_id, user.id, micros)
            if found.outcome == "busy" and self.store.expire_reservations(
                stale_after_s(self.settings)
            ):  # the run in the way was lost (a crash, a settle that never got through)
                found = self.store.reserve(reservation_id, user.id, micros)
            return found

        call = asyncio.ensure_future(asyncio.to_thread(reserve))
        try:
            found = await asyncio.shield(call)
        except asyncio.CancelledError:  # the thread goes on and may still reserve: undo it
            call.add_done_callback(lambda _: self.background(self.store.release, reservation_id))
            raise
        if found.outcome == "busy":
            raise ProblemError("run-in-progress", "one question at a time", retry_after=5)
        if found.outcome == "exhausted":
            left = usd(found.remaining_micros)
            raise ProblemError(
                "user-budget-exhausted",
                f"${left:.4f} is left and a question needs ${micros / MICROS:.2f} free: "
                "ask the owner for more",
                remaining_usd=left,
            )
        if found.outcome == "not-approved":
            raise ProblemError("access-revoked", "access to this demo was withdrawn")
        return reservation_id

    def background(self, fn: Callable[..., Any], *args: Any) -> None:
        """Run a blocking store call off the event loop, tracked so shutdown waits for it
        (12.2: with Postgres a store call is a network round trip)."""

        async def call() -> None:
            try:
                await asyncio.to_thread(fn, *args)
            except Exception:
                logger.exception("a background store call failed: %s", getattr(fn, "__name__", fn))

        task = asyncio.get_running_loop().create_task(call())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def send_email(self, email: Email) -> None:
        """``deliver`` in the background, tracked like ``background`` (12.5)."""

        def send() -> None:
            error = deliver(self.mailer, self.store, email)
            self.metrics.emails.labels(email.kind, "failed" if error else "sent").inc()

        async def call() -> None:
            try:
                await self.loop.run_in_executor(self.mail_pool, send)
            except Exception:
                logger.exception("an email's result could not be stored")

        task = self.loop.create_task(call())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def alert_admin(self, key: str, make: Callable[[str], Email]) -> None:
        """Email the admin, at most once a day for each ``key`` (12.10; a restart forgets).
        ``make`` builds the message for the admin's address. Call it on the event loop."""
        admin, now = self.accounts.admin_email, self.loop.time()
        if admin is None or now - self._alerted.get(key, -ALERT_EVERY_S) < ALERT_EVERY_S:
            return
        self._alerted[key] = now
        self.send_email(make(admin))

    async def heartbeat(self) -> None:
        """A small read of the store every APP_DB_HEARTBEAT_H hours (12.2): Supabase Free
        pauses a project after about a week without database activity."""
        while True:
            await asyncio.sleep(self.settings.app_db_heartbeat_h * 3600)
            try:
                await asyncio.to_thread(self.store.ping)
            except Exception:
                logger.exception("the store heartbeat failed; it goes on")

    def start(
        self,
        state: ServingState,
        question: str,
        caller: Caller,
        done: Admission,
        *,
        session_id: str | None = None,
        metadata: dict[str, str] | None = None,
    ) -> RunHandle:
        try:
            return self.executor.start(
                state.agent,
                question,
                trace_attributes=trace_attributes(caller, state, session_id, metadata),
                on_done=done,
            )
        except BaseException:
            done.abandon()
            raise

    def deadline(self) -> float:
        return asyncio.get_running_loop().time() + self.settings.app_run_timeout_s


def _context(request: Request) -> AppContext:
    return request.app.state.ctx


def ready_state(request: Request) -> ServingState:
    ctx = _context(request)
    name, detail = ctx.status
    if name == "updating":
        raise ProblemError("index-updating", detail, retry_after=30)
    if name != "ready" or ctx.state is None:
        raise ProblemError("index-unavailable", detail, retry_after=30)
    return ctx.state


def trace_attributes(
    caller: Caller,
    state: ServingState,
    session_id: str | None = None,
    extra: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Langfuse attributes of an API run: the key id as user (never the key), tags for the
    source and the served release, ids in the metadata (values stay under 200 characters),
    and for a conversation turn its session (the conversation id)."""
    commit = state.served.commit or ""
    metadata = {"request_id": request_id_var.get(), "commit": commit[:7], **(extra or {})}
    if caller.end_user:
        metadata["end_user"] = caller.end_user
    tags = ["source:api", f"release:{state.served.release or commit[:7]}"]
    attributes: dict[str, Any] = {"user_id": caller.trace_user, "tags": tags, "metadata": metadata}
    if session_id:
        attributes["session_id"] = session_id
        tags.append("conversation")
    return attributes


def log_run(request: Request, question: str, answer: AgentAnswer | None = None, **extra) -> None:
    """What the access log line adds for an agent run (``codegraph.api.observability``)."""
    fields: dict[str, Any] = {"question": question, **extra}
    if answer is not None:
        fields.update(
            trace_id=answer.trace_id,
            cost_usd=answer.cost_usd,
            answer_status=answer.status,
            agent_route=answer.route,
            run_ms=answer.elapsed_ms,
        )
    request.state.log = fields


StateDep = Annotated[ServingState, Depends(ready_state)]
CallerDep = Annotated[Caller, Depends(asker)]
ReaderDep = Annotated[Caller, Depends(reader)]
SignedInDep = Annotated[Caller, Depends(signed_in)]


def me_out(user: UserRow) -> Me:
    return Me(
        email=user.email,
        role=user.role,
        status=user.status,
        budget_usd=user.budget_micros / MICROS,
        spent_usd=user.spent_micros / MICROS,
        reserved_usd=user.reserved_micros / MICROS,
        remaining_usd=usd(user.remaining_micros),
    )


def _email_or_problem(raw: str) -> str:
    email = normalize_email(raw)
    if email is None:
        raise ProblemError("invalid-request", "email: not a valid address")
    return email


def _client_ip(request: Request, caller: Caller) -> str:
    if caller.client_ip:
        return caller.client_ip
    return request.client.host if request.client else "unknown"


def create_app(
    settings: Settings | None = None,
    *,
    loader: Loader | None = None,
    store: AppStore | None = None,
    client: Any = None,
    langfuse: Any = None,
    condenser: Any = None,
    mailer: Mailer | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    own_client = client is None and loader is None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        check_auth_settings(settings)  # refuse to start exposed or locked
        check_prices(settings)  # ... or with costs it could not count (12.4)
        ctx = AppContext(
            settings,
            loader=loader or (lambda: load_serving_state(settings, ctx.client, ctx.langfuse)),
            store=store or await asyncio.to_thread(open_store, settings),
            client=client,
            langfuse=langfuse,
            condenser=condenser,
            mailer=mailer or make_mailer(settings),
        )
        if own_client:
            from codegraph.qdrant import connect_qdrant

            ctx.client = connect_qdrant(settings, timeout=30)
            ctx.langfuse = _optional_langfuse(settings)
        app.state.ctx = ctx
        await asyncio.to_thread(ctx.accounts.ensure_admin)
        lost = await asyncio.to_thread(ctx.store.expire_reservations, stale_after_s(settings))
        if lost:
            logger.warning("%d run(s) lost in a crash were charged at the reserve", lost)
        telemetry = TelemetryLogHandler(ctx.metrics)
        telemetry.attach()
        await asyncio.to_thread(ctx.refresh)
        watcher = asyncio.create_task(ctx.watch(), name="index-watcher")
        heartbeat = asyncio.create_task(ctx.heartbeat(), name="store-heartbeat")
        try:
            yield
        finally:
            for task in (watcher, heartbeat):
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            if ctx.tasks:  # conversation turns: let them save their answer
                await asyncio.wait(set(ctx.tasks), timeout=settings.app_shutdown_grace_s)
            drained = await ctx.slots.drain(settings.app_shutdown_grace_s)
            if not drained:
                logger.warning("%d run(s) still running at shutdown", ctx.slots.running)
            if ctx.tasks:  # the spend of runs that ended while draining
                await asyncio.wait(set(ctx.tasks), timeout=5)
            ctx.executor.shutdown(wait=drained)
            ctx.mail_pool.shutdown(wait=False, cancel_futures=True)
            if ctx.langfuse is not None:
                ctx.langfuse.flush()
            if own_client and ctx.client is not None:
                ctx.client.close()
            telemetry.detach()
            if store is None:
                ctx.store.close()

    docs = settings.app_docs
    app = FastAPI(
        title="CodeGraph RAG API",
        version=API_VERSION,
        summary="Questions about a Python codebase, answered with file:line citations.",
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
    )
    if settings.app_cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.app_cors_origins,
            allow_methods=["GET", "POST"],
            allow_headers=["Authorization", "Content-Type", "X-Request-ID", "X-End-User"],
            expose_headers=["X-Request-ID", "Retry-After"],
        )
    app.add_middleware(BodyLimitMiddleware, max_bytes=settings.app_max_body_bytes)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(
        AccessLogMiddleware,
        metrics_of=lambda: getattr(getattr(app.state, "ctx", None), "metrics", None),
        log_questions_of=lambda: settings.app_log_questions,
    )
    app.add_middleware(RequestIdMiddleware)  # outermost: every response has the id
    install_problem_handlers(app)
    _routes(app)
    app.include_router(admin.router)
    app.openapi = lambda: _openapi(app)  # type: ignore[method-assign]
    return app


def _optional_langfuse(settings: Settings) -> Any:
    from codegraph.config.settings import MissingSecretError
    from codegraph.tracing import get_langfuse

    try:
        # The app's traces go to their own environment, apart from the evaluation's.
        env = settings.model_copy(
            update={"langfuse_environment": settings.app_langfuse_environment}
        )
        return get_langfuse(env)
    except MissingSecretError:
        logger.warning("Langfuse keys are not set: runs are not traced")
        return None


def _routes(app: FastAPI) -> None:
    access = ("unauthorized", "forbidden", "session-required", "access-revoked")
    read_problems = problem_responses(*access, "index-unavailable", "index-updating")
    run_problems = problem_responses(
        *access,
        "invalid-request",
        "body-too-large",
        "rate-limited",
        "budget-exhausted",
        "user-budget-exhausted",
        "run-in-progress",
        "overloaded",
        "index-unavailable",
        "index-updating",
        "internal",
        "run-timeout",
    )

    @app.post("/v1/ask", tags=["ask"], responses=run_problems)
    async def ask(body: AskRequest, request: Request, caller: CallerDep, state: StateDep) -> Answer:
        """Answer one question (the evaluated, stateless path)."""
        ctx = _context(request)
        done = await ctx.admit(caller)
        handle = ctx.start(state, body.question, caller, done)
        try:
            answer = await handle.answer(ctx.deadline())
        except RunTimeout:
            log_run(request, body.question)
            raise ProblemError(
                "run-timeout", f"no answer within {ctx.settings.app_run_timeout_s:g} s"
            ) from None
        except Exception as exc:
            log_run(request, body.question)
            logger.exception("run failed (request %s)", request_id_var.get())
            raise ProblemError("internal", f"request {request_id_var.get()}") from exc
        if answer.trace_id:
            await asyncio.to_thread(ctx.store.record_trace, answer.trace_id, caller.owner)
        await done.settled()
        log_run(request, body.question, answer)
        return answer_out(
            answer,
            state.served,
            request_id=request_id_var.get(),
            trace_link=caller.sees_trace_links,
            debug=body.debug,
        )

    @app.post(
        "/v1/ask/stream",
        tags=["ask"],
        response_class=EventSourceResponse,
        responses=run_problems,
        openapi_extra={"x-sse-events": SSE_EVENTS},
    )
    async def ask_stream(
        run: Annotated[StartedRun, Depends(started_run)],
    ) -> AsyncIterable[ServerSentEvent]:
        """Answer one question as Server-Sent Events: `progress` after each node, then
        `answer` (or `error`). FastAPI sends a `: ping` comment every 15 s while idle.
        Refusals (key, limits, index) come before the stream, as problems."""
        ctx, state, caller, body, handle = run.ctx, run.state, run.caller, run.body, run.handle
        request_id = request_id_var.get()
        log_run(run.request, body.question)
        number = 0
        try:
            async for item in handle.items(ctx.deadline()):
                number += 1
                if isinstance(item, NodeEvent):
                    yield ServerSentEvent(event="progress", data=progress_out(item), id=str(number))
                elif isinstance(item, AgentAnswer):
                    if item.trace_id:
                        await asyncio.to_thread(ctx.store.record_trace, item.trace_id, caller.owner)
                    await run.done.settled()
                    log_run(run.request, body.question, item, events=number - 1)
                    out = answer_out(
                        item,
                        state.served,
                        request_id=request_id,
                        trace_link=caller.sees_trace_links,
                        debug=body.debug,
                    )
                    yield ServerSentEvent(event="answer", data=out, id=str(number))
        except RunTimeout:
            error = ProblemError(
                "run-timeout", f"no answer within {ctx.settings.app_run_timeout_s:g} s"
            )
            run.request.state.problem = "run-timeout"
            yield _error_event(error, request_id, number + 1)
        except Exception:
            run.request.state.problem = "internal"
            logger.exception("run failed (request %s)", request_id)
            yield _error_event(
                ProblemError("internal", f"request {request_id}"), request_id, number + 1
            )

    conversation_problems = problem_responses(*access, "not-found")
    turn_problems = {**run_problems, **problem_responses("not-found", "conversation-full")}

    @app.post(
        "/v1/conversations",
        tags=["conversations"],
        status_code=201,
        responses=problem_responses(*access),
    )
    async def create_conversation(request: Request, caller: CallerDep) -> ConversationOut:
        """Start a conversation: its turns may follow up on each other."""
        ctx = _context(request)
        ttl = ctx.settings.app_conversation_ttl_h * 3600
        row = await asyncio.to_thread(ctx.store.create_conversation, caller.owner, ttl)
        return conversation_out(row, [])

    @app.get(
        "/v1/conversations/{conversation_id}",
        tags=["conversations"],
        responses=conversation_problems,
    )
    async def get_conversation(
        conversation_id: str, request: Request, caller: CallerDep
    ) -> ConversationOut:
        """A conversation and its turns (absent, expired and other keys' are 404)."""
        ctx = _context(request)
        row = await _own_conversation(ctx, conversation_id, caller)
        return conversation_out(row, await asyncio.to_thread(ctx.store.turns, conversation_id))

    @app.delete(
        "/v1/conversations/{conversation_id}",
        tags=["conversations"],
        status_code=204,
        responses=conversation_problems,
    )
    async def delete_conversation(
        conversation_id: str, request: Request, caller: CallerDep
    ) -> Response:
        """Delete a conversation and its turns."""
        ctx = _context(request)
        await _own_conversation(ctx, conversation_id, caller)
        await asyncio.to_thread(ctx.store.delete_conversation, conversation_id)
        return Response(status_code=204)

    @app.post(
        "/v1/conversations/{conversation_id}/turns",
        tags=["conversations"],
        responses=turn_problems,
    )
    async def turn(
        run: Annotated[StartedTurn, Depends(started_turn)],
    ) -> Answer:
        """Ask in a conversation: a follow-up is made standalone first (`interpreted_as`),
        then answered by the same agent as `/v1/ask`."""
        try:
            async for kind, value in run.turn.items(run.deadline):
                if kind == "answer":
                    out, item = value
                    log_run(run.request, run.body.question, item, conversation=run.id)
                    return out
        except RunTimeout:
            log_run(run.request, run.body.question, conversation=run.id)
            raise ProblemError(
                "run-timeout", f"no answer within {run.ctx.settings.app_run_timeout_s:g} s"
            ) from None
        except Exception as exc:
            log_run(run.request, run.body.question, conversation=run.id)
            logger.exception("turn failed (request %s)", request_id_var.get())
            raise ProblemError("internal", f"request {request_id_var.get()}") from exc
        raise ProblemError("internal", f"request {request_id_var.get()}")

    @app.post(
        "/v1/conversations/{conversation_id}/turns/stream",
        tags=["conversations"],
        response_class=EventSourceResponse,
        responses=turn_problems,
        openapi_extra={"x-sse-events": {**TURN_EVENTS, **SSE_EVENTS}},
    )
    async def turn_stream(
        run: Annotated[StartedTurn, Depends(started_turn)],
    ) -> AsyncIterable[ServerSentEvent]:
        """A turn as Server-Sent Events: `condensed` first, then `progress`, then `answer`
        (or `error`)."""
        request_id = request_id_var.get()
        log_run(run.request, run.body.question, conversation=run.id)
        number = 0
        try:
            async for kind, value in run.turn.items(run.deadline):
                number += 1
                if kind == "condensed":
                    yield ServerSentEvent(event="condensed", data=value, id=str(number))
                elif kind == "progress":
                    yield ServerSentEvent(
                        event="progress", data=progress_out(value), id=str(number)
                    )
                else:
                    out, item = value
                    log_run(
                        run.request, run.body.question, item, conversation=run.id, events=number - 1
                    )
                    yield ServerSentEvent(event="answer", data=out, id=str(number))
        except RunTimeout:
            run.request.state.problem = "run-timeout"
            error = ProblemError(
                "run-timeout", f"no answer within {run.ctx.settings.app_run_timeout_s:g} s"
            )
            yield _error_event(error, request_id, number + 1)
        except Exception:
            run.request.state.problem = "internal"
            logger.exception("turn failed (request %s)", request_id)
            yield _error_event(
                ProblemError("internal", f"request {request_id}"), request_id, number + 1
            )

    @app.get(
        "/v1/source",
        tags=["source"],
        responses={**read_problems, **problem_responses("not-found", "invalid-request")},
    )
    async def source(
        caller: CallerDep,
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
        try:
            return slice_lines(file, state.served, path, start, end, context)
        except ValueError as err:
            raise ProblemError("invalid-request", str(err)) from None

    @app.get(
        "/v1/chunks/{chunk_id:path}",
        tags=["source"],
        responses={**read_problems, **problem_responses("not-found")},
    )
    async def chunk(
        caller: CallerDep, state: StateDep, chunk_id: Annotated[str, Path()]
    ) -> ChunkOut:
        """One indexed chunk of the served commit."""
        found = state.served.chunks.get(chunk_id)
        if found is None:
            raise ProblemError("not-found", "no such chunk in the served index")
        return chunk_out(found)

    @app.get(
        "/v1/graph/neighbors/{name:path}",
        tags=["graph"],
        responses={**read_problems, **problem_responses("not-found")},
    )
    async def neighbors(
        caller: CallerDep,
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

    @app.get("/v1/index", tags=["service"], responses=problem_responses(*access))
    async def index(request: Request, caller: ReaderDep) -> IndexInfoOut:
        """What is served: repo, release, commit, and whether it is ready."""
        ctx = _context(request)
        name, detail = ctx.status
        sign_in = ctx.settings.app_user_auth == "on"
        if ctx.state is None:
            return IndexInfoOut(state="unavailable", detail=detail, sign_in_required=sign_in)
        m = ctx.state.bundle.manifest
        return IndexInfoOut(
            repo=m.repo,
            release=m.release,
            commit=m.commit,
            chunks=m.chunk_count,
            built_at=m.created_at,
            evaluated=load_examples().examples[0].answer.index,
            state=name,
            detail=detail,
            sign_in_required=sign_in,
        )

    @app.get("/v1/examples", tags=["service"], responses=problem_responses(*access))
    def examples(caller: ReaderDep) -> Examples:
        """A few recorded answers of the release evaluation, with the cited lines. No session
        is needed and nothing is run."""
        return load_examples()

    # --- People (12.3): access requests, magic links, sessions ---------------------------

    public_problems = problem_responses(*access, "invalid-request", "rate-limited")

    @app.post(
        "/v1/access-requests",
        tags=["people"],
        status_code=202,
        responses=public_problems,
    )
    async def request_access(body: AccessRequest, request: Request, caller: ReaderDep) -> Accepted:
        """Ask for access with an email address. The answer is the same for every address; a
        new one waits for the admin, who is told by email."""
        ctx = _context(request)
        if body.website:  # the hidden field: a bot
            return Accepted(status="received")
        email = _email_or_problem(body.email)
        async with _even_time():
            outcome = await asyncio.to_thread(
                ctx.accounts.request_access, email, _client_ip(request, caller)
            )
            for message in outcome.emails:
                ctx.send_email(message)
        return Accepted(status="received")

    @app.post("/v1/auth/links", tags=["people"], status_code=202, responses=public_problems)
    async def request_link(body: LinkRequest, request: Request, caller: ReaderDep) -> Accepted:
        """Email a sign-in link, if the address belongs to an approved user. The answer is the
        same either way."""
        ctx = _context(request)
        email = _email_or_problem(body.email)
        async with _even_time():
            outcome = await asyncio.to_thread(
                ctx.accounts.request_sign_in_link, email, _client_ip(request, caller)
            )
            for message in outcome.emails:
                ctx.send_email(message)
        return Accepted(status="sent-if-allowed")

    @app.post(
        "/v1/auth/sessions",
        tags=["people"],
        status_code=201,
        responses=problem_responses(*access, "invalid-request", "link-invalid"),
    )
    async def redeem(body: RedeemRequest, request: Request, caller: ReaderDep) -> SessionOut:
        """Use a magic link once: a session for its user. Call it from a button (POST), never
        when the link's page loads, so mail scanners that open links do not use it up."""
        redeemed = await asyncio.to_thread(_context(request).accounts.redeem, body.token)
        return SessionOut(
            session_token=redeemed.session_token,
            expires_at=iso(redeemed.expires),
            me=me_out(redeemed.user),
        )

    @app.delete(
        "/v1/auth/sessions/current",
        tags=["people"],
        status_code=204,
        responses=problem_responses(*access, "session-required"),
    )
    async def sign_out(request: Request, caller: SignedInDep) -> Response:
        """End this session (the `X-User-Session` sent)."""
        token = request.headers.get("x-user-session", "")
        await asyncio.to_thread(_context(request).store.delete_session, token)
        return Response(status_code=204)

    @app.get(
        "/v1/me",
        tags=["people"],
        responses=problem_responses(*access, "session-required", "access-revoked"),
    )
    async def me(caller: SignedInDep) -> Me:
        """The signed-in person: role, status and budget."""
        assert caller.user is not None
        return me_out(caller.user)

    @app.post(
        "/v1/feedback",
        tags=["ask"],
        status_code=202,
        responses=problem_responses(*access, "not-found", "invalid-request", "body-too-large"),
    )
    async def feedback(body: Feedback, request: Request, caller: CallerDep) -> Response:
        """Thumbs up or down on an answer: the Langfuse score `user_feedback` on its trace."""
        ctx = _context(request)
        if await asyncio.to_thread(ctx.store.trace_owner, body.trace_id) != caller.owner:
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

    @app.get(
        "/metrics",
        tags=["service"],
        response_class=Response,
        responses={
            200: {"content": {"text/plain": {}}, "description": "Prometheus text format."},
            **problem_responses(*access),
        },
    )
    async def metrics(request: Request, _: Annotated[Caller, Depends(metrics_reader)]) -> Response:
        """Prometheus metrics (a `metrics` key)."""
        registry = _context(request).metrics.registry
        body = await asyncio.to_thread(generate_latest, registry)
        return Response(body, media_type=CONTENT_TYPE_LATEST)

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
        if readiness.status == "ready" and ctx.status[0] != "ready":
            # the watcher's view (a bundle that did not load for the new commit) wins
            readiness = readiness.model_copy(update={"status": "unavailable"})
        code = 200 if readiness.status == "ready" else 503
        return JSONResponse(readiness.model_dump(), status_code=code)


@dataclass
class StartedRun:
    ctx: AppContext
    state: ServingState
    caller: Caller
    body: AskRequest
    handle: RunHandle
    request: Request
    done: Admission


async def started_run(
    body: AskRequest, request: Request, caller: CallerDep, state: StateDep
) -> StartedRun:
    """The stream's admission and start, as a dependency: a refusal is a problem response
    before the stream starts, and once admitted the run's thread always starts (so its slot
    is always given back, even if the client leaves before the stream does)."""
    ctx = _context(request)
    done = await ctx.admit(caller)
    handle = ctx.start(state, body.question, caller, done)
    return StartedRun(
        ctx=ctx, state=state, caller=caller, body=body, handle=handle, request=request, done=done
    )


async def _own_conversation(ctx: AppContext, conversation_id: str, caller: Caller) -> Any:
    row = await asyncio.to_thread(ctx.store.conversation, conversation_id, caller.owner)
    if row is None:
        raise ProblemError("not-found", "no such conversation for this key (or it expired)")
    return row


@dataclass
class StartedTurn:
    ctx: AppContext
    id: str
    body: TurnRequest
    request: Request
    turn: Any
    deadline: float


async def started_turn(
    conversation_id: str,
    body: TurnRequest,
    request: Request,
    caller: CallerDep,
    state: StateDep,
) -> StartedTurn:
    """A turn's checks, admission and start, as a dependency (refusals come before any
    response; once admitted the turn always runs to its end)."""
    ctx = _context(request)
    await _own_conversation(ctx, conversation_id, caller)
    turns = await asyncio.to_thread(ctx.store.turns, conversation_id)
    limit = ctx.settings.app_conversation_max_turns
    if len(turns) >= limit:
        raise ProblemError("conversation-full", f"at most {limit} turns: start a new conversation")
    done = await ctx.admit(caller, "turn")
    deadline = ctx.deadline()
    run = start_turn(
        ctx,
        state,
        caller,
        conversation_id,
        body.question,
        as_written=body.standalone,
        history=history_of(turns, ctx.settings.app_conversation_window),
        done=done,
        request_id=request_id_var.get(),
        debug=body.debug,
    )
    return StartedTurn(
        ctx=ctx, id=conversation_id, body=body, request=request, turn=run, deadline=deadline
    )


def _error_event(error: ProblemError, request_id: str, number: int) -> ServerSentEvent:
    problem = error.problem().model_copy(update={"request_id": request_id})
    return ServerSentEvent(
        event="error", data=problem.model_dump(exclude_none=True), id=str(number)
    )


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
    for model in (ProgressEvent, CondensedEvent, Problem, Answer, Readiness):
        extra = model.model_json_schema(ref_template="#/components/schemas/{model}")
        for name, definition in extra.pop("$defs", {}).items():
            components.setdefault(name, definition)
        components.setdefault(model.__name__, extra)
    app.openapi_schema = schema
    return schema


def app_factory() -> FastAPI:
    """For uvicorn: ``uvicorn codegraph.api.app:app_factory --factory``. The production entry:
    it sets up JSON logging, which ``create_app`` (and so the tests) leaves alone."""
    settings = get_settings()
    configure_logging(settings.app_log_level)
    return create_app(settings)
