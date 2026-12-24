"""Scheduled jobs (``tools/cron``): five-part cron expressions, in UTC.

``app.cron.add("cleanup", "0 3 * * *", function)``. Jobs run while the server runs, each in its own thread.
"""

from __future__ import annotations

import inspect
import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

__all__ = ["Cron", "Job", "parse"]

log = logging.getLogger("pybase.cron")

SYSTEM_PREFIX = "__pb"  # PyBase's own jobs, listed last
_MACROS = {
    "@yearly": "0 0 1 1 *", "@annually": "0 0 1 1 *", "@monthly": "0 0 1 * *", "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *", "@midnight": "0 0 * * *", "@hourly": "0 * * * *",
}  # fmt: skip
_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 6))  # minute, hour, day, month, day of the week (0 is Sunday)
_PART = re.compile(r"(\*|(\d{1,2})(?:-(\d{1,2}))?)(?:/(\d{1,2}))?", re.ASCII)


def parse(expression: str) -> tuple[frozenset[int], ...]:
    """The allowed values of each of the five parts. Raises ``ValueError`` for anything else."""
    parts = _MACROS.get(expression, expression).split(" ")
    if len(parts) != 5:
        raise ValueError(f"invalid cron expression {expression!r}: it needs five parts, or a name such as @daily")
    schedule = []
    for part, (low, high) in zip(parts, _RANGES, strict=True):
        values: set[int] = set()
        for item in part.split(","):
            m = _PART.fullmatch(item)
            # a step needs "*" or a range to step through
            if m is None or (m[4] and m[1] != "*" and not m[3]):
                raise ValueError(f"invalid cron expression {expression!r}: {item!r}")
            first, last = (low, high) if m[1] == "*" else (int(m[2]), int(m[3] or m[2]))
            step = int(m[4] or 1)
            if not (low <= first <= last <= high and 1 <= step <= high):
                raise ValueError(f"invalid cron expression {expression!r}: {item!r} is out of range")
            values.update(range(first, last + 1, step))
        schedule.append(frozenset(values))
    return tuple(schedule)


@dataclass(frozen=True)
class Job:
    id: str
    expression: str
    function: Callable[[], Any]
    schedule: tuple[frozenset[int], ...]

    def is_due(self, moment: datetime) -> bool:
        """Whether all five parts match, in UTC."""
        t = moment.astimezone(UTC)
        now = (t.minute, t.hour, t.day, t.month, t.isoweekday() % 7)
        return all(value in allowed for value, allowed in zip(now, self.schedule, strict=True))


class Cron:
    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._running: dict[str, threading.Thread] = {}
        self._lock = threading.Lock()
        self._halted = threading.Event()
        self._ticker: threading.Thread | None = None

    def add(self, job_id: str, expression: str, function: Callable[[], Any]) -> None:
        """Add a job, or replace the one with the same id."""
        if not job_id:
            raise ValueError("a job needs an id")
        if not callable(function) or inspect.iscoroutinefunction(function):
            raise TypeError(f"the job {job_id!r} needs a plain function, not an async one")
        job = Job(job_id, _MACROS.get(expression, expression), function, parse(expression))
        with self._lock:
            self._jobs[job_id] = job

    def remove(self, job_id: str) -> None:
        with self._lock:
            self._jobs.pop(job_id, None)

    def jobs(self) -> list[Job]:
        """By id, with PyBase's own jobs last."""
        with self._lock:
            return sorted(self._jobs.values(), key=lambda j: (j.id.startswith(SYSTEM_PREFIX), j.id))

    def run(self, job_id: str) -> bool:
        """Start a job now in its own thread. ``False`` if there is no such job."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return False
            if self._halted.is_set():
                log.info("not starting the job %s: the server is stopping", job_id)
            elif job_id in self._running:
                log.warning("skipped the job %s: its last run hasn't finished", job_id)
            else:
                # daemon: a job that outlives the wait in stop() mustn't keep the process alive
                thread = self._running[job_id] = threading.Thread(target=self._call, args=(job,), name=f"cron-{job_id}", daemon=True)
                try:
                    thread.start()
                except RuntimeError:  # the system has no thread left; the next run may work
                    del self._running[job_id]
                    log.exception("can't start the job %s", job_id)
        return True

    def _call(self, job: Job) -> None:
        try:
            job.function()
        except Exception:  # noqa: BLE001 - one job never stops the others
            log.exception("the job %s failed", job.id)
        finally:
            with self._lock:
                self._running.pop(job.id, None)

    def tick(self, moment: datetime) -> None:
        """Start every job that is due at ``moment``."""
        for job in self.jobs():
            if job.is_due(moment):
                self.run(job.id)

    def start(self) -> None:
        """Start due jobs every minute, until ``halt`` or ``stop``."""
        self._halted.clear()
        self._ticker = threading.Thread(target=self._loop, name="cron", daemon=True)
        self._ticker.start()

    def _loop(self) -> None:
        minute = int(time.time() // 60)
        while not self._halted.wait(60 - time.time() % 60):
            now = time.time()
            # a wait can end a moment early, and a clock is often set back a little. After a larger step back, go on from there
            if not minute - 1 <= int(now // 60) <= minute:
                minute = int(now // 60)
                self.tick(datetime.fromtimestamp(now, UTC))

    def halt(self) -> None:
        """Start no new jobs."""
        self._halted.set()

    def stop(self, timeout: float = 10, interrupt: Callable[[], None] | None = None) -> None:
        """Start no new jobs, and wait up to ``timeout`` seconds for the running ones.

        After that, ``interrupt`` is called to make them fail, and they get one more second to end.
        """
        self.halt()
        deadline = time.monotonic() + timeout
        with self._lock:
            threads = list(self._running.values())
        for thread in [*threads, *([self._ticker] if self._ticker else [])]:
            thread.join(max(0, deadline - time.monotonic()))
        self._ticker = None
        if interrupt is not None and any(t.is_alive() for t in threads):
            interrupt()
            deadline = time.monotonic() + 1
            for thread in threads:
                thread.join(max(0, deadline - time.monotonic()))
