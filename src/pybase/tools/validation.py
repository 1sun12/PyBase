"""Validation errors with ozzo-validation's codes, which the API returns.

A ``ValidationError`` is one failed rule. ``ValidationErrors`` maps keys (field names,
list indexes) to errors and can nest. ``to_data()`` gives the JSON the API sends under
``data``: ``{"key": {"code", "message", "params"?}}``.
"""

from __future__ import annotations

import re
from typing import Any

__all__ = ["ValidationError", "ValidationErrors", "fmt", "sentenize"]

_PARAM = re.compile(r"\{\{\.(\w+)\}\}")


def fmt(value: Any) -> str:
    """Format a value the way Go's text/template prints it (5.0 → "5")."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, bool):
        return str(value).lower()
    return str(value)


def sentenize(text: str) -> str:
    """``inflector.Sentenize``: trim, capitalize the first letter and end with a period."""
    text = text.strip()
    if not text:
        return ""
    text = text[0].upper() + text[1:]
    return text if text[-1] in ".?!" else text + "."


class ValidationError(Exception):
    """One failed rule. ``message`` may hold ``{{.param}}`` placeholders, filled from ``params``."""

    def __init__(self, code: str, message: str, params: dict[str, Any] | None = None) -> None:
        self.code, self.template, self.params = code, message, params or {}
        super().__init__(self.message)

    @property
    def message(self) -> str:
        return _PARAM.sub(lambda m: fmt(self.params.get(m.group(1), "")), self.template)

    def to_data(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "message": sentenize(self.message)}
        if self.params:
            out["params"] = self.params
        return out


class ValidationErrors(Exception):
    """Errors keyed by field name or index. Values are ``ValidationError`` or nested ``ValidationErrors``."""

    def __init__(self, errors: dict[str, ValidationError | ValidationErrors] | None = None) -> None:
        self.errors = dict(errors or {})
        super().__init__("; ".join(f"{k}: {v}" for k, v in self.errors.items()))

    def __bool__(self) -> bool:
        return bool(self.errors)

    def to_data(self) -> dict[str, Any]:
        return {k: v.to_data() for k, v in self.errors.items()}


# Rules shared across the codebase, as in ozzo's built-ins.
REQUIRED = ("validation_required", "cannot be blank")
UNSUPPORTED = ("validation_unsupported_value_type", "Invalid or unsupported value type.")


def is_empty(value: Any) -> bool:
    """ozzo's notion of an empty value: zero numbers, "", False, None, empty collections."""
    return value is None or value is False or value == 0 or (hasattr(value, "__len__") and len(value) == 0)


def required(value: Any) -> None:
    if is_empty(value):
        raise ValidationError(*REQUIRED)


def length(value: Any, min: int, max: int) -> None:
    """ozzo ``Length``: skips empty values, counts ``len()``."""
    if is_empty(value):
        return
    n = len(value)
    if (min and n < min) or (max and n > max):
        params = {"min": min, "max": max}  # ozzo always sets both
        if min and max:
            if min == max:
                raise ValidationError("validation_length_invalid", "the length must be exactly {{.min}}", params)
            raise ValidationError("validation_length_out_of_range", "the length must be between {{.min}} and {{.max}}", params)
        if max:
            raise ValidationError("validation_length_too_long", "the length must be no more than {{.max}}", params)
        raise ValidationError("validation_length_too_short", "the length must be no less than {{.min}}", params)


def min_value(value: Any, threshold: Any) -> None:
    """ozzo ``Min``: skips empty values."""
    if not is_empty(value) and value < threshold:
        raise ValidationError(
            "validation_min_greater_equal_than_required", "must be no less than {{.threshold}}", {"threshold": threshold}
        )


def max_value(value: Any, threshold: Any) -> None:
    """ozzo ``Max``: skips empty values."""
    if not is_empty(value) and value > threshold:
        raise ValidationError(
            "validation_max_less_equal_than_required", "must be no greater than {{.threshold}}", {"threshold": threshold}
        )


def collect(rules: dict[str, Any]) -> ValidationErrors:
    """Run ``{key: callable}`` rules like ozzo ``ValidateStruct``: every key, first failure per key."""
    errs: dict[str, ValidationError | ValidationErrors] = {}
    for key, rule in rules.items():
        try:
            rule()
        except (ValidationError, ValidationErrors) as e:
            errs[key] = e
    return ValidationErrors(errs)
