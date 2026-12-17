"""Every node runs inside its own Langfuse span that fills the trace contract (Stage 7.2).

A node is written as ``fn(state, call) -> NodeOutcome``: it reads the state, records its
model calls' usage in ``call.usage``, and returns its state update with its decision, its
confidence and the chunk ids it produced. ``traced_node`` turns it into a LangGraph node:
it opens ``agent.<name>`` (metadata: node, round; input: the question and what the node is
given), times it, writes the contract's output fields (``decision``, ``confidence``,
``chunk_ids``, ``usage``, ``calls``, ``cost_usd``, ``elapsed_ms``, ``error``), and appends a
``StepRecord`` (and an ``ErrorRecord`` for a failure) to the state.

Two kinds of failure. A node that handles one itself (every decider backend failed, so it
takes the conservative path) returns it as ``NodeOutcome.error``: the span is marked
``ERROR`` and the run goes on. Any exception that escapes the node is also recorded on the
span, then raised, which ends the run.

The trace contract's fields are listed in ``CONTRACT_FIELDS``; 7.8 checks every trace
against it.
"""

import dataclasses
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from codegraph.agent.models import AgentOptions, ErrorRecord, StepRecord
from codegraph.agent.state import AgentState
from codegraph.agent.usage import NodeUsage
from codegraph.decider.frame import Prices
from codegraph.tracing import traced_span

SPAN_PREFIX = "agent."
ROOT_SPAN = "agent.run"
CONTRACT_FIELDS = (
    "decision",
    "confidence",
    "chunk_ids",
    "usage",
    "calls",
    "cost_usd",
    "elapsed_ms",
    "error",
)
CONTRACT_METADATA = ("node", "round")


@dataclass
class NodeOutcome:
    update: dict[str, Any] = field(default_factory=dict)
    decision: Any = None
    confidence: float | None = None
    chunk_ids: Sequence[str] = ()
    error: BaseException | None = None  # handled: the run goes on


@dataclass
class NodeCall:
    """What a node gets besides the state."""

    name: str
    round: int
    options: AgentOptions
    usage: NodeUsage


NodeFn = Callable[[AgentState, NodeCall], NodeOutcome]
InputsFn = Callable[[AgentState], Mapping[str, Any]]


def jsonable(value: Any) -> Any:
    """Pydantic models, dataclasses, tuples and sets, made JSON-friendly."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if hasattr(value, "as_dict"):
        return value.as_dict()
    if dataclasses.is_dataclass(value) and not isinstance(value, type):  # ContextTrim (8.12)
        return jsonable(dataclasses.asdict(value))
    if isinstance(value, Mapping):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [jsonable(v) for v in value]
    return value


def error_view(error: BaseException | None) -> dict[str, str] | None:
    if error is None:
        return None
    return {"type": type(error).__name__, "message": str(error)}


def contract_output(
    outcome: NodeOutcome | None,
    usage: NodeUsage,
    elapsed_ms: float,
    error: BaseException | None,
) -> dict[str, Any]:
    return {
        "decision": jsonable(outcome.decision) if outcome else None,
        "confidence": outcome.confidence if outcome else None,
        "chunk_ids": list(outcome.chunk_ids) if outcome else [],
        "usage": usage.usage,
        "calls": [call.as_dict() for call in usage.calls],
        "cost_usd": usage.cost_usd,
        "elapsed_ms": round(elapsed_ms, 1),
        "error": error_view(error),
    }


def traced_node(
    name: str,
    fn: NodeFn,
    *,
    prices: Prices,
    langfuse: Any = None,
    inputs: InputsFn | None = None,
) -> Callable[..., dict[str, Any]]:
    """``fn`` as a LangGraph node, traced as ``agent.<name>``."""

    def run(state: AgentState, runtime: Any = None) -> dict[str, Any]:
        context = getattr(runtime, "context", None)
        options = context if isinstance(context, AgentOptions) else AgentOptions()
        round_ = int(state.get("round", 0))
        call = NodeCall(name, round_, options, NodeUsage(prices))
        given = {
            "question": state.get("question"),
            **jsonable(dict(inputs(state) if inputs else {})),
        }
        started = time.perf_counter()
        with traced_span(
            langfuse,
            SPAN_PREFIX + name,
            input=given,
            metadata={"node": name, "round": round_},
        ) as span:
            try:
                outcome = fn(state, call)
            except Exception as exc:
                elapsed = (time.perf_counter() - started) * 1000
                span.update(
                    output=contract_output(None, call.usage, elapsed, exc),
                    level="ERROR",
                    status_message=f"{type(exc).__name__}: {exc}",
                )
                raise
            elapsed = (time.perf_counter() - started) * 1000
            failed = {}
            if outcome.error is not None:
                failed = {
                    "level": "ERROR",
                    "status_message": f"{type(outcome.error).__name__}: {outcome.error}",
                }
            span.update(
                output=contract_output(outcome, call.usage, elapsed, outcome.error), **failed
            )

        update = dict(outcome.update)
        update["steps"] = [
            StepRecord(
                node=name,
                round=round_,
                elapsed_ms=round(elapsed, 1),
                usage=call.usage.usage,
                cost_usd=call.usage.cost_usd,
                calls=tuple(c.as_dict() for c in call.usage.calls),
                error=outcome.error is not None,
            )
        ]
        if outcome.error is not None:
            update["errors"] = [
                ErrorRecord(
                    node=name,
                    round=round_,
                    type=type(outcome.error).__name__,
                    message=str(outcome.error),
                )
            ]
        return update

    run.__name__ = name
    run.__qualname__ = name
    return run
