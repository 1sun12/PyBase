"""Value helpers."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

__all__ = ["datetime_now", "json_loads"]


def datetime_now() -> str:
    """The current UTC time in the storage format, ``2006-01-02 15:04:05.000Z``."""
    now = datetime.now(UTC)
    return now.strftime("%Y-%m-%d %H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def json_loads(text: str | bytes) -> Any:
    """Parse JSON that can be sent back: ``ValueError`` for NaN, Infinity, lone surrogates or extreme nesting.

    Python's parser accepts all of these, and a stored one breaks every response that contains it.
    """
    try:
        value = json.loads(text.decode() if isinstance(text, bytes) else text)
        wrapped = value
        for _ in range(100):  # room for the levels a response adds (list, record, expand)
            wrapped = [wrapped]
        json.dumps(wrapped, ensure_ascii=False, allow_nan=False).encode()
    except RecursionError:
        raise ValueError("the JSON is nested too deeply") from None
    return value
