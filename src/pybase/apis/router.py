"""The HTTP layer: a small router on Starlette.

Handlers are plain ``def`` functions taking a ``RequestEvent``. They run in Starlette's
thread pool, because the database is synchronous. A handler returns a ``Response``
(``e.json(...)``, ``e.no_content()``) or raises an ``ApiError``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from pybase.apis.errors import ApiError, bad_request, to_api_error

__all__ = ["RequestEvent", "Router", "build_asgi", "dumps"]

log = logging.getLogger("pybase")

DEFAULT_MAX_BODY_SIZE = 32 << 20
CORS_METHODS = "GET,HEAD,PUT,PATCH,POST,DELETE"
SECURITY_HEADERS = [
    (b"x-xss-protection", b"1; mode=block"),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"SAMEORIGIN"),
    (b"cross-origin-opener-policy", b"same-origin"),
]

Handler = Callable[["RequestEvent"], Response | None]


def dumps(data: Any) -> bytes:
    """Compact JSON without HTML or non-ASCII escaping, like Go's json v2."""
    return json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode()


def json_response(status: int, data: Any) -> Response:
    return Response(dumps(data), status_code=status, media_type="application/json")


class RequestEvent:
    """What a handler gets: the app, the request, its body and the authenticated record."""

    def __init__(self, app: Any, request: Request, body: bytes) -> None:
        self.app = app
        self.request = request
        self.raw_body = body
        self.auth: Any = None  # the authenticated Record, or None for guests

    def json_body(self) -> Any:
        """The parsed JSON body. An empty body is ``{}``; malformed JSON raises ``ValueError``."""
        if not self.raw_body:
            return {}
        content_type = self.request.headers.get("content-type", "")
        if content_type and "json" not in content_type:
            raise ValueError(f"unsupported content type {content_type!r}")
        return json.loads(self.raw_body)

    def json(self, status: int, data: Any) -> Response:
        """A JSON response. On success, the ``fields`` query param picks which keys are sent."""
        raw = self.request.query_params.get("fields", "")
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


def error_response(exc: BaseException) -> Response:
    err = to_api_error(exc)
    if not isinstance(exc, ApiError):
        log.debug("request error", exc_info=exc)
    return json_response(err.status, err.to_json())


def build_asgi(app: Any, router: Router, load_auth: Callable[[RequestEvent], None] | None = None) -> ASGIApp:
    """The ASGI app: routes, the API error handling, CORS, security headers and body limit."""

    def endpoint(handler: Handler) -> Callable[[Request], Any]:
        async def run(request: Request) -> Response:
            try:
                body = await request.body()
                e = RequestEvent(app, request, body)
                if load_auth is not None:
                    await run_in_threadpool(load_auth, e)
                response = await run_in_threadpool(handler, e)
                return response if response is not None else Response(status_code=204)
            except Exception as exc:  # noqa: BLE001 - every error becomes an API-shaped response
                return error_response(exc)

        return run

    routes = [Route(path, endpoint(handler), methods=[method]) for method, path, handler in router.routes]

    async def http_error(request: Request, exc: Exception) -> Response:
        # unknown routes and unregistered methods are both 404
        status = exc.status_code if isinstance(exc, HTTPException) and exc.status_code not in (404, 405) else 404
        return json_response(status, ApiError(status).to_json())

    async def server_error(request: Request, exc: Exception) -> Response:
        log.exception("unhandled error", exc_info=exc)
        return json_response(500, ApiError(500).to_json())

    starlette = Starlette(routes=routes, exception_handlers={HTTPException: http_error, Exception: server_error})
    return Middleware(starlette)


class Middleware:
    """CORS, security headers and the body limit, as plain ASGI (safe for SSE streaming)."""

    def __init__(self, app: ASGIApp, max_body_size: int = DEFAULT_MAX_BODY_SIZE) -> None:
        self.app = app
        self.max_body_size = max_body_size

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
        origin = headers.get("origin")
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
                if "access-control-request-headers" in headers:
                    extra.append((b"access-control-allow-headers", headers["access-control-request-headers"].encode()))
            await send({"type": "http.response.start", "status": 204, "headers": extra + SECURITY_HEADERS})
            await send({"type": "http.response.body", "body": b""})
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = list(message.get("headers", [])) + extra + SECURITY_HEADERS
            await send(message)

        length = headers.get("content-length", "")
        if length.isdigit() and int(length) > self.max_body_size:
            await json_response(413, ApiError(413).to_json())(scope, receive, send_with_headers)
            return

        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_body_size:
                    raise ApiError(413)
            return message

        await self.app(scope, limited_receive, send_with_headers)


def parse_json_body(e: RequestEvent, message: str) -> Any:
    """``BindBody`` for JSON: a malformed body becomes 400 with ``message``."""
    try:
        return e.json_body()
    except ValueError:
        raise bad_request(message) from None
