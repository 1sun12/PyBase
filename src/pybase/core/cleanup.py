"""PyBase's own scheduled jobs: old logs, expired codes and the upkeep of the databases (``core/base.go``, ``core/otp_model.go``)."""

from __future__ import annotations

import logging
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

from pybase.core import collection as C
from pybase.core.otps import cutoff

__all__ = ["delete_expired", "delete_old_logs", "optimize_databases", "register"]

log = logging.getLogger("pybase.cleanup")

VACUUM_AFTER = 50_000  # deleted log entries


def register(app: Any) -> None:
    deleted = [0]  # log entries since the last VACUUM

    def logs_job() -> None:
        deleted[0] += delete_old_logs(app)
        if app.logs is None:
            return
        if deleted[0] >= VACUUM_AFTER:
            deleted[0] = 0
            app.logs.vacuum()
        try:
            if app.logs.db is not None:  # a large delete leaves a large WAL file behind
                app.logs.db.checkpoint()
        except sqlite3.Error as err:
            log.warning("can't shorten the WAL file of the logs: %s", err)

    app.cron.add("__pbLogsCleanup__", "0 */6 * * *", logs_job)
    app.cron.add("__pbOTPCleanup__", "0 * * * *", lambda: delete_expired(app, "_otps", "otp"))
    app.cron.add("__pbMFACleanup__", "0 * * * *", lambda: delete_expired(app, "_mfas", "mfa"))
    app.cron.add("__pbDBOptimize__", "0 */12 * * *", lambda: optimize_databases(app))


def delete_old_logs(app: Any) -> int:
    """Delete the entries older than ``logs.maxDays``. Returns how many."""
    if app.logs is None:
        return 0
    try:
        before = datetime.now(UTC) - timedelta(days=app.settings["logs"]["maxDays"])
    except OverflowError:  # further back than dates go, so nothing is that old
        return 0
    return app.logs.delete_before(before.strftime("%Y-%m-%d %H:%M:%S.") + f"{before.microsecond // 1000:03d}Z")


def delete_expired(app: Any, table: str, option: str) -> None:
    """Delete the codes or MFA sessions that have expired, also in collections where they are switched off by now."""
    if app.db is None:
        return
    with app.db.write() as tx:
        for col in C.find_all(tx):
            if col["type"] == "auth":
                tx.execute(f"DELETE FROM `{table}` WHERE `collectionRef` = ? AND `created` < ?", (col["id"], cutoff(col["options"][option]["duration"])))


def optimize_databases(app: Any) -> None:
    """Shorten the WAL files and refresh SQLite's statistics. A failure only means that queries may stay slower."""
    for db in (app.db, app.logs.db if app.logs else None):
        if db is not None:
            try:
                db.checkpoint()
                db.optimize()
            except sqlite3.Error as err:
                log.warning("can't optimize %s: %s", db.path, err)
