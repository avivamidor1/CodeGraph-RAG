"""What the Voyage requests made inside a block cost (Stage 12.10).

The graph tools' description search has a retriever of its own, several calls below the agent's
node, so its cost was traced but never counted: a user was not charged for it. ``metered``
collects every request made in the block by this thread (its context), so questions answered at
the same time never see each other's, and nothing has to run one at a time.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True)
class VoyageRequest:
    model: str
    tokens: int
    cost_usd: float | None  # None: the model has no price


_requests: ContextVar[list[VoyageRequest] | None] = ContextVar("voyage_requests", default=None)


@contextmanager
def metered() -> Iterator[list[VoyageRequest]]:
    requests: list[VoyageRequest] = []
    token = _requests.set(requests)
    try:
        yield requests
    finally:
        _requests.reset(token)


def record_request(model: str, tokens: int, cost_usd: float | None) -> None:
    requests = _requests.get()
    if requests is not None:
        requests.append(VoyageRequest(model, tokens, cost_usd))
