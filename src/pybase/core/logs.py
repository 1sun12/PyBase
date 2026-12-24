"""Request and error logs in ``auxiliary.db`` (``core/log_model.go``, ``tools/logger``).

``Logs.add`` only puts an entry in a queue. A background thread writes the queue in groups, so nothing waits for the
log database, and nothing fails when it can't be written.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import sqlite3
import threading
import traceback
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, unquote_plus

from pybase.core.db import DB
from pybase.tools.security import random_string
from pybase.tools.types import datetime_now

__all__ = ["DEBUG", "ERROR", "INFO", "Logs", "WARNING", "hide_tokens"]

DEBUG, INFO, WARNING, ERROR = -4, 0, 4, 8  # the levels in the database

BATCH = 200  # this many entries are written at once, without waiting for more
WAIT = 3.0  # seconds that an entry waits for others at most
MAX_WAITING = 5000  # further entries are dropped, so that a stuck disk can't fill the memory
MIN_FREE = 200 << 20  # bytes on the disk that are left for data.db: anyone can cause log entries
MAX_MESSAGE = 8000  # characters
DEFAULT_DATA_SIZE = 16 << 10  # bytes, for maxDataSize 0

# IF NOT EXISTS instead of a migration: existing data folders list the reference server's one as applied already
SCHEMA = (
    "CREATE TABLE IF NOT EXISTS `_logs` ("
    "`id` TEXT PRIMARY KEY DEFAULT ('r'||lower(hex(randomblob(7)))) NOT NULL, `level` INTEGER DEFAULT 0 NOT NULL, "
    "`message` TEXT DEFAULT '' NOT NULL, `data` JSON DEFAULT '{}' NOT NULL, "
    "`created` TEXT DEFAULT (strftime('%Y-%m-%d %H:%M:%fZ', 'now')) NOT NULL)",
    "CREATE INDEX IF NOT EXISTS `idx_logs_level` ON `_logs` (`level`)",
    "CREATE INDEX IF NOT EXISTS `idx_logs_message` ON `_logs` (`message`)",
    "CREATE INDEX IF NOT EXISTS `idx_logs_created_hour` ON `_logs` (strftime('%Y-%m-%d %H:00:00', `created`))",
    # what core/webhooks.py has sent. `body` is only there while the state is waiting
    "CREATE TABLE IF NOT EXISTS `_webhookDeliveries` ("
    "`id` TEXT PRIMARY KEY NOT NULL, `webhook` TEXT NOT NULL, `event` TEXT NOT NULL, `state` TEXT DEFAULT 'waiting' NOT NULL, "
    "`status` INTEGER DEFAULT 0 NOT NULL, `error` TEXT DEFAULT '' NOT NULL, `tries` INTEGER DEFAULT 0 NOT NULL, `body` BLOB, "
    "`created` TEXT NOT NULL, `updated` TEXT NOT NULL, `nextTry` TEXT DEFAULT '' NOT NULL, `retries` INTEGER DEFAULT 0 NOT NULL)",
    "CREATE INDEX IF NOT EXISTS `idx_webhookDeliveries_state` ON `_webhookDeliveries` (`state`, `nextTry`)",
    "CREATE INDEX IF NOT EXISTS `idx_webhookDeliveries_created` ON `_webhookDeliveries` (`created`)",
)

log = logging.getLogger("pybase.logs")  # about this module's own failures: printed, never stored

_ID_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789"
# the header has a limit, or a long text without any token takes quadratic time
_JWT = re.compile(r"eyJ[\w-]{1,200}(?:\.|%2[eE])[\w-]+(?:\.|%2[eE])[\w-]*", re.ASCII)
_HIDDEN = "***"
_SECRET = {"token", "password", "passwordconfirm", "oldpassword"}  # URL parameters, in lower case


def hide_tokens(url: str) -> str:
    """A URL without the parameters that log somebody in: ``token``, passwords, and what an OAuth2 provider sends back.

    Tokens in other places are hidden when the entry is written, because searching for them takes longer.
    """
    path, mark, query = url.partition("?")
    secret = _SECRET | {"code", "state"} if path.endswith("/oauth2-redirect") else _SECRET
    parts = []
    for part in query.split("&"):
        name, equals, value = part.partition("=")
        # the name may be percent-encoded, and is still read as "token"
        parts.append(f"{name}={_HIDDEN}" if value and unquote_plus(name).lower() in secret else name + equals + value)
    return path + mark + "&".join(parts)


def _dumps(value: Any) -> str:
    text = json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False, default=str)
    return text.encode(errors="replace").decode()  # half a surrogate pair can't be stored


def _fit(data: dict[str, Any], limit: int) -> str:
    """``data`` as JSON of about ``limit`` bytes at most. Long texts are cut, and what still doesn't fit is left out."""
    text = _dumps(data)
    if len(text.encode()) <= limit:
        return text
    kept: dict[str, Any] = {"__pb_truncated__": True}
    for key, value in data.items():
        room = limit - len(_dumps(kept).encode())
        if isinstance(value, str):
            value = value[: max(room, 0)]
        while len(_dumps({key: value}).encode()) > room:
            value = value[: len(value) * 3 // 4] if isinstance(value, str) else ""
            if not value:
                break
        else:
            kept[key] = value
    return _dumps(kept)


def _row(created: str, level: int, message: str, data: dict[str, Any], limit: int) -> tuple[Any, ...]:
    message = _JWT.sub(_HIDDEN, message)[:MAX_MESSAGE].encode(errors="replace").decode()
    try:
        text = _fit(json.loads(_JWT.sub(_HIDDEN, _dumps(data))), limit)
    except (TypeError, ValueError, RecursionError):  # an app's own error can carry data that isn't JSON
        text = "{}"
    return random_string(15, _ID_CHARS), level, message, text, created


class _Handler(logging.Handler):
    """Passes the messages of the ``pybase`` loggers to every open ``Logs``."""

    def __init__(self) -> None:
        super().__init__()
        self.open: tuple[Logs, ...] = ()

    def emit(self, record: logging.LogRecord) -> None:
        if record.name != log.name:
            for logs in self.open:
                logs.add_record(record)
        # Python prints warnings only as long as no logger has a handler, so do it here
        last = logging.lastResort
        if last is not None and record.levelno >= last.level and not self._others(record.name):
            last.handle(record)

    def _others(self, name: str) -> bool:
        logger: logging.Logger | None = logging.getLogger(name)
        while logger is not None:
            if any(h is not self for h in logger.handlers):
                return True
            logger = logger.parent if logger.propagate else None
        return False


_root = logging.getLogger("pybase")
_handler = _Handler()
_handler_lock = threading.Lock()
_own_level = logging.NOTSET  # what refresh() set on the logger


def _refresh_handler() -> None:
    """Let the messages through that an open ``Logs`` wants. A level that the app set itself stays."""
    global _own_level
    if _root.level == _own_level:
        wanted = [_python_level(logs.config()["minLevel"]) for logs in _handler.open if logs.config()["maxDays"] > 0]
        _own_level = min(wanted, default=logging.NOTSET)
        _root.setLevel(_own_level)


def _level(python_level: int) -> int:
    """``logging``'s levels (10, 20, 30, 40) as the database's (-4, 0, 4, 8)."""
    return ERROR if python_level >= logging.ERROR else WARNING if python_level >= logging.WARNING else INFO if python_level >= logging.INFO else DEBUG


def _python_level(level: int) -> int:
    return logging.DEBUG if level < INFO else logging.INFO if level == INFO else logging.WARNING


class Logs:
    """The log database of one app. ``config`` returns the current ``logs`` settings."""

    def __init__(self, path: str | Path, config: Callable[[], dict[str, Any]]) -> None:
        self.path, self.config = path, config
        self.db: DB | None = None  # None while it can't be opened
        self._queue: deque[tuple[str, int, str, dict[str, Any]]] = deque()
        self._dropped = 0
        self._failing = False
        self._changed = threading.Condition()
        self._writing = threading.Lock()
        self._closing = False
        self._thread: threading.Thread | None = None

    def open(self) -> None:
        self._write([])  # creates the table
        self._thread = threading.Thread(target=self._loop, name="pybase-logs", daemon=True)
        self._thread.start()
        with _handler_lock:
            _handler.open += (self,)
            _root.addHandler(_handler)
        self.refresh()

    def refresh(self) -> None:
        """Call this after the settings changed."""
        with _handler_lock:
            _refresh_handler()

    def close(self) -> None:
        """Write what is waiting, then close the database."""
        with _handler_lock:
            _handler.open = tuple(logs for logs in _handler.open if logs is not self)
            if not _handler.open:
                _root.removeHandler(_handler)
            _refresh_handler()
        with self._changed:
            self._closing = True
            self._changed.notify()
        if self._thread is not None:
            self._thread.join()
            self._thread = None
        if self.db is not None:
            self.db.close()
            self.db = None

    def add(self, level: int, message: str, data: dict[str, Any]) -> None:
        """Queue an entry, if the settings want it."""
        config = self.config()
        if config["maxDays"] <= 0 or level < config["minLevel"]:
            return
        with self._changed:
            if len(self._queue) >= MAX_WAITING:
                self._dropped += 1
                return
            self._queue.append((datetime_now(), level, message, data))
            if len(self._queue) in (1, BATCH):
                self._changed.notify()

    def add_record(self, record: logging.LogRecord) -> None:
        """Queue a message of Python's ``logging``."""
        try:
            message, data = record.getMessage(), {"type": "app", "logger": record.name}
            if record.exc_info and record.exc_info[1]:
                error = record.exc_info[1]
                data["error"] = f"{type(error).__name__}: {error}"
                data["traceback"] = "".join(traceback.format_exception(error))
        except Exception:  # noqa: BLE001 - a wrong format string; Python prints it, and the code that logs goes on
            message, data = str(record.msg), {"type": "app", "logger": record.name}
        self.add(_level(record.levelno), message, data)

    def flush(self) -> None:
        """Write what is waiting now."""
        with self._writing:
            while self._queue:
                with self._changed:
                    entries = [self._queue.popleft() for _ in range(min(BATCH, len(self._queue)))]
                self._write(entries)

    def clear(self) -> None:
        """Delete every entry, also those still waiting, and give the space back to the disk."""
        with self._writing:
            with self._changed:
                self._queue.clear()
            if self.db is None:
                raise sqlite3.OperationalError("the log database isn't open")
            with self.db.write() as tx:
                tx.execute("DELETE FROM `_logs`")
        self.vacuum()

    def delete_before(self, created: str) -> int:
        """Delete the entries made before this time. Returns how many, and 0 if the database can't be written."""
        return self._delete("`created` <= ?", created)

    def delete_below(self, level: int) -> int:
        """Delete the entries under this level. Returns how many, and 0 if the database can't be written."""
        return self._delete("`level` < ?", level)

    def _delete(self, where: str, value: Any) -> int:
        try:
            if self.db is None:
                return 0
            with self.db.write() as tx:
                return tx.execute(f"DELETE FROM `_logs` WHERE {where}", (value,)).rowcount
        except sqlite3.Error as err:
            log.warning("can't delete old entries of %s: %s", self.path, err)
            return 0

    def vacuum(self) -> None:
        """Make the file smaller after many entries were deleted. A failure only means that it stays large."""
        try:
            if self.db is not None:
                self.db.vacuum()
        except sqlite3.Error as err:
            log.warning("can't make %s smaller: %s", self.path, err)

    def _loop(self) -> None:
        while True:
            with self._changed:
                self._changed.wait_for(lambda: self._queue or self._closing)
                self._changed.wait_for(lambda: len(self._queue) >= BATCH or self._closing, WAIT)
                closing = self._closing
            self.flush()
            if closing:
                return

    def _write(self, entries: list[tuple[str, int, str, dict[str, Any]]]) -> None:
        try:
            if entries and (free := shutil.disk_usage(Path(self.path).parent).free) < MIN_FREE:
                raise OSError(f"the disk has only {free >> 20} MB left")
            limit = self.config()["maxDataSize"] or DEFAULT_DATA_SIZE
            rows = [_row(*entry, limit) for entry in entries]
            if self.db is None:
                self.db = DB(self.path)
            with self.db.write() as tx:
                for sql in SCHEMA:  # each time, in case someone deleted the table
                    tx.execute(sql)
                tx.executemany("INSERT INTO `_logs` (`id`, `level`, `message`, `data`, `created`) VALUES (?, ?, ?, ?, ?)", rows)
            self._failing = False
            if self._dropped:
                log.warning("%d log entries were dropped, because the log database was too slow", self._dropped)
                self._dropped = 0
        except Exception as err:  # noqa: BLE001 - logging never breaks the app
            if not self._failing:  # once, until it works again
                log.error("can't write the logs to %s: %s", self.path, err)
            self._failing = True


def request_message(method: str, url: str) -> str:
    """The message of a request, with a readable URL. Line breaks and the like stay encoded, or they could fake an entry."""
    text = unquote(url, errors="replace")
    return f"{method} {text if text.isprintable() else ''.join(c if c.isprintable() else quote(c) for c in text)}"
