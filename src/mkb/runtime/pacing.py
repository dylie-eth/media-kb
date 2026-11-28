"""Download pacer and circuit breaker.

The pacer spaces successful downloads. Transient failure retries live in `mkb.runtime.net.retrying`,
not here. The breaker still trips on consecutive rate-limited/blocked *outcomes* after
in-call retries have been exhausted.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Callable

from mkb.core.errors import BreakerOpen


class Pacer:
    """The next download starts no sooner than uniform(lo, hi) seconds after the previous one finished."""

    def __init__(
        self, gap_s: tuple[float, float], rng: Callable[[float, float], float] = random.uniform
    ) -> None:
        self._gap = gap_s
        self._rng = rng
        self._lock = asyncio.Lock()
        self._ready_at = 0.0

    async def __aenter__(self) -> None:
        await self._lock.acquire()
        wait = self._ready_at - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)

    async def __aexit__(self, *exc: object) -> None:
        self._ready_at = time.monotonic() + self._rng(*self._gap)
        self._lock.release()


class Breaker:
    """Counts consecutive rate-limited/blocked outcomes; any successful download resets the streak."""

    def __init__(self, threshold: int) -> None:
        self.threshold = threshold
        self.streak = 0
        self.tripped = False

    def ok(self) -> None:
        self.streak = 0

    def fail(self) -> None:
        self.streak += 1
        if self.streak >= self.threshold:
            self.tripped = True
            raise BreakerOpen(
                f"{self.streak} rate-limited/blocked downloads in a row; wait >= 30 min, "
                "refresh cookies, or check the IP"
            )

    def check(self) -> None:
        if self.tripped:
            raise BreakerOpen("breaker is open")
