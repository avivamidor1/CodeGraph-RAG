"""What each node's model calls used and cost (Stage 7.2).

Every Claude and Jev call is priced from ``LLM_PRICES_PER_MTOK`` (``codegraph.decider.Prices``)
by the model its response reports, Voyage calls by what the retriever's own counters say.
Usage is kept in Anthropic's bucket names (``input`` uncached, ``output``,
``cache_read_input_tokens``, ``cache_creation_input_tokens``), the keys the price table uses.

A cost is ``None`` when any call in a total has no price: a partial sum would look complete.
Calls answered from a cache cost nothing now, so they count as zero, marked ``cached``.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from codegraph.decider.frame import Prices
from codegraph.decider.models import DecisionMeta

Source = Literal["llm", "decider", "voyage"]
BUCKETS = ("input", "output", "cache_read_input_tokens", "cache_creation_input_tokens")


@dataclass(frozen=True)
class CallCost:
    """One model call as a node saw it."""

    source: Source
    model: str
    usage: dict[str, int] = field(default_factory=dict)
    cost_usd: float | None = None
    cached: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "model": self.model,
            "usage": dict(self.usage),
            "cost_usd": self.cost_usd,
            "cached": self.cached,
        }


def langchain_usage(usage_metadata: Mapping[str, Any] | None) -> dict[str, int]:
    """LangChain's ``usage_metadata`` in Anthropic's buckets.

    ``langchain-anthropic`` counts cache reads and writes inside ``input_tokens`` and gives
    them apart in ``input_token_details`` (cache writes either as ``cache_creation`` or split
    by lifetime), so uncached input is what is left (checked in 7.1).
    """
    if not usage_metadata:
        return {}
    details = usage_metadata.get("input_token_details") or {}
    read = int(details.get("cache_read") or 0)
    by_ttl = int(details.get("ephemeral_5m_input_tokens") or 0) + int(
        details.get("ephemeral_1h_input_tokens") or 0
    )
    written = by_ttl or int(details.get("cache_creation") or 0)
    total_in = int(usage_metadata.get("input_tokens") or 0)
    usage = {
        "input": max(total_in - read - written, 0),
        "output": int(usage_metadata.get("output_tokens") or 0),
        "cache_read_input_tokens": read,
        "cache_creation_input_tokens": written,
    }
    return {k: v for k, v in usage.items() if v}


def message_model(message: Any) -> str:
    """The model a LangChain chat response reports."""
    meta = getattr(message, "response_metadata", None) or {}
    return str(meta.get("model_name") or meta.get("model") or "unknown")


def add_usage(totals: dict[str, int], usage: Mapping[str, int]) -> dict[str, int]:
    for key, value in usage.items():
        totals[key] = totals.get(key, 0) + int(value)
    return totals


def sum_costs(costs: Iterable[float | None]) -> float | None:
    """The sum, or None when any part has no price."""
    total = 0.0
    for cost in costs:
        if cost is None:
            return None
        total += cost
    return total


class NodeUsage:
    """Collects the calls made during one node visit."""

    def __init__(self, prices: Prices) -> None:
        self.prices = prices
        self.calls: list[CallCost] = []

    def add_message(self, message: Any) -> CallCost:
        """A LangChain chat-model response (the graph planner, the answer)."""
        model = message_model(message)
        usage = langchain_usage(getattr(message, "usage_metadata", None))
        call = CallCost("llm", model, usage, self.prices.cost(model, usage))
        self.calls.append(call)
        return call

    def add_decision(self, meta: DecisionMeta) -> list[CallCost]:
        """A decider or query-writer result: each model request it made."""
        added = [
            CallCost(
                "decider",
                call.model,
                {} if meta.cached else dict(call.usage),
                0.0 if meta.cached else call.cost_usd,
                cached=meta.cached,
            )
            for call in meta.calls
        ]
        self.calls.extend(added)
        return added

    def add_voyage(self, model: str, tokens: int, cost_usd: float | None) -> CallCost:
        """Voyage tokens and cost, as the embedder's or reranker's counters moved."""
        call = CallCost("voyage", model, {"input": tokens} if tokens else {}, cost_usd)
        self.calls.append(call)
        return call

    @property
    def usage(self) -> dict[str, int]:
        totals: dict[str, int] = {}
        for call in self.calls:
            add_usage(totals, call.usage)
        return totals

    @property
    def cost_usd(self) -> float | None:
        return sum_costs(call.cost_usd for call in self.calls)
