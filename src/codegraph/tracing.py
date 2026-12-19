"""Langfuse tracing: one client for the whole process, built from Settings.

The Langfuse SDK keeps one client per public key, so integrations that call
``langfuse.get_client()`` (for example the LangChain callback handler, later)
reuse the client created here. Always create it through ``get_langfuse`` first,
so it is configured from our Settings (which read .env) rather than from bare
environment variables.

Each model call is recorded once, as a generation made by our own code (or, from
Stage 7, by Langfuse's LangChain handler). The Anthropic SDK also emits its own
OpenTelemetry span per request, with ``gen_ai.*`` attributes that Langfuse's default
filter exports; it would count every call's tokens and cost a second time, so its
scope is blocked.
"""

import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from langfuse import Langfuse
from langfuse.span_filter import is_default_export_span

from codegraph.config import Settings, get_settings

if TYPE_CHECKING:
    from opentelemetry.sdk.trace import ReadableSpan  # installed with langfuse


logger = logging.getLogger(__name__)

BLOCKED_SCOPES = frozenset({"com.anthropic.sdk.python"})


def should_export_span(span: "ReadableSpan") -> bool:
    """Langfuse's default export filter, minus the scopes in ``BLOCKED_SCOPES``."""
    scope = span.instrumentation_scope
    if scope is not None and scope.name in BLOCKED_SCOPES:
        return False
    return is_default_export_span(span)


@dataclass(frozen=True)
class SmokeTrace:
    trace_id: str
    url: str


def get_langfuse(settings: Settings | None = None) -> Langfuse:
    """The Langfuse client. Raises MissingSecretError if the keys are not set."""
    settings = settings or get_settings()
    return Langfuse(
        public_key=settings.require_secret("langfuse_public_key"),
        secret_key=settings.require_secret("langfuse_secret_key"),
        base_url=settings.langfuse_base_url,
        environment=settings.langfuse_environment,
        should_export_span=should_export_span,
    )


def check_connection(client: Langfuse) -> bool:
    """True if Langfuse is reachable and accepts the keys. For setup checks only."""
    return client.auth_check()


def send_test_trace(client: Langfuse) -> SmokeTrace:
    """Send one trace with one span, flush it, and return where to see it."""
    with client.start_as_current_observation(
        as_type="span",
        name="codegraph.smoke-test",
        input={"check": "Stage 0 tracing smoke test"},
        metadata={"stage": "0.6"},
    ) as span:
        trace_id = client.get_current_trace_id()
        url = client.get_trace_url(trace_id=trace_id)
        span.update(output={"status": "ok"})
    client.flush()
    return SmokeTrace(trace_id=trace_id, url=url)


class _NoSpan:
    """Stands in for a Langfuse span when tracing is off."""

    def update(self, **_: Any) -> "_NoSpan":
        return self


@contextmanager
def fresh_trace() -> Iterator[None]:
    """Run the block with no current span, so what it traces starts a trace of its own.

    The API starts agent runs and condenser calls from inside FastAPI's request handling,
    and FastAPI (0.168) opens OpenTelemetry spans of its own there (``fastapi.dependencies``,
    found in 10.7). Langfuse does not export them, but they would be the parent of our root
    span: every run would join the request's trace, and a conversation turn's condenser call
    and agent run would share one trace instead of one each.
    """
    from opentelemetry import context as otel_context

    token = otel_context.attach(otel_context.Context())
    try:
        yield
    finally:
        otel_context.detach(token)


@contextmanager
def traced_span(
    client: Langfuse | None, name: str, *, as_type: str = "span", **fields: Any
) -> Iterator[Any]:
    """A Langfuse observation (a span by default, or ``as_type="generation"`` for an LLM
    call), or a no-op when ``client`` is None (unit tests, ``--no-trace``)."""
    if client is None:
        yield _NoSpan()
        return
    with client.start_as_current_observation(as_type=as_type, name=name, **fields) as span:
        yield span


class TraceLinks:
    """Links to traces in Langfuse's UI that can never fail a run (Stage 10.1, finding 1).

    ``Langfuse.get_trace_url`` asks Langfuse for the project id until that succeeds once, and
    raises while Langfuse is unreachable, which used to fail the whole run. Here a failure
    gives no link and is not retried for ``retry_s`` seconds (so an outage costs at most one
    call a minute). With ``project_id`` known (``LANGFUSE_PROJECT_ID``) no call is made at all.
    Links use ``public_url`` (``LANGFUSE_PUBLIC_URL``), the address a user's browser can open,
    which differs from ``base_url`` inside a container (``host.docker.internal``).
    """

    def __init__(
        self,
        langfuse: Any,
        *,
        base_url: str | None = None,
        public_url: str | None = None,
        project_id: str | None = None,
        retry_s: float = 60.0,
    ) -> None:
        self.langfuse = langfuse
        self.base_url = base_url.rstrip("/") if base_url else None
        self.public_url = (public_url or base_url or "").rstrip("/") or None
        self.project_id = project_id
        self.retry_s = retry_s
        self._retry_at = 0.0
        self._lock = threading.Lock()

    @classmethod
    def from_settings(cls, langfuse: Any, settings: Settings) -> "TraceLinks":
        return cls(
            langfuse,
            base_url=settings.langfuse_base_url,
            public_url=settings.langfuse_public_url,
            project_id=settings.langfuse_project_id,
        )

    def url(self, trace_id: str | None) -> str | None:
        if self.langfuse is None or not trace_id:
            return None
        if self.project_id and self.public_url:
            return f"{self.public_url}/project/{self.project_id}/traces/{trace_id}"
        with self._lock:
            if time.monotonic() < self._retry_at:
                return None
        try:
            url = self.langfuse.get_trace_url(trace_id=trace_id)
        except Exception as exc:  # Langfuse down or refusing: no link, never a failed run
            with self._lock:
                self._retry_at = time.monotonic() + self.retry_s
            logger.warning("no Langfuse trace link (%s: %s)", type(exc).__name__, exc)
            return None
        if url and self.public_url and self.base_url and url.startswith(self.base_url + "/"):
            url = self.public_url + url[len(self.base_url) :]
        return url
