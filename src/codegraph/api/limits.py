"""What one caller, and the whole service, may spend (Stage 10.5, D4).

- ``RateLimiter``: a token bucket per caller (a key, or a ui key's end user): agent runs a
  minute, refilled continuously, burst the same size.
- ``RunSlots``: at most ``size`` agent runs at once; past them at most ``max_queued`` wait, each
  at most ``timeout_s``; otherwise 503 ``overloaded`` with ``Retry-After``. A slot is given
  back when the run's thread ends, not when its response does, so runs that outlived their
  deadline or their client still count.
- The daily budget lives in the store (``AppStore.spent_today``); ``seconds_to_midnight`` is
  its ``Retry-After``.

All of it is per process: correct for one replica (the runbook says what more would need).
"""

import asyncio
import math
import threading
import time
from datetime import UTC, datetime, timedelta

from codegraph.api.errors import ProblemError


class RateLimiter:
    def __init__(self, per_minute: int, *, clock=time.monotonic) -> None:
        self.rate = per_minute / 60.0
        self.capacity = float(per_minute)
        self.clock = clock
        self._buckets: dict[str, tuple[float, float]] = {}

    def take(self, who: str) -> None:
        """Take one run for ``who``, or raise 429 ``rate-limited``."""
        now = self.clock()
        tokens, last = self._buckets.get(who, (self.capacity, now))
        tokens = min(self.capacity, tokens + (now - last) * self.rate)
        if tokens < 1.0:
            self._buckets[who] = (tokens, now)
            wait = math.ceil((1.0 - tokens) / self.rate)
            raise ProblemError(
                "rate-limited",
                f"at most {int(self.capacity)} questions a minute",
                retry_after=max(1, wait),
            )
        self._buckets[who] = (tokens - 1.0, now)
        if len(self._buckets) > 10_000:  # forget callers that are full again
            full = [
                k
                for k, (t, at) in self._buckets.items()
                if t + (now - at) * self.rate >= self.capacity
            ]
            for key in full:
                del self._buckets[key]


class QuotaLimiter:
    """At most ``count`` events per ``window_s`` for each key (a token bucket refilled
    continuously): the public routes' limits per client IP and per email (12.3). Thread-safe,
    because the accounts layer runs in threads."""

    def __init__(self, count: int, window_s: float, *, clock=time.monotonic) -> None:
        self.capacity = float(count)
        self.rate = count / window_s
        self.clock = clock
        self._buckets: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        with self._lock:
            now = self.clock()
            tokens, last = self._buckets.get(key, (self.capacity, now))
            tokens = min(self.capacity, tokens + (now - last) * self.rate)
            if tokens < 1.0:
                self._buckets[key] = (tokens, now)
                return False
            self._buckets[key] = (tokens - 1.0, now)
            if len(self._buckets) > 10_000:  # forget keys that are full again
                for k in [
                    k
                    for k, (t, at) in self._buckets.items()
                    if t + (now - at) * self.rate >= self.capacity
                ]:
                    del self._buckets[k]
            return True

    def retry_after(self, key: str) -> int:
        with self._lock:
            tokens, last = self._buckets.get(key, (self.capacity, self.clock()))
            tokens = min(self.capacity, tokens + (self.clock() - last) * self.rate)
            return max(1, math.ceil((1.0 - tokens) / self.rate)) if tokens < 1.0 else 1


class RunSlots:
    def __init__(self, size: int, *, max_queued: int, timeout_s: float) -> None:
        self.size, self.max_queued, self.timeout_s = size, max_queued, timeout_s
        self._semaphore = asyncio.Semaphore(size)
        self.waiting = 0
        self.running = 0
        self.accepting = True

    async def acquire(self) -> None:
        if not self.accepting:
            raise ProblemError("overloaded", "the service is shutting down", retry_after=30)
        if self._semaphore.locked() and self.waiting >= self.max_queued:
            raise ProblemError(
                "overloaded", "every run slot is taken and the queue is full", retry_after=5
            )
        self.waiting += 1
        try:
            await asyncio.wait_for(self._semaphore.acquire(), self.timeout_s)
        except TimeoutError:
            raise ProblemError(
                "overloaded", f"no run slot freed within {self.timeout_s:g} s", retry_after=5
            ) from None
        finally:
            self.waiting -= 1
        self.running += 1

    def release(self) -> None:
        self.running -= 1
        self._semaphore.release()

    async def drain(self, grace_s: float) -> bool:
        """Stop admitting runs and wait up to ``grace_s`` for the running ones; True if all
        ended."""
        self.accepting = False
        deadline = time.monotonic() + grace_s
        while self.running and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        return self.running == 0


def utc_day(now: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if now is None else now, UTC).date().isoformat()


def seconds_to_midnight(now: float | None = None) -> int:
    moment = datetime.fromtimestamp(time.time() if now is None else now, UTC)
    midnight = datetime(moment.year, moment.month, moment.day, tzinfo=UTC) + timedelta(days=1)
    return max(1, math.ceil((midnight - moment).total_seconds()))
