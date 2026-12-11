"""Auth tokens (``core/record_tokens.go``, ``FindAuthRecordByToken``).

A token is signed with the record's ``tokenKey`` plus its collection's secret, so
rotating either one invalidates every token issued before.
"""

from __future__ import annotations

from typing import Any

from pybase.core import records
from pybase.core.record import Record
from pybase.tools.security import new_jwt, parse_jwt, parse_unverified_jwt

__all__ = ["find_auth_record_by_token", "new_auth_token", "new_token"]

# token type -> the collection option with its secret and duration
_OPTIONS = {
    "auth": "authToken",
    "file": "fileToken",
    "verification": "verificationToken",
    "passwordReset": "passwordResetToken",
    "emailChange": "emailChangeToken",
}


def _key(rec: Record, kind: str) -> str:
    return (rec.get("tokenKey") or "") + rec.collection["options"][_OPTIONS[kind]]["secret"]


def new_token(rec: Record, kind: str, seconds: int = 0, **claims: Any) -> str:
    """A token of type ``kind`` for an auth record; ``seconds=0`` uses the collection's duration."""
    claims = {"id": rec.id, "type": kind, "collectionId": rec.collection["id"], **claims}
    return new_jwt(claims, _key(rec, kind), seconds or rec.collection["options"][_OPTIONS[kind]]["duration"])


def new_auth_token(rec: Record, refreshable: bool = True, seconds: int = 0) -> str:
    return new_token(rec, "auth", seconds, refreshable=refreshable)


def find_auth_record_by_token(app: Any, token: str, kind: str = "auth") -> Record | None:
    """The auth record a valid token of type ``kind`` belongs to, or ``None`` for any other token."""
    if not token:
        return None
    try:
        claims = parse_unverified_jwt(token)
        rec_id, col_id = claims.get("id"), claims.get("collectionId")
        # still unverified: a non-string collectionId would be used as the collection itself, secret included
        if not (isinstance(rec_id, str) and isinstance(col_id, str) and rec_id and col_id and claims.get("type") == kind):
            return None
        rec = records.find_by_id(app, col_id, rec_id)
        if rec.collection["type"] != "auth":
            return None
        parse_jwt(token, _key(rec, kind))
        return rec
    except Exception:  # noqa: BLE001 - a bad token means guest, never an error
        return None
