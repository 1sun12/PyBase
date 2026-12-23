"""Auth loading and route guards (``apis/middlewares.go``)."""

from __future__ import annotations

from typing import Any

from pybase.apis.errors import forbidden, unauthorized
from pybase.apis.rate_limit import ip_in_list
from pybase.apis.router import RequestEvent
from pybase.core.record import Record
from pybase.core.tokens import find_auth_record_by_token

__all__ = ["check_superuser_ip", "file_token_auth", "load_auth_token", "require_auth", "require_superuser", "superuser_ip_allowed", "token_from_request"]

SUPERUSERS = "_superusers"


def load_auth_token(e: RequestEvent) -> None:
    """``loadAuthToken``: the ``Authorization`` token (optional ``Bearer ``) becomes ``e.auth``.
    An invalid or expired token is a guest, not an error."""
    if e.auth is None:
        e.auth = find_auth_record_by_token(e.app, token_from_request(e))


def superuser_ip_allowed(app: Any, ip: str) -> bool:
    allowed = app.settings["superuserIPs"]
    return not allowed or ip_in_list(ip, allowed)


def check_superuser_ip(e: RequestEvent, collection: dict[str, Any]) -> None:
    """403 if ``collection`` is ``_superusers`` and this address isn't in the ``superuserIPs`` setting."""
    if collection["name"] == SUPERUSERS and not superuser_ip_allowed(e.app, e.ip):
        raise forbidden("Superusers aren't allowed from this IP address.")


def file_token_auth(e: RequestEvent) -> Record | None:
    """The owner of the ``?token=`` file token. The Authorization header doesn't count."""
    auth = find_auth_record_by_token(e.app, e.request.query_params.get("token", ""), "file")
    if auth is not None:
        check_superuser_ip(e, auth.collection)
    return auth


def token_from_request(e: RequestEvent) -> str:
    token = e.request.headers.get("authorization", "")
    return token[7:] if token[:7].lower() == "bearer " else token


def require_auth(e: RequestEvent) -> None:
    if e.auth is None:
        raise unauthorized("The request requires valid record authorization token.")


def require_superuser(e: RequestEvent) -> None:
    """``RequireSuperuserAuth``: 401 for guests, 403 for records outside ``_superusers``."""
    require_auth(e)
    if e.auth.collection["name"] != SUPERUSERS:
        raise forbidden("The authorized record is not allowed to perform this action.")
