"""A small SQL expression and SELECT builder with dbx-style syntax.

SQL text may contain ``{:name}`` placeholders, ``[[table.column]]`` column quoting and
``{{table}}`` table quoting. ``compile()`` turns that into SQLite SQL with named parameters,
so user values are always bound, never spliced into the SQL.
"""

from __future__ import annotations

import re
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

__all__ = ["Expr", "SelectQuery", "and_", "compile", "enclose", "not_", "or_", "quote_column", "quote_table", "time_limit"]

QUERY_SECONDS = 30

_PLACEHOLDER = re.compile(r"\{:(\w+)\}")
_COLUMN = re.compile(r"\[\[([^\]]+)\]\]")
_TABLE = re.compile(r"\{\{([^}]+)\}\}")


_deadlines: dict[int, float] = {}  # by id(conn), only while a time_limit block runs


@contextmanager
def time_limit(conn: sqlite3.Connection, seconds: float | None = None) -> Iterator[float]:
    """Interrupt SQL that runs longer than ``seconds``, or than ``QUERY_SECONDS`` (``OperationalError: interrupted``).

    Yields the end, as ``time.monotonic()``. A nested limit never outlasts the outer one.

    Interrupting a write rolls back the whole transaction: use it around writes only when that's wanted.
    """
    seconds = QUERY_SECONDS if seconds is None else seconds
    outer = _deadlines.get(id(conn))
    deadline = time.monotonic() + seconds if outer is None else min(time.monotonic() + seconds, outer)
    _deadlines[id(conn)] = deadline
    conn.set_progress_handler(lambda: time.monotonic() > deadline, 20_000)
    try:
        yield deadline
    finally:
        if outer is None:
            del _deadlines[id(conn)]
            conn.set_progress_handler(None, 0)
        else:
            _deadlines[id(conn)] = outer
            conn.set_progress_handler(lambda: time.monotonic() > outer, 20_000)


def _quote_part(part: str) -> str:
    part = part.strip()
    if part == "*" or (part.startswith("`") and part.endswith("`")):
        return part
    return "`" + part.replace("`", "``") + "`"


def quote_column(name: str) -> str:
    return ".".join(_quote_part(p) for p in name.split("."))


def quote_table(name: str) -> str:
    """Quote a table name. Expressions like ``json_each(...)`` are left as they are."""
    if "(" in name:
        return name
    # "table alias" pairs stay pairs: {{posts p}} -> `posts` `p`
    return " ".join(quote_column(p) for p in name.split())


def compile(sql: str, params: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Expand dbx syntax into SQLite SQL. Raises KeyError for a placeholder without a value."""
    sql = _COLUMN.sub(lambda m: quote_column(m.group(1)), sql)
    sql = _TABLE.sub(lambda m: quote_table(m.group(1)), sql)
    used = {}
    for name in _PLACEHOLDER.findall(sql):
        used[name] = params[name]
    return _PLACEHOLDER.sub(lambda m: ":" + m.group(1), sql), used


@dataclass
class Expr:
    """A SQL fragment and the values of its ``{:name}`` placeholders."""

    sql: str
    params: dict[str, Any] = field(default_factory=dict)


def _join(op: str, exprs: list[Expr | None]) -> Expr | None:
    parts = [e for e in exprs if e is not None and e.sql]
    if not parts:
        return None
    if len(parts) == 1:
        return parts[0]
    params: dict[str, Any] = {}
    for p in parts:
        params |= p.params
    return Expr("(" + f") {op} (".join(p.sql for p in parts) + ")", params)


def and_(*exprs: Expr | None) -> Expr | None:
    return _join("AND", list(exprs))


def or_(*exprs: Expr | None) -> Expr | None:
    return _join("OR", list(exprs))


def not_(e: Expr) -> Expr:
    return Expr(f"NOT ({e.sql})", e.params)


def enclose(e: Expr) -> Expr:
    return Expr(f"({e.sql})", e.params)


@dataclass
class Join:
    kind: str  # "LEFT JOIN", "INNER JOIN"
    table: str  # a table name or an expression such as json_each(...)
    alias: str = ""
    on: Expr | None = None


@dataclass
class SelectQuery:
    """Enough of dbx.SelectQuery for record and collection queries."""

    table: str
    select: list[str] = field(default_factory=lambda: ["*"])
    joins: dict[str, Join] = field(default_factory=dict)
    where: Expr | None = None
    order_by: list[str] = field(default_factory=list)
    distinct: bool = False
    limit: int | None = None
    offset: int | None = None

    def and_where(self, e: Expr | None) -> SelectQuery:
        self.where = and_(self.where, e)
        return self

    def join(self, kind: str, table: str, alias: str = "", on: Expr | None = None) -> SelectQuery:
        """Add a join, replacing in place an earlier one with the same alias (or table, without an alias)."""
        self.joins[alias or table] = Join(kind, table, alias, on)
        return self

    def build(self, select: list[str] | None = None, *, paginate: bool = True, order: bool = True) -> tuple[str, dict[str, Any]]:
        params: dict[str, Any] = {}
        sql = "SELECT " + ("DISTINCT " if self.distinct and select is None else "") + ", ".join(select or self.select)
        sql += " FROM " + quote_table(self.table)
        for j in self.joins.values():
            sql += f" {j.kind} {quote_table(j.table)}" + (f" {quote_table(j.alias)}" if j.alias else "")
            if j.on is not None:
                sql += f" ON {j.on.sql}"
                params |= j.on.params
        if self.where is not None and self.where.sql:
            sql += f" WHERE {self.where.sql}"
            params |= self.where.params
        if order and self.order_by:
            sql += " ORDER BY " + ", ".join(self.order_by)
        if paginate and self.limit is not None:
            sql += f" LIMIT {int(self.limit)}"
            if self.offset:
                sql += f" OFFSET {int(self.offset)}"
        return compile(sql, params)

    def all(self, conn: sqlite3.Connection) -> list[sqlite3.Row]:
        sql, params = self.build()
        with time_limit(conn):
            return conn.execute(sql, params).fetchall()

    def count(self, conn: sqlite3.Connection, column: str = "id") -> int:
        alias = self.table.split()[-1]
        sql, params = self.build([f"COUNT(DISTINCT [[{alias}.{column}]])"], paginate=False, order=False)
        with time_limit(conn):
            return conn.execute(sql, params).fetchone()[0]
