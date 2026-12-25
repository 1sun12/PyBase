"""Collections: model, validation, persistence and record-table sync.

A collection is a plain dict with the
``_collections`` row's columns; ``fields``, ``indexes`` and ``options`` hold decoded JSON.
"""

from __future__ import annotations

import copy
import json
import logging
import re
import sqlite3
from collections.abc import Collection
from typing import Any

from pybase.core.fields import column_type, crc32, is_multiple, new_field, normalize, validate_settings
from pybase.tools.dbutils import find_single_column_unique_index, parse_index
from pybase.tools.oauth2 import PROVIDERS
from pybase.tools.search.fexpr import FexprError, parse
from pybase.tools.security import random_string
from pybase.tools.types import datetime_now
from pybase.tools.validation import REQUIRED, ValidationError, ValidationErrors, collect, length, max_value, min_value, required

__all__ = [
    "BindError",
    "ImportFailed",
    "add_field",
    "add_index",
    "bind",
    "delete",
    "find",
    "find_all",
    "from_row",
    "has_table",
    "import_all",
    "merge",
    "new_collection",
    "references",
    "report_broken_rules",
    "save",
    "to_json",
]

TYPES = ("base", "auth", "view")
_RECORD_ID_PATTERN = "^[a-z0-9]+$"
_RULES = ("listRule", "viewRule", "createRule", "updateRule", "deleteRule")
_WEB_URL = re.compile(r"https?://[^\s/?#]+\S*")
# without these, one provider account could log in to several records, and a device could be stored twice
_LOGIN_INDEXES = {
    "_externalAuths": ({"collectionRef", "recordRef", "provider"}, {"collectionRef", "provider", "providerId"}),
    "_authOrigins": ({"collectionRef", "recordRef", "fingerprint"},),
}
_NAME_CHARS = re.compile(r"^\w+\Z", re.ASCII)
log = logging.getLogger("pybase")

# --- defaults -------------------------------------------------------------------------------

_AUTH_ALERT_BODY = (
    "<p>Hello,</p>\n<p>We noticed a login to your {APP_NAME} account from a new location:</p>\n"
    "<p><em>{ALERT_INFO}</em></p>\n<p><strong>If this wasn't you, you should immediately change your "
    "{APP_NAME} account password to revoke access from all other locations.</strong></p>\n"
    "<p>If this was you, you may disregard this email.</p>\n<p>\n  Thanks,<br/>\n  {APP_NAME} team\n</p>"
)
_OTP_BODY = (
    "<p>Hello,</p>\n<p>Your one-time password is: <strong>{OTP}</strong></p>\n"
    "<p><i>If you didn't ask for the one-time password, you can ignore this email.</i></p>\n"
    "<p>\n  Thanks,<br/>\n  {APP_NAME} team\n</p>"
)


def _action_template(subject: str, intro: str, path: str, button: str, ignore: str) -> dict[str, str]:
    body = (
        f"<p>Hello,</p>\n{intro}"
        f'<p>\n  <a class="btn" href="{{APP_URL}}/_/#/auth/{path}/{{TOKEN}}" target="_blank" rel="noopener">{button}</a>\n</p>\n'
        f"<p><i>{ignore}</i></p>\n<p>\n  Thanks,<br/>\n  {{APP_NAME}} team\n</p>"
    )
    return {"subject": subject, "body": body}


_TOKENS = {"authToken": 432000, "passwordResetToken": 1800, "emailChangeToken": 1800, "verificationToken": 86400, "fileToken": 180}


def _auth_options() -> dict[str, Any]:
    """Defaults from ``setDefaultAuthOptions`` (collection_model_auth_options.go), in its key order."""
    return {
        "authRule": "",
        "manageRule": None,
        "authAlert": {"enabled": True, "emailTemplate": {"subject": "Login from a new location", "body": _AUTH_ALERT_BODY}},
        "oauth2": {"providers": [], "mappedFields": {"id": "", "name": "", "username": "", "avatarURL": ""}, "enabled": False},
        "passwordAuth": {"enabled": True, "identityFields": ["email"]},
        "mfa": {"enabled": False, "duration": 600, "rule": ""},
        "otp": {"enabled": False, "duration": 180, "length": 8, "emailTemplate": {"subject": "OTP for {APP_NAME}", "body": _OTP_BODY}},
        **{k: {"secret": random_string(50), "duration": d} for k, d in _TOKENS.items()},
        "verificationTemplate": _action_template(
            "Verify your {APP_NAME} email",
            "<p>Thank you for joining us at {APP_NAME}.</p>\n<p>Click on the button below to verify your email address.</p>\n",
            "confirm-verification",
            "Verify",
            "If you didn't recently register, please ignore this email.",
        ),
        "resetPasswordTemplate": _action_template(
            "Reset your {APP_NAME} password",
            "<p>Click on the button below to reset your password.</p>\n",
            "confirm-password-reset",
            "Reset password",
            "If you didn't ask to reset your password, please ignore this email.",
        ),
        "confirmEmailChangeTemplate": _action_template(
            "Confirm your {APP_NAME} new email address",
            "<p>Click on the button below to confirm your new email address.</p>\n",
            "confirm-email-change",
            "Confirm new email",
            "If you didn't ask to change your email address, please ignore this email.",
        ),
    }


_AUTH_DEFAULTS = _auth_options()
_AUTH_OPTION_KEYS = tuple(_AUTH_DEFAULTS)


def new_collection(type: str, name: str, id: str | None = None) -> dict[str, Any]:
    """A new collection with the type's default fields, indexes and options (``NewCollection``).

    An unknown type falls back to "base".
    """
    type = type if type in TYPES else "base"
    col: dict[str, Any] = {
        "id": id or "pbc_" + crc32(type + name),
        "system": False,
        "type": type,
        "name": name,
        "fields": [],
        "indexes": [],
        **dict.fromkeys(_RULES),
        "options": _auth_options() if type == "auth" else ({"viewQuery": ""} if type == "view" else {}),
        "created": "",
        "updated": "",
    }
    init_default_fields(col)
    return col


def _get(col: dict[str, Any], name: str, type: str) -> dict[str, Any] | None:
    return next((f for f in col["fields"] if f["name"] == name and f["type"] == type), None)


def init_default_fields(col: dict[str, Any]) -> None:
    """Add missing system fields and enforce their flags (``initDefaultFields``)."""
    if col["type"] == "view":
        return
    f = _get(col, "id", "text")
    if f is None:
        f = new_field(
            "text", "id", system=True, primaryKey=True, required=True, min=15, max=15,
            pattern=_RECORD_ID_PATTERN, autogeneratePattern="[a-z0-9]{15}",
        )  # fmt: skip
        f["id"] = "text" + crc32("id")
        col["fields"].insert(0, f)
    else:
        f.update(system=True, required=True, primaryKey=True, hidden=False)
        f["pattern"] = f["pattern"] or _RECORD_ID_PATTERN
    if col["type"] != "auth":
        return
    specs = [
        ("password", "password", {"hidden": True, "required": True, "min": 8}, {"hidden": True, "required": True}),
        ("tokenKey", "text", {"hidden": True, "required": True, "min": 30, "max": 60, "autogeneratePattern": "[a-zA-Z0-9]{50}"},
         {"hidden": True, "required": True}),
        ("email", "email", {"required": True}, {"hidden": False}),
        ("emailVisibility", "bool", {}, {}),
        ("verified", "bool", {}, {}),
    ]  # fmt: skip
    for name, type, defaults, enforced in specs:
        f = _get(col, name, type)
        if f is None:
            add_field(col, new_field(type, name, system=True, **defaults))
        else:
            f.update(system=True, **enforced)
        if name == "tokenKey" and not find_single_column_unique_index(col["indexes"], "tokenKey"):
            col["indexes"].append(f"CREATE UNIQUE INDEX `{_field_index_name(col, 'tokenKey')}` ON `{col['name']}` (`tokenKey`)")
        if name == "email" and not find_single_column_unique_index(col["indexes"], "email"):
            col["indexes"].append(
                f"CREATE UNIQUE INDEX `{_field_index_name(col, 'email')}` ON `{col['name']}` (`email`) WHERE `email` != ''"
            )


def _field_index_name(col: dict[str, Any], field: str) -> str:
    return f"idx_{field}_{col['id'] or col['name'] or random_string(10)}"[:64]


def add_field(col: dict[str, Any], field: dict[str, Any]) -> None:
    """Add or replace a field, like ``FieldsList.Add``.

    With an id, it replaces the field with that id. Without one, it replaces the field with
    the same name (keeping its id) or appends with id type + crc32(name), suffixed if taken.
    """
    fields = col["fields"]
    for i, existing in enumerate(fields):
        if (field["id"] and existing["id"] == field["id"]) or (not field["id"] and existing["name"] == field["name"]):
            fields[i] = field | {"id": field["id"] or existing["id"]}
            return
    if not field["id"]:
        base = field["type"] + crc32(field["name"])
        taken = {f["id"] for f in fields}
        field = field | {"id": next(c for c in [base, *(f"{base}{i}" for i in range(2, 1000))] if c not in taken)}
    fields.append(field)


def add_index(col: dict[str, Any], name: str, unique: bool, columns: str, where: str = "") -> None:
    """Append a ``CREATE INDEX`` statement in ``Collection.AddIndex``'s exact format."""
    sql = f"CREATE {'UNIQUE ' if unique else ''}INDEX `{name}` ON `{col['name']}` ({columns})"
    col["indexes"].append(sql + (f" WHERE {where}" if where else ""))


# --- JSON in and out -----------------------------------------------------------------------


class BindError(ValueError):
    """The request body doesn't fit the collection's shape (unmarshal errors)."""


def _check_type(key: str, value: Any, types: tuple[type, ...]) -> None:
    if not isinstance(value, types) or (bool not in types and isinstance(value, bool)):
        raise BindError(f"invalid type for {key!r}")


_PROVIDER = {"name": "", "clientId": "", "clientSecret": "", "authURL": "", "tokenURL": "", "userInfoURL": "", "displayName": "", "extra": {}}


def _merge_providers(old: list[dict[str, Any]], new: Any) -> list[dict[str, Any]]:
    """A provider keeps what isn't sent, so its secret (never returned by the API) survives a round trip."""
    _check_type("providers", new, (list,))
    out = []
    for item in new:
        _check_type("providers", item, (dict,))
        stored = next((p for p in old if p.get("name") == item.get("name")), {})
        provider = {"pkce": None} | copy.deepcopy(_PROVIDER) | stored
        for k, default in _PROVIDER.items():
            if item.get(k) is not None:
                _check_type(k, item[k], (type(default),))
                provider[k] = item[k]
        if "pkce" in item:
            _check_type("pkce", item["pkce"], (bool, type(None)))
            provider["pkce"] = item["pkce"]
        out.append(provider)
    return out


def merge(target: dict[str, Any], patch: dict[str, Any], defaults: dict[str, Any], path: str = "") -> None:
    """Unmarshal ``patch`` into ``target`` like Go: nested objects merge, other values replace.

    ``defaults`` gives the known keys and their types. ``null`` clears a list or a rule and leaves anything else as it is.
    """
    for k, v in patch.items():
        if k not in defaults:
            continue  # unknown keys are ignored
        name, default = f"{path}{k}", defaults[k]
        if k in ("authRule", "manageRule"):
            _check_type(name, v, (str, type(None)))
            target[k] = v
        elif k == "providers":
            target[k] = _merge_providers(target.get(k) or [], v or [])
        elif isinstance(default, list):
            _check_type(name, v or [], (list,))
            for item in v or []:
                _check_type(name, item, (dict if k in ("rules", "webhooks") else str,))
            target[k] = v or []
        elif v is not None:
            _check_type(name, v, (type(default),))
            if isinstance(default, dict):
                merge(target.setdefault(k, {}), v, default, f"{name}.")
            else:
                target[k] = v


def bind(col: dict[str, Any], body: dict[str, Any]) -> None:
    """Apply a JSON body to a collection, like ``json.Unmarshal`` over the model.

    ``created`` and ``updated`` are the server's, and a stored collection keeps its id: ``save``
    relies on both to find the row to update.
    """
    if not isinstance(body, dict):
        raise BindError("the body must be an object")
    for key in ("id", "name", "type"):
        if key in body:
            _check_type(key, body[key], (str,))
            if key == "id" and col["created"] and body[key] != col["id"]:
                raise ValidationErrors({"id": ValidationError("validation_values_mismatch", "Values don't match.")})
            col[key] = body[key]
    if "system" in body:
        _check_type("system", body["system"], (bool,))
        col["system"] = body["system"]
    for key in _RULES:
        if key in body:
            _check_type(key, body[key], (str, type(None)))
            col[key] = body[key]
    if "indexes" in body:
        value = body["indexes"] or []
        _check_type("indexes", value, (list,))
        for item in value:
            _check_type("indexes", item, (str,))
        col["indexes"] = list(value)
    if "fields" in body:
        value = body["fields"] or []
        _check_type("fields", value, (list,))
        col["fields"] = []
        for item in value:
            _check_type("fields", item, (dict,))
            try:
                field = normalize(item)
            except ValidationError as e:
                raise BindError(f"{e} In: {json.dumps(item)}") from e
            add_field(col, field)
    # Options are flattened into the top level of the JSON.
    if col["type"] == "auth" or any(k in body for k in _AUTH_OPTION_KEYS):
        options = col["options"] if col["type"] == "auth" else _auth_options()
        merge(options, {k: body[k] for k in _AUTH_OPTION_KEYS if k in body}, _AUTH_DEFAULTS)
        if col["type"] == "auth":
            col["options"] = options
    if col["type"] == "view" and "viewQuery" in body:
        _check_type("viewQuery", body["viewQuery"], (str,))
        col["options"]["viewQuery"] = body["viewQuery"]


def to_json(col: dict[str, Any]) -> dict[str, Any]:
    """The API shape: fixed key order, options flattened, token secrets removed."""
    out = {k: col[k] for k in ("id", *_RULES, "name", "type")}
    out["fields"] = [dict(sorted(f.items())) for f in col["fields"]]
    out |= {"indexes": col["indexes"], "created": col["created"], "updated": col["updated"], "system": col["system"]}
    if col["type"] == "auth":
        options = copy.deepcopy(col["options"])
        for key in _TOKENS:
            options.get(key, {}).pop("secret", None)
        for provider in options.get("oauth2", {}).get("providers") or []:
            provider.pop("clientSecret", None)
        out |= options
    elif col["type"] == "view":
        out["viewQuery"] = col["options"].get("viewQuery", "")
    return out


# --- queries ---------------------------------------------------------------------------------


def from_row(row: sqlite3.Row) -> dict[str, Any]:
    col = dict(row)
    col["system"] = bool(col["system"])
    for key in ("fields", "indexes", "options"):
        col[key] = json.loads(col[key]) if col[key] else ([] if key != "options" else {})
    return col


def find(conn: sqlite3.Connection, id_or_name: str) -> dict[str, Any] | None:
    """``FindCollectionByNameOrId``: match the id, or the name ignoring case."""
    row = conn.execute(
        "SELECT * FROM `_collections` WHERE `id` = ? OR LOWER(`name`) = ? LIMIT 1", (id_or_name, id_or_name.lower())
    ).fetchone()
    return from_row(row) if row else None


def find_all(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [from_row(r) for r in conn.execute("SELECT * FROM `_collections` ORDER BY `rowid`")]


def has_table(conn: sqlite3.Connection, name: str) -> bool:
    sql = "SELECT 1 FROM sqlite_schema WHERE type IN ('table', 'view') AND LOWER(name) = LOWER(?)"
    return conn.execute(sql, (name,)).fetchone() is not None


def references(conn: sqlite3.Connection, col: dict[str, Any]) -> list[str]:
    """Names of other collections with a relation field pointing at ``col``."""
    return [
        c["name"]
        for c in find_all(conn)
        if c["id"] != col["id"] and any(f["type"] == "relation" and f.get("collectionId") == col["id"] for f in c["fields"])
    ]


# --- save ------------------------------------------------------------------------------------


def _prepare(conn: sqlite3.Connection, col: dict[str, Any], original: dict[str, Any] | None, auto_id: bool) -> None:
    """``onCollectionSave``: timestamps, default fields, generated ids and index table names."""
    col["type"] = col["type"] or "base"
    now = datetime_now()
    if original is None:
        col["created"] = now
        if auto_id or not col["id"]:
            old_id, base = col["id"], "pbc_" + crc32(col["type"] + col["name"])
            taken = {r[0] for r in conn.execute("SELECT id FROM `_collections`")}
            col["id"] = next(c for c in [base, *(f"{base}{i}" for i in range(2, 1000))] if c not in taken)
            if old_id and old_id != col["id"]:
                col["indexes"] = [sql.replace(old_id, col["id"]) for sql in col["indexes"]]
    col["updated"] = now
    if col["type"] == "view":
        from pybase.core import view  # circular: views read collections

        try:
            col["fields"] = view.fields_of(conn, col["options"].get("viewQuery") or "")
        except view.ViewError:
            col["fields"] = []  # reported by the viewQuery validation
    init_default_fields(col)
    if col["type"] == "auth":
        if col["name"] == "_superusers":
            col["options"]["passwordAuth"]["enabled"] = True  # their only way in
            col["options"]["oauth2"] |= {"enabled": False, "providers": []}  # a sign-in must never create a superuser
            if col["options"]["otp"]["enabled"]:
                col["options"]["mfa"]["enabled"] = True  # a code alone is too little for a superuser
        mapped = col["options"]["oauth2"]["mappedFields"]
        names = {f["name"] for f in col["fields"]}
        for key, value in mapped.items():
            if value and value not in names:
                mapped[key] = ""
    rewritten = []
    for sql in col["indexes"]:
        idx = parse_index(sql)
        if idx.table_name and idx.table_name != col["name"]:
            idx.table_name = col["name"]
            sql = idx.build() or sql
        rewritten.append(sql)
    col["indexes"] = rewritten


def _check_rule(conn: sqlite3.Connection, col: dict[str, Any], rule: Any) -> None:
    """A rule must compile against the collection (``checkRule``); empty and nil always pass."""
    if rule is None or rule == "":
        return
    if not isinstance(rule, str):
        raise ValidationError("validation_invalid_rule", "Invalid rule.")
    from pybase.core.record_field_resolver import RecordFieldResolver  # circular: the resolver reads collections
    from pybase.tools.search.filter import build_filter

    try:
        build_filter(rule, RecordFieldResolver(conn, col, None, True))
    except Exception as err:
        raise ValidationError("validation_invalid_rule", f"Invalid rule. Raw error: {err}") from None


def report_broken_rules(conn: sqlite3.Connection) -> None:
    """Log the stored rules that can't be read, e.g. because an older version accepted them. They let nobody in."""
    for col in find_all(conn):
        options = col["options"]
        mfa = options.get("mfa") or {}
        rules = {key: col[key] for key in _RULES} | {key: options.get(key) for key in ("authRule", "manageRule")}
        for key, rule in (rules | {"mfa.rule": mfa.get("rule") if mfa.get("enabled") else None}).items():
            try:
                if rule:
                    parse(rule)
            except (FexprError, RecursionError) as err:  # nothing here may stop the start
                log.warning(
                    "the %s of the collection %r can't be read, so it lets nobody in but superusers. Correct it in the dashboard: %s. The rule is: %s",
                    key, col["name"], err, rule,
                )  # fmt: skip


def validate(conn: sqlite3.Connection, col: dict[str, Any], original: dict[str, Any] | None, *, saved: bool = False, tried: bool = False) -> ValidationErrors:
    """``collectionValidator``: every rule, keyed like its JSON (first failure per key).

    ``saved`` means ``col`` is already written (an import), so its own table isn't a conflict.
    ``tried`` means a view's query has been run before, so it isn't run again.
    """
    is_view = col["type"] == "view"
    is_new = original is None
    old = original or new_collection(col["type"], "")

    def check_id() -> None:
        required(col["id"])
        if is_new:
            length(col["id"], 1, 100)
            if not _NAME_CHARS.match(col["id"]):
                raise ValidationError("validation_match_invalid", "must be in a valid format")
            if conn.execute("SELECT 1 FROM `_collections` WHERE `id` = ?", (col["id"],)).fetchone():
                raise ValidationError("validation_invalid_or_existing_id", "The model id is invalid or already exists.")
        elif col["id"] != old["id"]:
            raise ValidationError("validation_values_mismatch", "Values don't match.")

    def check_system() -> None:
        if not is_new and col["system"] != old["system"]:
            raise ValidationError("validation_collection_system_flag_change", "System collection state cannot be changed.")

    def check_type() -> None:
        required(col["type"])
        if col["type"] not in TYPES:
            raise ValidationError("validation_in_invalid", "must be a valid value")
        if not is_new and col["type"] != old["type"]:
            raise ValidationError("validation_collection_type_change", "Collection type cannot be changed.")

    def check_name() -> None:
        name = col["name"]
        required(name)
        length(name, 1, 255)
        if "_via_" in name.lower():
            raise ValidationError("validation_found_via", 'The value cannot contain "_via_".')
        if not _NAME_CHARS.match(name):
            raise ValidationError("validation_match_invalid", "must be in a valid format")
        if not is_new and old["system"] and name != old["name"]:
            raise ValidationError("validation_collection_system_name_change", "System collection name cannot be changed.")
        if conn.execute("SELECT 1 FROM `_collections` WHERE LOWER(`name`) = LOWER(?) AND `id` != ?", (name, old["id"])).fetchone():
            raise ValidationError("validation_collection_name_exists", "Collection name must be unique (case insensitive).")
        if conn.execute("SELECT 1 FROM `_collections` WHERE `id` = ? AND `id` != ?", (name, old["id"])).fetchone():
            raise ValidationError("validation_collection_name_id_duplicate", "The name must not match an existing collection id.")
        if not saved and (is_new or name.lower() != old["name"].lower()) and has_table(conn, name):
            raise ValidationError("validation_collection_name_invalid", "The name shouldn't match with an existing internal table.")
        if name.lower() == "json_each":  # its table would hide the SQLite function that reads fields with several values
            raise ValidationError("validation_collection_name_invalid", "The name is used by SQLite.")

    def check_fields() -> None:
        fields = col["fields"]
        seen_ids, seen_names = set(), set()
        for i, f in enumerate(fields):
            if f["id"] in seen_ids:
                raise ValidationErrors({str(i): ValidationErrors({"id": ValidationError(
                    "validation_duplicated_field_id", f"Duplicated or invalid field id {json.dumps(f['id'])}"
                )})})  # fmt: skip
            if f["name"].lower() in seen_names:
                raise ValidationErrors({str(i): ValidationErrors({"name": ValidationError(
                    "validation_duplicated_field_name", "Duplicated or invalid field name {{.fieldName}}", {"fieldName": f["name"]}
                )})})  # fmt: skip
            seen_ids.add(f["id"])
            seen_names.add(f["name"].lower())
        required(fields)
        pk = _get(col, "id", "text")
        if pk is None or not pk.get("primaryKey"):
            raise ValidationError("validation_missing_primary_key", 'Missing or invalid "id" PK field.')
        if col["type"] == "auth":
            for name, type, hidden in [
                ("password", "password", True), ("tokenKey", "text", True), ("email", "email", False),
                ("emailVisibility", "bool", False), ("verified", "bool", False),
            ]:  # fmt: skip
                f = _get(col, name, type)
                if f is None:
                    raise ValidationError(f"validation_missing_{name}_field", f'System "{name}" field is required.')
                if not f.get("system") or (hidden and not f.get("hidden")):
                    code, msg = (
                        ("validation_must_be_system_and_hidden", 'The field must be marked as "System" and "Hidden".')
                        if hidden
                        else ("validation_must_be_system", 'The field must be marked as "System".')
                    )
                    raise ValidationErrors({name: ValidationError(code, msg)})
        by_id = {f["id"]: f for f in fields}
        if not is_new and not is_view:
            for o in old["fields"]:
                if o.get("system") and (o["id"] not in by_id or by_id[o["id"]]["name"] != o["name"]):
                    raise ValidationError("validation_system_field_change", "System fields cannot be deleted or renamed.")
        old_by_id = {} if is_view else {o["id"]: o for o in old["fields"]}  # a view's fields follow its query
        for i, f in enumerate(fields):
            if f["id"] in old_by_id and old_by_id[f["id"]]["type"] != f["type"]:
                raise ValidationErrors({str(i): ValidationError("validation_field_type_change", "Field type cannot be changed.")})
        if col["type"] == "auth":
            for i, f in enumerate(fields):
                if f["name"] in ("passwordConfirm", "oldPassword"):
                    raise ValidationErrors({str(i): ValidationErrors({"name": ValidationError(
                        "validation_reserved_field_name", "The field name is reserved and cannot be used."
                    )})})  # fmt: skip
        errs = {}
        for i, f in enumerate(fields):
            e = validate_settings(f, col, None if is_view else original, lambda x: find(conn, x))
            if e:
                errs[str(i)] = e
        if errs:
            raise ValidationErrors(errs)

    def no_system_rule_change(new: Any, before: Any) -> None:
        if not is_new and old["system"] and new != before:
            raise ValidationError("validation_collection_system_rule_change", "System collection API rule cannot be changed.")

    def check_rule(key: str) -> Any:
        def check() -> None:
            if col["type"] == "view" and key in ("createRule", "updateRule", "deleteRule") and col[key] is not None:
                raise ValidationError("validation_nil", "must be blank")
            _check_rule(conn, col, col[key])
            no_system_rule_change(col[key], old[key])

        return check

    def check_indexes() -> None:
        if is_view and col["indexes"]:
            raise ValidationError("validation_indexes_not_supported", "View collections don't support indexes.")
        names, definitions = set(), set()
        for i, sql in enumerate(col["indexes"]):
            idx = parse_index(sql)
            idx.table_name = "validator"
            if not idx.is_valid():
                raise ValidationErrors({str(i): ValidationError("validation_invalid_index_expression", "Invalid CREATE INDEX expression.")})
            name = idx.index_name.lower()
            if name in names:
                raise ValidationErrors({str(i): ValidationError("validation_duplicated_index_name", "The index name already exists.")})
            names.add(name)
            row = conn.execute("SELECT tbl_name FROM sqlite_master WHERE type = 'index' AND LOWER(name) = ?", (name,)).fetchone()
            if row and row[0].lower() not in (old["name"].lower(), col["name"].lower()):
                raise ValidationErrors({str(i): ValidationError(
                    "validation_existing_index_name", "The index name is already used in {{.usedTableName}} collection.",
                    {"usedTableName": row[0]},
                )})  # fmt: skip
            idx.schema_name = idx.index_name = "validator"
            definition = idx.build()
            if definition in definitions:
                raise ValidationErrors({str(i): ValidationError("validation_duplicated_index_definition", "The index definition already exists.")})
            definitions.add(definition)
        if col["system"] and col["name"] in _LOGIN_INDEXES:
            unique = [{c.name for c in idx.columns} for idx in map(parse_index, col["indexes"]) if idx.unique and not idx.where]
            for columns in _LOGIN_INDEXES[col["name"]]:
                if columns not in unique:
                    names = ", ".join(sorted(columns))
                    raise ValidationError("validation_missing_required_unique_index", f"Missing required unique index for the fields {names}.")
        if col["type"] == "auth":
            for name in ("tokenKey", "email"):
                if not find_single_column_unique_index(col["indexes"], name):
                    raise ValidationError(
                        "validation_missing_required_unique_index",
                        'Missing required unique index for field "{{.fieldName}}".',
                        {"fieldName": name},
                    )

    rules = {
        "id": check_id,
        "system": check_system,
        "type": check_type,
        "name": check_name,
        "fields": check_fields,
        **{key: check_rule(key) for key in _RULES},
        "indexes": check_indexes,
    }
    if is_view:

        def view_query() -> None:
            from pybase.core import view  # circular: views read collections

            required(col["options"].get("viewQuery"))
            try:
                # an import holds the write lock here: the query may use a collection that only this transaction sees
                view.dry_run(conn, col["options"]["viewQuery"], 0 if tried else 10, view.LOCKED_SECONDS if saved else None)
            except view.ViewError as err:
                raise ValidationError("validation_invalid_view_query", f"Invalid query - {str(err)[:500]}") from None

        rules["viewQuery"] = view_query
    if col["type"] == "auth":
        opts = col["options"]

        def manage_rule() -> None:
            if opts.get("manageRule") == "":
                raise ValidationError("validation_nil_or_not_empty_required", "cannot be blank")
            _check_rule(conn, col, opts.get("manageRule"))
            no_system_rule_change(opts.get("manageRule"), old["options"].get("manageRule"))

        def auth_rule() -> None:
            _check_rule(conn, col, opts.get("authRule"))
            no_system_rule_change(opts.get("authRule"), old["options"].get("authRule"))

        def token(key: str) -> Any:
            def check() -> None:
                t = opts.get(key) or {}
                secret, duration = t.get("secret"), t.get("duration")
                errs = collect({
                    "secret": lambda: (required(secret), length(secret, 30, 255)),
                    "duration": lambda: (required(duration), min_value(duration, 10), max_value(duration, 94670856)),  # about 3 years
                })  # fmt: skip
                if errs:
                    raise errs

            return check

        def password_auth() -> None:
            if not opts["passwordAuth"].get("enabled"):
                return
            if not opts["passwordAuth"].get("identityFields"):
                raise ValidationErrors({"identityFields": ValidationError(*REQUIRED)})
            for name in opts["passwordAuth"].get("identityFields") or []:
                if not any(f["name"] == name for f in col["fields"]):
                    err = ValidationError("validation_missing_field", f"Invalid or missing field {name}.")
                elif not find_single_column_unique_index(col["indexes"], name):
                    err = ValidationError("validation_missing_unique_constraint", f"The field {name} doesn't have a UNIQUE constraint.")
                else:
                    continue
                raise ValidationErrors({"identityFields": err})

        def template(key: str) -> Any:
            def check() -> None:
                t = opts.get(key) or {}
                errs = collect({"subject": lambda: required(t.get("subject")), "body": lambda: required(t.get("body"))})
                if errs:
                    raise errs

            return check

        def auth_alert() -> None:
            t = (opts.get("authAlert") or {}).get("emailTemplate") or {}
            errs = collect({"subject": lambda: required(t.get("subject")), "body": lambda: required(t.get("body"))})
            if errs:
                raise ValidationErrors({"emailTemplate": errs})

        def duration(value: Any) -> None:
            required(value)
            min_value(value, 10)
            max_value(value, 86400)

        def otp() -> None:
            o = opts["otp"]
            t = o.get("emailTemplate") or {}
            template_errs = collect({"subject": lambda: required(t.get("subject")), "body": lambda: required(t.get("body"))})
            errs = collect({} if not o.get("enabled") else {
                "duration": lambda: duration(o.get("duration")),
                "length": lambda: (required(o.get("length")), o != old["options"].get("otp") and min_value(o.get("length"), 6), max_value(o.get("length"), 71)),
            })  # fmt: skip
            if template_errs:
                errs.errors["emailTemplate"] = template_errs
            if errs:
                raise errs

        def mfa() -> None:
            m = opts["mfa"]
            if not m.get("enabled"):
                return
            if sum(bool(opts[k].get("enabled")) for k in ("passwordAuth", "oauth2", "otp")) < 2:
                err = ValidationError("validation_mfa_not_enough_auths", "MFA requires at least 2 auth methods to be enabled.")
                raise ValidationErrors({"enabled": err})

            def rule() -> None:
                _check_rule(conn, col, m.get("rule"))
                no_system_rule_change(m.get("rule") or "", (old["options"].get("mfa") or {}).get("rule") or "")

            errs = collect({"duration": lambda: duration(m.get("duration")), "rule": rule})
            if errs:
                raise errs

        def oauth2() -> None:
            o = opts["oauth2"]
            before = (old["options"].get("oauth2") or {}).get("providers") or []
            errs: dict[str, Any] = {}
            seen: set[str] = set()
            for i, p in enumerate(o.get("providers") or [] if o.get("enabled") else []):
                if p in before and p["name"] not in seen:
                    seen.add(p["name"])
                    continue  # unchanged, so imported data with other providers can still be edited
                bad = collect({k: lambda k=k, p=p: required(p.get(k)) for k in ("name", "clientId", "clientSecret")})
                for k in ("authURL", "tokenURL", "userInfoURL"):
                    needed = k != "userInfoURL" and p["name"].startswith("oidc")
                    if (p.get(k) and not _WEB_URL.fullmatch(p[k])) or (needed and not p.get(k)):
                        bad.errors[k] = ValidationError("validation_is_url", "must be a valid URL") if p.get(k) else ValidationError(*REQUIRED)
                if p["name"] and p["name"] not in PROVIDERS:
                    text = "Invalid or missing provider with name {{.name}}."
                    bad.errors["name"] = ValidationError("validation_missing_provider", text, {"name": p["name"]})
                elif p["name"] in seen:
                    text = "The provider {{.name}} is already registered."
                    bad.errors["name"] = ValidationError("validation_duplicated_provider", text, {"name": p["name"]})
                if (p.get("extra") or {}).get("jwksURL") and not p.get("userInfoURL"):
                    bad.errors["extra"] = ValidationError("validation_not_supported", "jwksURL is not supported yet, set userInfoURL instead.")
                seen.add(p["name"])
                if bad:
                    errs[str(i)] = bad
            if errs:
                raise ValidationErrors({"providers": ValidationErrors(errs)})

        rules |= {
            "authRule": auth_rule,
            "manageRule": manage_rule,
            "passwordAuth": password_auth,
            "authAlert": auth_alert,
            "otp": otp,
            "mfa": mfa,
            "oauth2": oauth2,
            **{k: token(k) for k in _TOKENS},
            **{k: template(k) for k in ("verificationTemplate", "resetPasswordTemplate", "confirmEmailChangeTemplate")},
        }
    return collect(rules)


def check(conn: sqlite3.Connection, col: dict[str, Any], *, auto_id: bool = False, tried: bool = False) -> dict[str, Any] | None:
    """Prepare and validate a collection like ``save``, without writing. Returns the stored one."""
    original = _stored(conn, col)
    _prepare(conn, col, original, auto_id)
    errors = validate(conn, col, original, tried=tried)
    if errors:
        raise errors
    return original


def save(conn: sqlite3.Connection, col: dict[str, Any], *, auto_id: bool = False, tried: bool = False) -> None:
    """Validate and persist a collection, then sync its record table. Runs in the caller's transaction.

    A collection with an empty ``created`` is new (``IsNew``); otherwise the stored
    row with the same id is updated. ``auto_id`` means the id came from the scaffold, so it's
    recomputed from the final type and name. ``tried`` means that ``check`` has run a view's query already.
    Raises ``ValidationErrors`` when it's invalid.
    """
    original = check(conn, col, auto_id=auto_id, tried=tried)
    working = {v["id"] for v in find_all(conn) if v["type"] == "view" and v["id"] != col["id"] and not _view_error(conn, v)}
    _write(conn, col, original)
    _refresh_views(conn, working)


def _view_error(conn: sqlite3.Connection, col: dict[str, Any]) -> str:
    """Why the view's query doesn't work at the moment, or an empty string."""
    from pybase.core import view  # circular: views read collections

    try:
        view.fields_of(conn, col["options"]["viewQuery"])
    except view.ViewError as err:
        return str(err)
    return ""


def _stored(conn: sqlite3.Connection, col: dict[str, Any]) -> dict[str, Any] | None:
    if not col["created"]:
        return None
    row = conn.execute("SELECT * FROM `_collections` WHERE `id` = ?", (col["id"],)).fetchone()
    if row is None:
        raise LookupError(f"collection {col['id']!r} doesn't exist")
    return from_row(row)


def _write(conn: sqlite3.Connection, col: dict[str, Any], original: dict[str, Any] | None) -> None:
    """Store the row, and create or change the table or SQL view behind it."""
    if original and col["type"] == "auth" and col["options"].get("authRule") != original["options"].get("authRule"):
        col["options"]["authToken"]["secret"] = random_string(50)
    if col["type"] == "view":
        from pybase.core import view  # circular: views read collections

        if original:
            conn.execute(f"DROP VIEW IF EXISTS `{original['name']}`")
        view.create(conn, col["name"], col["options"]["viewQuery"])
    row = col | {k: json.dumps(col[k], separators=(",", ":")) for k in ("fields", "indexes", "options")}
    names = list(row)
    if original is None:
        conn.execute(
            f"INSERT INTO `_collections` ({', '.join(f'`{k}`' for k in names)}) VALUES ({', '.join('?' * len(names))})",
            [row[k] for k in names],
        )
    else:
        sets = ", ".join(f"`{k}` = ?" for k in names)
        conn.execute(f"UPDATE `_collections` SET {sets} WHERE `id` = ?", [row[k] for k in names] + [original["id"]])
    sync_table(conn, col, original)


def _refresh_views(conn: sqlite3.Connection, working: set[str]) -> None:
    """Update the views after a collection they may use has changed (``resaveViewsWithChangedFields``).

    A change that breaks a view that worked is refused: SQLite would leave it running, with empty fields.
    """
    from pybase.core import view  # circular: views read collections

    def shape(fields: list[dict[str, Any]]) -> str:
        return json.dumps([f | {"id": ""} for f in fields], sort_keys=True)

    for col in find_all(conn):
        if col["id"] in working:
            error = _view_error(conn, col)
            if error:
                raise ValueError(f"the view {col['name']!r} uses it ({error}). Change or delete the view first, or import both changes together")
            if shape(view.fields_of(conn, col["options"]["viewQuery"])) != shape(col["fields"]):
                save(conn, col, tried=True)


# --- import ----------------------------------------------------------------------------------


class ImportFailed(ValueError):
    """The import was refused. Nothing of it is kept, because the caller's transaction rolls back."""


def _merged(conn: sqlite3.Connection, data: dict[str, Any], delete_missing: bool) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """One imported collection on top of the stored one, and the stored one."""
    key = data.get("id") or data.get("name") or ""
    existing = find(conn, key) if isinstance(key, str) and key else None
    if existing is None:
        kind, name = data.get("type") or "base", data.get("name") or ""
        if not isinstance(kind, str) or not isinstance(name, str):
            raise BindError("the type and name must be text")
        col = new_collection(kind, name)
        bind(col, data)
        return col, None
    col = copy.deepcopy(existing)
    bind(col, data | ({"fields": []} if delete_missing and data.get("fields") is None else {}))
    stored_ids = {f["id"] for f in existing["fields"]}
    for f in col["fields"]:
        if f["id"] not in stored_ids:  # the same field under another id: keep its column and data
            same = next((x for x in existing["fields"] if (x["name"], x["type"]) == (f["name"], f["type"])), None)
            if same is not None and all(x["id"] != same["id"] for x in col["fields"]):
                f["id"] = same["id"]
    for f in existing["fields"]:
        if (f.get("system") or not delete_missing) and all(x["id"] != f["id"] for x in col["fields"]):
            add_field(col, f)
    return col, existing


def import_all(
    conn: sqlite3.Connection, items: list[dict[str, Any]], delete_missing: bool = False, tried: Collection[str] = ()
) -> list[dict[str, Any]]:
    """Create or update many collections at once (``ImportCollections``). Runs in the caller's transaction.

    With ``delete_missing``, every other collection that isn't a system one is deleted with its records,
    and so are the fields that aren't in ``items``. The view queries in ``tried`` aren't run again. Returns the deleted collections.
    """
    from pybase.core import view  # circular: views read collections

    if not items:
        raise ImportFailed("no collections to import")  # would delete everything
    merged = [_merged(conn, data, delete_missing) for data in items]
    for col, original in merged:  # these end up in SQL before the full validation
        # the id of a new collection names its storage folder; the full validation below no longer sees it as new
        cid = col["id"]
        if not original and cid and not (isinstance(cid, str) and len(cid) <= 100 and _NAME_CHARS.match(cid)):
            raise ImportFailed(f"invalid id {cid!r}")
        for name in (col["name"], *(f["name"] for f in col["fields"])):
            if not isinstance(name, str) or not _NAME_CHARS.match(name):
                raise ImportFailed(f"invalid name {name!r}")
    ids = {col["id"] for col, _ in merged}
    if len(ids) != len(merged):
        raise ImportFailed("the same collection is listed twice")

    stored = find_all(conn)
    # views that don't work before the import and aren't part of it mustn't block it
    broken = {c["id"] for c in stored if c["type"] == "view" and c["id"] not in ids and _view_error(conn, c)}
    # SQLite refuses to change a table while a view is broken, so the views come back at the end
    sql_views = dict(conn.execute("SELECT `name`, `sql` FROM `sqlite_master` WHERE `type` = 'view'").fetchall())
    for name in sql_views:
        conn.execute(f"DROP VIEW `{name}`")
    deleted = [c for c in stored if delete_missing and c["id"] not in ids and not c["system"]]
    for col in deleted:
        delete(conn, col, check=False)

    def put(col: dict[str, Any], original: dict[str, Any] | None) -> None:
        _prepare(conn, col, original, False)
        _write(conn, col, original)

    views = [m for m in merged if m[0]["type"] == "view"]
    views += [(c, copy.deepcopy(c)) for c in stored if c["type"] == "view" and c["id"] not in ids and c not in deleted]
    for col, original in merged:
        if col["type"] != "view":
            put(col, original)
    while views:  # a view can use another one, in any order
        waiting, errors = [], []
        for col, original in views:
            try:
                with view.savepoint(conn):
                    put(col, original)
            except (ValueError, sqlite3.Error) as err:
                waiting.append((col, original))
                errors.append(f"failed to save collection {col['name']!r}: {err}")
        if len(waiting) == len(views):
            for (col, _), error in zip(waiting, errors, strict=True):
                if col["id"] not in broken:
                    raise ImportFailed(error)
            # one that still runs stays as it was: superusers may be reading it
            skipped = [col["name"] for col, _ in waiting if col["name"] in sql_views]
            for name in skipped:
                conn.execute(sql_views[name])
            for name in skipped:  # after all are back, as they can use each other
                try:
                    conn.execute(f"SELECT * FROM `{name}` LIMIT 0")
                except sqlite3.Error:
                    conn.execute(f"DROP VIEW `{name}`")  # it would block table changes
            for error in errors:
                log.warning("skipped a broken view, fix its viewQuery and save it again: %s", error)
            break
        views = waiting

    for col, original in merged:  # last, so that collections can refer to each other
        errs = validate(conn, col, original or col, saved=True, tried=col["options"].get("viewQuery") in tried)
        if errs:
            details = json.dumps(errs.to_data(), indent=2)
            raise ImportFailed(f"Data validations failed for collection {col['name']!r} ({col['id']}):\n{details}")
    return deleted


# --- record table sync ---------------------------------------------------------------------


def _create_indexes(conn: sqlite3.Connection, col: dict[str, Any]) -> None:
    errs = {}
    for i, sql in enumerate(col["indexes"]):
        idx = parse_index(sql)
        idx.table_name = col["name"]
        if not idx.is_valid():
            errs[str(i)] = ValidationError("validation_invalid_index_expression", "Invalid CREATE INDEX expression.")
            continue
        try:
            conn.execute(idx.build())
        except sqlite3.Error as e:
            errs[str(i)] = ValidationError("validation_invalid_index_expression", f"Failed to create index {idx.index_name} - {e}.")
    if errs:
        raise ValidationErrors({"indexes": ValidationErrors(errs)})


def sync_table(conn: sqlite3.Connection, new: dict[str, Any], old: dict[str, Any] | None) -> None:
    """``SyncRecordTableSchema``: create the record table, or alter it to match ``new``."""
    if new["type"] == "view":
        return
    if old is None or not has_table(conn, old["name"]):
        cols = ", ".join(f"`{f['name']}` {column_type(f)}" for f in sorted(new["fields"], key=lambda f: f["name"]))
        conn.execute(f"CREATE TABLE `{new['name']}` ({cols})")
        _create_indexes(conn, new)
        return

    table = new["name"]
    renamed = old["name"].lower() != table.lower()  # like strings.EqualFold: case-only renames keep the table
    dumps = lambda v: json.dumps(v, sort_keys=True)  # noqa: E731
    indexes_changed = renamed or dumps(old["fields"]) != dumps(new["fields"]) or old["indexes"] != new["indexes"]
    if indexes_changed:
        for sql in old["indexes"]:
            name = parse_index(sql).index_name
            if not name:
                raise ValueError(f"failed to drop index - missing index name: {sql}")
            conn.execute("DROP INDEX IF EXISTS `" + name.replace("`", "``") + "`")
    if renamed:
        conn.execute(f"ALTER TABLE `{old['name']}` RENAME TO `{table}`")

    new_ids = {f["id"] for f in new["fields"]}
    for f in old["fields"]:
        if f["id"] not in new_ids:
            conn.execute(f"ALTER TABLE `{table}` DROP COLUMN `{f['name']}`")

    old_by_id = {f["id"]: f for f in old["fields"]}
    pending = []
    for f in new["fields"]:
        o = old_by_id.get(f["id"])
        tmp = f["name"] + random_string(5)
        if o is None:
            conn.execute(f"ALTER TABLE `{table}` ADD `{tmp}` {column_type(f)}")
        elif o["name"] != f["name"]:
            conn.execute(f"ALTER TABLE `{table}` RENAME COLUMN `{o['name']}` TO `{tmp}`")
        else:
            continue
        pending.append((tmp, f["name"]))
    for tmp, name in pending:
        conn.execute(f"ALTER TABLE `{table}` RENAME COLUMN `{tmp}` TO `{name}`")

    converted = [f for f in new["fields"] if is_multiple(f) != is_multiple(old_by_id.get(f["id"]) or {"type": ""})]
    views = conn.execute("SELECT `name`, `sql` FROM `sqlite_master` WHERE `type` = 'view'").fetchall() if converted else []
    for v in views:  # SQLite would follow the temporary name into them
        conn.execute(f"DROP VIEW `{v['name']}`")
    for f in converted:
        tmp = "_" + f["name"] + random_string(5)
        conn.execute(f"ALTER TABLE `{table}` RENAME COLUMN `{f['name']}` TO `{tmp}`")
        conn.execute(f"ALTER TABLE `{table}` ADD `{f['name']}` {column_type(f)}")
        if is_multiple(f):
            expr = (
                f"CASE WHEN COALESCE(`{tmp}`, '') = '' THEN '[]' ELSE (CASE WHEN json_valid(`{tmp}`) AND "
                f"json_type(`{tmp}`) == 'array' THEN `{tmp}` ELSE json_array(`{tmp}`) END) END"
            )
        else:
            expr = (
                f"CASE WHEN COALESCE(`{tmp}`, '[]') = '[]' THEN '' ELSE (CASE WHEN json_valid(`{tmp}`) AND "
                f"json_type(`{tmp}`) == 'array' THEN COALESCE(json_extract(`{tmp}`, '$[#-1]'), '') ELSE `{tmp}` END) END"
            )
        conn.execute(f"UPDATE `{table}` SET `{f['name']}` = ({expr})")
        conn.execute(f"ALTER TABLE `{table}` DROP COLUMN `{tmp}`")
    for v in views:
        conn.execute(v["sql"])

    if indexes_changed:
        _create_indexes(conn, new)
    conn.execute("PRAGMA optimize")


# --- delete ----------------------------------------------------------------------------------


def delete(conn: sqlite3.Connection, col: dict[str, Any], *, check: bool = True) -> None:
    """Delete a collection and drop its table. Refuses system collections, and ones that others depend on."""
    if col["system"]:
        raise ValueError(f"[{col['name']}] system collections cannot be deleted")
    refs = references(conn, col) if check else []
    if refs:
        raise ValueError(f"[{col['name']}] failed to delete due to existing relation references: {', '.join(refs)}")
    conn.execute(f"DROP {'VIEW' if col['type'] == 'view' else 'TABLE'} IF EXISTS `{col['name']}`")
    conn.execute("DELETE FROM `_collections` WHERE `id` = ?", (col["id"],))
    if col["type"] == "auth":  # a collection recreated under the same name gets the same id
        for table in ("_mfas", "_otps", "_authOrigins", "_externalAuths"):
            conn.execute(f"DELETE FROM `{table}` WHERE `collectionRef` = ?", (col["id"],))
    if check:
        for other in find_all(conn):
            error = _view_error(conn, other) if other["type"] == "view" else ""
            if error:
                raise ValueError(f"[{col['name']}] failed to delete due to the existing view {other['name']}: {error}")
