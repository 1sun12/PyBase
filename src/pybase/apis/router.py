"""The HTTP layer: a small router on Starlette.

Handlers are plain ``def`` functions taking a ``RequestEvent``. They run in Starlette's
thread pool, because the database is synchronous. A handler returns a ``Response``
(``e.json(...)``, ``e.no_content()``) or raises an ``ApiError``.
"""

from __future__ import annotations

import functools
import ipaddress
import json
import logging
import re
import time
from decimal import Decimal
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, unquote

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.datastructures import FormData, UploadFile
from starlette.routing import Match, Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from pybase.apis.errors import ApiError, bad_request, to_api_error
from pybase.core import logs
from pybase.core.records import RecordError
from pybase.tools.filesystem import File
from pybase.tools.limiter import Shares
from pybase.tools.types import json_loads
from pybase.tools.validation import ValidationErrors

__all__ = ["RequestEvent", "Router", "build_asgi", "dumps"]

log = logging.getLogger("pybase")

DEFAULT_MAX_BODY_SIZE = 32 << 20
WORKERS = 40  # the threads for all handlers, the default of Starlette's pool
BODY_MEMORY = 256 << 20  # what all request bodies may take at once
ADDRESS_MEMORY = 32 << 20  # and those of one address
SMALL_BODY = 64 << 10  # these don't count: a connection takes about as much anyway
BODY_WAIT = 30  # seconds a large body waits for the memory
MAX_PARALLEL = 10  # handlers one address may run at once, or fewer when others are busy too (Shares)
LOG_KEY = "pybase.log"  # in the ASGI scope: what the request log needs to know from the route
MAX_LOGGED_URL = 3000
PROXY_HEADERS = (  # what proxies add to a request
    "X-Forwarded-For", "X-Real-IP", "Forwarded", "CF-Connecting-IP", "Fly-Client-IP", "True-Client-IP", "X-Forwarded-Host", "X-Forwarded-Proto", "Via",
)  # fmt: skip
CORS_METHODS = "GET,HEAD,PUT,PATCH,POST,DELETE"
SECURITY_HEADERS = [
    (b"x-xss-protection", b"1; mode=block"),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"SAMEORIGIN"),
    (b"cross-origin-opener-policy", b"same-origin"),
]

_JSON_HEADERS = {"Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'"}  # data is never a page

Handler = Callable[["RequestEvent"], Response | None]


def dumps(data: Any) -> bytes:
    """Compact JSON without HTML or non-ASCII escaping, like Go's json v2."""
    return json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode()


def json_response(status: int, data: Any) -> Response:
    return Response(dumps(data), status_code=status, media_type="application/json", headers=_JSON_HEADERS)


JSON_PAYLOAD_KEY = "@jsonPayload"
_FORM_TYPES = ("multipart/form-data", "application/x-www-form-urlencoded")
_NUMBER_CHARS = re.compile(r"^[\-\.\d]+$")


def _plain_ip(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """Parse an IP; an IPv4 address written as IPv6 becomes plain IPv4."""
    ip = ipaddress.ip_address(text)
    return getattr(ip, "ipv4_mapped", None) or ip


class RequestEvent:
    """What a handler gets: the app, the request, its body and the authenticated record."""

    def __init__(self, app: Any, request: Request, body: bytes) -> None:
        self.app = app
        self.request = request
        self.raw_body = body
        self.auth: Any = None  # the authenticated Record, or None for guests
        self.form: Any = None  # the parsed multipart/urlencoded form, if the body is one
        self.form_error: Exception | None = None
        self.info_context = "default"  # what API rules see as @request.context
        self.body_data: dict[str, Any] | None = None  # an already parsed body (batch requests)
        self._files: dict[str, list[File]] | None = None

    @property
    def ip(self) -> str:
        """The client's IP: from a ``trustedProxy`` header if one is set up, else the connection's."""
        return self.ip_with(self.app.settings["trustedProxy"])

    def ip_with(self, config: dict[str, Any]) -> str:
        """``ip``, if ``config`` were the ``trustedProxy`` setting."""
        if ip := self._forwarded_ip(config):
            return ip
        host = self.request.client.host if self.request.client else ""
        try:
            return str(_plain_ip(host))
        except ValueError:
            return host

    @property
    def unknown_proxy(self) -> str:
        """The header that shows that this request came through a proxy that ``trustedProxy`` doesn't cover, or "".

        Then ``ip`` is probably the proxy's address, and the same for all its visitors.
        """
        if self._forwarded_ip(self.app.settings["trustedProxy"]):
            return ""
        return next((name for name in PROXY_HEADERS if name in self.request.headers), "")

    def _forwarded_ip(self, config: dict[str, Any]) -> str:
        """The client's IP from the headers in ``config``, or "" if none of them holds one."""
        for name in config["headers"]:
            values = self.request.headers.getlist(name)
            parts = values[-1].split(",") if values else []  # the last header is the one the proxy wrote
            for part in parts if config["useLeftmostIP"] else reversed(parts):
                try:
                    return str(_plain_ip(part.strip()))
                except ValueError:
                    continue
        return ""

    @functools.cached_property
    def query(self) -> dict[str, str]:
        """The query parameters. Of a repeated one, the first value counts, so that the rules check the value that is used."""
        return dict(reversed(self.request.query_params.multi_items()))

    @property
    def files(self) -> dict[str, list[File]]:
        """The uploaded files of a multipart body, by form key."""
        if self._files is None:
            self._files = {}
            for key, value in self.form.multi_items() if self.form is not None else []:
                if isinstance(value, UploadFile) and value.filename:
                    self._files.setdefault(key, []).append(File(value.file, value.filename))
        return self._files

    def json_body(self) -> Any:
        """The parsed JSON body. An empty body is ``{}``; malformed JSON raises ``ValueError``."""
        if not self.raw_body:
            return {}
        content_type = self.request.headers.get("content-type", "")
        if content_type and "json" not in content_type:
            raise ValueError(f"unsupported content type {content_type!r}")
        return json_loads(self.raw_body)

    def json(self, status: int, data: Any) -> Response:
        """A JSON response. On success, the ``fields`` query param picks which keys are sent."""
        raw = self.query.get("fields", "")
        if raw and 200 <= status < 300:
            from pybase.tools.picker import pick  # local import keeps the router free of search deps

            try:
                data = pick(data, raw)
            except ValueError as err:
                raise bad_request(str(err)) from None
        return json_response(status, data)

    def no_content(self) -> Response:
        return Response(status_code=204)


class Router:
    """Collects routes. ``@router.get("/api/x/{id}")`` registers a handler."""

    def __init__(self) -> None:
        self.routes: list[tuple[str, str, Handler]] = []
        self.builtin = 0  # how many of the first routes are PyBase's own

    def add(self, method: str, path: str, handler: Handler) -> Handler:
        self.routes.append((method.upper(), path, handler))
        return handler

    def _decorator(self, method: str, path: str) -> Callable[[Handler], Handler]:
        return lambda handler: self.add(method, path, handler)

    def get(self, path: str) -> Callable[[Handler], Handler]:
        return self._decorator("GET", path)

    def post(self, path: str) -> Callable[[Handler], Handler]:
        return self._decorator("POST", path)

    def patch(self, path: str) -> Callable[[Handler], Handler]:
        return self._decorator("PATCH", path)

    def put(self, path: str) -> Callable[[Handler], Handler]:
        return self._decorator("PUT", path)

    def delete(self, path: str) -> Callable[[Handler], Handler]:
        return self._decorator("DELETE", path)


class _Multipart(MultiPartParser):
    """Starlette's parser takes a body that stops short, and leaves out what was cut."""

    ended = False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.files: list[UploadFile] = []
        self.spilled: set[UploadFile] = set()

    def on_headers_finished(self) -> None:
        super().on_headers_finished()
        if self._current_part.file is not None:
            self.files.append(self._current_part.file)

    def on_disk(self) -> int:
        """How many bytes are in temporary files. Files up to ``spool_max_size`` stay in memory, unless it runs short."""
        return sum(f.size or 0 for f in self.files if (f.size or 0) > self.spool_max_size or f in self.spilled)

    def spill(self) -> None:
        """Move files from memory to the disk. Only some of them, because each takes one of the process's open files."""
        for f in self.files:
            if len(self.spilled) < 32 and SMALL_BODY < (f.size or 0) <= self.spool_max_size and f not in self.spilled:
                f.file.rollover()  # pyright: ignore[reportAttributeAccessIssue]
                self.spilled.add(f)

    def on_end(self) -> None:  # called only for the closing boundary
        self.ended = True

    async def parse(self) -> FormData:
        form = await super().parse()
        if not self.ended:
            await form.close()
            raise MultiPartException("The multipart body is cut off.")
        return form


class _BodyMemory:
    """The memory that the body of one request holds."""

    def __init__(self, shares: Shares, visitor: tuple[str, str]) -> None:
        self.shares, self.visitor = shares, visitor
        self.held = 0

    def try_hold(self, amount: int) -> bool:
        """Hold ``amount`` bytes instead of what it held before, if there is room."""
        amount = amount if amount > SMALL_BODY else 0
        if amount > self.held and not self.shares.try_take(self.visitor, amount - self.held, self.held):
            return False
        if amount < self.held:
            self.shares.give_back(self.visitor, self.held - amount)
        self.held = amount
        return True

    async def hold(self, amount: int) -> None:
        """Like ``try_hold``, but wait for the room. Meanwhile nothing more is read."""
        if not self.try_hold(amount):
            try:
                await self.shares.take(self.visitor, amount - self.held, self.held, BODY_WAIT)
            except TimeoutError:
                raise ApiError(429, "Too many large requests at the same time.") from None
            self.held = amount


async def _read_body(e: RequestEvent, memory: _BodyMemory) -> None:
    """Fill ``e.raw_body`` or ``e.form``. ``memory`` holds what that takes."""
    request, received, form = e.request, 0, None
    content_type = request.headers.get("content-type", "").lower()
    length = request.headers.get("content-length", "")
    expected = int(length) if length.isdigit() else DEFAULT_MAX_BODY_SIZE

    async def receive() -> Message:
        nonlocal received
        if form is not None and not memory.try_hold(received - form.on_disk()):
            await run_in_threadpool(form.spill)
            await memory.hold(received - form.on_disk())
        message = await request.receive()
        received += len(message.get("body", b""))
        if form is None and received > SMALL_BODY:
            if received > max(expected, DEFAULT_MAX_BODY_SIZE):  # only without a content-length
                raise ApiError(413)
            # take it all before the rest is read: bodies that each wait for a bit more would wait for each other
            await memory.hold(max(expected, received))
        return message

    e.request = Request(request.scope, receive)
    if content_type.startswith("multipart/form-data"):
        form = _Multipart(request.headers, e.request.stream(), max_part_size=DEFAULT_MAX_BODY_SIZE)
    else:
        e.raw_body = await e.request.body()
    if content_type.startswith(_FORM_TYPES):
        try:
            e.form = await (form.parse() if form is not None else e.request.form())
        except ApiError:  # a limit
            raise
        except Exception as err:  # noqa: BLE001 - reported by bind_body as a bad request
            e.form_error = err


def error_response(exc: BaseException) -> Response:
    err = to_api_error(exc)
    if not isinstance(exc, ApiError):
        log.debug("request error", exc_info=exc)
    return json_response(err.status, err.to_json())


def build_asgi(
    app: Any,
    router: Router,
    before: Callable[[RequestEvent, str], None] | None = None,
    body_limit: Callable[[str, str], int] | None = None,
) -> ASGIApp:
    """The ASGI app: routes, the API error handling, CORS, security headers and body limit.

    ``before(e, route)`` runs ahead of every handler, and before the body is read.
    """
    from pybase.apis.rate_limit import _visitor  # local import: rate_limit imports this module

    workers = Shares(WORKERS, MAX_PARALLEL)
    bodies = Shares(BODY_MEMORY, ADDRESS_MEMORY)

    def endpoint(handler: Handler, route: str, custom: bool) -> Callable[[Request], Any]:
        async def run(request: Request) -> Response:
            e = request.scope[LOG_KEY]["event"] = RequestEvent(app, request, b"")
            in_custom = False
            memory = None
            try:
                if before is not None:
                    await run_in_threadpool(before, e, route)
                if not custom and request.method in ("POST", "PATCH"):
                    e.json(200, {})  # refuses a wrong `fields` now, not once something is saved
                visitor = _visitor(e.ip)
                memory = _BodyMemory(bodies, visitor)
                await _read_body(e, memory)
                async with workers.place(visitor):  # the rest wait here, without holding a thread
                    in_custom = custom
                    response = await run_in_threadpool(handler, e)
                return response if response is not None else Response(status_code=204)
            except Exception as exc:  # noqa: BLE001 - every error becomes an API-shaped response
                request.scope[LOG_KEY]["error"] = exc
                # in an app's own route, only these are answers; anything else is a bug. A missing
                # record is a plain LookupError, while KeyError and IndexError are subclasses.
                if in_custom and not isinstance(exc, (ApiError, ValidationErrors, RecordError)) and type(exc) is not LookupError:
                    log.error("error in the route %s", route, exc_info=exc)
                    return json_response(500, ApiError(500).to_json())
                return error_response(exc)
            finally:
                if e.form is not None:
                    await e.form.close()
                if memory is not None:
                    memory.try_hold(0)

        return run

    seen: set[tuple[str, str]] = set()
    for method, path, _ in router.routes:
        key = (method, re.sub(r"\{\w+", "{", path))  # {id} and {name} match the same requests
        if key in seen:
            log.warning("the route %s %s is never called: an earlier one has the same method and path", method, path)
        seen.add(key)

    routes = [
        Route(path, endpoint(handler, path, i >= router.builtin), methods=[method])
        for i, (method, path, handler) in enumerate(router.routes)
    ]

    async def http_error(request: Request, exc: Exception) -> Response:
        # unknown routes and unregistered methods are both 404
        status = exc.status_code if isinstance(exc, HTTPException) and exc.status_code not in (404, 405) else 404
        if isinstance(exc, HTTPException) and exc.status_code == 404 and (url := _other_slash(request, routes)):
            return RedirectResponse(url)
        return json_response(status, ApiError(status).to_json())

    async def server_error(request: Request, exc: Exception) -> Response:
        request.scope[LOG_KEY]["error"] = exc
        log.exception("unhandled error", exc_info=exc)
        return json_response(500, ApiError(500).to_json())

    starlette = Starlette(routes=routes, exception_handlers={HTTPException: http_error, Exception: server_error})
    starlette.router.redirect_slashes = False  # it decodes the address, see _other_slash
    return Middleware(app, starlette, body_limit)


def _other_slash(request: Request, routes: list[Route]) -> str:
    """The address with a slash added to its end, or without the ones there, if a route has that one. Else "".

    It stays encoded, and an encoded slash doesn't count: ``records/..%2F`` would become ``records/..``, which clients
    shorten, so a request for a record would reach its collection. It has no scheme and host, because behind a proxy
    the server doesn't know that the client uses https, and the next request would send its login unencrypted.
    """
    raw = request.scope.get("raw_path") or quote(request.scope["path"]).encode()
    other = raw.rstrip(b"/") if raw.endswith(b"/") else raw + b"/"
    scope = {**request.scope, "path": unquote(other)}
    # a client would read what follows two slashes as a host
    if not other or other.startswith(b"//") or all(route.matches(scope)[0] is Match.NONE for route in routes):
        return ""
    query = request.url.query
    return quote(other, safe="/%") + (f"?{query}" if query else "")


def _text(raw: bytes, limit: int = 2000) -> str:
    return raw[:limit].decode(errors="replace")


def skip_success_log(e: RequestEvent) -> None:
    """Store this request in the log only if it fails (``SkipSuccessActivityLog``)."""
    e.request.scope[LOG_KEY]["quiet"] = True


def log_account(e: RequestEvent, rec: Any) -> None:
    """Remember for the log which account this request tries to log in to."""
    e.request.scope.setdefault(LOG_KEY, {})["account"] = rec  # an app may call `auth_response` with a request of its own


def log_request(app: Any, scope: Scope, headers: dict[bytes, bytes], status: int, seconds: float) -> None:
    """Queue the log entry of an answered request. Its keys are the reference server's (``logRequest``)."""
    if app.logs is None or (status < 400 and scope[LOG_KEY].get("quiet")):
        return
    config, exc, e = app.settings["logs"], scope[LOG_KEY].get("error"), scope[LOG_KEY].get("event")
    path = scope.get("raw_path") or scope["path"].encode()
    url = logs.hide_tokens(_text(path + (b"?" + scope["query_string"] if scope["query_string"] else b""), MAX_LOGGED_URL * 4))[:MAX_LOGGED_URL]
    data: dict[str, Any] = {
        "type": "request",
        "method": scope["method"][:50],
        "status": status,
        "execTime": round(seconds * 1000, 3),  # milliseconds
        "auth": e.auth.collection["name"] if e and e.auth else "",
    }
    # for ordinary visitors only if `logAuthId` is on, but what superusers do and who is under attack must be known
    if e and e.auth and (config["logAuthId"] or e.auth.collection["name"] == "_superusers"):
        data["authId"] = e.auth.id
    account = scope[LOG_KEY].get("account")
    if account and (config["logAuthId"] or status >= 400 or account.collection["name"] == "_superusers"):
        data["loginId"] = account.id
    if config["logIP"]:
        data["userIP"] = (e or RequestEvent(app, Request(scope), b"")).ip
        data["remoteIP"] = scope["client"][0] if scope.get("client") else ""
    data["url"] = url
    if status >= 400:
        known = to_api_error(exc) if exc else ApiError(status)
        data["error"] = known.message if exc is None or isinstance(exc, (ApiError, ValidationErrors)) else f"{type(exc).__name__}: {exc}"
        data["details"] = known.data
    data["referer"] = logs.hide_tokens(_text(headers.get(b"referer", b""), 8000))[:2000]
    data["userAgent"] = _text(headers.get(b"user-agent", b""))
    app.logs.add(logs.ERROR if status >= 400 else logs.INFO, logs.request_message(data["method"], url), data)


class Middleware:
    """CORS, security headers, the body limit and the request log, as plain ASGI (safe for SSE streaming)."""

    def __init__(self, pb: Any, app: ASGIApp, body_limit: Callable[[str, str], int] | None = None) -> None:
        self.pb = pb
        self.app = app
        self.body_limit = body_limit  # (method, path) -> bytes, for routes that allow more than the default

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.lower(): v for k, v in scope["headers"]}  # bytes: clients may send any
        origin = headers.get(b"origin")
        extra: list[tuple[bytes, bytes]] = [(b"vary", b"Origin")]
        if origin:
            extra.append((b"access-control-allow-origin", b"*"))

        if scope["method"] == "OPTIONS":
            if origin:
                extra += [
                    (b"vary", b"Access-Control-Request-Method"),
                    (b"vary", b"Access-Control-Request-Headers"),
                    (b"access-control-allow-methods", CORS_METHODS.encode()),
                ]
                if b"access-control-request-headers" in headers:
                    extra.append((b"access-control-allow-headers", headers[b"access-control-request-headers"]))
            await send({"type": "http.response.start", "status": 204, "headers": extra + SECURITY_HEADERS})
            await send({"type": "http.response.body", "body": b""})
            return

        security = SECURITY_HEADERS
        if scope["path"].startswith("/api/files/"):  # uploaded files may be embedded in other sites
            security = [h for h in SECURITY_HEADERS if h[0] != b"x-frame-options"]

        status, started = 0, time.perf_counter()
        scope[LOG_KEY] = {}

        async def send_with_headers(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                sent = list(message.get("headers", []))
                if scope["path"].startswith("/api/") and all(k.lower() != b"cache-control" for k, _ in sent):
                    sent.append((b"cache-control", b"no-store"))  # answers can hold personal data and logins
                message["headers"] = sent + extra + security
            await send(message)

        limit: int | None = None

        async def too_large(size: int) -> bool:
            nonlocal limit
            if size <= DEFAULT_MAX_BODY_SIZE or self.body_limit is None:
                return size > DEFAULT_MAX_BODY_SIZE
            if limit is None:  # needs the database, so it's only looked up for large bodies
                limit = await run_in_threadpool(self.body_limit, scope["method"], scope["path"])
            return size > limit

        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if await too_large(received):
                    raise ApiError(413)
            return message

        try:
            length = headers.get(b"content-length", b"")
            if length.isdigit() and await too_large(int(length)):
                await json_response(413, ApiError(413).to_json())(scope, receive, send_with_headers)
            else:
                await self.app(scope, limited_receive, send_with_headers)
        finally:
            try:
                log_request(self.pb, scope, headers, status, time.perf_counter() - started)
            except Exception:  # noqa: BLE001 - the request has its answer already
                log.warning("failed to log a request", exc_info=True)


def bind_body(e: RequestEvent, message: str) -> Any:
    """``BindBody``: a JSON body, or a multipart/urlencoded form turned into the same shape.

    Form values are inferred like the reference server does ("true" is a bool, "12" a number
    when it prints back the same, repeated keys become lists), then every ``@jsonPayload``
    part is merged over them. Uploaded files are in ``e.files``. A malformed body becomes 400 with ``message``.
    """
    if e.body_data is not None:
        return dict(e.body_data)
    if e.form_error is not None:
        raise bad_request(message)
    if e.form is None:
        try:
            return e.json_body()
        except ValueError:
            raise bad_request(message) from None
    data: dict[str, Any] = {}
    for key in dict.fromkeys(e.form.keys()):
        # a file input left empty is sent as a file without a name, and means an empty value
        values = ["" if isinstance(v, UploadFile) else v for v in e.form.getlist(key) if not (isinstance(v, UploadFile) and v.filename)]
        if key == JSON_PAYLOAD_KEY or not values:
            continue
        data[key] = infer_value(values[0]) if len(values) == 1 else [infer_value(v) for v in values]
    for payload in e.form.getlist(JSON_PAYLOAD_KEY):
        try:
            extra = json_loads(payload)
        except (TypeError, ValueError, AttributeError):  # also when the part is a file
            raise bad_request(message) from None
        if not isinstance(extra, dict):
            raise bad_request(message)
        data.update(extra)
    return data


def infer_value(raw: str) -> Any:
    """``inferValue``: plain form strings to bools and numbers, only when that loses nothing."""
    if raw in ("true", "false"):
        return raw == "true"
    if raw and (raw[0] == "-" or raw[0].isdigit()) and _NUMBER_CHARS.match(raw):
        try:
            v = float(raw)
        except ValueError:
            return raw
        if _format_float(v) == raw:
            return int(raw) if v.is_integer() and "." not in raw else v
    return raw


def _format_float(v: float) -> str:
    """Go's ``FormatFloat(v, 'f', -1, 64)``: the shortest round-trip digits, never an exponent."""
    text = format(Decimal(repr(v)), "f")
    return text.removesuffix(".0") if text.endswith(".0") else text
