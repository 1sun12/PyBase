"""``/api/logs``, superusers only (``apis/logs.go``)."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from starlette.responses import Response

from pybase.apis.errors import bad_request, not_found
from pybase.apis.middlewares import require_superuser
from pybase.apis.router import RequestEvent, Router, skip_success_log
from pybase.core import logs
from pybase.core.db import DB
from pybase.tools.dbx import SelectQuery, time_limit
from pybase.tools.search.filter import build_filter
from pybase.tools.search.provider import MAX_FILTER_LENGTH, Provider, SimpleFieldResolver

__all__ = ["bind_logs_api"]

_FIELDS = ("id", "created", "level", "message", "data", r"data\.[\w.:]*\w+")


def _export(row: sqlite3.Row) -> dict[str, Any]:
    try:
        data = json.loads(row["data"])
    except ValueError:  # written by something else than PyBase
        data = {}
    return {"id": row["id"], "created": row["created"], "level": row["level"], "message": row["message"], "data": data}


def _database(e: RequestEvent) -> DB:
    """The log database. Superusers only, and the request itself isn't stored unless it fails."""
    require_superuser(e)
    skip_success_log(e)
    if e.app.logs is None or e.app.logs.db is None:  # a failure to open it was logged when it happened
        raise bad_request("The log database can't be read.")
    return e.app.logs.db


def bind_logs_api(router: Router) -> None:
    @router.get("/api/logs")
    def list_logs(e: RequestEvent) -> Response:
        db = _database(e)
        provider = Provider(SimpleFieldResolver(*_FIELDS), SelectQuery("_logs"))
        try:
            rows, meta = provider.parse(e.request.query_params).exec(db.reader())
        except Exception:
            raise bad_request() from None
        return e.json(200, {"items": [_export(r) for r in rows], **meta})

    @router.get("/api/logs/stats")  # ahead of /api/logs/{id}
    def stats(e: RequestEvent) -> Response:
        db = _database(e)
        query = SelectQuery("_logs", select=["count(id) AS total", "strftime('%Y-%m-%d %H:00:00', created) AS date"])
        text = e.request.query_params.get("filter", "")
        try:
            if len(text) > MAX_FILTER_LENGTH:
                raise ValueError("max filter length limit reached")
            if text:
                query.and_where(build_filter(text, SimpleFieldResolver(*_FIELDS)))
        except Exception:
            raise bad_request("Invalid filter format.") from None
        sql, params = query.build()
        conn = db.reader()
        try:
            with time_limit(conn):
                rows = conn.execute(sql + " GROUP BY date ORDER BY date", params).fetchall()
        except sqlite3.Error:
            raise bad_request("Failed to generate logs stats.") from None
        return e.json(200, [{"total": r["total"], "date": r["date"] + ".000Z"} for r in rows if r["date"]])

    @router.get("/api/logs/{id}")
    def view(e: RequestEvent) -> Response:
        db = _database(e)
        row = db.reader().execute("SELECT * FROM `_logs` WHERE `id` = ?", (e.request.path_params["id"],)).fetchone()
        if row is None:
            raise not_found()
        return e.json(200, _export(row))

    @router.delete("/api/logs")
    def clear(e: RequestEvent) -> Response:
        _database(e)
        try:
            e.app.logs.clear()
        except sqlite3.Error:
            raise bad_request("Failed to clear the logs.") from None
        # the first entry afterwards, because the request itself isn't stored
        e.app.logs.add(logs.WARNING, "the logs were cleared", {"type": "app", "authId": e.auth.id})
        return e.no_content()
