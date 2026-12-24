"""SQLite access.

There is one writer connection behind a lock, and a read connection per thread.
Writes go through ``DB.write()``, which runs a transaction. Nested ``write()``
calls on the same thread join the outer transaction.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from pybase.tools.filesystem import close_to_others

__all__ = ["DB", "MIN_SQLITE_VERSION", "connect"]

MIN_SQLITE_VERSION = (3, 38, 0)  # JSON functions and DROP COLUMN

# Same pragmas and order as db_connect.go: busy_timeout must come before WAL.
PRAGMAS = (
    "busy_timeout = 10000",
    "journal_mode = WAL",
    "journal_size_limit = 200000000",
    "synchronous = NORMAL",
    "foreign_keys = ON",
    "temp_store = MEMORY",
    "cache_size = -32000",
)


def connect(path: str | Path, *, cached_statements: int = 128) -> sqlite3.Connection:
    """Open a connection with the standard pragmas. Transactions are explicit (autocommit on)."""
    if sqlite3.sqlite_version_info < MIN_SQLITE_VERSION:
        need = ".".join(map(str, MIN_SQLITE_VERSION))
        raise RuntimeError(f"PyBase needs SQLite >= {need}, but Python is linked against {sqlite3.sqlite_version}.")
    conn = sqlite3.connect(path, autocommit=True, check_same_thread=False, cached_statements=cached_statements)
    conn.row_factory = sqlite3.Row
    conn.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)  # defensive mode
    for pragma in PRAGMAS:
        conn.execute(f"PRAGMA {pragma}")
    return conn


_WRITES = {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE}  # DDL also writes sqlite_master


def writes_in_transaction(conn: sqlite3.Connection) -> Callable[..., int]:
    """An authorizer that refuses writes outside a transaction.

    An interrupted write makes SQLite roll the whole transaction back. Code that catches that error and goes on
    would otherwise write outside any transaction, so part of a failed transaction would be kept.
    """

    def check(action: int, *_: Any) -> int:
        return sqlite3.SQLITE_DENY if action in _WRITES and not conn.in_transaction else sqlite3.SQLITE_OK

    return check


class DB:
    """A ``data.db`` handle: one locked writer, one reader per thread."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        with suppress(OSError):  # it exists already, or connecting says what's wrong
            os.close(os.open(self.path, os.O_CREAT | os.O_EXCL, 0o600))  # SQLite gives its other files the same mode
        for end in ("", "-wal", "-shm"):
            close_to_others(self.path + end)
        # no statement cache: the authorizer runs only when a statement is compiled, never when a cached one is reused
        self._writer = connect(self.path, cached_statements=0)
        self._writer.set_authorizer(writes_in_transaction(self._writer))
        self._lock = threading.RLock()
        self._depth = 0
        self._owner: int | None = None
        self._after: list[tuple[Callable[[], None], Callable[[BaseException], None] | None]] = []
        self._local = threading.local()
        self._readers: list[tuple[threading.Thread, sqlite3.Connection]] = []
        self._readers_lock = threading.Lock()

    def reader(self) -> sqlite3.Connection:
        """This thread's read connection. Inside ``write()``, use the connection it yields instead."""
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._local.conn = connect(self.path)
            with self._readers_lock:
                # the server's thread pool replaces idle threads, so close what finished ones left open
                for thread, old in self._readers:
                    if not thread.is_alive():
                        old.close()
                self._readers = [r for r in self._readers if r[0].is_alive()]
                self._readers.append((threading.current_thread(), conn))
        return conn

    def conn(self) -> sqlite3.Connection:
        """The writer if this thread is inside ``write()``, else this thread's reader. The innermost of ``write()`` and ``snapshot()`` wins."""
        if self._depth > getattr(self._local, "snapshot_depth", 0) and self._owner == threading.get_ident():
            return self._writer
        return self.reader()

    @contextmanager
    def snapshot(self) -> Iterator[None]:
        """Make this thread's reads see one fixed state of the database, whatever other threads commit.

        Inside ``write()``, that is the state from before the transaction.
        """
        outer = self.reader()
        depth = getattr(self._local, "snapshot_depth", 0)
        nested = outer.in_transaction  # e.g. a hook that saves while a broadcast is being built
        conn = self._local.conn = connect(self.path) if nested else outer
        try:
            conn.execute("BEGIN")
            self._local.snapshot_depth = self._depth if self._owner == threading.get_ident() else 0
            yield
        finally:
            self._local.conn, self._local.snapshot_depth = outer, depth
            if nested:
                conn.close()
            elif conn.in_transaction:
                conn.execute("ROLLBACK")

    def after_commit(self, on_success: Callable[[], None], on_error: Callable[[BaseException], None] | None = None) -> None:
        """Run ``on_success`` once the outermost transaction commits (``on_error`` if it rolls back).

        Callbacks run after the write lock is released, so other threads may have written since.
        Outside a transaction, ``on_success`` runs right away.
        """
        if self._depth and self._owner == threading.get_ident():
            self._after.append((on_success, on_error))
        else:
            on_success()

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        """Run a write transaction. It commits on success and rolls back on any exception."""
        with self._lock:
            if self._depth:  # nested call on this thread: join the outer transaction
                self.check_open()
                self._depth += 1
                try:
                    yield self._writer
                finally:
                    self._depth -= 1
                return
            # shortcut: no retry loop like db_retry.go, busy_timeout covers lock waits; add one if SQLITE_BUSY shows up
            self._writer.execute("BEGIN IMMEDIATE")
            self._depth, self._owner, self._after = 1, threading.get_ident(), []
            error: BaseException | None = None
            try:
                yield self._writer
                self.check_open()
                self._writer.execute("COMMIT")
            except BaseException as e:  # noqa: BLE001 - raised again below, once the lock is free
                error = e
                if self._writer.in_transaction:  # SQLite may have rolled back already
                    self._writer.execute("ROLLBACK")
            finally:
                self._depth, self._owner = 0, None
                callbacks, self._after = self._after, []
        failed = error
        for on_success, on_error in callbacks:
            try:
                if error is None:
                    on_success()
                elif on_error is not None:
                    on_error(error)
            except Exception as e:  # noqa: BLE001 - one failing callback must not skip the others
                if failed is None:
                    failed = e
        if failed is not None:
            raise failed

    def vacuum(self) -> None:
        """Give free space back to the disk. It blocks other writes, and raises if the disk has too little room for the copies."""
        with self._lock:
            if self._depth:
                raise RuntimeError("VACUUM can't run inside a transaction")
            conn = connect(self.path)  # the writer's authorizer refuses writes outside a transaction
            try:
                pages, unused, size = (conn.execute(f"PRAGMA {name}").fetchone()[0] for name in ("page_count", "freelist_count", "page_size"))
                # it writes two copies of what stays; the other half is left for data.db
                if (pages - unused) * size * 4 > shutil.disk_usage(Path(self.path).parent).free:
                    raise sqlite3.OperationalError("the disk has too little room for it")
                conn.execute("PRAGMA temp_store = FILE")  # else one copy is in the memory
                conn.execute("VACUUM")
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()  # VACUUM wrote a whole copy to the WAL file
            finally:
                conn.close()

    def checkpoint(self) -> None:
        """Move the WAL file into the database and make it small. With a reader or writer busy, it does what it can and doesn't wait."""
        conn = connect(self.path)  # not the writer, and no waiting: a long read, such as a backup, must not hold up every save
        try:
            conn.execute("PRAGMA busy_timeout = 0")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        finally:
            conn.close()

    def optimize(self) -> None:
        """Refresh SQLite's statistics for all tables (``0x10000``), where that's worth it."""
        conn = connect(self.path)  # it writes, which the writer's authorizer refuses outside a transaction
        try:
            conn.execute("PRAGMA optimize=0x1fffe").fetchall()
        finally:
            conn.close()

    def check_open(self) -> None:
        """Inside ``write()``: raise if SQLite has already rolled the transaction back."""
        # an interrupted write rolls the whole transaction back; going on would write outside any transaction
        if not self._writer.in_transaction:
            raise sqlite3.OperationalError("the transaction was rolled back")

    def interrupt(self) -> None:
        """End all queries that run now, in any thread, with an ``OperationalError`` there."""
        with self._readers_lock:
            for conn in (self._writer, *(conn for _, conn in self._readers)):
                conn.interrupt()

    def close(self) -> None:
        with self._readers_lock:
            for conn in (*(conn for _, conn in self._readers), self._writer):
                with suppress(sqlite3.Error):  # closed already, or a result that nobody has read to its end
                    conn.interrupt()  # closing waits for the running query, which may never end
                    conn.execute("SELECT 1")  # resets the interrupt, which would keep close() from emptying the -wal file
                conn.close()
            self._readers.clear()
