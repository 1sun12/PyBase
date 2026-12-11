"""Value helpers."""

from __future__ import annotations

from datetime import UTC, datetime

__all__ = ["datetime_now"]


def datetime_now() -> str:
    """The current UTC time in the storage format, ``2006-01-02 15:04:05.000Z``."""
    now = datetime.now(UTC)
    return now.strftime("%Y-%m-%d %H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"
