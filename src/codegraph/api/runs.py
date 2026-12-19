"""Agent runs off the event loop, each on one thread from start to end (10.1's thread model).

``Agent.stream`` holds OpenTelemetry contexts that are attached to the thread that opens
them, so a run must not hop between threads (as FastAPI's own iteration of a sync generator
would, one ``next()`` per pool task). Each run is one task on a dedicated pool: the thread
iterates the stream to its end and hands every item to the event loop through an
``asyncio.Queue``. If the response stops reading (a client gone, a deadline), the thread
still finishes, so the trace is complete and the run's cost is known.

10.5 adds the bounded slots, the wait queue and the deadline on top of this.
"""

import asyncio
import contextlib
import contextvars
from collections.abc import AsyncIterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from codegraph.agent.models import AgentAnswer, NodeEvent

_DONE = object()


@dataclass
class RunHandle:
    queue: asyncio.Queue
    future: asyncio.Future

    async def items(self) -> AsyncIterator[NodeEvent | AgentAnswer]:
        """The run's events and answer as they come; re-raises the run's exception."""
        while True:
            kind, value = await self.queue.get()
            if kind == "item":
                yield value
            elif kind == "error":
                raise value
            else:
                return

    async def answer(self) -> AgentAnswer:
        answer = None
        async for item in self.items():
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
    ) -> RunHandle:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()

        def put(kind: str, value: Any) -> None:
            # A closed loop (shutdown) raises RuntimeError: nobody is reading any more.
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(queue.put_nowait, (kind, value))

        def work() -> None:
            try:
                for item in agent.stream(question, options, trace_attributes=trace_attributes):
                    put("item", item)
            except BaseException as exc:
                put("error", exc)
            finally:
                put("done", _DONE)

        context = contextvars.copy_context()  # the request id, for logs
        future = loop.run_in_executor(self.pool, context.run, work)
        return RunHandle(queue=queue, future=future)

    def shutdown(self, wait: bool = True) -> None:
        self.pool.shutdown(wait=wait, cancel_futures=False)
