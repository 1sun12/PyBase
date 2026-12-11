"""Migration runner.

Applied migrations are recorded by file name in ``_migrations(file, applied)``, where
``applied`` is a Unix time in microseconds. Each migration runs in its own transaction.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Sequence

from pybase.core.db import DB

__all__ = ["Migration", "applied", "run"]

Migration = tuple[str, Callable[[sqlite3.Connection], None]]


def applied(tx: sqlite3.Connection) -> set[str]:
    """Names of the migrations already applied. Creates ``_migrations`` if needed."""
    tx.execute("CREATE TABLE IF NOT EXISTS `_migrations` (file VARCHAR(255) PRIMARY KEY NOT NULL, applied INTEGER NOT NULL)")
    return {row[0] for row in tx.execute("SELECT file FROM `_migrations`")}


def run(db: DB, migrations: Sequence[Migration]) -> list[str]:
    """Apply the migrations that haven't run yet, in order. Returns the names that ran."""
    with db.write() as tx:
        done = applied(tx)
    ran = []
    for name, up in migrations:
        if name in done:
            continue
        with db.write() as tx:
            up(tx)
            tx.execute("INSERT INTO `_migrations` (file, applied) VALUES (?, ?)", (name, time.time_ns() // 1000))
        ran.append(name)
    return ran
