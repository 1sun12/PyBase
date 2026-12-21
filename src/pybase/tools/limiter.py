"""A small in-memory rate limiter (fixed windows, one process)."""

from __future__ import annotations

import threading
import time
from typing import Any

__all__ = ["RateLimiter"]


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
