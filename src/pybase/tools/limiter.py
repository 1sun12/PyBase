"""Limits in memory, for one process: rate limits (fixed windows), and places shared between visitors."""

from __future__ import annotations

import asyncio
import threading
import time
from collections import Counter, deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

__all__ = ["Budget", "RateLimiter", "Shares"]


class RateLimiter:
    """``allow`` counts a hit and says whether it's within ``limit`` hits per ``seconds``."""

    def __init__(self) -> None:
        self._windows: dict[Any, tuple[float, int]] = {}  # key -> (when the window ends, hits)
        self._lock = threading.Lock()
        self._next_cleanup = 0.0

    def allow(self, key: Any, limit: int, seconds: float) -> bool:
        key, now = (key, limit, seconds), time.monotonic()
        with self._lock:
            if now >= self._next_cleanup:
                self._windows = {k: w for k, w in self._windows.items() if w[0] > now}
                self._next_cleanup = now + 60
            end, hits = self._windows.get(key, (0.0, 0))
            if end <= now:
                end, hits = now + seconds, 0
            if hits >= limit:
                return False
            self._windows[key] = (end, hits + 1)
            return True

    def spent(self, key: Any, limit: int, seconds: float) -> bool:
        """Whether ``allow`` would refuse ``key`` now, without counting a hit."""
        with self._lock:
            end, hits = self._windows.get((key, limit, seconds), (0.0, 0))
            return end > time.monotonic() and hits >= limit


class Budget:
    """Seconds of work per key: up to ``burst`` at once, and ``rate`` more for each second that passes."""

    def __init__(self, burst: float, rate: float) -> None:
        self.burst, self.rate = burst, rate
        self._debts: dict[Any, tuple[float, float]] = {}  # key -> (seconds used, when)
        self._lock = threading.Lock()

    def _debt(self, key: Any, now: float) -> float:
        used, when = self._debts.get(key, (0.0, now))
        return max(0.0, used - (now - when) * self.rate)

    def left(self, key: Any) -> bool:
        with self._lock:
            return self._debt(key, time.monotonic()) < self.burst

    def spend(self, key: Any, seconds: float) -> None:
        now = time.monotonic()
        with self._lock:
            if len(self._debts) > 1000:
                self._debts = {k: d for k, d in self._debts.items() if self._debt(k, now) > 0}
            self._debts[key] = (self._debt(key, now) + seconds, now)


class Shares:
    """Shares ``total`` of something between visitors, such as threads or bytes. Who can't get any waits for it.

    A visitor may hold up to ``each``, but never more than what stays free. So a few of them can't take everything:
    one alone gets up to half, and with four busy ones each gets a fifth, and a fifth stays free for the next.
    A single amount above ``each`` is fine for a visitor who holds nothing else, and any amount when nobody holds anything.

    A visitor is an ``(address, site)`` pair. All addresses of a site together may not hold more than what stays free either.
    Only for use inside one event loop.
    """

    def __init__(self, total: int, each: int) -> None:
        self.total, self.each = total, each
        self._used = 0
        self._held: Counter[str] = Counter()
        self._waiting: dict[tuple[str, str], deque[tuple[int, int, asyncio.Future[None]]]] = {}

    def try_take(self, visitor: tuple[str, str], amount: int = 1, held: int = 0) -> bool:
        """Take ``amount`` if there is room, and say whether there was. ``held`` is what it adds to: both count as one."""
        address, site = visitor
        others = self._held[address] - held
        if self._used > held and (self._held[site] + amount > self.total - self._used - amount or others and others + held + amount > self.each):
            return False
        self._used += amount
        self._held.update({address: amount, site: amount})
        return True

    def give_back(self, visitor: tuple[str, str], amount: int = 1) -> None:
        address, site = visitor
        self._used -= amount
        self._held.subtract({address: amount, site: amount})
        self._held = +self._held  # forgets who holds nothing
        served = True
        while served:  # one per visitor and round, and who got something goes to the back
            served = False
            for v, queue in list(self._waiting.items()):
                while queue and queue[0][2].done():  # cancelled
                    queue.popleft()
                if queue and self.try_take(v, *queue[0][:2]):
                    queue.popleft()[2].set_result(None)
                    self._waiting[v] = self._waiting.pop(v)
                    served = True
                if not queue:
                    del self._waiting[v]

    async def take(self, visitor: tuple[str, str], amount: int = 1, held: int = 0, seconds: float | None = None) -> None:
        """Wait for ``amount``, or raise ``TimeoutError`` after ``seconds``. Whoever takes it must give it back."""
        if self.try_take(visitor, amount, held):
            return
        future = asyncio.get_running_loop().create_future()
        self._waiting.setdefault(visitor, deque()).append((amount, held, future))
        try:
            async with asyncio.timeout(seconds):
                await future
        except (asyncio.CancelledError, TimeoutError):
            if not future.cancelled():  # it got its share at the same moment
                self.give_back(visitor, amount)
            raise

    @asynccontextmanager
    async def place(self, visitor: tuple[str, str]) -> AsyncIterator[None]:
        await self.take(visitor)
        try:
            yield
        finally:
            self.give_back(visitor)
