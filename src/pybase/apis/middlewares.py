"""Route guards (``apis/middlewares.go``)."""

from __future__ import annotations

from pybase.apis.errors import forbidden, unauthorized
from pybase.apis.router import RequestEvent

__all__ = ["require_superuser"]

SUPERUSERS = "_superusers"


def require_superuser(e: RequestEvent) -> None:
    """``RequireSuperuserAuth``: 401 for guests, 403 for records outside ``_superusers``."""
    if e.auth is None:
        raise unauthorized("The request requires valid record authorization token.")
    if e.auth.get("collectionName") != SUPERUSERS:
        raise forbidden("The authorized record is not allowed to perform this action.")
