"""One-time codes and MFA sessions: the ``_otps`` and ``_mfas`` records (``core/otp_model.go``, ``core/mfa_model.go``)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from pybase.core.record import Record
from pybase.tools.security import random_string

__all__ = ["create_mfa", "create_otp", "cutoff", "new_code", "recent_otps"]


def cutoff(seconds: int) -> str:
    """The ``created`` value of something that is exactly ``seconds`` old."""
    t = datetime.now(UTC) - timedelta(seconds=seconds)
    return t.strftime("%Y-%m-%d %H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


def new_code(collection: dict[str, Any]) -> str:
    return random_string(collection["options"]["otp"]["length"], "0123456789")


def recent_otps(app: Any, rec: Record) -> list[str]:
    """The ids of the record's codes that haven't expired, newest first."""
    sql = "SELECT `id` FROM `_otps` WHERE `collectionRef` = ? AND `recordRef` = ? AND `created` > ? ORDER BY `created` DESC, `rowid` DESC"
    args = (rec.collection["id"], rec.id, cutoff(rec.collection["options"]["otp"]["duration"]))
    return [row[0] for row in app.db.conn().execute(sql, args)]


def _create(app: Any, table: str, rec: Record, **data: str) -> Record:
    with app.db.write() as tx:
        # shortcut: leftovers are removed here instead of by a scheduled job; nothing lives longer than a day
        tx.execute(f"DELETE FROM `{table}` WHERE `created` < ?", (cutoff(86400),))
        return app.records(table).create({"collectionRef": rec.collection["id"], "recordRef": rec.id, **data})


def create_otp(app: Any, rec: Record, code: str) -> Record:
    return _create(app, "_otps", rec, password=code)


def create_mfa(app: Any, rec: Record, method: str) -> Record:
    return _create(app, "_mfas", rec, method=method)
