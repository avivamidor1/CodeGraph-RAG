"""Stage 10.7: agent runs and condenser calls start traces of their own.

FastAPI (0.168) opens OpenTelemetry spans while it handles a request; a run started there
used to become their child, so a conversation turn's condenser call and agent run shared one
trace (found live in 10.7). A local tracer stands in for FastAPI's spans here.
"""

import asyncio
from types import SimpleNamespace
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider

from codegraph.api.runs import RunExecutor
from codegraph.conversation.condenser import CondenseOutput
from codegraph.tracing import fresh_trace
from tests.test_api import FakeAgent
from tests.test_conversation_condenser import HISTORY, fake

TRACER = TracerProvider().get_tracer("fastapi-stand-in")


def current_is_valid() -> bool:
    return trace.get_current_span().get_span_context().is_valid


def test_fresh_trace_clears_the_current_span() -> None:
    with TRACER.start_as_current_span("fastapi.dependencies"):
        assert current_is_valid()
        with fresh_trace():
            assert not current_is_valid()
        assert current_is_valid()  # restored after


def test_an_agent_run_does_not_inherit_the_requests_span() -> None:
    seen: list[bool] = []

    class Agent(FakeAgent):
        def stream(self, question: str, options: Any = None, *, trace_attributes: Any = None):
            seen.append(current_is_valid())
            yield from super().stream(question, options, trace_attributes=trace_attributes)

    async def scenario() -> None:
        executor = RunExecutor(1)
        with TRACER.start_as_current_span("fastapi.dependencies"):
            handle = executor.start(Agent(), "Q?")
        await handle.answer()
        executor.shutdown()

    asyncio.run(scenario())
    assert seen == [False]


def test_a_condenser_call_does_not_inherit_the_callers_span() -> None:
    condenser, (messages, _) = fake(CondenseOutput(references=["it"], question="Who calls f?"))
    seen: list[bool] = []
    original = messages.parse

    def parse(**kwargs: Any) -> SimpleNamespace:
        seen.append(current_is_valid())
        return original(**kwargs)

    messages.parse = parse
    with TRACER.start_as_current_span("fastapi.dependencies"):
        condenser.condense("Who calls it?", HISTORY)
    assert seen == [False]
