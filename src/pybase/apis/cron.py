"""``/api/crons``, superusers only (``apis/cron.go``)."""

from __future__ import annotations

from starlette.responses import Response

from pybase.apis.errors import not_found
from pybase.apis.middlewares import require_superuser
from pybase.apis.router import RequestEvent, Router

__all__ = ["bind_cron_api"]


def bind_cron_api(router: Router) -> None:
    @router.get("/api/crons")
    def list_jobs(e: RequestEvent) -> Response:
        require_superuser(e)
        return e.json(200, [{"id": j.id, "expression": j.expression} for j in e.app.cron.jobs()])

    @router.post("/api/crons/{id}")
    def run_job(e: RequestEvent) -> Response:
        require_superuser(e)
        if not e.app.cron.run(e.request.path_params["id"]):
            raise not_found("Missing or invalid cron job")
        return e.no_content()
