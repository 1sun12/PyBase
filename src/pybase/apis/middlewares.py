"""Auth loading and route guards (``apis/middlewares.go``)."""

from __future__ import annotations

from pybase.apis.errors import forbidden, unauthorized
from pybase.apis.router import RequestEvent
from pybase.core.tokens import find_auth_record_by_token

__all__ = ["load_auth_token", "token_from_request", "require_auth", "require_superuser"]

SUPERUSERS = "_superusers"


def load_auth_token(e: RequestEvent) -> None:
    """``loadAuthToken``: the ``Authorization`` token (optional ``Bearer ``) becomes ``e.auth``.
    An invalid or expired token is a guest, not an error."""
    if e.auth is None:
        e.auth = find_auth_record_by_token(e.app, token_from_request(e))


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
