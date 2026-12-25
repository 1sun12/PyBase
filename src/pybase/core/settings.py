"""App settings: one JSON row in ``_params`` (``core/settings_model.go``)."""

from __future__ import annotations

import base64
import copy
import ipaddress
import json
import logging
import re
import secrets
import sqlite3
from typing import Any

from pybase.core.collection import BindError, merge
from pybase.core.fields import _EMAIL, _URL, MAX_SAFE_INT
from pybase.tools.cron import parse as parse_schedule
from pybase.tools.security import random_string
from pybase.tools.types import datetime_now
from pybase.tools.validation import ValidationError, ValidationErrors, collect, length, max_value, min_value, required

__all__ = ["DEFAULTS", "load", "save", "to_json", "updated"]

log = logging.getLogger("pybase.settings")

_RULE = {"label": "", "audience": "", "duration": 0, "maxRequests": 0}
_WEBHOOK = {"id": "", "name": "", "url": "", "collections": [], "events": [], "enabled": True}
_LABEL = re.compile(r"\w+ /[\w/-]*|/[\w/-]*|\w+:\w+|\*:\w+|\w+", re.ASCII)
_HOST = re.compile(r"[A-Za-z0-9._:-]{1,255}")
_ID_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789"
_S3 = {"enabled": False, "bucket": "", "region": "", "endpoint": "", "accessKey": "", "secret": "", "forcePathStyle": False}

DEFAULTS: dict[str, Any] = {
    "superuserIPs": [],
    "smtp": {
        "enabled": False, "port": 587, "host": "smtp.example.com", "username": "", "password": "",
        "authMethod": "", "tls": False, "requireTLS": False, "localName": "",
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
    "webhooks": [],
}  # fmt: skip
_SECRETS = (("smtp", "password"), ("s3", "secret"), ("backups", "s3", "secret"))
# Settings whose feature doesn't exist yet. They can't be turned on, so nobody relies on protection that isn't there.
_UNSUPPORTED = (("backups", "s3", "enabled"), ("s3", "enabled"))


def _at(settings: dict[str, Any], path: tuple[str, ...]) -> Any:
    for key in path:
        settings = settings[key]
    return settings


def updated(current: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """A copy of ``current`` with a JSON body applied. Raises ``BindError`` for a wrong shape."""
    new = copy.deepcopy(current)
    merge(new, copy.deepcopy(patch), DEFAULTS)
    rules = []
    for item in new["rateLimits"]["rules"]:
        rule = _RULE | {k: v for k, v in item.items() if k in _RULE and v is not None}
        if any(type(rule[k]) is not type(default) for k, default in _RULE.items()):
            raise BindError("invalid rate limit rule")
        rules.append(rule)
    new["rateLimits"]["rules"] = rules
    known = {w["id"]: w for w in current["webhooks"]}
    new["webhooks"] = [_webhook(item, known) for item in new["webhooks"]]
    return new


def _webhook(item: dict[str, Any], known: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """A sent webhook over the known one with its id. Without one it's new, and gets an id and a secret here."""
    sent = {k: v for k, v in item.items() if k in _WEBHOOK and v is not None}
    if any(type(v) is not type(_WEBHOOK[k]) for k, v in sent.items()):
        raise BindError("invalid webhook")
    if not all(isinstance(v, str) for v in sent.get("collections", []) + sent.get("events", [])):
        raise BindError("invalid webhook")
    old = known.pop(sent.get("id", ""), None)  # popped, so that a repeated id makes a new webhook
    if old is None:
        new = {"id": random_string(15, _ID_CHARS), "secret": "whsec_" + base64.b64encode(secrets.token_bytes(32)).decode()}
        return _WEBHOOK | sent | new
    return old | sent


def load(tx: sqlite3.Connection, new_install: bool = False) -> dict[str, Any]:
    """The stored settings over the defaults. The defaults are stored on the first start.

    Rate limits start out on for a new installation only, so an upgrade never adds them by itself.
    """
    row = tx.execute("SELECT `value` FROM `_params` WHERE `id` = 'settings'").fetchone()
    if row is None:
        settings = copy.deepcopy(DEFAULTS)
        settings["rateLimits"]["enabled"] = new_install
        save(tx, settings)
        return settings
    try:
        stored = json.loads(row[0])
    except ValueError:
        raise RuntimeError("the stored settings can't be read; encrypted settings aren't supported") from None
    settings = updated(DEFAULTS | {"webhooks": stored.get("webhooks") or []}, stored)  # known, so they keep their secrets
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


def to_json(settings: dict[str, Any], old: dict[str, Any] | None = None) -> dict[str, Any]:
    """The API shape, without any secret. Only a webhook that isn't in the ``old`` settings shows its own, this one time."""
    out = copy.deepcopy(settings)
    for path in _SECRETS:
        _at(out, path[:-1]).pop(path[-1], None)
    shown = {w["id"] for w in out["webhooks"]} - {w["id"] for w in old["webhooks"]} if old else set()
    for webhook in out["webhooks"]:
        if webhook["id"] not in shown:
            del webhook["secret"]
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

    def check_rules() -> None:
        if limits["enabled"]:
            required(limits["rules"])
        seen: list[str] = []
        errs: dict[str, Any] = {}
        for i, r in enumerate(limits["rules"]):
            key = f"{r['label']}@@{r['audience']}"
            bad = collect({
                "label": lambda r=r: (required(r["label"]), matches(_LABEL, r["label"], "validation_match_invalid", "must be in a valid format")),
                "maxRequests": lambda r=r: (required(r["maxRequests"]), min_value(r["maxRequests"], 1)),
                "duration": lambda r=r: (required(r["duration"]), min_value(r["duration"], 1)),
                "audience": lambda r=r: in_list(r["audience"], "@guest", "@auth"),
            })  # fmt: skip
            if any(k.startswith(key) or key.startswith(k) for k in seen):
                bad.errors["label"] = ValidationError(
                    "validation_conflicting_rate_limit_rule",
                    "Rate limit rule configuration with label {{.label}} already exists or conflicts with another rule.",
                    {"label": r["label"]},
                )
            seen.append(key)
            if bad:
                errs[str(i)] = bad
        if errs:
            raise ValidationErrors(errs)

    def check_ips(items: list[str]) -> None:
        errs: dict[str, Any] = {}
        for i, item in enumerate(items):
            try:
                ipaddress.ip_network(item, strict=False)
            except ValueError:
                errs[str(i)] = ValidationError("validation_invalid_ip_or_subnet", "Invalid IP or subnet.")
        if errs:
            raise ValidationErrors(errs)

    def check_schedule(expression: str) -> None:
        try:
            if expression:
                parse_schedule(expression)
        except ValueError:
            raise ValidationError("validation_invalid_cron", "Invalid cron expression.") from None

    limits = new["rateLimits"]
    meta, batch, logs, smtp, backups = new["meta"], new["batch"], new["logs"], new["smtp"], new["backups"]
    bad_host = ("validation_is_host", "must be a valid IP address or DNS name")
    errors = collect({
        "superuserIPs": lambda: check_ips(new["superuserIPs"]),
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
        "backups": section({
            "cron": lambda: check_schedule(backups["cron"]),
            "cronMaxKeep": lambda: (min_value(backups["cronMaxKeep"], 0), max_value(backups["cronMaxKeep"], MAX_SAFE_INT)),
        }),
        "rateLimits": section({"rules": check_rules, "excludedIPs": lambda: check_ips(limits["excludedIPs"])}),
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
