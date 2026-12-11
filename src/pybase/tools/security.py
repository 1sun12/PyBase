"""Random strings. JWT and bcrypt arrive in M6."""

from __future__ import annotations

import secrets
import string

__all__ = ["ALPHANUMERIC", "random_string"]

ALPHANUMERIC = string.ascii_letters + string.digits


def random_string(length: int, alphabet: str = ALPHANUMERIC) -> str:
    """A cryptographically random string drawn from ``alphabet``."""
    return "".join(secrets.choice(alphabet) for _ in range(length))
