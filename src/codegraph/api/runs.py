"""Agent runs off the event loop, each on one thread from start to end (10.1's thread model).

``Agent.stream`` holds OpenTelemetry contexts that are attached to the thread that opens
them, so a run must not hop between threads (as FastAPI's own iteration of a sync generator
would, one ``next()`` per pool task). Each run is one task on a dedicated pool: the thread
iterates the stream to its end and hands every item to the event loop through an
``asyncio.Queue``. If the response stops reading (a client gone, a deadline), the thread
still finishes, so the trace is complete and the run's cost is known.

10.5: ``items(deadline=)`` raises ``RunTimeout`` when the next item does not come in time
(the thread runs on), and ``on_done`` is called on the event loop when the thread ends, with
the answer if there was one: the run slot is given back and the run's cost counted there.
"""

import asyncio
import contextlib
import contextvars
from collections.abc import AsyncIterator, Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from codegraph.agent.models import AgentAnswer, NodeEvent
from codegraph.tracing import fresh_trace

_DONE = object()


class RunTimeout(Exception):
    """The run passed its deadline; its thread is still running and will finish."""


@dataclass
class RunHandle:
    queue: asyncio.Queue
    future: asyncio.Future

    async def items(self, deadline: float | None = None) -> AsyncIterator[NodeEvent | AgentAnswer]:
        """The run's events and answer as they come; re-raises the run's exception. With a
        ``deadline`` (the loop's clock), raises ``RunTimeout`` once it passes."""
        loop = asyncio.get_running_loop()
        while True:
            if deadline is None:
                kind, value = await self.queue.get()
            else:
                try:
                    kind, value = await asyncio.wait_for(
                        self.queue.get(), max(0.0, deadline - loop.time())
                    )
                except TimeoutError:
                    raise RunTimeout from None
            if kind == "item":
                yield value
            elif kind == "error":
                raise value
            else:
                return

    async def answer(self, deadline: float | None = None) -> AgentAnswer:
        answer = None
        async for item in self.items(deadline):
            if isinstance(item, AgentAnswer):
                answer = item
        if answer is None:
            raise RuntimeError("the run ended without an answer")
        return answer


class RunExecutor:
    def __init__(self, max_workers: int) -> None:
        self.pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="agent-run")

    def start(
        self,
        agent: Any,
        question: str,
        *,
        options: Any = None,
        trace_attributes: Mapping[str, Any] | None = None,
        on_done: Callable[[AgentAnswer | None], None] | None = None,
    ) -> RunHandle:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()

        def put(kind: str, value: Any) -> None:
            # A closed loop (shutdown) raises RuntimeError: nobody is reading any more.
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(queue.put_nowait, (kind, value))

        def work() -> AgentAnswer | None:
            answer = None
            try:
                # A trace of its own, not a child of FastAPI's request spans (10.7).
                with fresh_trace():
                    for item in agent.stream(question, options, trace_attributes=trace_attributes):
                        if isinstance(item, AgentAnswer):
                            answer = item
                        put("item", item)
            except BaseException as exc:
                put("error", exc)
            finally:
                put("done", _DONE)
            return answer

        context = contextvars.copy_context()  # the request id, for logs
        future = loop.run_in_executor(self.pool, context.run, work)
        if on_done is not None:

            def done(f: asyncio.Future) -> None:
                on_done(None if f.cancelled() or f.exception() else f.result())

            future.add_done_callback(done)
        return RunHandle(queue=queue, future=future)

    def shutdown(self, wait: bool = True) -> None:
        self.pool.shutdown(wait=wait, cancel_futures=False)
