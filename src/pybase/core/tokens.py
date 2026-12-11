"""Auth tokens (``core/record_tokens.go``, ``FindAuthRecordByToken``).

A token is signed with the record's ``tokenKey`` plus its collection's secret, so
rotating either one invalidates every token issued before.
"""

from __future__ import annotations

from typing import Any

from pybase.core import records
from pybase.core.record import Record
from pybase.tools.security import new_jwt, parse_jwt, parse_unverified_jwt

__all__ = ["find_auth_record_by_token", "new_auth_token"]


def _key(rec: Record) -> str:
    return (rec.get("tokenKey") or "") + rec.collection["options"]["authToken"]["secret"]


def new_auth_token(rec: Record, refreshable: bool = True, seconds: int = 0) -> str:
    """An auth token for ``rec``; ``seconds=0`` uses the collection's authToken duration."""
    claims = {"id": rec.id, "type": "auth", "collectionId": rec.collection["id"], "refreshable": refreshable}
    return new_jwt(claims, _key(rec), seconds or rec.collection["options"]["authToken"]["duration"])


def find_auth_record_by_token(app: Any, token: str) -> Record | None:
    """The auth record a valid token belongs to, or ``None`` for any invalid or expired token."""
    if not token:
        return None
    try:
        claims = parse_unverified_jwt(token)
        rec_id, col_id = claims.get("id"), claims.get("collectionId")
        # still unverified: a non-string collectionId would be used as the collection itself, secret included
        if not (isinstance(rec_id, str) and isinstance(col_id, str) and rec_id and col_id and claims.get("type") == "auth"):
            return None
        rec = records.find_by_id(app, col_id, rec_id)
        if rec.collection["type"] != "auth":
            return None
        parse_jwt(token, _key(rec))
        return rec
    except Exception:  # noqa: BLE001 - a bad token means guest, never an error
        return None
