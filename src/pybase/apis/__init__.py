"""The HTTP API."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from starlette.types import ASGIApp

from pybase.apis.backup import UPLOAD, bind_backup_api, check_upload
from pybase.apis.batch import bind_batch_api
from pybase.apis.collection import bind_collection_api
from pybase.apis.cron import bind_cron_api
from pybase.apis.file import bind_file_api, body_limit
from pybase.apis.health import bind_health_api
from pybase.apis.errors import unauthorized
from pybase.apis.logs import bind_logs_api
from pybase.apis.middlewares import check_superuser_ip, load_auth_token, token_from_request
from pybase.apis.rate_limit import check_rate_limit
from pybase.apis.realtime import bind_realtime_api, bind_realtime_events
from pybase.apis.record_auth import bind_record_auth_api
from pybase.apis.record_crud import bind_record_crud_api
from pybase.apis.record_email import bind_record_email_api
from pybase.apis.record_oauth2 import bind_record_oauth2_api
from pybase.apis.record_otp import bind_record_otp_api
from pybase.apis.router import RequestEvent, Router, build_asgi
from pybase.apis.settings import bind_settings_api
from pybase.apis.sql import bind_sql_api
from pybase.apis.ui import bind_ui
from pybase.apis.webhooks import bind_webhooks_api

__all__ = ["new_router", "new_asgi"]


def new_router() -> Router:
    """A router with PyBase's built-in routes (``apis.NewRouter``)."""
    router = Router()
    bind_health_api(router)
    bind_collection_api(router)
    bind_record_crud_api(router)
    bind_record_auth_api(router)
    bind_record_email_api(router)
    bind_record_otp_api(router)
    bind_record_oauth2_api(router)
    bind_realtime_api(router)
    bind_file_api(router)
    bind_settings_api(router)
    bind_batch_api(router)
    bind_cron_api(router)
    bind_backup_api(router)
    bind_logs_api(router)
    bind_webhooks_api(router)
    bind_sql_api(router)
    bind_ui(router)
    router.builtin = len(router.routes)
    return router


def new_asgi(app: Any, router: Router | None = None, load_auth: Callable[[RequestEvent], None] | None = None) -> ASGIApp:
    bind_realtime_events(app)
    load = load_auth or load_auth_token

    def before(e: RequestEvent, route: str) -> None:
        load(e)
        if e.auth is not None:
            check_superuser_ip(e, e.auth.collection)
        check_rate_limit(e, route)
        # last, so a custom loader and the rate limits come first; routes outside /api/ may use their own scheme
        if e.auth is None and route.startswith("/api/") and token_from_request(e):
            raise unauthorized("", {})
        if route == UPLOAD:
            check_upload(e)

    return build_asgi(app, router or new_router(), before, lambda method, path: body_limit(app, method, path))
