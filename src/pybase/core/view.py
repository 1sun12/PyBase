"""View collections: read-only collections made from a SQL query (``core/view.go``).

The fields of a view are worked out from its query: a plain column keeps its field's type and
settings, ``count()`` and casts have a known type, and anything else becomes a ``json`` field.

Queries come from superusers only. They can read every table, so a view decides what it shows.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from pybase.core import collection as C
from pybase.core.db import writes_in_transaction
from pybase.core.fields import DEFAULT_ID_PATTERN, is_multiple, new_field, validate_settings
from pybase.core.record import Record
from pybase.tools.dbutils import split
from pybase.tools.dbx import time_limit
from pybase.tools.security import random_string

__all__ = ["SECRET_TABLES", "ViewError", "close_unsafe", "create", "dry_run", "fields_of", "files_path", "merges_secret", "savepoint", "secret_columns"]

log = logging.getLogger("pybase")

SAMPLE_SECONDS = 10
LOCKED_SECONDS = 1  # while other saves have to wait


class ViewError(ValueError):
    """The query can't be used for a view."""


@contextmanager
def savepoint(conn: sqlite3.Connection, *, keep: bool = True) -> Iterator[None]:
    """Undo everything inside on an error, or always with ``keep=False``, without ending the transaction."""
    name = "sp_" + random_string(8)
    conn.execute(f"SAVEPOINT {name}")
    try:
        yield
        if not keep:
            conn.execute(f"ROLLBACK TO {name}")
    except BaseException:
        conn.execute(f"ROLLBACK TO {name}")
        raise
    finally:
        conn.execute(f"RELEASE {name}")


# --- reading the query -----------------------------------------------------------------------

_JOINS = re.compile(r"\s+(?:full\s+outer|left\s+outer|right\s+outer|full|cross|inner|outer|left|right)?\s*\bjoin\s", re.I)
_DISCARD = re.compile(r"\s+(?:where|group\s+by|having|order|limit|with)\s", re.I)
_CAST = re.compile(r"cast\s*\(.*\s+as\s+(\w+)\s*\)", re.I | re.S)
_CASTS: dict[str, tuple[str, dict[str, Any]]] = {
    **dict.fromkeys(("real", "decimal", "numeric"), ("number", {})),
    **dict.fromkeys(("int", "integer"), ("number", {"onlyInt": True})),
    "text": ("text", {}),
    **dict.fromkeys(("boolean", "bool"), ("bool", {})),
}


@dataclass
class _Name:
    original: str
    alias: str


def _tokens(text: str) -> Iterator[str]:
    """Split on commas and blanks outside of quotes and parentheses. Each token keeps its separator."""
    buf, depth, quote = [], 0, ""
    for ch in text:
        buf.append(ch)
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "'\"`":
            quote = ch
        elif ch in "()":
            depth = max(0, depth + (1 if ch == "(" else -1))
        elif not depth and ch in ", \n\t\r":
            yield "".join(buf)
            buf = []
    if depth or quote:
        raise ViewError("unbalanced parentheses or quotes")
    yield "".join(buf)


def _clean(name: str, extra: str = "") -> str:
    return ".".join(part.strip("`\"[];" + extra) for part in name.split("."))


def _names(text: str) -> list[_Name]:
    out = []
    for item in split(text, ",") or []:
        parts = [t.strip() for t in _tokens(item) if t.strip()]
        if len(parts) == 3 and parts[1].lower() == "as":
            original, alias = parts[0], parts[2]
        elif len(parts) == 2:
            original, alias = parts
        elif len(parts) == 1:
            original, alias = parts[0], parts[0].rpartition(".")[2]
        else:
            raise ViewError(f"can't read {item!r}, give the expression parentheses and a name with AS")
        out.append(_Name(_clean(original), _clean(alias, "'")))
    return out


def _parse(query: str) -> tuple[list[_Name], list[_Name]]:
    """The query's columns and tables."""
    text = _without_comments(query.strip().strip(";"))
    text = _DISCARD.sub(" __discard__ ", _JOINS.sub(" __join__ ", text))
    parts: dict[str, list[str]] = {"select": [], "from": [], "join": []}
    part, skip = "", False
    for token in _tokens(text):
        word = token.strip().lower()
        if word == "distinct":
            continue
        if word in ("select", "from", "__join__"):
            if word == "__join__" and part == "join":
                parts["join"].append(",")
            part, skip = word.strip("_"), False
        elif word == "__discard__" or (part == "join" and word == "on"):
            skip = True
        elif part and not skip:
            parts[part].append(token)
    columns, froms, joins = (_names(" ".join(parts[k])) for k in ("select", "from", "join"))
    return columns, froms + joins


def _without_comments(query: str) -> str:
    """Text in quotes stays as it is, also with ``--`` in it."""
    return _COMMENT_OR_TOKEN.sub(lambda m: " " if m[0].startswith(("--", "/*")) else m[0], query)


def normalize(query: str) -> str:
    query = query.strip().strip(";").strip()
    if len(split(_without_comments(query), ";") or []) > 1:
        raise ViewError("multiple statements are not supported")
    return query


def _id_field() -> dict[str, Any]:
    return new_field("text", "id", system=True, required=True, primaryKey=True, pattern=DEFAULT_ID_PATTERN)


def _guess(conn: sqlite3.Connection, query: str) -> dict[str, tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any] | None]]:
    """``{column: (field, the collection it's from, its original field)}``."""
    columns, tables = _parse(query)
    by_alias = {}
    for t in tables:
        found = C.find(conn, t.original) if "(" not in t.original else None
        if found is not None and found["name"].lower() == t.original.lower():
            by_alias[t.alias.lower()] = found
    out: dict[str, Any] = {}
    for col in columns:
        name, lower = col.alias, col.original.lower()
        if name == "*":
            raise ViewError("wildcard columns (*) are not supported, name the fields that the view should have")
        field: dict[str, Any] | None = None
        source = original = None
        cast = _CAST.fullmatch(col.original)
        if name == "id":
            field = _id_field()
        elif lower.startswith("count("):
            field = new_field("number", name, onlyInt=True)
        elif lower.startswith("total("):
            field = new_field("number", name)
        elif cast and cast[1].lower() in _CASTS:
            kind, settings = _CASTS[cast[1].lower()]
            field = new_field(kind, name, **settings)
        else:
            table, _, column = lower.rpartition(".")
            source = by_alias.get(table or (tables[0].alias.lower() if tables else ""))
            original = next((f for f in source["fields"] if f["name"].lower() == column), None) if source else None
            if original is not None and original["name"] == "id":
                field, original = new_field("relation", name, maxSelect=1, collectionId=source["id"]), None  # type: ignore[index]
            elif original is not None:
                # the same field can be used twice under different names, so it needs its own id
                field = original | {"id": "_clone_" + random_string(8), "name": name}
        out[name] = (field or new_field("json", name, maxSize=1), source, original)
    return out


# --- views -----------------------------------------------------------------------------------


# a view's records may be public, so its query may not read the server's secrets (a deliberate difference from the reference)
SECRET_TABLES = {"_params", "_collections", "_otps", "_mfas", "_authorigins", "_externalauths",
                  "sqlite_master", "sqlite_schema", "sqlite_temp_master", "sqlite_temp_schema", "sqlite_dbpage", "sqlite_stmt", "dbstat"}  # fmt: skip
_COMMENT_OR_TOKEN = re.compile(r"""--[^\n]*|/\*[\s\S]*?(?:\*/|\Z)|'(?:[^']|'')*'|"(?:[^"]|"")*"|`(?:[^`]|``)*`|\[[^\]]*\]|[\w$]+|\S""")
_JOIN_WORDS = {"left", "right", "full", "inner", "cross", "outer", "join"}


def secret_columns(cols: list[dict[str, Any]]) -> set[tuple[str, str]]:
    """Every password field and ``tokenKey``, as ``(collection, field)`` in lower case."""
    return {
        (c["name"].lower(), f["name"].lower())
        for c in cols
        for f in c["fields"]
        if f["type"] == "password" or (c["type"] == "auth" and f["name"] == "tokenKey")
    }


def merges_secret(cols: list[dict[str, Any]], secret: set[tuple[str, str]], query: str) -> str:
    """What the query, or a view that it uses, may not merge with ``USING`` or ``NATURAL``, or an empty string.

    SQLite joins such columns without asking the authorizer about them.
    """
    views = {c["name"].lower(): c["options"].get("viewQuery") or "" for c in cols if c["type"] == "view"}
    waiting = [query]
    while waiting:
        tokens = [t for t in _COMMENT_OR_TOKEN.findall(waiting.pop()) if not t.startswith(("--", "/*"))]
        words = [t.lower() for t in tokens]  # keywords are never quoted, names may be
        names = [w[1:-1].replace(w[0] * 2, w[0]) if w[0] in "'\"`[" and len(w) > 1 else w for w in words]
        if table := next((n for n in names if n in SECRET_TABLES), ""):
            return table
        columns = {column: f"{table}.{column}" for table, column in secret if table in names}
        for i, word in enumerate(words):
            if columns and word == "natural" and words[i + 1 : i + 2] and words[i + 1] in _JOIN_WORDS:
                return next(iter(columns.values())) + " with a NATURAL JOIN"
            if word == "using" and words[i + 1 : i + 2] == ["("]:
                merged = names[i + 2 : words.index(")", i)] if ")" in words[i:] else []
                if column := next((c for c in merged if c in columns), ""):
                    return columns[column]
        waiting += [views.pop(n) for n in set(names) if n in views]
    return ""


def _guard(conn: sqlite3.Connection, query: str) -> None:
    """Raise ``ViewError`` if the query reads a secret table, a password field or an auth collection's ``tokenKey``."""
    cols = C.find_all(conn)
    secret = secret_columns(cols)
    if merged := merges_secret(cols, secret, query):
        raise ViewError(f"the view may not read {merged}")
    denied: list[str] = []
    base = writes_in_transaction(conn)

    def check(action: int, table: str | None, column: str | None, _db: str | None, _source: str | None) -> int:
        # pragma_database_list, sqlite_dbpage and the like show the server's files and schema
        if action == sqlite3.SQLITE_READ and table and (
            table.lower() in SECRET_TABLES or table.lower().startswith(("pragma_", "sqlite_")) or (table.lower(), (column or "").lower()) in secret
        ):
            denied.append(f"{table}.{column}" if column else table)
            return sqlite3.SQLITE_DENY
        return base(action, table, column, _db, _source)

    # SQLite skips the authorizer while it names a view's columns, so the query itself is compiled under it
    conn.set_authorizer(check)
    try:
        conn.execute(f"EXPLAIN QUERY PLAN SELECT * FROM ({query}\n)").fetchall()  # compiles it without running any of it
    except sqlite3.DatabaseError as err:
        if denied:
            raise ViewError(f"the view may not read {denied[0]}") from err
        raise
    finally:
        conn.set_authorizer(writes_in_transaction(conn))  # the writer's own rule


def _create(conn: sqlite3.Connection, name: str, query: str, kind: str = "VIEW") -> list[sqlite3.Row]:
    """Create the SQL view and return its columns. Reading them is what finds missing tables and columns."""
    _guard(conn, query)
    # wrapped, so the query can't be anything but a SELECT
    conn.execute(f"CREATE {kind} `{name}` AS SELECT * FROM ({query}\n)")
    return conn.execute(f"PRAGMA table_info(`{name}`)").fetchall()


def _columns(conn: sqlite3.Connection, query: str) -> list[sqlite3.Row]:
    with savepoint(conn, keep=False):
        return _create(conn, "_temp_" + random_string(8), query, "TEMP VIEW")  # needs no write lock


def fields_of(conn: sqlite3.Connection, query: str) -> list[dict[str, Any]]:
    """The fields of a view with this query. Raises ``ViewError``."""
    try:
        query = normalize(query)
        if not query:
            raise ViewError("the query is empty")
        guessed = _guess(conn, query)
        col: dict[str, Any] = {"fields": []}
        for row in _columns(conn, query):
            name = row["name"]
            default = _id_field() if name == "id" else new_field("json", name, maxSize=1)
            C.add_field(col, guessed[name][0] if name in guessed else default)
    except sqlite3.Error as err:
        raise ViewError(str(err)) from err
    if not any(f["name"] == "id" for f in col["fields"]):
        raise ViewError("missing required id column (you can use `(ROW_NUMBER() OVER()) as id` if you don't have one)")
    return col["fields"]


def _with_text_id(conn: sqlite3.Connection, query: str) -> str:
    """Record ids are text, so any other kind of id is cast."""
    columns = _columns(conn, query)
    if any(r["name"].lower() == "id" and r["type"].upper() == "TEXT" for r in columns):
        return query
    names = ["CAST(`id` AS TEXT) `id`" if r["name"] == "id" else "`" + r["name"].replace("`", "``") + "`" for r in columns]
    return f"SELECT {', '.join(names)} FROM ({query}\n)"


def create(conn: sqlite3.Connection, name: str, query: str) -> None:
    """(Re)create the SQL view of a collection."""
    try:
        conn.execute(f"DROP VIEW IF EXISTS `{name}`")
        _create(conn, name, _with_text_id(conn, normalize(query)))
    except sqlite3.Error as err:
        raise ViewError(str(err)) from err


def dry_run(conn: sqlite3.Connection, query: str, size: int = 10, seconds: float | None = None) -> tuple[list[dict[str, Any]], list[Record]]:
    """The fields and a few records of a query, without saving anything. Raises ``ViewError``.

    With ``size=0`` the query is only checked, not run.
    """
    fields = fields_of(conn, query)
    col = C.new_collection("view", "temp_view_" + random_string(5)) | {"fields": fields}
    for f in fields:
        errs = validate_settings(f, col, None, lambda x: C.find(conn, x))
        if errs:
            raise ViewError(f"invalid field {f['name']!r}: {errs}")
    if not size:
        return fields, []
    try:
        with time_limit(conn, seconds or SAMPLE_SECONDS):
            rows = conn.execute(f"SELECT * FROM ({_with_text_id(conn, normalize(query))}\n) LIMIT {int(size)}").fetchall()
    except sqlite3.Error as err:
        raise ViewError("the query is too slow" if "interrupted" in str(err) else str(err)) from err
    sample = [Record.from_row(col, r) for r in rows]
    if any(not r.id for r in sample):
        raise ViewError("the query could return records with empty or invalid ids")
    if len({r.id for r in sample}) != len(sample):
        raise ViewError("the query could return records with non-unique ids")
    return fields, sample


def files_path(conn: sqlite3.Connection, view: dict[str, Any], field: str, filename: str) -> str | None:
    """Where a file shown by a view is really stored: with the record it comes from."""
    for _ in range(5):  # views of views
        _, source, original = _guess(conn, view["options"]["viewQuery"]).get(field, (None, None, None))
        if source is None or original is None:
            return None
        field = original["name"]
        if source["type"] != "view":
            break
        view = source
    else:
        return None
    table = source["name"]
    match = f"EXISTS (SELECT 1 FROM json_each(`{table}`.`{field}`) je WHERE je.value = ?)" if is_multiple(original) else f"`{field}` = ?"
    row = conn.execute(f"SELECT `id` FROM `{table}` WHERE {match} LIMIT 1", (filename,)).fetchone()
    return f"{source['id']}/{row[0]}" if row else None


def close_unsafe(conn: sqlite3.Connection) -> None:
    """Leave stored views that read secrets to superusers: versions before 0.2.7 saved them without the check."""
    for col in C.find_all(conn):
        if col["type"] != "view" or (col["listRule"] is None and col["viewRule"] is None):
            continue
        try:
            _guard(conn, normalize(col["options"].get("viewQuery") or ""))
        except ViewError as err:
            conn.execute("UPDATE `_collections` SET `listRule` = NULL, `viewRule` = NULL WHERE `id` = ?", (col["id"],))
            log.warning(
                "only superusers can read the view %r now: %s. Change its viewQuery, then set its rules again (listRule was %r, viewRule was %r)",
                col["name"], err, col["listRule"], col["viewRule"],
            )  # fmt: skip
        except sqlite3.Error:
            pass  # the query doesn't work, so nobody can read the view
