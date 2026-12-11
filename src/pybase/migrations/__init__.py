"""System migrations: the ``data.db`` schema.

PyBase writes the final v0.40.6 schema in one step (``1640988000_init.go``) and records
the later system migrations as applied, because their changes are already in it.
That keeps ``pb_data`` interchangeable with other compatible servers in both directions.
"""

from __future__ import annotations

import sqlite3

from pybase.core import migrations
from pybase.core.collection import add_field, add_index, new_collection, save
from pybase.core.db import DB
from pybase.core.fields import new_field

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
    ("1640988000_aux_init.go", _in_init),  # auxiliary.db (_logs); PyBase has no aux DB yet
    ("1640988000_init.go", _init),
    ("1717233556_v0.23_migrate.go", _in_init),
    ("1717233557_v0.23_migrate2.go", _in_init),
    ("1717233558_v0.23_migrate3.go", _in_init),
    ("1717233559_v0.23_migrate4.go", _in_init),
    ("1763020353_update_default_auth_alert_templates.go", _in_init),
    ("1778828400_normalize_indexes.go", _in_init),
]


def run_system(db: DB) -> list[str]:
    """Bring ``data.db`` to the v0.40.6 system schema. Returns the migrations that ran.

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
    return migrations.run(db, SYSTEM)
