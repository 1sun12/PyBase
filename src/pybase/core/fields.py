"""The 14 field types: settings, column types, value casting and validation.

A field is a plain dict in the JSON shape stored in ``_collections.fields``.
Error codes and messages are part of the API contract.
"""

from __future__ import annotations

import json
import math
import re
import stringprep
import unicodedata
import zlib
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote

from pybase.tools.filesystem import File, file_name
from pybase.tools.pattern import compile_pattern, search
from pybase.tools.types import json_loads
from pybase.tools.validation import (
    UNSUPPORTED,
    ValidationError,
    ValidationErrors,
    collect,
    length,
    max_value,
    min_value,
    required,
)

__all__ = [
    "DEFAULTS",
    "column_type",
    "crc32",
    "fits",
    "is_multiple",
    "new_field",
    "prepare_value",
    "to_files",
    "validate_files",
    "validate_settings",
    "validate_value",
]

MAX_SAFE_INT = (1 << 53) - 1
RESERVED_NAMES = ("null", "true", "false", "_rowid_", "collectionId", "collectionName", "expand")
DEFAULT_ID_PATTERN = "^[a-z0-9]+$"
PATTERN_MAX = 255  # the longest value a field pattern is checked against
DEFAULT_FILE_SIZE = 5 << 20

_COMMON = {"help": "", "hidden": False, "presentable": False, "required": False, "system": False}
_DOMAINS = {"exceptDomains": [], "onlyDomains": []}

# Per-type settings and defaults, matching the Go structs' JSON tags.
DEFAULTS: dict[str, dict[str, Any]] = {
    "text": _COMMON | {"autogeneratePattern": "", "max": 0, "min": 0, "pattern": "", "primaryKey": False},
    "number": _COMMON | {"max": None, "min": None, "onlyInt": False},
    "bool": dict(_COMMON),
    "email": _COMMON | _DOMAINS,
    "url": _COMMON | _DOMAINS,
    "editor": _COMMON | {"convertURLs": False, "maxSize": 0},
    "date": _COMMON | {"max": "", "min": ""},
    "autodate": {"hidden": False, "onCreate": False, "onUpdate": False, "presentable": False, "system": False},
    "select": _COMMON | {"maxSelect": 0, "values": []},
    "json": _COMMON | {"maxSize": 0},
    "relation": _COMMON | {"cascadeDelete": False, "collectionId": "", "maxSelect": 0, "minSelect": 0},
    "file": _COMMON | {"maxSelect": 0, "maxSize": 0, "mimeTypes": [], "protected": False, "thumbs": []},
    "password": _COMMON | {"cost": 0, "max": 0, "min": 0, "pattern": ""},
    "geoPoint": dict(_COMMON),
}


def crc32(value: str) -> str:
    """The IEEE CRC-32 of the string, in decimal."""
    return str(zlib.crc32(value.encode()))


def new_field(type: str, name: str, **settings: Any) -> dict[str, Any]:
    """A field dict with the type's defaults. The id is assigned when it's added to a collection."""
    if type not in DEFAULTS:
        raise ValueError(f"Unknown field type {type!r}.")
    field = {"id": "", "name": name, "type": type} | {k: (v.copy() if isinstance(v, list) else v) for k, v in DEFAULTS[type].items()}
    unknown = settings.keys() - field.keys()
    if unknown:
        raise ValueError(f"Unknown {type} field settings: {', '.join(sorted(unknown))}.")
    return field | settings


def normalize(field: dict[str, Any]) -> dict[str, Any]:
    """A field from JSON: known keys only, defaults filled in, like Go's typed unmarshal."""
    t = field.get("type")
    if t not in DEFAULTS:
        raise ValidationError("validation_invalid_field_type", "Missing or unknown field type.")
    out = new_field(t, "")
    for k, v in field.items():
        if k in out and v is not None:  # null means the default
            if not fits(out[k], v):
                raise ValidationError("validation_invalid_field_setting", f"Invalid type for the field setting {k!r}.")
            out[k] = v
    return out


def fits(default: Any, value: Any) -> bool:
    """Whether a setting has the type of its default. A ``None`` default stands for an optional number."""
    if default is None:
        return value is None or type(value) in (int, float)
    if isinstance(default, list):
        return isinstance(value, list) and all(isinstance(v, str) for v in value)
    return type(value) is type(default)  # not isinstance: a bool is an int in Python


def is_multiple(field: dict[str, Any]) -> bool:
    return field["type"] in ("select", "relation", "file") and (field.get("maxSelect") or 0) > 1


def column_type(field: dict[str, Any]) -> str:
    """The SQLite column definition (each type's ``ColumnType``)."""
    t = field["type"]
    if t == "text" and field.get("primaryKey"):
        # Only a fallback for raw SQL inserts; records get their ids from the autogenerate pattern.
        return "TEXT PRIMARY KEY DEFAULT ('r'||lower(hex(randomblob(7)))) NOT NULL"
    if t == "number":
        return "NUMERIC DEFAULT 0 NOT NULL"
    if t == "bool":
        return "BOOLEAN DEFAULT FALSE NOT NULL"
    if t == "json":
        return "JSON DEFAULT NULL"
    if t == "geoPoint":
        return """JSON DEFAULT '{"lon":0,"lat":0}' NOT NULL"""
    if is_multiple(field):
        return "JSON DEFAULT '[]' NOT NULL"
    return "TEXT DEFAULT '' NOT NULL"


# --- casting (spf13/cast and tools/types equivalents) -------------------------------------


def to_string(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, bool):
        return "true" if raw else "false"
    if isinstance(raw, float):
        return repr(raw) if not raw.is_integer() else str(int(raw))
    if isinstance(raw, (dict, list)):
        return json.dumps(raw, separators=(",", ":"))
    return str(raw)


def to_float(raw: Any) -> float:
    if isinstance(raw, bool):
        return 1.0 if raw else 0.0
    try:
        return float(raw)
    except OverflowError:
        return math.inf  # refused by the validation, instead of saving another number
    except (TypeError, ValueError):
        return 0.0


def to_bool(raw: Any) -> bool:
    if isinstance(raw, str):
        return raw.strip() in ("1", "t", "T", "TRUE", "true", "True")
    if isinstance(raw, (int, float)):
        return raw != 0
    return bool(raw) if raw is not None else False


def to_datetime(raw: Any) -> str:
    """``types.ParseDateTime``: "" for unparsable or empty input, else ``2006-01-02 15:04:05.000Z``."""
    if raw is None or raw == "":
        return ""
    try:
        if isinstance(raw, datetime):
            dt = raw
        elif isinstance(raw, (int, float)) and not isinstance(raw, bool):
            dt = datetime.fromtimestamp(raw, UTC)
        else:
            dt = datetime.fromisoformat(str(raw).strip())
        dt = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    except (ValueError, OverflowError, OSError):
        return ""
    return dt.replace(tzinfo=None).isoformat(" ", "milliseconds") + "Z"


def to_unique_strings(raw: Any) -> list[str]:
    """``list.ToUniqueStringSlice``: strings, JSON-array strings and lists, minus blanks and duplicates."""
    if raw is None:
        items: list[Any] = []
    elif isinstance(raw, str):
        items = [raw]
        if "[" in raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    items = parsed
            except ValueError:
                pass
    elif isinstance(raw, (list, tuple, set)):
        items = list(raw)
    else:
        items = [raw]
    return [s for s in dict.fromkeys(map(to_string, items)) if s]


def to_files(raw: Any) -> list[str | File]:
    """File field items: existing names and new ``File`` objects, without blanks and duplicates."""
    items: list[str | File] = []
    for item in raw if isinstance(raw, (list, tuple)) else [raw]:
        items += [item] if isinstance(item, File) else to_unique_strings(item)
    return list({file_name(i): i for i in items}.values())


def _json_raw(raw: Any) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        if raw == "":
            return '""'
        if raw in ("null", "true", "false"):
            return raw
        if raw[0] in '0123456789-"[{':
            try:
                json_loads(raw)
                return raw
            except ValueError:
                pass
        return json.dumps(raw, ensure_ascii=False)
    return json.dumps(raw, separators=(",", ":"), sort_keys=True, ensure_ascii=False)  # a filter searches this text


def prepare_value(field: dict[str, Any], raw: Any) -> Any:
    """Cast a raw input or DB value to the field's value type (``PrepareValue``)."""
    t = field["type"]
    if t in ("text", "email", "url", "editor", "password"):
        return to_string(raw)
    if t == "number":
        return to_float(raw)
    if t == "bool":
        return to_bool(raw)
    if t in ("date", "autodate"):
        return to_datetime(raw)
    if t in ("select", "relation", "file"):
        values = to_files(raw) if t == "file" else to_unique_strings(raw)
        if is_multiple(field):
            return values
        return values[-1] if values else ""
    if t == "json":
        return _json_raw(raw)
    if t == "geoPoint":
        point = raw
        if isinstance(raw, (str, bytes)):
            point = json.loads(raw) if raw else {}
        if point is None:
            point = {}
        if not isinstance(point, dict):
            raise ValidationError("validation_invalid_value", "Invalid value.")
        return {"lon": to_float(point.get("lon", 0)), "lat": to_float(point.get("lat", 0))}
    raise ValueError(f"Unknown field type {t!r}.")


# --- value validation ----------------------------------------------------------------------


def _domain_rules(field: dict[str, Any], domain: str, code: str, message: str) -> None:
    only, exc = ([d.lower() for d in field.get(k) or []] for k in ("onlyDomains", "exceptDomains"))
    if (only and domain.lower() not in only) or domain.lower() in exc:
        raise ValidationError(code, message)


_EMAIL = re.compile(r"^[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*\Z")
_URL = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://[^\s/?#]+[^\s]*\Z")


def _url_domain(url: str) -> str:
    """The domain a browser opens: without user name, port and final dot, decoded, and in its ASCII form."""
    host = re.split(r"[/?#]", url.split("://", 1)[1], maxsplit=1)[0].rsplit("@", 1)[-1]
    host = unquote(re.sub(r":[0-9]*\Z", "", host))
    host = "".join(c for c in host if not stringprep.in_table_b1(c))  # invisible characters, which browsers drop
    host = unicodedata.normalize("NFKC", host).lower().replace("\u3002", ".").rstrip(".")
    # a longer label is never valid, and encoding it would be slow
    return ".".join(p if p.isascii() or len(p) > 63 else "xn--" + p.encode("punycode").decode() for p in host.split("."))


def validate_value(field: dict[str, Any], value: Any, *, changed: bool = True) -> None:
    """Check a prepared value against the field's settings (``ValidateValue``).

    ``changed`` is false for a value that's already stored. It may stay if only a newer check refuses it.

    shortcut: checks that need the database (text primary key uniqueness, relation ids exist,
    file uploads) run in the record save pipeline (``core/records.py``), not here.
    """
    t = field["type"]
    req = field.get("required", False)
    if t in ("text", "password"):
        if not isinstance(value, str):
            raise ValidationError(*UNSUPPORTED)
        if req or field.get("primaryKey"):
            required(value)
        if value == "":
            return
        n = len(value)
        if field.get("min") and n < field["min"]:
            raise ValidationError("validation_min_text_constraint", "Must be at least {{.min}} character(s).", {"min": field["min"]})
        limit = field.get("max") or (5000 if t == "text" else 71)
        if field.get("pattern") and changed:  # a value saved before the cap may stay
            # a check takes time in proportion to the length, but up to MAX_SIZE steps per character
            limit = min(limit, PATTERN_MAX)
        if n > limit:
            if t == "password":
                raise ValidationError("validation_max_text_constraint", f"Must be less than {limit} character(s)")
            raise ValidationError("validation_max_text_constraint", "Must be no more than {{.max}} character(s).", {"max": limit})
        if field.get("pattern"):
            _check_regex(field["pattern"])  # a pattern saved before this check existed may be unsupported
            if not search(field["pattern"], value):
                raise ValidationError("validation_invalid_format", "Invalid value format.")
        if t == "text" and field.get("primaryKey") and field.get("pattern") != DEFAULT_ID_PATTERN:
            for ch in ".\\/|\"'`<>:?*%$\0\t\n\r ":
                if ch in value:
                    raise ValidationError("validation_forbidden_pk_character", "'{{.ch}}' is not a valid primary key character.", {"ch": ch})
            reserved = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
            if len(value) <= 4 and value.upper() in reserved:
                raise ValidationError(
                    "validation_reserved_pk", "The primary key '{{.reserved}}' is reserved and cannot be used.", {"reserved": value}
                )
    elif t == "number":
        if not isinstance(value, float):
            raise ValidationError(*UNSUPPORTED)
        if math.isnan(value) or math.isinf(value):
            raise ValidationError("validation_not_a_number", "The submitted number is not properly formatted")
        if value == 0:
            if req:
                required(value)
            return
        if field.get("onlyInt") and not value.is_integer():
            raise ValidationError("validation_only_int_constraint", "Decimal numbers are not allowed")
        if field.get("min") is not None and value < field["min"]:
            raise ValidationError("validation_min_number_constraint", "Must be greater or equal than {{.min}}", {"min": field["min"]})
        if field.get("max") is not None and value > field["max"]:
            raise ValidationError("validation_max_number_constraint", "Must be less or equal than {{.max}}", {"max": field["max"]})
    elif t == "bool":
        if not isinstance(value, bool):
            raise ValidationError(*UNSUPPORTED)
        if req:
            required(value)
    elif t in ("email", "url"):
        if not isinstance(value, str):
            raise ValidationError(*UNSUPPORTED)
        if req:
            required(value)
        if value == "":
            return
        if t == "email":
            if not _EMAIL.match(value):
                raise ValidationError("validation_is_email", "must be a valid email address")
            _domain_rules(field, value.rsplit("@", 1)[1], "validation_email_domain_not_allowed", "Email domain is not allowed")
        elif changed:
            # browsers read a backslash as a slash, so the domain isn't the one it seems to be
            if not _URL.match(value) or "\\" in value or value.lower().startswith("javascript:"):
                raise ValidationError("validation_invalid_url", "Must be a valid url")
            _domain_rules(field, _url_domain(value), "validation_url_domain_not_allowed", "Url domain is not allowed")
    elif t == "editor":
        if not isinstance(value, str):
            raise ValidationError(*UNSUPPORTED)
        if req:
            required(value)
        limit = field.get("maxSize") or 5 << 20
        if len(value.encode()) > limit:
            raise ValidationError("validation_content_size_limit", "The maximum allowed content size is {{.maxSize}} bytes", {"maxSize": limit})
    elif t == "date":
        if not isinstance(value, str):
            raise ValidationError(*UNSUPPORTED)
        if value == "":
            if req:
                required(value)
            return
        if field.get("min"):
            min_value(value, to_datetime(field["min"]))
        if field.get("max"):
            max_value(value, to_datetime(field["max"]))
    elif t in ("select", "relation", "file"):
        values = value if isinstance(value, list) else ([value] if value else [])
        if not values:
            if req:
                required(values)
            return
        if t == "relation" and field.get("minSelect") and len(values) < field["minSelect"]:
            raise ValidationError("validation_not_enough_values", "Select at least {{.minSelect}}", {"minSelect": field["minSelect"]})
        limit = max(field.get("maxSelect") or 0, 1)
        if len(values) > limit:
            if t == "file":
                raise ValidationError("validation_too_many_files", "The maximum allowed files is {{.maxSelect}}", {"maxSelect": limit})
            raise ValidationError("validation_too_many_values", "Select no more than {{.maxSelect}}", {"maxSelect": limit})
        if t == "select":
            for v in values:
                if v not in field.get("values", []):
                    raise ValidationError("validation_invalid_value", "Invalid value {{.value}}", {"value": v})
    elif t == "json":
        if value is not None and not isinstance(value, str):
            raise ValidationError(*UNSUPPORTED)
        raw = value or ""
        limit = field.get("maxSize") or 1 << 20
        if len(raw.encode()) > limit:
            raise ValidationError("validation_json_size_limit", "The maximum allowed JSON size is {{.maxSize}} bytes", {"maxSize": limit})
        if raw:
            try:
                json_loads(raw)
            except ValueError:
                raise ValidationError("validation_invalid_json", "Must be a valid json value") from None
        if req and raw.strip() in ("null", '""', "[]", "{}", ""):
            required("")
    elif t == "geoPoint":
        if not isinstance(value, dict):
            raise ValidationError(*UNSUPPORTED)
        if value["lat"] == 0 and value["lon"] == 0:
            if req:
                required(0)
            return
        if not -90 <= value["lat"] <= 90:
            raise ValidationError("validation_invalid_latitude", "Latitude must be between -90 and 90 degrees.")
        if not -180 <= value["lon"] <= 180:
            raise ValidationError("validation_invalid_longitude", "Longitude must be between -180 and 180 degrees.")


_LOOSE_FILE_NAME = re.compile(r"[^./\\][^/\\]+")


def validate_files(field: dict[str, Any], value: Any, existing: set[str]) -> None:
    """Check a file field's items. Plain names must already belong to the record: only uploads add files."""
    items = to_files(value)
    unknown = [i[:250] for i in items if isinstance(i, str) and i not in existing]
    if unknown:
        raise ValidationError("validation_invalid_file", "Invalid new files: {{.invalidFiles}}.", {"invalidFiles": unknown})
    validate_value(field, value)  # required and maxSelect
    limit, types = field.get("maxSize") or DEFAULT_FILE_SIZE, field.get("mimeTypes") or []
    for f in items:
        if not isinstance(f, File):
            continue
        length(f.name, 1, 150)
        if not _LOOSE_FILE_NAME.fullmatch(f.name):
            raise ValidationError("validation_match_invalid", "must be in a valid format")
        if f.size > limit:
            raise ValidationError(
                "validation_file_size_limit",
                "Failed to upload {{.file}} - the maximum allowed file size is {{.maxSize}} bytes.",
                {"file": f.original_name[:300], "maxSize": limit},
            )
        if types and f.content_type not in {str(t).partition(";")[0].strip().lower() for t in types}:
            raise ValidationError("validation_invalid_mime_type", f'"{f.name}" mime type must be one of: {", ".join(map(str, types))}.')


# --- settings validation -------------------------------------------------------------------

_NAME = re.compile(r"^\w+\Z", re.ASCII)
_DOMAIN = re.compile(r"^(?=.{1,253}$)(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,}\Z")
_THUMB = re.compile(r"^(\d+)x(\d+)(t|b|f)?\Z")


def _str(value: Any) -> str:
    if not isinstance(value, str):
        raise ValidationError(*UNSUPPORTED)
    return value


def _check_id(value: Any) -> None:
    required(_str(value))
    length(value, 1, 100)


def _check_name(value: Any) -> None:
    required(_str(value))
    length(value, 1, 100)
    if not _NAME.match(value):
        raise ValidationError("validation_match_invalid", "must be in a valid format")
    if value in RESERVED_NAMES:
        raise ValidationError("validation_not_in_invalid", "must not be in list")
    if "_via_" in value.lower():
        raise ValidationError("validation_found_via", 'The value cannot contain "_via_".')


def _check_help(value: Any) -> None:
    length(_str(value), 1, 300)


def _check_regex(value: Any) -> None:
    try:
        compile_pattern(_str(value))
    except re.error as e:
        raise ValidationError("validation_invalid_regex", str(e)) from None


def _int_range(lo: int, hi: int = MAX_SAFE_INT) -> Callable[[Any], None]:
    def check(value: Any) -> None:
        min_value(value, lo)
        max_value(value, hi)

    return check


def _domains(field: dict[str, Any], key: str, other: str) -> Callable[[], None]:
    def check() -> None:
        values = field.get(key) or []
        if field.get(other) and values:
            raise ValidationError("validation_empty", "must be blank")
        errs = {}
        for i, d in enumerate(values):
            if not isinstance(d, str) or not _DOMAIN.match(d):
                errs[str(i)] = ValidationError("validation_is_domain", "must be a valid domain")
        if errs:
            raise ValidationErrors(errs)

    return check


def validate_settings(
    field: dict[str, Any],
    collection: dict[str, Any],
    old_collection: dict[str, Any] | None,
    find_collection: Callable[[str], dict[str, Any] | None],
) -> ValidationErrors:
    """Check a field's settings (``ValidateSettings``). Returns errors keyed by setting name."""
    t = field["type"]
    f = field
    rules: dict[str, Callable[[], None]] = {"id": lambda: _check_id(f.get("id")), "name": lambda: _check_name(f.get("name"))}
    if "help" in DEFAULTS[t]:
        rules["help"] = lambda: _check_help(f.get("help", ""))

    old = next((o for o in (old_collection or {}).get("fields", []) if o.get("id") == f.get("id")), None)

    if t == "text":
        def name() -> None:
            _check_name(f.get("name"))
            if f.get("primaryKey") and f["name"] != "id":
                raise ValidationError("validation_in_invalid", 'The primary key must be named "id".')

        def pk() -> None:
            pks = [x for x in collection.get("fields", []) if x.get("type") == "text" and x.get("primaryKey")]
            if f.get("primaryKey") and len(pks) > 1:
                raise ValidationError(
                    "validation_unsupported_composite_pk", "Composite PKs are not supported and the collection must have only 1 PK."
                )

        def pattern() -> None:
            if f.get("primaryKey"):
                required(f.get("pattern"))
            _check_regex(f.get("pattern", ""))

        def hidden() -> None:
            if f.get("primaryKey") and f.get("hidden"):
                raise ValidationError("validation_empty", "must be blank")

        def req() -> None:
            if f.get("primaryKey"):
                required(f.get("required"))

        rules |= {
            "name": name,
            "primaryKey": pk,
            "min": lambda: _int_range(0)(f.get("min")),
            "max": lambda: _int_range(f.get("min") or 0)(f.get("max")),
            "pattern": pattern,
            "hidden": hidden,
            "required": req,
            # shortcut: only checks the pattern compiles; it could also test-generate sample values
            "autogeneratePattern": lambda: _check_regex(f.get("autogeneratePattern", "")),
        }
    elif t == "number":
        def only_int(key: str) -> Callable[[], None]:
            def check() -> None:
                v = f.get(key)
                if v is not None and f.get("onlyInt") and not float(v).is_integer():
                    raise ValidationError("validation_only_int_constraint", "Decimal numbers are not allowed")
                if key == "max" and v is not None and f.get("min") is not None and v < f["min"]:
                    raise ValidationError("validation_min_number_constraint", "Must be greater or equal than {{.min}}", {"min": f["min"]})

            return check

        rules |= {"min": only_int("min"), "max": only_int("max")}
    elif t in ("email", "url"):
        rules |= {"exceptDomains": _domains(f, "exceptDomains", "onlyDomains"), "onlyDomains": _domains(f, "onlyDomains", "exceptDomains")}
    elif t in ("editor", "json"):
        rules["maxSize"] = lambda: _int_range(0)(f.get("maxSize"))
    elif t == "date":
        rules["max"] = lambda: None  # intentionally no min/max range check, for compatibility
    elif t == "autodate":
        def flag(key: str, other: str) -> Callable[[], None]:
            def check() -> None:
                if f.get("system") and old is not None and bool(f.get(key)) != bool(old.get(key)):
                    raise ValidationError("validation_values_mismatch", "Values don't match.")
                if not f.get(other) and not f.get(key):
                    raise ValidationError("validation_required", "either onCreate or onUpdate must be enabled")

            return check

        rules |= {"onCreate": flag("onCreate", "onUpdate"), "onUpdate": flag("onUpdate", "onCreate")}
    elif t == "select":
        rules |= {
            "values": lambda: required(f.get("values")),
            "maxSelect": lambda: _int_range(0, len(f.get("values") or []) or 1)(f.get("maxSelect")),
        }
    elif t == "relation":
        def collection_id() -> None:
            cid = f.get("collectionId")
            required(_str(cid))
            if old is not None and old.get("collectionId") != cid:
                raise ValidationError("validation_field_relation_change", "The relation collection cannot be changed.")
            rel = find_collection(cid)  # pyright: ignore[reportArgumentType]
            if rel is None or rel["id"] != cid:
                raise ValidationError("validation_field_relation_missing_collection", "The relation collection doesn't exist.")
            if rel["type"] == "view" and collection.get("type") != "view":
                raise ValidationError(
                    "validation_relation_field_non_view_base_collection",
                    "Only view collections are allowed to have relations to other views.",
                )

        def max_select() -> None:
            if f.get("minSelect"):
                required(f.get("maxSelect"))
            min_value(f.get("maxSelect"), f.get("minSelect") or 0)

        rules |= {"collectionId": collection_id, "minSelect": lambda: min_value(f.get("minSelect"), 0), "maxSelect": max_select}
    elif t == "file":
        def thumbs() -> None:
            errs = {}
            for i, th in enumerate(f.get("thumbs") or []):
                if th in ("0x0", "0x0t", "0x0b", "0x0f"):
                    errs[str(i)] = ValidationError("validation_not_in_invalid", "must not be in list")
                elif not isinstance(th, str) or not _THUMB.match(th):
                    errs[str(i)] = ValidationError("validation_match_invalid", "must be in a valid format")
            if errs:
                raise ValidationErrors(errs)

        rules |= {
            "maxSelect": lambda: _int_range(0)(f.get("maxSelect")),
            "maxSize": lambda: _int_range(0)(f.get("maxSize")),
            "thumbs": thumbs,
        }
    elif t == "password":
        rules |= {
            "min": lambda: _int_range(1, 71)(f.get("min")),
            "max": lambda: _int_range(f.get("min") or 0, 71)(f.get("max")),
            "cost": lambda: _int_range(4, 31)(f.get("cost")),
            "pattern": lambda: _check_regex(f.get("pattern", "")),
        }
    return collect(rules)
