"""A small in-memory rate limiter (fixed windows, one process)."""

from __future__ import annotations

import threading
import time
from typing import Any

__all__ = ["Budget", "RateLimiter"]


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
