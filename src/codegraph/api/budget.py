"""An admitted run and what it costs its user (12.4): reserve, run, settle.

``AppContext.admit`` holds ``APP_RUN_RESERVE_USD`` of a signed-in user's budget and returns an
``Admission``. Whoever runs the question must end it once, on the event loop:
- calling it with the run's answer (or None when the run failed) settles the real cost;
- ``abandon()`` is for a run that never started: only a condenser call already made is charged.

A cost that is not fully known (a model without a price, a run that failed part way) is charged
at the reserve or at the known part, whichever is more: the budget fails closed. Callers without
a user (client keys, the local UI) have no reservation; their spend is only added to the day's.
"""

import asyncio
import logging
import time
from typing import Any, Literal

from codegraph.agent.models import AgentAnswer
from codegraph.api.mail import unknown_cost_email
from codegraph.api.store import MICROS, to_micros
from codegraph.config import Settings
from codegraph.target import ServeConfigError

logger = logging.getLogger("codegraph.api")

EXPIRY_MARGIN_S = 600.0  # past a run's deadline: its thread may still be finishing
SETTLE_DELAYS_S = (0.5, 1.0, 2.0)  # waits between tries (shutdown gives them 5 s)
SETTLED_WAIT_S = 5.0


def stale_after_s(settings: Settings) -> float:
    """The age past which a reservation's run is taken for lost."""
    return settings.app_run_timeout_s + EXPIRY_MARGIN_S


def check_prices(settings: Settings) -> None:
    """Refuse to serve a model without a price: its runs' costs would be unknown, so the
    daily budget would miss them and each would cost its user the whole reserve."""
    prices = settings.llm_prices_per_mtok
    models = {settings.answer_llm_model, settings.fast_llm_model, settings.condense_llm_model}
    missing = sorted(m for m in models if m not in prices)
    # Jev's setting is an alias; prices are kept by the concrete model a response reports.
    if settings.decider_backend == "jev" and not any(m.startswith("jev-") for m in prices):
        missing.append(settings.jev_model)
    if missing:
        raise ServeConfigError(f"LLM_PRICES_PER_MTOK has no price for {', '.join(missing)}")
    voyage = []
    if settings.embedding_provider == "voyage":
        voyage.append(settings.embedding_model)
    if settings.reranker_provider == "voyage":
        voyage += [settings.reranker_model, settings.reranker_fallback_model]
    missing = [m for m in voyage if m not in settings.voyage_prices_per_mtok]
    if missing:
        raise ServeConfigError(f"VOYAGE_PRICES_PER_MTOK has no price for {', '.join(missing)}")


class Admission:
    """One admitted run: its slot, and its user's reservation if it has a user."""

    def __init__(
        self, ctx: Any, reservation_id: str | None, kind: Literal["run", "turn"] = "run"
    ) -> None:
        self.ctx, self.reservation_id, self.kind = ctx, reservation_id, kind
        self._condense_usd = 0.0
        self._condense_known = True
        self._settled = asyncio.Event()

    def condensed(self, cost_usd: float | None, *, called: bool) -> None:
        """The condenser's cost, part of the same reservation as the run that follows."""
        if self.reservation_id is None:
            if cost_usd:
                self.ctx.background(self.ctx.store.add_spend, cost_usd)
            return
        self._condense_usd = cost_usd or 0.0
        self._condense_known = cost_usd is not None or not called

    def __call__(self, answer: AgentAnswer | None) -> None:
        """The run ended (its thread is done), with its answer or None if it failed."""
        self.ctx.slots.release()
        self.ctx.metrics.run_ended(answer)
        cost = answer.cost_usd if answer is not None else None
        if answer is not None and cost is None:
            models = unpriced_models(answer)
            self.ctx.alert_admin("unknown-cost", lambda to: unknown_cost_email(to, models))
        if self.reservation_id is None:
            if cost:
                self.ctx.background(self.ctx.store.add_spend, cost)
            self._settled.set()
            return
        known = cost is not None and self._condense_known
        if answer is not None and not known:
            logger.warning(
                "a run's cost is not known (a model without a price in LLM_PRICES_PER_MTOK?):"
                " its user is charged the reserve"
            )
        self._settle(self._condense_usd + (cost or 0.0), known, answer.trace_id if answer else None)

    def abandon(self) -> None:
        """The agent never started: give the slot back, and charge only the condenser."""
        self.ctx.slots.release()
        self.ctx.metrics.run_ended(None)
        if self.reservation_id is None:
            self._settled.set()
        elif self._condense_usd or not self._condense_known:
            self._settle(self._condense_usd, self._condense_known, None)
        else:
            self.ctx.background(self._store_call, self.ctx.store.release, {})

    def _settle(self, usd: float, known: bool, trace_id: str | None) -> None:
        self.ctx.background(
            self._store_call,
            self.ctx.store.settle,
            {
                "micros": to_micros(usd),
                "kind": self.kind,
                "at_least_reserve": not known,
                "trace_id": trace_id,
            },
        )

    def _store_call(self, fn: Any, kwargs: dict[str, Any]) -> None:
        """End the reservation, in a worker thread. A reservation ends only once, so trying
        again is safe; if every try fails, it expires later and is charged at the reserve."""
        try:
            for delay in (*SETTLE_DELAYS_S, None):
                try:
                    fn(self.reservation_id, **kwargs)
                    return
                except Exception:
                    if delay is None:
                        raise
                    logger.warning("ending a reservation failed; trying again", exc_info=True)
                    time.sleep(delay)
        finally:
            self.ctx.loop.call_soon_threadsafe(self._settled.set)

    async def settled(self) -> None:
        """Wait (briefly) until the money has moved, so a caller who has the answer sees the
        new remaining budget and can ask again at once."""
        try:
            await asyncio.wait_for(self._settled.wait(), SETTLED_WAIT_S)
        except TimeoutError:
            logger.warning("the reservation was not settled within %g s", SETTLED_WAIT_S)


def unpriced_models(answer: AgentAnswer) -> list[str]:
    """The models whose calls in this run had no price, as the services named them."""
    calls = [call for step in answer.steps for call in step.calls]
    return sorted({str(c.get("model") or "?") for c in calls if c.get("cost_usd") is None})


def usd(micros: int) -> float:
    """What to show for an amount left: never below zero (a last run may overshoot)."""
    return max(0, micros) / MICROS
