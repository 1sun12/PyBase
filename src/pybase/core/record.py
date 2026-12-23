"""The Record model.

A record keeps the values it was loaded with (``original``) and the values set since
(``data``). ``set()`` understands the field modifiers (``+tags``, ``tags+``, ``tags-``,
``views+``, ``id:autogenerate``); ``get("password:hash")`` reads the stored hash.
"""

from __future__ import annotations

import copy
import json
import math
import re
import secrets
from typing import Any

import bcrypt

from pybase.core.fields import is_multiple, prepare_value, to_files, to_float, to_string, to_unique_strings
from pybase.tools.filesystem import file_name

__all__ = ["PasswordValue", "Record", "random_from_pattern"]


BCRYPT_MAX = 72  # bytes; bcrypt can't use more, and the library refuses them


class PasswordValue:
    """A password field's value: the plain text (only right after it's set) and the bcrypt hash."""

    __slots__ = ("hash", "plain")

    def __init__(self, plain: str = "", hash: str = "") -> None:
        self.plain, self.hash = plain, hash

    def __eq__(self, other: object) -> bool:
        return isinstance(other, PasswordValue) and (self.plain, self.hash) == (other.plain, other.hash)

    def __repr__(self) -> str:
        return f"PasswordValue(hash={self.hash[:7]!r}...)"


_CLASS = re.compile(r"(?:\[([^\]]+)\]|(\\[dw]))(?:\{(\d+)\})?|(\\?.)")


def random_from_pattern(pattern: str) -> str:
    """A random string matching a simple pattern such as ``[a-z0-9]{15}``.

    shortcut: supports character classes with ranges, \\d, \\w, {n} counts and literal characters,
    which covers the default patterns; full regex-based generation isn't supported.
    """
    out = []
    for m in _CLASS.finditer(pattern):
        if m[4] is not None:
            out.append(m[4].lstrip("\\"))
            continue
        spec, chars, i = (m[1] or m[2]).replace(r"\d", "0-9").replace(r"\w", "a-zA-Z0-9_"), [], 0
        while i < len(spec):
            if i + 2 < len(spec) and spec[i + 1] == "-":
                chars += [chr(c) for c in range(ord(spec[i]), ord(spec[i + 2]) + 1)]
                i += 3
            else:
                chars.append(spec[i])
                i += 1
        out.append("".join(secrets.choice(chars) for _ in range(int(m[3] or 1))))
    return "".join(out)


def _subtract(values: list[Any], remove: list[Any]) -> list[Any]:
    names = {file_name(v) for v in remove}
    return [v for v in values if file_name(v) not in names]


class Record:
    def __init__(self, collection: dict[str, Any]) -> None:
        self.collection = collection
        self.id = ""
        self.last_saved_pk = ""
        self.original: dict[str, Any] = {f["name"]: self._prepare(f, None) for f in collection["fields"] if f["name"] != "id"}
        self.uncommitted: dict[str, Any] = {}  # columns written in the open transaction; `original` follows after the commit
        self.data: dict[str, Any] = {}
        self.expand: dict[str, Any] | None = None
        self.visibility: dict[str, bool] = {}
        self.ignore_email_visibility = False
        self.export_custom_data = False

    # --- identity -------------------------------------------------------------------------

    @property
    def is_new(self) -> bool:
        return self.last_saved_pk == ""

    def mark_as_new(self) -> None:
        self.last_saved_pk = ""

    def mark_as_not_new(self) -> None:
        self.last_saved_pk = self.id

    @property
    def files_path(self) -> str:
        """The storage key of the directory that holds this record's files."""
        return f"{self.collection['id']}/{self.last_saved_pk or self.id}"

    def hook_tags(self) -> list[str]:
        return [self.collection["name"], self.collection["id"]]

    @classmethod
    def from_row(cls, collection: dict[str, Any], row: Any) -> Record:
        """A saved record loaded from a database row."""
        rec = cls(collection)
        keys = row.keys()
        for f in collection["fields"]:
            raw = row[f["name"]] if f["name"] in keys else None
            if isinstance(raw, bytes):  # a view can select anything, but a response can't hold it
                raw = raw.decode(errors="replace")
            elif isinstance(raw, float) and not math.isfinite(raw):
                raw = None
            if f["type"] in ("select", "relation", "file") and isinstance(raw, str) and is_multiple(f):
                try:
                    raw = json.loads(raw)
                except ValueError:
                    pass
            value = rec._prepare(f, raw)
            if f["name"] == "id":
                rec.id = value
            rec.original[f["name"]] = value
        rec.mark_as_not_new()
        return rec

    def _prepare(self, field: dict[str, Any], raw: Any) -> Any:
        if field["type"] == "password":
            return PasswordValue(hash=to_string(raw))
        if field["type"] == "bool" and isinstance(raw, int):
            return bool(raw)
        return prepare_value(field, raw)

    # --- raw access -----------------------------------------------------------------------

    def field(self, name: str) -> dict[str, Any] | None:
        return next((f for f in self.collection["fields"] if f["name"] == name), None)

    def set_raw(self, key: str, value: Any) -> None:
        if key == "id":
            self.id = to_string(value)
        self.data[key] = value

    def get_raw(self, key: str) -> Any:
        if key == "id":
            return self.id
        if key in self.data:
            return self.data[key]
        value = self.original.get(key)
        if isinstance(value, (list, dict)):  # a copy: changing it in place must count as a change, not edit `original`
            value = self.data[key] = copy.deepcopy(value)
        return value

    # --- get / set with modifiers ---------------------------------------------------------

    def set(self, key: str, value: Any) -> None:
        if key == "expand":
            self.expand = dict(value or {})
            return
        if not self.set_if_field_exists(key, value):
            self.set_raw(key, value)

    def set_if_field_exists(self, key: str, value: Any) -> dict[str, Any] | None:
        """Apply ``key`` (a field name, possibly with a modifier) if it matches a field."""
        for f in self.collection["fields"]:
            name, t = f["name"], f["type"]
            if t == "text" and key == f"{name}:autogenerate":
                suffix = random_from_pattern(f["autogeneratePattern"]) if f.get("autogeneratePattern") else ""
                self.set_raw(name, to_string(value) + suffix)
                return f
            if t == "number" and key in (f"{name}+", f"{name}-"):
                current = to_float(self.get_raw(name))
                self.set_raw(name, current + to_float(value) if key.endswith("+") else current - to_float(value))
                return f
            if t in ("select", "relation", "file") and key in (f"+{name}", f"{name}+", f"{name}-"):
                items = to_files if t == "file" else to_unique_strings
                current, mod = items(self.get_raw(name)), items(value)
                if key.startswith("+"):
                    merged = mod + current
                elif key.endswith("+"):
                    merged = current + mod
                else:
                    merged = _subtract(current, mod)
                self.set_raw(name, prepare_value(f, merged))
                return f
            if key == name:
                if t == "autodate":
                    return f  # only set_raw can change autodate values
                if t == "password":
                    plain = to_string(value)
                    cost = f.get("cost") or 10
                    hashed = bcrypt.hashpw(plain.encode()[:BCRYPT_MAX], bcrypt.gensalt(cost)).decode() if plain else ""
                    self.set_raw(name, PasswordValue(plain, hashed))
                    return f
                try:
                    self.set_raw(name, prepare_value(f, value))
                except Exception:
                    pass  # casting errors are ignored here; validation reports the bad value
                return f
        return None

    def get(self, key: str) -> Any:
        if key == "expand":
            return self.expand or {}
        for f in self.collection["fields"]:
            if f["type"] == "password" and key in (f["name"], f"{f['name']}:hash"):
                value = self.get_raw(f["name"])
                pv = value if isinstance(value, PasswordValue) else PasswordValue()
                if isinstance(value, str) and value.startswith("$2"):
                    pv = PasswordValue(hash=value)
                return pv.hash if key.endswith(":hash") else pv.plain
        return self.get_raw(key)

    def load(self, data: dict[str, Any]) -> None:
        for k, v in data.items():
            self.set(k, v)

    def replace_modifiers(self, data: dict[str, Any]) -> dict[str, Any]:
        """Resolve modifier keys (``tags+`` etc.) into plain field values (``ReplaceModifiers``)."""
        out = dict(data)
        copy = self.fresh()
        for key in sorted(data, key=len):
            f = copy.set_if_field_exists(key, data[key])
            if f is not None:
                out.pop(key, None)
                out[f["name"]] = copy.get(f["name"])
        return out

    # --- copies -----------------------------------------------------------------------------

    def original_copy(self) -> Record:
        rec = Record(self.collection)
        rec.original = dict(self.original)
        if self.original.get("id"):
            rec.id = rec.last_saved_pk = self.original["id"]
        return rec

    def fresh(self) -> Record:
        rec = self.original_copy()
        for f in self.collection["fields"]:
            rec.set_raw(f["name"], self.get_raw(f["name"]))
        return rec

    def clone(self) -> Record:
        rec = self.original_copy()
        rec.id = self.id
        rec.last_saved_pk = self.last_saved_pk
        rec.data = dict(self.data)
        rec.expand = dict(self.expand) if self.expand is not None else None
        rec.visibility = dict(self.visibility)
        rec.ignore_email_visibility = self.ignore_email_visibility
        rec.export_custom_data = self.export_custom_data
        return rec

    # --- exports ----------------------------------------------------------------------------

    def fields_data(self) -> dict[str, Any]:
        return {f["name"]: self.get(f["name"]) for f in self.collection["fields"]}

    def custom_data(self) -> dict[str, Any]:
        names = {f["name"] for f in self.collection["fields"]}
        return {k: v for k, v in self.data.items() if k not in names and not k.startswith("@pbInternal")}

    def db_export(self) -> dict[str, Any]:
        """Column values for the database (``DBExport``)."""
        out: dict[str, Any] = {}
        for f in self.collection["fields"]:
            value = self.get_raw(f["name"])
            t = f["type"]
            if t == "password":
                pv = value if isinstance(value, PasswordValue) else PasswordValue(hash=to_string(value))
                value = pv.hash
            elif t in ("select", "relation", "file"):
                value = prepare_value(f, value)
                if t == "file":
                    value = [file_name(v) for v in value] if isinstance(value, list) else file_name(value)
                if isinstance(value, list):
                    value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            elif t == "geoPoint":
                value = json.dumps(value if isinstance(value, dict) else {"lon": 0, "lat": 0}, separators=(",", ":"))
            elif t == "bool":
                value = bool(value)
            out[f["name"]] = value
        out["id"] = self.id
        return out

    def hide(self, *names: str) -> None:
        self.visibility.update(dict.fromkeys(names, False))

    def unhide(self, *names: str) -> None:
        self.visibility.update(dict.fromkeys(names, True))

    def public_export(self) -> dict[str, Any]:
        """The API JSON for the record (``PublicExport``), with keys sorted like Go's output."""
        out: dict[str, Any] = {}
        for f in self.collection["fields"]:
            name = f["name"]
            if not self.visibility.get(name, not f.get("hidden")):
                continue
            value = self.get(name)
            if f["type"] == "json":
                value = json.loads(value) if value else None
            elif isinstance(value, float) and value.is_integer():
                value = int(value)  # Go prints whole float64 values without ".0"
            out[name] = value
        if self.export_custom_data:
            for k, v in self.custom_data().items():
                if self.visibility.get(k, True):
                    out[k] = v
        if self.collection["type"] == "auth":
            out.pop("password", None)
            out.pop("tokenKey", None)
            if not self.ignore_email_visibility and not self.get("emailVisibility"):
                out.pop("email", None)
        if self.visibility.get("collectionId", True):
            out["collectionId"] = self.collection["id"]
        if self.visibility.get("collectionName", True):
            out["collectionName"] = self.collection["name"]
        if self.expand is not None and self.visibility.get("expand", True):
            out["expand"] = {
                k: [r.public_export() for r in v] if isinstance(v, list) else v.public_export() for k, v in self.expand.items()
            }
        return dict(sorted(out.items()))

    # --- auth helpers -----------------------------------------------------------------------

    def validate_password(self, password: str) -> bool:
        hashed = self.get("password:hash")
        if not hashed or not password:
            return False
        try:
            return bcrypt.checkpw(password.encode()[:BCRYPT_MAX], hashed.encode())
        except ValueError:
            return False

    def refresh_token_key(self) -> None:
        self.set("tokenKey:autogenerate", "")

    def __repr__(self) -> str:
        return f"Record({self.collection['name']}:{self.id or '<new>'})"
