"""Conversation turns (Stage 10.7): the condenser, then the unchanged agent, then the turn
saved, as one background task.

The task starts once the turn is admitted (the rate limit, the budget and a run slot, as for
``/v1/ask``) and runs to its end whether or not anyone is still reading, so the turn is
saved, the slot given back and the cost counted even when the client leaves or the deadline
passes. Readers (the JSON route and the SSE route) take its items from a queue.
"""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from codegraph.agent.models import AgentAnswer, NodeEvent
from codegraph.api.budget import Admission
from codegraph.api.convert import answer_out
from codegraph.api.runs import RunTimeout
from codegraph.api.schemas import Answer, CondensedEvent, ConversationOut, TurnOut
from codegraph.conversation.condenser import Condensation, HistoryTurn

_DONE = object()


def iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, UTC).isoformat(timespec="seconds")


def conversation_out(row: Any, turns: list[Any]) -> ConversationOut:
    return ConversationOut(
        id=row.id,
        created_at=iso(row.created),
        expires_at=iso(row.expires),
        turns=[
            TurnOut(
                question=t.question,
                interpreted_as=t.interpreted_as,
                answer=Answer.model_validate(t.answer),
                created_at=iso(t.created),
            )
            for t in turns
        ],
    )


def history_of(turns: list[Any], window: int) -> list[HistoryTurn]:
    return [
        HistoryTurn(
            question=t.question,
            interpreted_as=t.interpreted_as,
            answer=t.answer.get("answer", ""),
            cited=t.cited,
        )
        for t in turns[-window:]
    ]


@dataclass
class TurnRun:
    """One admitted turn running in the background; ``items`` reads it."""

    queue: asyncio.Queue
    task: asyncio.Task

    async def items(self, deadline: float) -> AsyncIterator[tuple[str, Any]]:
        """``("condensed", CondensedEvent)``, ``("progress", NodeEvent)``,
        ``("answer", Answer)``, in order; raises the turn's error, or ``RunTimeout``."""
        loop = asyncio.get_running_loop()
        while True:
            try:
                kind, value = await asyncio.wait_for(
                    self.queue.get(), max(0.0, deadline - loop.time())
                )
            except TimeoutError:
                raise RunTimeout from None
            if kind == "error":
                raise value
            if value is _DONE:
                return
            yield kind, value


def start_turn(
    ctx: Any,
    state: Any,
    caller: Any,
    conversation_id: str,
    question: str,
    *,
    as_written: bool,
    history: list[HistoryTurn],
    done: Admission,
    request_id: str,
    debug: bool,
) -> TurnRun:
    queue: asyncio.Queue = asyncio.Queue()

    async def run() -> None:
        try:
            try:
                condensation: Condensation = await asyncio.to_thread(
                    ctx.condenser().condense,
                    question,
                    history,
                    session_id=conversation_id,
                    as_written=as_written,
                )
            except BaseException:  # the agent never starts: give the slot back here
                done.condensed(None, called=True)  # a call may have been made: not known
                done.abandon()
                raise
            done.condensed(condensation.cost_usd, called=condensation.called)
            ctx.metrics.condensed(condensation)
            queue.put_nowait(
                (
                    "condensed",
                    CondensedEvent(
                        interpreted_as=condensation.question, standalone=condensation.standalone
                    ),
                )
            )
            handle = ctx.start(
                state,
                condensation.question,
                caller,
                done,
                session_id=conversation_id,
                metadata={"condense_trace_id": condensation.trace_id or ""},
            )
            async for item in handle.items():
                if isinstance(item, NodeEvent):
                    queue.put_nowait(("progress", item))
                elif isinstance(item, AgentAnswer):
                    out = answer_out(
                        item,
                        state.served,
                        request_id=request_id,
                        trace_link=caller.sees_trace_links,
                        debug=debug,
                        interpreted_as=condensation.question,
                    )
                    out = _with_condensation(out, condensation, debug)
                    if item.trace_id:
                        await asyncio.to_thread(ctx.store.record_trace, item.trace_id, caller.owner)
                    cited = tuple(
                        dict.fromkeys(c.qualified_name for c in out.citations if c.qualified_name)
                    )
                    await asyncio.to_thread(
                        ctx.store.add_turn,
                        conversation_id,
                        question=question,
                        interpreted_as=condensation.question,
                        answer=out.model_dump(mode="json", exclude={"debug"}),
                        cited=cited,
                        trace_id=item.trace_id,
                        max_turns=ctx.settings.app_conversation_max_turns,
                    )
                    await done.settled()
                    queue.put_nowait(("answer", (out, item)))
        except BaseException as exc:
            queue.put_nowait(("error", exc))
        finally:
            queue.put_nowait(("done", _DONE))

    task = asyncio.get_running_loop().create_task(run(), name=f"turn {conversation_id}")
    ctx.tasks.add(task)
    task.add_done_callback(ctx.tasks.discard)
    return TurnRun(queue=queue, task=task)


def _with_condensation(out: Answer, condensation: Condensation, debug: bool) -> Answer:
    """The turn's cost includes the condenser's; debug shows how the question came to be."""
    update: dict[str, Any] = {}
    if condensation.cost_usd:
        total = (out.usage.cost_usd or 0.0) + condensation.cost_usd
        update["usage"] = out.usage.model_copy(update={"cost_usd": total})
    if debug and out.debug is not None:
        update["debug"] = out.debug.model_copy(
            update={"condense": condensation.model_dump(mode="json", exclude={"usage"})}
        )
    return out.model_copy(update=update) if update else out
