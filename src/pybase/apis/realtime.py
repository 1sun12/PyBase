"""Realtime over SSE (``apis/realtime.go``).

``GET /api/realtime`` opens the stream and sends ``PB_CONNECT``. ``POST /api/realtime``
binds the caller's auth to the client and replaces its subscriptions. Record changes
are broadcast once their transaction commits, to every client whose subscription
rule (view rule for ``coll/id``, list rule for ``coll/*`` and ``coll``) lets it see them.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from starlette.responses import Response, StreamingResponse

from pybase.apis.errors import bad_request, forbidden, not_found, unauthorized
from pybase.apis.record_helpers import auth_export, enrich
from pybase.apis.router import RequestEvent, Router, dumps, bind_body
from pybase.core import records
from pybase.core.events import RecordEvent
from pybase.core.record import Record
from pybase.core.record_field_resolver import RecordFieldResolver, RequestInfo, can_access_record
from pybase.core.tokens import _key
from pybase.tools.dbx import Expr, SelectQuery
from pybase.tools.hook import Handler
from pybase.tools.picker import pick
from pybase.tools.search.filter import build_filter
from pybase.tools.subscriptions import Client, frame
from pybase.tools.validation import collect, length, required

__all__ = ["bind_realtime_api", "bind_realtime_events", "unset_clients_auth"]

log = logging.getLogger("pybase.realtime")

IDLE_TIMEOUT = 5 * 60
MAX_TIMEOUT = 30 * 60
HOOK_ID = "__pbRealtimeHook__"


def _same_auth(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return a is b
    return a.id == b.id and a.collection["id"] == b.collection["id"]


def _current(app: Any, rec: Record) -> Record | None:
    # ``rec`` may be out of date (the after hooks run without the write lock) or hold uncommitted changes
    try:
        return records.find_by_id(app, rec.collection["id"], rec.id)
    except LookupError:
        return None


def bind_realtime_api(router: Router) -> None:
    @router.get("/api/realtime")
    def connect(e: RequestEvent) -> Response:
        app = e.app
        client = Client(e.ip)

        async def stream() -> Any:
            loop = asyncio.get_running_loop()
            client.loop = loop
            app.subscriptions.register(client)
            try:
                yield frame(client.id, "PB_CONNECT", dumps({"clientId": client.id}).decode())
                deadline = loop.time() + MAX_TIMEOUT
                while (left := deadline - loop.time()) > 0:
                    try:
                        message = await asyncio.wait_for(client.queue.get(), min(IDLE_TIMEOUT, left))
                    except TimeoutError:
                        return  # idle or too old: the SDK reconnects on its own
                    if message is None:
                        return  # the server is stopping
                    yield frame(client.id, *message)
            finally:
                app.subscriptions.unregister(client.id)

        headers = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
        return StreamingResponse(stream(), media_type="text/event-stream", headers=headers)  # pyright: ignore[reportArgumentType]

    @router.post("/api/realtime")
    def set_subscriptions(e: RequestEvent) -> Response:
        body = bind_body(e, "")
        body = body if isinstance(body, dict) else {}
        client_id = body.get("clientId") if isinstance(body.get("clientId"), str) else ""
        subs = body.get("subscriptions") or []
        if not isinstance(subs, list) or not all(isinstance(s, str) for s in subs):
            raise bad_request()

        def each_sub() -> None:
            length(subs, 0, 1000)
            errs = collect({str(i): (lambda s=s: length(s, 0, 2500)) for i, s in enumerate(subs)})
            if errs:
                raise errs

        errs = collect({"clientId": lambda: (required(client_id), length(client_id, 1, 255)), "subscriptions": each_sub})
        if errs:
            raise bad_request("", errs)
        client = e.app.subscriptions.client(client_id)
        if client is None:
            raise not_found("Missing or invalid client id.")
        if client.auth is not None and not _same_auth(client.auth, e.auth):
            raise forbidden("The current and the previous request authorization don't match.")
        # shortcut: no realtime connect/subscribe/message hooks yet; add them when a user asks
        with e.app.subscriptions.auth_lock:  # a login that ends later finds this client, one that ended since the token check is refused
            auth = _current(e.app, e.auth) if e.auth is not None else None
            if e.auth is not None and (auth is None or _key(auth, "auth") != _key(e.auth, "auth")):
                raise unauthorized("The request requires valid record authorization token.")
            client.auth = auth
        client.unsubscribe()
        client.subscribe(*subs)
        return e.no_content()


# --- broadcasting -------------------------------------------------------------------------


def _can_access(app: Any, rec: Record, info: RequestInfo, rule: str | None) -> bool:
    """``realtimeCanAccessRecord``: the subscription rule, then the optional ``options.query.filter``."""
    conn = app.db.conn()
    try:
        if not can_access_record(conn, rec.collection, rec.id, info, rule):
            return False
        flt = info.query.get("filter", "")
        if not flt:
            return True
        if not info.is_superuser() and any(p in flt for p in ("@collection.", "@request.")):
            return False
        name = rec.collection["name"]
        q = SelectQuery(name, select=["(1)"])
        q.and_where(Expr(f"[[{name}.id]] = {{:rid}}", {"rid": rec.id}))
        resolver = RecordFieldResolver(conn, rec.collection, info, info.is_superuser())  # superusers may use hidden fields
        q.and_where(build_filter(flt, resolver))
        resolver.update_query(q)
        q.limit = 1
        return bool(q.all(conn))
    except Exception:  # noqa: BLE001 - a broken rule or filter just means no access
        return False


def messages_for(app: Any, action: str, rec: Record) -> list[tuple[Client, str, str]]:
    """Every ``(client, subscription, data)`` the change of ``rec`` should be delivered as."""
    col = rec.collection
    rules = {
        f"{col['name']}/{rec.id}?": col["viewRule"],
        f"{col['id']}/{rec.id}?": col["viewRule"],
        f"{col['name']}/*?": col["listRule"],
        f"{col['id']}/*?": col["listRule"],
        f"{col['name']}?": col["listRule"],
        f"{col['id']}?": col["listRule"],
    }
    out = []
    for client in app.subscriptions.clients():
        for prefix, rule in rules.items():
            for sub, options in client.subscriptions_with_prefix(prefix).items():
                info = RequestInfo("realtime", "GET", options["query"], options["headers"], {}, auth_export(client.auth))
                if not _can_access(app, rec, info, rule):
                    continue
                clean = rec.fresh()
                try:
                    enrich(app, [clean], info)
                except Exception:  # noqa: BLE001 - a failing enrich hook skips this client only
                    log.debug("realtime enrich failed", exc_info=True)
                    continue
                record = clean.public_export()
                if options["query"].get("fields"):
                    try:
                        record = pick(record, options["query"]["fields"])
                    except Exception:  # noqa: BLE001 - bad fields fall back to the whole record
                        pass
                out.append((client, sub, dumps({"action": action, "record": record}).decode()))
    return out


def unset_clients_auth(app: Any, collection_id: str, record_id: str | None = None) -> None:
    """Drop the auth of clients bound to a deleted or rotated auth record (or a whole collection)."""
    with app.subscriptions.auth_lock:
        for client in app.subscriptions.clients():
            auth = client.auth
            if auth is not None and auth.collection["id"] == collection_id and record_id in (None, auth.id):
                client.auth = None


def bind_realtime_events(app: Any) -> None:
    """Broadcast record changes and keep client auth in sync. Safe to call more than once."""
    hooks = app.hooks

    def send(messages: list[tuple[Client, str, str]]) -> None:
        for client, name, data in messages:
            client.send(name, data)

    def on_change(action: str) -> Any:
        def handler(e: RecordEvent) -> Any:
            if e.app.subscriptions.clients():
                with e.app.db.snapshot():  # check access on exactly the version that is sent
                    rec = _current(e.app, e.record)
                    messages = messages_for(e.app, action, rec) if rec else []
                send(messages)
            return e.next()

        return handler

    def on_delete(e: RecordEvent) -> Any:
        if e.app.subscriptions.clients():
            # what subscribers could see before the transaction: a cascade or batch may already have removed what the rules look at
            with e.app.db.snapshot():
                rec = _current(e.app, e.record)
                messages = messages_for(e.app, "delete", rec) if rec else []
            e.app.db.after_commit(lambda: send(messages))  # only if the delete commits
        return e.next()

    def on_auth_update(e: RecordEvent) -> Any:
        if e.record.collection["type"] == "auth" and e.app.subscriptions.clients():
            with e.app.subscriptions.auth_lock:  # read and assign together, so a slower update can't restore an older record
                rec = _current(e.app, e.record)
                for client in e.app.subscriptions.clients():
                    auth = client.auth
                    if auth is not None and auth.id == e.record.id and auth.collection["id"] == e.record.collection["id"]:
                        client.auth = rec if rec and auth.get("tokenKey") == rec.get("tokenKey") else None
        return e.next()

    def on_auth_delete(e: RecordEvent) -> Any:
        if e.record.collection["type"] == "auth":
            unset_clients_auth(e.app, e.record.collection["id"], e.record.id)
        return e.next()

    bindings = [
        ("record_after_create_success", -99, on_change("create")),
        ("record_after_update_success", -99, on_auth_update),  # first, so a revoked login misses this update too
        ("record_after_update_success", -98, on_change("update")),
        ("record_delete", 99, on_delete),
        ("record_after_delete_success", -99, on_auth_delete),
    ]
    for i, (name, priority, func) in enumerate(bindings):
        hooks[name].bind(Handler(func, id=f"{HOOK_ID}{i}", priority=priority))
