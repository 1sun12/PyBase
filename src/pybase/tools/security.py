"""Random strings and HS256 JWTs (``tools/security``)."""

from __future__ import annotations

import secrets
import string
import time
from typing import Any

import jwt

__all__ = ["ALPHANUMERIC", "new_jwt", "parse_jwt", "parse_unverified_jwt", "random_string"]

ALPHANUMERIC = string.ascii_letters + string.digits


def random_string(length: int, alphabet: str = ALPHANUMERIC) -> str:
    """A cryptographically random string drawn from ``alphabet``."""
    return "".join(secrets.choice(alphabet) for _ in range(length))


def new_jwt(payload: dict[str, Any], key: str, seconds: int) -> str:
    """An HS256 token that expires in ``seconds``; ``payload`` is merged over ``exp``."""
    return jwt.encode({"exp": int(time.time()) + seconds, **payload}, key, algorithm="HS256")


def parse_jwt(token: str, key: str) -> dict[str, Any]:
    """Verify signature and expiry (HS256 only). Raises ``jwt.InvalidTokenError``, also without a numeric ``exp``."""
    claims = jwt.decode(token, key, algorithms=["HS256"], options={"require": ["exp"]})
    if not isinstance(claims["exp"], (int, float)):  # the library also accepts a number as text
        raise jwt.InvalidTokenError("exp must be a number")
    return claims


def parse_unverified_jwt(token: str) -> dict[str, Any]:
    """The claims without any check. Only for picking the verification key."""
    return jwt.decode(token, options={"verify_signature": False})
