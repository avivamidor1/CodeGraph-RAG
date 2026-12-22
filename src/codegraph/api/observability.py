"""Logs and metrics of the API service (Stage 10.6).

- **Logs:** JSON lines on stdout (``configure_logging``, called by the production entry
  ``app_factory``, not by tests). ``AccessLogMiddleware`` writes one line per request: the
  request id, method, route template, status, latency, the caller's key id, and what the
  route left in ``request.state.log`` (trace id, cost, the answer's status and route, the
  problem's kind). The question is logged only with ``APP_LOG_QUESTIONS=true``. Keys never
  reach a log: only their ids do. Health and readiness probes are logged only when they
  fail.
- **Metrics:** Prometheus counters, histograms and gauges in a registry of the app's own
  (``Metrics``), served at ``/metrics`` to a ``metrics`` key. Labels are route templates and
  small enums, never ids or questions.
- **Tracing trouble:** ``TelemetryLogHandler`` counts the warnings and errors that
  Langfuse's exporter and our trace links log (an unreachable Langfuse) and lets one such
  line through every five minutes, so an outage is visible without flooding the log. The
  answers do not wait for Langfuse (10.3).
"""

import json
import logging
import sys
import time
from datetime import UTC, datetime
from typing import Any

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from codegraph.api.errors import request_id_var

access_logger = logging.getLogger("codegraph.api.access")

PROBES = ("/healthz", "/readyz", "/metrics")
EXPORTER_LOGGERS = ("opentelemetry.exporter.otlp.proto.http.trace_exporter", "langfuse")
LINK_LOGGER = "codegraph.tracing"
_STANDARD = set(vars(logging.LogRecord("", 0, "", 0, "", (), None))) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": record.getMessage(),
        }
        request_id = request_id_var.get()
        if request_id != "-":
            entry["request_id"] = request_id
        for key, value in vars(record).items():
            if key not in _STANDARD and not key.startswith("_"):
                entry[key] = value
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str, ensure_ascii=False)


def configure_logging(level: str = "info") -> None:
    """JSON lines on stdout for every logger (uvicorn's included: it runs with
    ``log_config=None`` and its own access log off, since ours replaces it)."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers[:] = []
        logging.getLogger(name).propagate = True
    logging.getLogger("uvicorn.access").disabled = True
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per outbound call otherwise


class Metrics:
    """The app's Prometheus metrics, in a registry of its own (one per app: tests build many)."""

    def __init__(self) -> None:
        r = self.registry = CollectorRegistry()
        self.requests = Counter(
            "codegraph_http_requests", "HTTP requests.", ["route", "method", "code"], registry=r
        )
        self.latency = Histogram(
            "codegraph_http_request_duration_seconds",
            "HTTP request duration (a stream: until its last event).",
            ["route"],
            buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 40, 80, 160),
            registry=r,
        )
        self.refusals = Counter(
            "codegraph_problems",
            "Problem responses and error events by kind.",
            ["kind"],
            registry=r,
        )
        self.runs = Counter(
            "codegraph_runs",
            "Agent runs that ended, by status and route.",
            ["status", "route"],
            registry=r,
        )
        self.run_seconds = Histogram(
            "codegraph_run_duration_seconds",
            "Agent run duration, as the agent measured it.",
            buckets=(1, 2.5, 5, 7.5, 10, 15, 20, 30, 45, 60, 90, 120, 180),
            registry=r,
        )
        self.run_cost = Counter("codegraph_run_cost_usd", "Agent runs' cost in USD.", registry=r)
        self.condensations = Counter(
            "codegraph_condensations",
            "Conversation turns by how the question reached the agent.",
            ["outcome"],
            registry=r,
        )
        self.condense_cost = Counter(
            "codegraph_condense_cost_usd", "The condenser's cost in USD.", registry=r
        )
        self.emails = Counter(
            "codegraph_emails", "Emails by kind and outcome.", ["kind", "outcome"], registry=r
        )
        self.trace_export_failures = Counter(
            "codegraph_trace_export_failures",
            "Langfuse export errors (traces dropped while it is unreachable).",
            registry=r,
        )
        self.trace_link_failures = Counter(
            "codegraph_trace_link_failures", "Trace links that could not be made.", registry=r
        )
        self.in_flight = Gauge("codegraph_runs_in_flight", "Agent runs running.", registry=r)
        self.waiting = Gauge(
            "codegraph_runs_waiting", "Questions waiting for a run slot.", registry=r
        )
        self.spend_today = Gauge("codegraph_spend_today_usd", "Spend today (UTC).", registry=r)
        self.budget_left = Gauge("codegraph_budget_left_usd", "Daily budget left.", registry=r)
        self.index_state = Gauge(
            "codegraph_index_state", "1 for the index's current state.", ["state"], registry=r
        )
        self.index_info = Gauge(
            "codegraph_index_info",
            "The served commit and release (value 1).",
            ["commit", "release"],
            registry=r,
        )

    def bind(self, ctx: Any) -> None:
        """Gauges read at scrape time from the app's context."""
        self.in_flight.set_function(lambda: ctx.slots.running)
        self.waiting.set_function(lambda: ctx.slots.waiting)
        self.spend_today.set_function(ctx.store.spent_today)
        self.budget_left.set_function(
            lambda: max(0.0, ctx.settings.app_daily_budget_usd - ctx.store.spent_today())
        )
        for state in ("ready", "updating", "unavailable"):
            self.index_state.labels(state).set_function(
                lambda state=state: 1.0 if ctx.status[0] == state else 0.0
            )

    def served(self, commit: str, release: str | None) -> None:
        self.index_info.clear()
        self.index_info.labels(commit[:7], release or "").set(1)

    def condensed(self, condensation: Any) -> None:
        """skipped (a first turn, or asked as written), as_written (the model kept it),
        rewritten, or error (the model failed: the question went as written)."""
        if not condensation.called:
            outcome = "skipped"
        elif condensation.error:
            outcome = "error"
        else:
            outcome = "as_written" if condensation.standalone else "rewritten"
        self.condensations.labels(outcome).inc()
        if condensation.cost_usd:
            self.condense_cost.inc(condensation.cost_usd)

    def run_ended(self, answer: Any) -> None:
        if answer is None:
            self.runs.labels("error", "none").inc()
            return
        self.runs.labels(answer.status, answer.route).inc()
        self.run_seconds.observe(answer.elapsed_ms / 1000)
        if answer.cost_usd:
            self.run_cost.inc(answer.cost_usd)


class TelemetryLogHandler(logging.Handler):
    """Counts tracing trouble from the exporter's and the trace links' log lines, and keeps
    their noise down: those loggers stop propagating, this handler counts every record and
    forwards one per ``quiet_s`` (per logger) to the root's handlers."""

    def __init__(self, metrics: Metrics, *, quiet_s: float = 300.0) -> None:
        super().__init__(level=logging.WARNING)
        self.metrics, self.quiet_s = metrics, quiet_s
        self._last_shown: dict[str, float] = {}
        self._propagate: dict[str, bool] = {}

    def emit(self, record: logging.LogRecord) -> None:
        if record.name == LINK_LOGGER:
            if record.getMessage().startswith("no Langfuse trace link"):
                self.metrics.trace_link_failures.inc()
        elif record.levelno >= logging.ERROR:
            self.metrics.trace_export_failures.inc()
        now = time.monotonic()
        if now - self._last_shown.get(record.name, float("-inf")) >= self.quiet_s:
            self._last_shown[record.name] = now
            for handler in logging.getLogger().handlers:
                if record.levelno >= handler.level:
                    handler.handle(record)

    def _loggers(self) -> list[logging.Logger]:
        return [logging.getLogger(n) for n in (*EXPORTER_LOGGERS, LINK_LOGGER)]

    def attach(self) -> None:
        for logger in self._loggers():
            self._propagate[logger.name] = logger.propagate
            logger.propagate = False
            logger.addHandler(self)

    def detach(self) -> None:
        for logger in self._loggers():
            logger.removeHandler(self)
            logger.propagate = self._propagate.get(logger.name, True)


class AccessLogMiddleware:
    """One log line and the HTTP metrics per request, when the response has ended (a
    stream's last event included). Pure ASGI: it never buffers a streamed response."""

    def __init__(self, app: ASGIApp, *, metrics_of, log_questions_of) -> None:
        self.app = app
        self.metrics_of = metrics_of  # () -> Metrics | None (the app's, once started)
        self.log_questions_of = log_questions_of

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        status = 500

        async def watching_send(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, watching_send)
        finally:
            elapsed = time.perf_counter() - started
            route = getattr(scope.get("route"), "path", None) or "unmatched"
            state = scope.get("state", {})
            problem = state.get("problem")
            metrics = self.metrics_of()
            if metrics is not None:
                metrics.requests.labels(route, scope["method"], str(status)).inc()
                metrics.latency.labels(route).observe(elapsed)
                if problem:
                    metrics.refusals.labels(problem).inc()
            if not (scope["path"] in PROBES and status < 400):
                fields: dict[str, Any] = {
                    "method": scope["method"],
                    "route": route,
                    "status": status,
                    "latency_ms": round(elapsed * 1000, 1),
                }
                caller = state.get("caller")
                if caller is not None:
                    fields["key_id"] = caller.key_id
                    if caller.user is not None:
                        fields["user"] = caller.user.owner  # an id, never the email
                if problem:
                    fields["problem"] = problem
                for key, value in (state.get("log") or {}).items():
                    if key == "question" and not self.log_questions_of():
                        continue
                    fields[key] = value
                access_logger.info("request", extra=fields)
