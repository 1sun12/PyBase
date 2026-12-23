"""``POST /api/sql``: one SQL statement of a superuser.

SQLite's authorizer decides what a statement may do. It hides passwords and the keys of login tokens, because
whoever reads those can forge logins that outlast a new password. The limits are stricter than the reference server's.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from typing import Any

from starlette.responses import Response

from pybase.apis.errors import bad_request
from pybase.apis.middlewares import require_superuser
from pybase.apis.record_email import check, form
from pybase.apis.router import RequestEvent, Router
from pybase.core import collection as C
from pybase.core.db import connect, writes_in_transaction
from pybase.core.view import SECRET_TABLES, merges_secret, secret_columns
from pybase.tools.validation import length, required

__all__ = ["bind_sql_api"]

log = logging.getLogger("pybase.sql")

MAX_QUERY = 5000  # characters
READ_SECONDS = 30
WRITE_SECONDS = 10  # nobody else can write meanwhile
MAX_ROWS = 1000
MAX_ANSWER = 10 << 20  # bytes, as JSON
MAX_VALUE = 2 << 20  # bytes of one value, also in between
MAX_COLUMNS = 200  # with MAX_VALUE, this bounds the memory for one row
CHECK_EVERY = 100  # SQLite's steps between two looks at the clock; a single one can take long with large values

_FUNCTIONS = {"json_each", "json_tree"}  # the ones that work like a table
_HARMLESS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}
_WRITES = {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE}


class _Refused(Exception):
    pass


class _Rules:
    """The authorizer for one statement. It also notes what the statement does."""

    def __init__(self, conn: sqlite3.Connection, query: str) -> None:
        cols = C.find_all(conn)
        self.secret = secret_columns(cols)
        if merged := merges_secret(cols, self.secret, query):
            raise _Refused(f"it may not read {merged}")
        self.readable = {c["name"].lower() for c in cols} - SECRET_TABLES | _FUNCTIONS
        self.internal = {row[0].lower() for row in conn.execute("SELECT `name` FROM `sqlite_master`")} - self.readable | SECRET_TABLES
        self.writable = {c["name"].lower() for c in cols if c["type"] != "view" and not c["system"]}
        # a new row could bring its own password, and SQLite doesn't say which columns an INSERT fills
        self.fixed = {c["name"].lower() for c in cols if c["type"] == "auth"} | {table for table, _ in self.secret}
        self.widest = max((len(c["fields"]) for c in cols), default=0)
        self.known = self.writes = False
        self.hidden = ""  # a secret column that it reads
        self.reason = ""

    def __call__(self, action: int, first: str | None, second: str | None, _db: str | None, _source: str | None) -> int:
        table, column = (first or "").lower(), (second or "").lower()
        reason = ""
        if action == sqlite3.SQLITE_READ:
            # a WITH or a subquery only shows up by its name, without a column
            named = not column and table not in self.internal and not table.startswith(("sqlite_", "pragma_"))
            if table not in self.readable and not named:
                reason = f"it may not read {first}"
            elif (table, column) in self.secret:
                self.hidden = f"{first}.{second}"
                return sqlite3.SQLITE_IGNORE  # the value is null
        elif action in _WRITES:
            self.writes = True
            if table not in self.writable:
                reason = f"it may not change {first}"
            elif action == sqlite3.SQLITE_INSERT and table in self.fixed:
                reason = f"it may not add rows to {first}, because it has a password field: use the records API"
            elif action == sqlite3.SQLITE_UPDATE and (table, column) in self.secret:
                reason = f"it may not change {first}.{second}"
        elif action not in _HARMLESS:
            reason = "only SELECT, INSERT, UPDATE and DELETE are allowed"
        if reason:
            self.reason = self.reason or reason
            return sqlite3.SQLITE_DENY
        self.known = True
        return sqlite3.SQLITE_OK


@contextmanager
def _limits(conn: sqlite3.Connection, seconds: float, widest: int) -> Iterator[None]:
    """Limit the time and memory of what runs on ``conn``, and undo that at the end.

    shortcut: SQLite can't be interrupted within one function call, and e.g. instr() of two very large values takes
    a minute. Only a smaller MAX_VALUE helps against that.
    """
    deadline = time.monotonic() + seconds
    limits = {
        sqlite3.SQLITE_LIMIT_LENGTH: MAX_VALUE,
        sqlite3.SQLITE_LIMIT_COLUMN: max(MAX_COLUMNS, widest),  # it counts for tables too
        sqlite3.SQLITE_LIMIT_LIKE_PATTERN_LENGTH: 1000,
    }
    before = {name: conn.setlimit(name, value) for name, value in limits.items()}
    conn.text_factory = lambda raw: raw.decode(errors="replace")
    conn.set_progress_handler(lambda: time.monotonic() > deadline, CHECK_EVERY)
    try:
        yield
    finally:
        conn.set_progress_handler(None, 0)
        conn.text_factory = str
        for name, value in before.items():
            conn.setlimit(name, value)


def _compile(conn: sqlite3.Connection, query: str, rules: _Rules) -> None:
    """Check the statement without running it. Raises ``_Refused``."""
    conn.set_authorizer(rules)
    try:
        conn.execute(f"EXPLAIN {query}").close()
    except sqlite3.Error as err:
        if rules.reason:
            raise _Refused(rules.reason) from err
        raise
    finally:
        conn.set_authorizer(None)
    if not rules.known:  # VACUUM doesn't ask the authorizer
        raise _Refused("only SELECT, INSERT, UPDATE and DELETE are allowed")
    if rules.writes and rules.hidden:
        # with INSERT ... SELECT * and RETURNING, SQLite ignores that the value should be null
        raise _Refused(f"a statement that changes something may not read {rules.hidden}")


def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    return str(int(value)) if isinstance(value, float) and value.is_integer() and abs(value) < 1e15 else str(value)


def _types(conn: sqlite3.Connection, query: str) -> list[str]:
    """The declared types of a SELECT's columns, which Python doesn't tell. An expression has none."""
    try:
        conn.execute(f"CREATE TEMP VIEW `_pb_types` AS {query}")
        types = [row["type"] for row in conn.execute("PRAGMA temp.table_info(`_pb_types`)")]
        conn.execute("DROP VIEW temp.`_pb_types`")
        return types
    except sqlite3.Error:
        return []


def _execute(conn: sqlite3.Connection, query: str, rules: _Rules, types: list[str]) -> dict[str, Any]:
    before = conn.total_changes  # cursor.rowcount doesn't know a change that starts with WITH
    conn.set_authorizer(rules)
    try:
        with closing(conn.execute(query)) as cursor:
            rows: list[list[str | None]] = []
            size, truncated = 0, False
            for row in cursor:
                if truncated:
                    continue  # to the end, or the number of changed rows would be wrong
                values = [_text(v) for v in row]
                size += len(json.dumps(values, ensure_ascii=False).encode()) + 1
                truncated = len(rows) == MAX_ROWS or size > MAX_ANSWER
                if not truncated:
                    rows.append(values)
                elif not rules.writes:
                    break
            columns = [
                {"name": d[0], "type": types[i] if i < len(types) else "", "nullable": True} for i, d in enumerate(cursor.description or [])
            ]
            return {"affectedRows": conn.total_changes - before, "columns": columns, "rows": rows, "truncated": truncated}
    finally:
        conn.set_authorizer(None)


def _run(app: Any, query: str) -> dict[str, Any]:
    # a connection of its own, so its settings and a long read touch nobody else
    with closing(connect(app.db.path, cached_statements=0)) as conn:
        conn.execute("PRAGMA temp_store = FILE")  # sorting may take more than the memory
        rules = _Rules(conn, query)
        with _limits(conn, READ_SECONDS, rules.widest):
            _compile(conn, query, rules)
            if not rules.writes:
                types = _types(conn, query)
                conn.execute("PRAGMA query_only = ON")
                return _execute(conn, query, rules, types)
    with app.db.write() as tx:
        rules = _Rules(tx, query)  # again, because the collections may have changed
        try:
            with _limits(tx, WRITE_SECONDS, rules.widest):
                _compile(tx, query, rules)
                return _execute(tx, query, rules, [])
        finally:
            tx.set_authorizer(writes_in_transaction(tx))  # the writer's own rule


def bind_sql_api(router: Router) -> None:
    @router.post("/api/sql")
    def run(e: RequestEvent) -> Response:
        require_superuser(e)
        (query,) = form(e, "query")
        query = query.strip()
        check({"query": lambda: (required(query), length(query, 1, MAX_QUERY))})
        log.info("superuser %s runs the SQL query: %s", e.auth.id, query)
        started = time.perf_counter()
        try:
            result = _run(e.app, query)
        except (_Refused, sqlite3.Error) as err:
            reason = "it took too long" if "interrupted" in str(err) else str(err)
            raise bad_request(f"Failed to run the query: {reason}") from None
        return e.json(200, {"execTime": round((time.perf_counter() - started) * 1000, 3), **result})
