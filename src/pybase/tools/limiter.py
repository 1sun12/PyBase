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
    """Shares ``total`` places between visitors. The ones that don't get a place wait for it.

    A visitor may hold up to ``each`` places, but never more than what stays free. So a few of them can't take everything:
    one alone gets up to half, and with four busy ones each gets a fifth, and a fifth stays free for the next.

    A visitor is an ``(address, site)`` pair. All addresses of a site together may not hold more than what stays free either.
    Only for use inside one event loop.
    """

    def __init__(self, total: int, each: int) -> None:
        self.total, self.each = total, each
        self._used = 0
        self._held: Counter[str] = Counter()
        self._waiting: dict[tuple[str, str], deque[asyncio.Future[None]]] = {}

    def _take(self, visitor: tuple[str, str]) -> bool:
        address, site = visitor
        free = self.total - self._used - 1
        if self._held[address] >= min(self.each, free) or self._held[site] >= free:
            return False
        self._used += 1
        self._held.update(visitor)
        return True

    def _give_back(self, visitor: tuple[str, str]) -> None:
        self._used -= 1
        self._held.subtract(visitor)
        self._held = +self._held  # forgets who holds nothing
        served = True
        while served:  # one place per visitor and round, and who got one goes to the back
            served = False
            for v, queue in list(self._waiting.items()):
                while queue and queue[0].done():  # cancelled
                    queue.popleft()
                if queue and self._take(v):
                    queue.popleft().set_result(None)
                    self._waiting[v] = self._waiting.pop(v)
                    served = True
                if not queue:
                    del self._waiting[v]

    @asynccontextmanager
    async def place(self, visitor: tuple[str, str]) -> AsyncIterator[None]:
        if not self._take(visitor):
            future = asyncio.get_running_loop().create_future()
            self._waiting.setdefault(visitor, deque()).append(future)
            try:
                await future
            except asyncio.CancelledError:
                if not future.cancelled():  # it got its place at the same moment
                    self._give_back(visitor)
                raise
        try:
            yield
        finally:
            self._give_back(visitor)
