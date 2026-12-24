"""``POST /api/batch``: several record writes in one transaction (``apis/batch.go``)."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from starlette.requests import Request
from starlette.responses import Response

from pybase.apis.errors import ApiError, bad_request, forbidden, to_api_error
from pybase.apis.rate_limit import check_rate_limit
from pybase.apis.record_crud import run_request_hook
from pybase.apis.router import RequestEvent, Router, bind_body
from pybase.core import records
from pybase.core.events import BatchRequestEvent
from pybase.tools.dbx import time_limit
from pybase.tools.validation import collect, length, required

__all__ = ["bind_batch_api", "run_record_request"]

_BASE = "/api/collections/{collection}/records"
_ACTION = re.compile(r"(?P<method>[A-Z]+) /api/collections/(?P<collection>[^/?]+)/records(?:/(?P<id>[^/?]+))?(?:\?(?P<query>.*))?", re.S)
_FILE_KEY = re.compile(r"requests(?:\.(\d+)\.|\[(\d+)\]\.)(.+)")
_BAD_DATA = "Failed to read the submitted batch data."


def _requests(e: RequestEvent) -> list[dict[str, Any]]:
    """The submitted requests, each ``{method, url, headers, body}``."""
    body = bind_body(e, _BAD_DATA)
    items = (body.get("requests") or []) if isinstance(body, dict) else None
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise bad_request(_BAD_DATA)
    out = []
    for item in items:
        new = {"method": item.get("method") or "", "url": item.get("url") or "", "headers": item.get("headers") or {}, "body": item.get("body") or {}}
        if not (isinstance(new["method"], str) and isinstance(new["url"], str) and isinstance(new["headers"], dict) and isinstance(new["body"], dict)):
            raise bad_request(_BAD_DATA)
        out.append(new)
    return out


def _files(e: RequestEvent, index: int) -> dict[str, list[Any]]:
    """Uploads for one request, sent as ``requests.N.field`` or ``requests[N].field``."""
    out: dict[str, list[Any]] = {}
    for key, files in e.files.items():
        m = _FILE_KEY.fullmatch(key)
        if m and int(m[1] or m[2]) == index:
            out.setdefault(m[3], []).extend(files)
    return out


def run_record_request(
    e: RequestEvent,
    router: Router,
    method: str,
    collection: str,
    record_id: str | None = None,
    body: dict[str, Any] | None = None,
    context: str = "default",
    query: str = "",
    headers: dict[str, str] | None = None,
    files: dict[str, list[Any]] | None = None,
) -> Response:
    """Run a record route from inside another request, with the same login, rules, hooks and rate limits."""
    route = _BASE + ("" if record_id is None else "/{id}")
    handler = next(h for verb, path, h in router.routes if (verb, path) == (method, route))
    # the real ones come first and win: rules may check a header that a proxy sets. A list, because a repeated
    # header has to stay one: rules use its first value, and `ip` its last
    merged = [(k, v) for k, v in e.request.headers.items() if k not in ("content-type", "content-length")]
    merged += [(k, v) for k, v in (headers or {}).items() if k not in e.request.headers]
    scope = {
        **e.request.scope,
        "method": method,
        "path": route.format(collection=collection, id=record_id),
        "path_params": {"collection": collection, "id": record_id},
        "query_string": query.encode(),
        "headers": [(k.encode("latin-1", "replace"), v.encode("latin-1", "replace")) for k, v in merged],
    }
    sub = RequestEvent(e.app, Request(scope), b"")
    sub.auth, sub.info_context, sub.body_data, sub._files = e.auth, context, body or {}, files or {}
    check_rate_limit(sub, route)  # no way around the limits
    return handler(sub)  # type: ignore[return-value]


def _run_one(e: RequestEvent, router: Router, item: dict[str, Any], files: dict[str, list[Any]]) -> dict[str, Any]:
    """Run one request through the same handler its own route uses."""
    m = _ACTION.fullmatch(f"{item['method'].upper()} {item['url']}")
    if m is None:
        raise bad_request()
    method, collection, record_id = m["method"], m["collection"], m["id"]
    if method == "PUT" and record_id is None:  # upsert
        method, wanted = "POST", str(item["body"].get("id") or "")
        if wanted:
            try:
                record_id = records.find_by_id(e.app, collection, wanted).id
                method = "PATCH"
            except LookupError:
                pass
    if (method, record_id is None) not in (("POST", True), ("PATCH", False), ("DELETE", False)):
        raise bad_request()
    # the login and the client's address always come from the batch request itself
    fixed = {"authorization", *(name.lower() for name in e.app.settings["trustedProxy"]["headers"])}
    own = {str(k).lower(): str(v) for k, v in item["headers"].items() if str(k).lower() not in fixed}
    response = run_record_request(e, router, method, collection, record_id, item["body"], "batch", m["query"] or "", own, files)
    return {"body": json.loads(response.body) if response.body else None, "status": response.status_code}  # pyright: ignore[reportArgumentType]


def bind_batch_api(router: Router) -> None:
    @router.post("/api/batch")
    def batch(e: RequestEvent) -> Response:
        config = e.app.settings["batch"]
        if not config["enabled"] or config["maxRequests"] <= 0:
            raise forbidden("Batch requests are not allowed.")
        items = _requests(e)
        errs = collect({"requests": lambda: (required(items), length(items, 0, config["maxRequests"]))})
        if errs:
            raise bad_request("Invalid batch request data.", errs)

        def respond(ev: BatchRequestEvent) -> None:
            seconds = config["timeout"] if config["timeout"] > 0 else 3
            deadline = time.monotonic() + seconds
            results = []
            # SQL past the deadline is interrupted; slow Python (a hook, bcrypt) is caught between requests
            with e.app.db.write() as conn, time_limit(conn, seconds):
                for i, item in enumerate(ev.batch):
                    if time.monotonic() > deadline:
                        raise bad_request("Batch transaction failed.")
                    try:
                        results.append(_run_one(e, router, item, _files(e, i)))
                    except Exception as err:
                        if time.monotonic() > deadline:
                            raise bad_request("Batch transaction failed.") from err
                        failed = {"code": "batch_request_failed", "message": "Batch request failed.", "response": to_api_error(err).to_json()}
                        raise ApiError(400, "Batch transaction failed.", {"requests": {str(i): failed}}) from err
            ev.response = e.json(200, results)

        return run_request_hook(e.app.hooks.batch_request, BatchRequestEvent(e, items), respond)
