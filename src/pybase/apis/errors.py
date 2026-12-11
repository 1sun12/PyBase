"""API errors in the shape ``{"data": {...}, "message": "...", "status": N}``.

A port of ``tools/router/error.go``.
"""

from __future__ import annotations

from typing import Any

from pybase.tools.validation import ValidationError, ValidationErrors, sentenize

__all__ = ["ApiError", "bad_request", "forbidden", "not_found", "to_api_error", "unauthorized"]

DEFAULT_MESSAGES = {
    400: "Something went wrong while processing your request.",
    401: "Missing or invalid authentication.",
    403: "You are not allowed to perform this request.",
    404: "The requested resource wasn't found.",
    413: "Request entity too large.",
    429: "Too Many Requests.",
    500: "Something went wrong while processing your request.",
}


class ApiError(Exception):
    def __init__(self, status: int, message: str = "", data: Any = None) -> None:
        self.status = status
        self.message = sentenize(message or DEFAULT_MESSAGES.get(status, ""))
        if isinstance(data, (ValidationError, ValidationErrors)):
            data = data.to_data() if isinstance(data, ValidationErrors) else {}
        self.data = data if isinstance(data, dict) else {}
        super().__init__(self.message)

    def to_json(self) -> dict[str, Any]:
        return {"data": self.data, "message": self.message, "status": self.status}


def bad_request(message: str = "", data: Any = None) -> ApiError:
    return ApiError(400, message, data)


def unauthorized(message: str = "", data: Any = None) -> ApiError:
    return ApiError(401, message, data)


def forbidden(message: str = "", data: Any = None) -> ApiError:
    return ApiError(403, message, data)


def not_found(message: str = "", data: Any = None) -> ApiError:
    return ApiError(404, message, data)


def to_api_error(exc: BaseException) -> ApiError:
    """``router.ToApiError``: ApiErrors pass through, "not found" becomes 404, anything else 400."""
    if isinstance(exc, ApiError):
        return exc
    if isinstance(exc, LookupError):
        return not_found()
    return bad_request(data=exc if isinstance(exc, ValidationErrors) else None)
