"""Sorting, pagination and the list query runner (``tools/search/provider.go``, ``sort.go``)."""

from __future__ import annotations

import math
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from pybase.tools.dbx import SelectQuery
from pybase.tools.search.filter import NULL_FALLBACK_DISABLED, DEFAULT_FILTER_EXPR_LIMIT, ResolverResult, build_filter

__all__ = ["Provider", "SearchError", "SimpleFieldResolver", "SortField", "columnify", "parse_sort"]

DEFAULT_PER_PAGE = 30
DEFAULT_SORT_EXPR_LIMIT = 8
MAX_PER_PAGE = 1000
MAX_FILTER_LENGTH = 3500
MAX_SORT_FIELD_LENGTH = 255

_COLUMNIFY = re.compile(r"[^\w.*\-@#]+")


class SearchError(ValueError):
    pass


def columnify(name: str) -> str:
    """``inflector.Columnify``: strip characters that can't be in an identifier."""
    return _COLUMNIFY.sub("", name)


@dataclass
class SortField:
    name: str
    direction: str  # "ASC" or "DESC"

    def build(self, resolver: Any) -> str:
        if self.name == "@random":
            return "RANDOM()"
        if self.name == "@rowid":
            return f"[[_rowid_]] {self.direction}"
        try:
            r = resolver.resolve(self.name)
        except Exception:
            r = None
        if r is None or r.params or not r.identifier or r.identifier.lower() == "null":
            raise SearchError(f"invalid sort field {self.name!r}")
        return f"{r.identifier} {self.direction}"


def parse_sort(text: str) -> list[SortField]:
    out = []
    for part in text.split(","):
        part = part.strip()
        if part.startswith("-"):
            out.append(SortField(part[1:], "DESC"))
        else:
            out.append(SortField(part.removeprefix("+"), "ASC"))
    return out


def _parse_bool(raw: str) -> bool:
    if raw in ("1", "t", "T", "TRUE", "true", "True"):
        return True
    if raw in ("0", "f", "F", "FALSE", "false", "False"):
        return False
    raise SearchError(f"invalid bool {raw!r}")


def _parse_int(raw: str) -> int:
    if not re.fullmatch(r"[+-]?\d+", raw):
        raise SearchError(f"invalid int {raw!r}")
    return int(raw)


@dataclass
class Provider:
    """Runs a list query with ``page``, ``perPage``, ``sort``, ``filter`` and ``skipTotal``."""

    resolver: Any
    query: SelectQuery
    page: int = 1
    per_page: int = DEFAULT_PER_PAGE
    skip_total: bool = False
    sort: list[SortField] = field(default_factory=list)
    filters: list[str] = field(default_factory=list)
    max_filter_expr: int = DEFAULT_FILTER_EXPR_LIMIT
    max_sort_expr: int = DEFAULT_SORT_EXPR_LIMIT

    def parse(self, query: Mapping[str, str]) -> Provider:
        if raw := query.get("skipTotal", ""):
            self.skip_total = _parse_bool(raw)
        if raw := query.get("page", ""):
            self.page = _parse_int(raw)
        if raw := query.get("perPage", ""):
            self.per_page = _parse_int(raw)
        if raw := query.get("sort", ""):
            self.sort += parse_sort(raw)
        if raw := query.get("filter", ""):
            self.filters.append(raw)
        return self

    def exec(self, conn: sqlite3.Connection) -> tuple[list[sqlite3.Row], dict[str, int]]:
        q = self.query
        for text in self.filters:
            if len(text) > MAX_FILTER_LENGTH:
                raise SearchError("max filter length limit reached")
            q.and_where(build_filter(text, self.resolver, max_expressions=self.max_filter_expr))
        if len(self.sort) > self.max_sort_expr:
            raise SearchError("max sort expressions limit reached")
        for s in self.sort:
            if len(s.name) > MAX_SORT_FIELD_LENGTH:
                raise SearchError("max sort field length limit reached")
            expr = s.build(self.resolver)
            if s.name == "@rowid":
                expr = f"[[{columnify(q.table.split()[-1])}]]." + expr
            q.order_by.append(expr)
        update = getattr(self.resolver, "update_query", None)
        if update is not None:
            update(q)
        self.page = max(self.page, 1)
        self.per_page = DEFAULT_PER_PAGE if self.per_page <= 0 else min(self.per_page, MAX_PER_PAGE)
        total = pages = -1
        if not self.skip_total:
            total = q.count(conn)
            pages = math.ceil(total / self.per_page)
        q.limit, q.offset = self.per_page, self.per_page * (self.page - 1)
        rows = q.all(conn)
        return rows, {"page": self.page, "perPage": self.per_page, "totalItems": total, "totalPages": pages}


class SimpleFieldResolver:
    """Resolves only the listed fields (regex patterns); ``a.b`` reads JSON (``simple_field_resolver.go``)."""

    def __init__(self, *allowed: str) -> None:
        self.allowed = [re.compile(f"^{p}$") for p in allowed]

    def resolve(self, name: str) -> ResolverResult:
        if not any(p.match(name) for p in self.allowed):
            raise SearchError(f"failed to resolve field {name!r}")
        parts = name.split(".")
        if len(parts) == 1:
            return ResolverResult(f"[[{columnify(parts[0])}]]")
        path = "$" + "".join(f"[{columnify(p)}]" if p.isdigit() else f".{columnify(p)}" for p in parts[1:])
        return ResolverResult(f"JSON_EXTRACT([[{columnify(parts[0])}]], '{path}')", NULL_FALLBACK_DISABLED)
