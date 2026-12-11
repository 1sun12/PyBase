"""App settings: one JSON row in ``_params`` (``core/settings_model.go``)."""

from __future__ import annotations

import copy
import json
import logging
import re
import sqlite3
from typing import Any

from pybase.core.collection import merge
from pybase.core.fields import _EMAIL, _URL, MAX_SAFE_INT
from pybase.tools.types import datetime_now
from pybase.tools.validation import ValidationError, ValidationErrors, collect, length, max_value, min_value, required

__all__ = ["DEFAULTS", "load", "save", "to_json", "updated"]

log = logging.getLogger("pybase.settings")

_HOST = re.compile(r"[A-Za-z0-9._:-]{1,255}")
_S3 = {"enabled": False, "bucket": "", "region": "", "endpoint": "", "accessKey": "", "secret": "", "forcePathStyle": False}

DEFAULTS: dict[str, Any] = {
    "superuserIPs": [],
    "smtp": {
        "enabled": False, "port": 587, "host": "smtp.example.com", "username": "", "password": "",
        "authMethod": "", "tls": False, "localName": "",
    },
    "backups": {"cron": "", "cronMaxKeep": 3, "s3": _S3},
    "s3": _S3,
    "meta": {
        "accentColor": "#1055c9", "appName": "Acme", "appURL": "http://localhost:8090",
        "senderName": "Support", "senderAddress": "support@example.com", "hideControls": False,
    },
    "rateLimits": {
        "rules": [
            {"label": "*:auth", "audience": "", "duration": 3, "maxRequests": 2},
            {"label": "*:create", "audience": "", "duration": 5, "maxRequests": 20},
            {"label": "/api/batch", "audience": "", "duration": 1, "maxRequests": 3},
            {"label": "/api/", "audience": "", "duration": 10, "maxRequests": 300},
        ],
        "excludedIPs": [], "enabled": False,
    },
    "trustedProxy": {"headers": [], "useLeftmostIP": False},
    "batch": {"enabled": False, "maxRequests": 50, "timeout": 3, "maxBodySize": 0},
    "logs": {"maxDataSize": 0, "maxDays": 5, "minLevel": 0, "logIP": True, "logAuthId": False},
}  # fmt: skip
_SECRETS = (("smtp", "password"), ("s3", "secret"), ("backups", "s3", "secret"))
# Settings whose feature doesn't exist yet. They can't be turned on, so nobody relies on protection that isn't there.
_UNSUPPORTED = (("superuserIPs",), ("backups", "cron"), ("backups", "s3", "enabled"), ("s3", "enabled"),
                ("rateLimits", "enabled"), ("trustedProxy", "headers"))  # fmt: skip


def _at(settings: dict[str, Any], path: tuple[str, ...]) -> Any:
    for key in path:
        settings = settings[key]
    return settings


def updated(current: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """A copy of ``current`` with a JSON body applied. Raises ``BindError`` for a wrong shape."""
    new = copy.deepcopy(current)
    merge(new, copy.deepcopy(patch), DEFAULTS)
    return new


def load(tx: sqlite3.Connection) -> dict[str, Any]:
    """The stored settings over the defaults. The defaults are stored on the first start."""
    row = tx.execute("SELECT `value` FROM `_params` WHERE `id` = 'settings'").fetchone()
    if row is None:
        settings = copy.deepcopy(DEFAULTS)
        save(tx, settings)
        return settings
    try:
        stored = json.loads(row[0])
    except ValueError:
        raise RuntimeError("the stored settings can't be read; encrypted settings aren't supported") from None
    settings = updated(DEFAULTS, stored)
    ignored = [".".join(p) for p in _UNSUPPORTED if _at(settings, p)]
    if ignored:
        log.warning("these stored settings aren't supported yet and have no effect: %s", ", ".join(ignored))
    return settings


def save(tx: sqlite3.Connection, settings: dict[str, Any]) -> None:
    now, value = datetime_now(), json.dumps(settings, separators=(",", ":"))
    tx.execute(
        "INSERT INTO `_params` (`id`, `value`, `created`, `updated`) VALUES ('settings', ?, ?, ?) "
        "ON CONFLICT (`id`) DO UPDATE SET `value` = excluded.`value`, `updated` = excluded.`updated`",
        (value, now, now),
    )


def to_json(settings: dict[str, Any]) -> dict[str, Any]:
    """The API shape, without any secret."""
    out = copy.deepcopy(settings)
    for path in _SECRETS:
        _at(out, path[:-1]).pop(path[-1], None)
    return out


def validate(new: dict[str, Any], old: dict[str, Any]) -> ValidationErrors:
    def section(rules: dict[str, Any]) -> Any:
        def check() -> None:
            errs = collect(rules)
            if errs:
                raise errs

        return check

    def matches(pattern: Any, value: str, code: str, message: str) -> None:
        if value and not pattern.fullmatch(value):
            raise ValidationError(code, message)

    def in_list(value: str, *allowed: str) -> None:
        if value and value not in allowed:
            raise ValidationError("validation_in_invalid", "must be a valid value")

    meta, batch, logs, smtp = new["meta"], new["batch"], new["logs"], new["smtp"]
    bad_host = ("validation_is_host", "must be a valid IP address or DNS name")
    errors = collect({
        "meta": section({
            "accentColor": lambda: length(meta["accentColor"], 7, 7),
            "appName": lambda: (required(meta["appName"]), length(meta["appName"], 1, 255)),
            "appURL": lambda: (required(meta["appURL"]), matches(_URL, meta["appURL"], "validation_is_url", "must be a valid URL")),
            "senderName": lambda: (required(meta["senderName"]), length(meta["senderName"], 1, 255)),
            "senderAddress": lambda: (
                required(meta["senderAddress"]),
                matches(_EMAIL, meta["senderAddress"], "validation_is_email", "must be a valid email address"),
            ),
        }),
        "smtp": section({
            "host": lambda: (smtp["enabled"] and required(smtp["host"]), matches(_HOST, smtp["host"], *bad_host)),
            "port": lambda: (smtp["enabled"] and required(smtp["port"]), min_value(smtp["port"], 0), max_value(smtp["port"], 65535)),
            "authMethod": lambda: in_list(smtp["authMethod"], "PLAIN", "LOGIN"),
            "localName": lambda: matches(_HOST, smtp["localName"], *bad_host),
        }),
        "batch": section({
            "maxRequests": lambda: (batch["enabled"] and required(batch["maxRequests"]), min_value(batch["maxRequests"], 0)),
            "timeout": lambda: (batch["enabled"] and required(batch["timeout"]), min_value(batch["timeout"], 0)),
            "maxBodySize": lambda: min_value(batch["maxBodySize"], 0),
        }),
        "logs": section({
            "maxDataSize": lambda: (min_value(logs["maxDataSize"], 0), max_value(logs["maxDataSize"], MAX_SAFE_INT)),
            "maxDays": lambda: (min_value(logs["maxDays"], 0), max_value(logs["maxDays"], MAX_SAFE_INT)),
        }),
    })  # fmt: skip
    for path in _UNSUPPORTED:
        if _at(new, path) and _at(new, path) != _at(old, path):
            err: Any = ValidationError("validation_not_supported", "Not supported yet.")
            for key in reversed(path[1:]):
                err = ValidationErrors({key: err})
            errors.errors.setdefault(path[0], err)
    return errors
