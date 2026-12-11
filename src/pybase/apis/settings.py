"""``/api/settings``, superusers only (``apis/settings.go``)."""

from __future__ import annotations

from starlette.responses import Response

from pybase.apis.errors import bad_request
from pybase.apis.middlewares import require_superuser
from pybase.apis.router import RequestEvent, Router, bind_body
from pybase.core import settings as S
from pybase.core.collection import BindError
from pybase.tools.validation import ValidationErrors

__all__ = ["bind_settings_api"]


def bind_settings_api(router: Router) -> None:
    @router.get("/api/settings")
    def view(e: RequestEvent) -> Response:
        require_superuser(e)
        return e.json(200, S.to_json(e.app.settings))

    @router.patch("/api/settings")
    def update(e: RequestEvent) -> Response:
        require_superuser(e)
        message = "An error occurred while loading the submitted data."
        body = bind_body(e, message)
        if not isinstance(body, dict):
            raise bad_request(message)
        try:
            e.app.save_settings(body)
        except BindError:
            raise bad_request(message) from None
        except ValidationErrors as err:
            raise bad_request("An error occurred while saving the new settings.", err) from None
        return e.json(200, S.to_json(e.app.settings))
