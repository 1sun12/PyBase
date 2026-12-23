"""``/api/webhooks/deliveries``, superusers only: what the webhooks have sent. The webhooks themselves are in the settings."""

from __future__ import annotations

import sqlite3
from typing import Any

from starlette.responses import Response

from pybase.apis.errors import bad_request, not_found
from pybase.apis.middlewares import require_superuser
from pybase.apis.router import RequestEvent, Router
from pybase.core.db import DB
from pybase.core.webhooks import WebhookError
from pybase.tools.dbx import SelectQuery
from pybase.tools.search.provider import Provider, SimpleFieldResolver

__all__ = ["bind_webhooks_api"]

_FIELDS = ("id", "webhook", "event", "state", "status", "error", "tries", "created", "updated", "nextTry")


def _export(row: sqlite3.Row) -> dict[str, Any]:
    return {name: row[name] for name in _FIELDS}


def _database(e: RequestEvent) -> DB:
    require_superuser(e)
    if e.app.logs is None or e.app.logs.db is None:  # a failure to open it was logged when it happened
        raise bad_request("The log database can't be read.")
    return e.app.logs.db


def bind_webhooks_api(router: Router) -> None:
    @router.get("/api/webhooks/deliveries")
    def list_deliveries(e: RequestEvent) -> Response:
        db = _database(e)
        provider = Provider(SimpleFieldResolver(*_FIELDS), SelectQuery("_webhookDeliveries", select=[f"`{name}`" for name in _FIELDS]))
        try:
            rows, meta = provider.parse(e.request.query_params).exec(db.reader())
        except Exception:
            raise bad_request() from None
        return e.json(200, {"items": [_export(r) for r in rows], **meta})

    @router.post("/api/webhooks/deliveries/{id}/retry")
    def retry(e: RequestEvent) -> Response:
        db = _database(e)
        delivery_id = e.request.path_params["id"]
        try:
            e.app.webhooks.retry(delivery_id)
        except LookupError:
            raise not_found() from None
        except WebhookError as err:
            raise bad_request(f"This delivery can't be sent again: {err}.") from None
        return e.json(200, _export(db.reader().execute("SELECT * FROM `_webhookDeliveries` WHERE `id` = ?", (delivery_id,)).fetchone()))
