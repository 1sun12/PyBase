"""``GET /api/health`` (``apis/health.go``)."""

from __future__ import annotations

from starlette.responses import Response

from pybase.apis.router import RequestEvent, Router

__all__ = ["bind_health_api"]


def bind_health_api(router: Router) -> None:
    @router.get("/api/health")
    def health(e: RequestEvent) -> Response:
        # shortcut: superusers get no extra diagnostics (canBackup, realIP); add them with the backups API
        return e.json(200, {"message": "API is healthy.", "code": 200, "data": {}})

    router.add("HEAD", "/api/health", health)
