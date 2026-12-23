"""``GET /api/health`` (``apis/health.go``)."""

from __future__ import annotations

from typing import Any

from starlette.responses import Response

from pybase.apis.record_helpers import is_superuser
from pybase.apis.router import RequestEvent, Router

__all__ = ["bind_health_api"]

_PROXY_HEADERS = ("CF-Connecting-IP", "Fly-Client-IP", "X-Forwarded-For")  # the usual ones, also when none is trusted yet


def bind_health_api(router: Router) -> None:
    @router.get("/api/health")
    def health(e: RequestEvent) -> Response:
        data: dict[str, Any] = {}
        if is_superuser(e):
            # the dashboard uses these to remind a superuser of a proxy that isn't set up
            names = [*e.app.settings["trustedProxy"]["headers"], *_PROXY_HEADERS]
            data = {
                "canBackup": e.app.backups.busy is None,
                "realIP": e.ip,
                "possibleProxyHeader": next((name for name in names if e.request.headers.get(name)), ""),
            }
        return e.json(200, {"message": "API is healthy.", "code": 200, "data": data})

    router.add("HEAD", "/api/health", health)
