"""System migrations: the ``data.db`` schema.

PyBase writes the final v0.40.6 schema in one step (``1640988000_init.go``) and records
the later system migrations as applied, because their changes are already in it.
That keeps ``pb_data`` interchangeable with other compatible servers in both directions.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from typing import Any

from pybase.core import migrations
from pybase.core.collection import add_field, add_index, new_collection, save
from pybase.core.db import DB
from pybase.core.fields import DEFAULTS, fits, is_multiple, new_field, to_bool, to_datetime, to_float, to_string, to_unique_strings

__all__ = ["SYSTEM", "run_system"]

_OWNER_RULE = "@request.auth.id != '' && recordRef = @request.auth.id && collectionRef = @request.auth.collectionId"


def _init(tx: sqlite3.Connection) -> None:
    """Port of ``migrations/1640988000_init.go``."""
    tx.executescript("""
        CREATE TABLE `_params` (
            `id`      TEXT PRIMARY KEY DEFAULT ('r'||lower(hex(randomblob(7)))) NOT NULL,
            `value`   JSON DEFAULT NULL,
            `created` TEXT DEFAULT (strftime('%Y-%m-%d %H:%M:%fZ')) NOT NULL,
            `updated` TEXT DEFAULT (strftime('%Y-%m-%d %H:%M:%fZ')) NOT NULL
        );
        CREATE TABLE `_collections` (
            `id`         TEXT PRIMARY KEY DEFAULT ('r'||lower(hex(randomblob(7)))) NOT NULL,
            `system`     BOOLEAN DEFAULT FALSE NOT NULL,
            `type`       TEXT DEFAULT "base" NOT NULL,
            `name`       TEXT UNIQUE NOT NULL,
            `fields`     JSON DEFAULT "[]" NOT NULL,
            `indexes`    JSON DEFAULT "[]" NOT NULL,
            `listRule`   TEXT DEFAULT NULL,
            `viewRule`   TEXT DEFAULT NULL,
            `createRule` TEXT DEFAULT NULL,
            `updateRule` TEXT DEFAULT NULL,
            `deleteRule` TEXT DEFAULT NULL,
            `options`    JSON DEFAULT "{}" NOT NULL,
            `created`    TEXT DEFAULT (strftime('%Y-%m-%d %H:%M:%fZ')) NOT NULL,
            `updated`    TEXT DEFAULT (strftime('%Y-%m-%d %H:%M:%fZ')) NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx__collections_type on `_collections` (`type`);
    """)  # with autocommit=True, executescript stays inside our transaction (no implicit COMMIT)

    def text(name: str, **kw):
        return new_field("text", name, system=True, required=True, **kw)

    def autodates(col, system=True):
        add_field(col, new_field("autodate", "created", system=system, onCreate=True))
        add_field(col, new_field("autodate", "updated", system=system, onCreate=True, onUpdate=True))

    def owned(name: str, extra: list, indexes: list, deletable: bool):
        col = new_collection("base", name)
        col["system"] = True
        col["listRule"] = col["viewRule"] = _OWNER_RULE
        if deletable:
            col["deleteRule"] = _OWNER_RULE
        for f in [text("collectionRef"), text("recordRef"), *extra]:
            add_field(col, f)
        autodates(col)
        for idx in indexes:
            add_index(col, *idx)
        save(tx, col)

    owned("_mfas", [text("method")], [("idx_mfas_collectionRef_recordRef", False, "collectionRef,recordRef")], False)
    owned(
        "_otps",
        [
            new_field("password", "password", system=True, hidden=True, required=True, cost=8),
            new_field("text", "sentTo", system=True, hidden=True),
        ],
        [("idx_otps_collectionRef_recordRef", False, "collectionRef, recordRef")],
        False,
    )
    owned(
        "_externalAuths",
        [text("provider"), text("providerId")],
        [
            ("idx_externalAuths_record_provider", True, "collectionRef, recordRef, provider"),
            ("idx_externalAuths_collection_provider", True, "collectionRef, provider, providerId"),
        ],
        True,
    )
    owned("_authOrigins", [text("fingerprint")], [("idx_authOrigins_unique_pairs", True, "collectionRef, recordRef, fingerprint")], True)

    superusers = new_collection("auth", "_superusers")
    superusers["system"] = True
    add_field(superusers, new_field("email", "email", system=True, required=True))
    autodates(superusers)
    superusers["options"]["authToken"]["duration"] = 86400
    save(tx, superusers)

    users = new_collection("auth", "users", "_pb_users_auth_")
    users["listRule"] = users["viewRule"] = users["updateRule"] = users["deleteRule"] = "id = @request.auth.id"
    users["createRule"] = ""
    add_field(users, new_field("text", "name", max=255))
    add_field(users, new_field(
        "file", "avatar", maxSelect=1,
        mimeTypes=["image/jpeg", "image/png", "image/svg+xml", "image/gif", "image/webp"],
    ))  # fmt: skip
    autodates(users, system=False)
    users["options"]["oauth2"]["mappedFields"] |= {"name": "name", "avatarURL": "avatar"}
    save(tx, users)


def _in_init(tx: sqlite3.Connection) -> None:
    """Already part of the schema ``_init`` writes."""


SYSTEM: list[migrations.Migration] = [
    ("1640988000_aux_init.go", _in_init),  # auxiliary.db (_logs), which core/logs.py makes
    ("1640988000_init.go", _init),
    ("1717233556_v0.23_migrate.go", _in_init),
    ("1717233557_v0.23_migrate2.go", _in_init),
    ("1717233558_v0.23_migrate3.go", _in_init),
    ("1717233559_v0.23_migrate4.go", _in_init),
    ("1763020353_update_default_auth_alert_templates.go", _in_init),
    ("1778828400_normalize_indexes.go", _in_init),
]


def _compact_lists(tx: sqlite3.Connection) -> None:
    """Rewrite the lists that PyBase up to 0.2.7 stored with spaces and escapes."""
    for table, fields in tx.execute("SELECT name, fields FROM `_collections` WHERE type != 'view'").fetchall():
        for f in json.loads(fields):
            if is_multiple(f):
                col = f"`{f['name']}`"
                # OR IGNORE: under a unique index, the compact form may already be taken by another row
                tx.execute(
                    f"UPDATE OR IGNORE `{table}` SET {col} = (SELECT json_group_array(value) FROM json_each({col})) "
                    f"WHERE iif(json_valid({col}), json_type({col}) = 'array', FALSE)"
                )


def _typed(field: dict[str, Any], key: str) -> Any:
    """A stored setting in its right type, so that the field keeps working the way it did."""
    value, default = field[key], DEFAULTS[field["type"]][key]
    if key == "cascadeDelete":
        return to_bool(value)  # "false" deleted records so far
    if isinstance(default, bool):
        return bool(value)  # "false" counted as true, and a hidden field must stay hidden
    if isinstance(default, int):
        return math.ceil(to_float(value))  # up, because maxSelect 1.5 made a list
    if isinstance(default, list):
        return to_unique_strings(value)
    if default is None:
        number = to_float(value)
        return number if value != "" and math.isfinite(number) else None
    return to_datetime(value) if field["type"] == "date" else to_string(value)


def _typed_settings(tx: sqlite3.Connection) -> None:
    """Correct the field settings that PyBase up to 0.2.7 stored with a wrong type."""
    for id, raw in tx.execute("SELECT id, fields FROM `_collections`").fetchall():
        fields = json.loads(raw)
        for f in fields:
            f |= {k: _typed(f, k) for k, default in DEFAULTS.get(f["type"], {}).items() if k in f and not fits(default, f[k])}
        fixed = json.dumps(fields, separators=(",", ":"))
        if fixed != json.dumps(json.loads(raw), separators=(",", ":")):
            tx.execute("UPDATE `_collections` SET fields = ? WHERE id = ?", (fixed, id))


def _unescape(text: str) -> str:
    """JSON text with its ``\\u00e9`` escapes replaced by the letters. The rest of the text stays as it is."""

    def letters(m: re.Match[str]) -> str:
        if m[0] == r"\\":  # an escaped backslash, so a "u" behind it is only a letter
            return m[0]
        out = json.dumps(json.loads(f'"{m[0]}"'), ensure_ascii=False)[1:-1]
        return m[0] if re.search("[\ud800-\udfff]", out) else out  # half a surrogate pair can't be stored

    return re.sub(r"\\\\|(?:\\u[0-9a-fA-F]{4})+", letters, text)


def _unescaped_json(tx: sqlite3.Connection) -> None:
    """Rewrite the ``json`` fields that PyBase up to 0.2.7 stored with escapes, which a search doesn't find."""
    tx.create_function("pybase_unescape", 1, _unescape)
    for table, fields in tx.execute("SELECT name, fields FROM `_collections` WHERE type != 'view'").fetchall():
        for f in json.loads(fields):
            if f["type"] == "json":
                col = f"`{f['name']}`"
                # OR IGNORE: under a unique index, the other form may already be taken by another row
                tx.execute(f"UPDATE OR IGNORE `{table}` SET {col} = pybase_unescape({col}) WHERE instr({col}, '\\u') AND json_valid({col})")


# PyBase's own data changes. Not in SYSTEM, whose names decide if a database is up to date.
DATA: list[migrations.Migration] = [
    ("pybase_0001_compact_lists.py", _compact_lists),
    ("pybase_0002_typed_settings.py", _typed_settings),
    ("pybase_0003_unescaped_json.py", _unescaped_json),
]


def run_system(db: DB) -> list[str]:
    """Bring ``data.db`` to the v0.40.6 system schema. Returns the system migrations that ran.

    A database from an older data format that wasn't fully migrated is refused,
    because recording the skipped migrations would leave its data unmigrated.
    """
    with db.write() as tx:
        done = migrations.applied(tx)
    names = [name for name, _ in SYSTEM]
    if "1640988000_init.go" in done and not done.issuperset(names):
        missing = ", ".join(n for n in names if n not in done)
        raise RuntimeError(
            f"{db.path} uses an older data format (missing system migrations: {missing}). "
            "Upgrade it to the current format, then try again."
        )
    ran = migrations.run(db, SYSTEM)
    migrations.run(db, DATA)
    return ran
