"""Langfuse tracing: one client for the whole process, built from Settings.

The Langfuse SDK keeps one client per public key, so integrations that call
``langfuse.get_client()`` (for example the LangChain callback handler, later)
reuse the client created here. Always create it through ``get_langfuse`` first,
so it is configured from our Settings (which read .env) rather than from bare
environment variables.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from langfuse import Langfuse

from codegraph.config import Settings, get_settings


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
def traced_span(client: Langfuse | None, name: str, **fields: Any) -> Iterator[Any]:
    """A Langfuse span, or a no-op when ``client`` is None (unit tests, ``--no-trace``)."""
    if client is None:
        yield _NoSpan()
        return
    with client.start_as_current_observation(as_type="span", name=name, **fields) as span:
        yield span
