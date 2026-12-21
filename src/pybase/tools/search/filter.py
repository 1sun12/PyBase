"""Filter expressions to parameterized SQL.

``build_filter(text, resolver)`` parses ``text`` with fexpr and asks the resolver for each
identifier. Literals always become bound parameters. Operators without ``?`` require every
value of a multi-valued field to match (an extra ``NOT EXISTS`` subquery); the ``?``
variants match if any value does.
"""

from __future__ import annotations

import json
import re
import secrets
import string
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any, Protocol

from pybase.tools.dbx import Expr, and_, enclose, not_, quote_table
from pybase.tools.search.fexpr import Expr as FExpr
from pybase.tools.search.fexpr import ExprGroup, FexprError, Token, parse

__all__ = [
    "DEFAULT_FILTER_EXPR_LIMIT",
    "FieldResolver",
    "MultiMatchSubquery",
    "NULL_FALLBACK_AUTO",
    "NULL_FALLBACK_DISABLED",
    "NULL_FALLBACK_ENFORCED",
    "ResolverResult",
    "build_filter",
    "pseudorandom",
]

DEFAULT_FILTER_EXPR_LIMIT = 200
NULL_FALLBACK_AUTO, NULL_FALLBACK_DISABLED, NULL_FALLBACK_ENFORCED = 0, 1, 2
_ALNUM = string.ascii_letters + string.digits


def pseudorandom(n: int) -> str:
    return "".join(secrets.choice(_ALNUM) for _ in range(n))


@dataclass
class JoinSpec:
    table: str
    alias: str
    on: Expr | None = None


@dataclass
class MultiMatchSubquery:
    """``SELECT <value> as multiMatchValue FROM <table> <alias> <joins> WHERE <alias>.id = <target>.id``."""

    target_alias: str
    from_table: str
    from_alias: str
    value_identifier: str
    joins: list[JoinSpec] = field(default_factory=list)
    params: dict[str, Any] = field(default_factory=dict)

    def build(self) -> Expr:
        if not (self.target_alias and self.from_table and self.from_alias):
            return Expr("0=1")
        params = dict(self.params)
        joins = []
        for j in self.joins:
            sql = f"LEFT JOIN {quote_table(j.table)} {quote_table(j.alias)}"
            if j.on is not None:
                sql += f" ON {j.on.sql}"
                params |= j.on.params
            joins.append(sql)
        value = self.value_identifier if "(" in self.value_identifier or "[[" in self.value_identifier else f"[[{self.value_identifier}]]"
        return Expr(
            f"SELECT {value} as [[multiMatchValue]] FROM {quote_table(self.from_table)} {quote_table(self.from_alias)} "
            f"{' '.join(joins)} WHERE [[{self.from_alias}.id]] = [[{self.target_alias}.id]]",
            params,
        )


@dataclass
class ResolverResult:
    identifier: str
    null_fallback: int = NULL_FALLBACK_AUTO
    params: dict[str, Any] = field(default_factory=dict)
    multi_match: MultiMatchSubquery | None = None
    after_build: Callable[[Expr], Expr] | None = None


class FieldResolver(Protocol):
    def resolve(self, field: str, /) -> ResolverResult: ...


class FilterError(ValueError):
    pass


# --- macros and functions -----------------------------------------------------------------


def _dt(d: datetime) -> str:
    return d.strftime("%Y-%m-%d %H:%M:%S.") + f"{d.microsecond // 1000:03d}Z"


def _macros() -> dict[str, Callable[[], Any]]:
    now = lambda: datetime.now(UTC)  # noqa: E731

    def day_start(d: datetime) -> datetime:
        return d.replace(hour=0, minute=0, second=0, microsecond=0)

    def day_end(d: datetime) -> datetime:
        return d.replace(hour=23, minute=59, second=59, microsecond=999999)

    def month_end(d: datetime) -> datetime:
        first_next = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
        return day_end(first_next - timedelta(days=1))

    return {
        "@now": lambda: _dt(now()),
        "@yesterday": lambda: _dt(now() - timedelta(days=1)),
        "@tomorrow": lambda: _dt(now() + timedelta(days=1)),
        "@second": lambda: now().second,
        "@minute": lambda: now().minute,
        "@hour": lambda: now().hour,
        "@day": lambda: now().day,
        "@month": lambda: now().month,
        "@weekday": lambda: (now().weekday() + 1) % 7,  # Go: Sunday = 0
        "@year": lambda: now().year,
        "@todayStart": lambda: _dt(day_start(now())),
        "@todayEnd": lambda: _dt(day_end(now())),
        "@monthStart": lambda: _dt(day_start(now().replace(day=1))),
        "@monthEnd": lambda: _dt(month_end(now())),
        "@yearStart": lambda: _dt(day_start(now().replace(month=1, day=1))),
        "@yearEnd": lambda: _dt(day_end(now().replace(month=12, day=31))),
    }


MACROS = _macros()


def _param(value: Any) -> ResolverResult:
    name = "t" + pseudorandom(8)
    return ResolverResult("{:" + name + "}", params={name: value})


def _geo_distance(resolve: Callable[[Token], ResolverResult], args: list[Token]) -> ResolverResult:
    if len(args) != 4:
        raise FilterError(f"[geoDistance] expected 4 arguments, got {len(args)}")
    r = []
    for i, a in enumerate(args):
        if a.type not in ("identifier", "number"):
            raise FilterError(f"[geoDistance] argument {i} must be an identifier or number")
        r.append(resolve(a))
    lon_a, lat_a, lon_b, lat_b = (x.identifier for x in r)
    params: dict[str, Any] = {}
    for x in r:
        params |= x.params
    return ResolverResult(
        f"(6371 * acos(min(1, max(-1, cos(radians({lat_a})) * cos(radians({lat_b})) * "
        f"cos(radians({lon_b}) - radians({lon_a})) + sin(radians({lat_a})) * sin(radians({lat_b}))))))",
        NULL_FALLBACK_DISABLED,
        params,
    )


def _strftime(resolve: Callable[[Token], ResolverResult], args: list[Token]) -> ResolverResult:
    if not args:
        raise FilterError("[strftime] expected at least 1 arguments, got 0")
    if len(args) > 10:
        raise FilterError(f"[strftime] too many arguments (max allowed 10, got {len(args)})")
    if args[0].type != "text":
        raise FilterError("[strftime] expects the first argument to be a format string")
    fmt = resolve(args[0])
    if len(args) == 1:
        return ResolverResult(f"strftime({fmt.identifier})", NULL_FALLBACK_ENFORCED, fmt.params)
    if args[1].type not in ("text", "identifier", "number"):
        raise FilterError("[strftime] expects the second argument to be of a valid time-value type")
    value = resolve(args[1])
    mods = []
    for i, a in enumerate(args[2:]):
        if a.type != "text":
            raise FilterError(f"[strftime] invalid modifier argument {i} - can be only string")
        mods.append(resolve(a))
    params: dict[str, Any] = {}
    for x in (fmt, value, *mods):
        for k, v in x.params.items():
            if k in params and params[k] != v:
                raise FilterError(f"conflicting param key {k}")
            params[k] = v
    ids = [fmt.identifier, value.identifier, *(m.identifier for m in mods)]
    result = ResolverResult(f"strftime({','.join(ids)})", NULL_FALLBACK_ENFORCED, params)
    if value.multi_match is not None:
        ids[1] = value.multi_match.value_identifier
        mm = value.multi_match
        mm.value_identifier = f"strftime({','.join(ids)})"
        mm.params |= params
        result.multi_match = mm
    return result


FUNCTIONS: dict[str, Callable[[Callable[[Token], ResolverResult], list[Token]], ResolverResult]] = {
    "geoDistance": _geo_distance,
    "strftime": _strftime,
}

_NORMALIZED = {"null": "NULL", "true": "1", "false": "0"}


def resolve_token(token: Token, resolver: FieldResolver) -> ResolverResult:
    if token.type == "identifier":
        if token.literal in MACROS:
            return _param(MACROS[token.literal]())
        try:
            result = resolver.resolve(token.literal)
        except Exception as err:
            result, error = None, err
        else:
            error = None
        if result is None or not result.identifier:
            normalized = _NORMALIZED.get(token.literal.lower())
            if normalized is not None:
                return ResolverResult(normalized)
            raise error or FilterError(f"invalid identifier {token.literal!r}")
        return result
    if token.type == "text":
        return _param(token.literal)
    if token.type == "number":
        return _param(float(token.literal))
    if token.type == "function":
        fn = FUNCTIONS.get(token.literal)
        if fn is None:
            raise FilterError(f"unknown function {token.literal!r}")
        return fn(lambda t: resolve_token(t, resolver), token.meta)
    raise FilterError(f"unsupported token type {token.type!r}")


# --- expressions ----------------------------------------------------------------------------


def _merge(*params: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for p in params:
        out |= p
    return out


def _has_empty_param(r: ResolverResult) -> bool:
    return any(v is None or v == "" for v in r.params.values())


def _is_empty_identifier(r: ResolverResult) -> bool:
    return r.identifier.lower() in ("", "null", "''", '""', "``")


def _is_known_non_empty(r: ResolverResult) -> bool:
    if r.null_fallback == NULL_FALLBACK_ENFORCED:
        return False
    if r.identifier.lower() in ("1", "0", "false", "true"):
        return True
    return bool(r.params) and not _has_empty_param(r) and not _is_empty_identifier(r)


def _equal_expr(equal: bool, left: ResolverResult, right: ResolverResult) -> Expr:
    eq, null_eq, concat, null_expr = ("=", "IS", "OR", "IS NULL") if equal else ("IS NOT", "IS NOT", "AND", "IS NOT NULL")
    params = _merge(left.params, right.params)
    if NULL_FALLBACK_DISABLED in (left.null_fallback, right.null_fallback):
        return Expr(f"{left.identifier} {null_eq} {right.identifier}", params)
    left_empty = _is_empty_identifier(left) or (
        left.null_fallback == NULL_FALLBACK_AUTO and len(left.params) == 1 and _has_empty_param(left)
    )
    right_empty = _is_empty_identifier(right) or (
        right.null_fallback == NULL_FALLBACK_AUTO and len(right.params) == 1 and _has_empty_param(right)
    )
    if left_empty and right_empty:
        return Expr(f"'' {eq} ''", params)
    if _is_known_non_empty(left) or _is_known_non_empty(right):
        li = "''" if left_empty else left.identifier
        ri = "''" if right_empty else right.identifier
        return Expr(f"{li} {eq} {ri}", params)
    if left_empty:
        return Expr(f"('' {eq} {right.identifier} {concat} {right.identifier} {null_expr})", params)
    if right_empty:
        return Expr(f"({left.identifier} {eq} '' {concat} {left.identifier} {null_expr})", params)
    return Expr(f"COALESCE({left.identifier}, '') {eq} COALESCE({right.identifier}, '')", params)


def _contains_unescaped(s: str, ch: str) -> bool:
    prev = ""
    for c in s:
        if c == ch and prev != "\\":
            return True
        prev = "" if (c == "\\" and prev == "\\") else c
    return False


def _escape_unescaped(s: str, chars: str) -> str:
    out: list[str] = []
    match = False
    for i in range(len(s) - 1, -1, -1):
        if match:
            if s[i] != "\\":
                out.append("\\")
            match = False
        elif s[i] in chars:
            match = True
        out.append(s[i])
        if i == 0 and match:
            out.append("\\")
    return "".join(reversed(out))


def _like_params(params: dict[str, Any]) -> dict[str, Any]:
    from pybase.core.fields import to_string

    out = {}
    for k, v in params.items():
        s = to_string(v)
        if not _contains_unescaped(s, "%"):
            s = "%" + _escape_unescaped(s, "\\%_") + "%"
        out[k] = s
    return out


def build_resolvers_expr(left: ResolverResult, op: str, right: ResolverResult) -> Expr:
    base = op.lstrip("?")
    if base == "=":
        expr = _equal_expr(True, left, right)
    elif base == "!=":
        expr = _equal_expr(False, left, right)
    elif base in ("~", "!~"):
        not_kw = "NOT " if base == "!~" else ""
        if not right.params:
            expr = Expr(f"{left.identifier} {not_kw}LIKE ('%' || {right.identifier} || '%') ESCAPE '\\'", dict(left.params))
        else:
            expr = Expr(f"{left.identifier} {not_kw}LIKE {right.identifier} ESCAPE '\\'", _merge(left.params, _like_params(right.params)))
    elif base in ("<", "<=", ">", ">="):
        expr = Expr(f"{left.identifier} {base} {right.identifier}", _merge(left.params, right.params))
    else:
        raise FilterError(f"unknown expression operator {op!r}")

    if not op.startswith("?"):
        if left.multi_match is not None and right.multi_match is not None:
            expr = enclose(and_(expr, _many_vs_many(left, right, op)))  # type: ignore[arg-type]
        elif left.multi_match is not None:
            expr = enclose(and_(expr, _many_vs_one(left.multi_match, left.null_fallback, op, right, False)))  # type: ignore[arg-type]
        elif right.multi_match is not None:
            expr = enclose(and_(expr, _many_vs_one(right.multi_match, right.null_fallback, op, left, True)))  # type: ignore[arg-type]
    if left.after_build is not None:
        expr = left.after_build(expr)
    if right.after_build is not None:
        expr = right.after_build(expr)
    return expr


def _many_vs_many(left: ResolverResult, right: ResolverResult, op: str) -> Expr:
    la, ra = "__ml" + pseudorandom(8), "__mr" + pseudorandom(8)
    where = build_resolvers_expr(
        ResolverResult(f"[[{la}.multiMatchValue]]", left.null_fallback),
        op,
        ResolverResult(f"[[{ra}.multiMatchValue]]", right.null_fallback, after_build=not_),
    )
    lq, rq = left.multi_match.build(), right.multi_match.build()  # type: ignore[union-attr]
    return Expr(
        f"NOT EXISTS (SELECT 1 FROM ({lq.sql}) {{{{{la}}}}} LEFT JOIN ({rq.sql}) {{{{{ra}}}}} WHERE {where.sql})",
        _merge(lq.params, rq.params, where.params),
    )


def _many_vs_one(sub: MultiMatchSubquery, null_fallback: int, op: str, other: ResolverResult, inverse: bool) -> Expr:
    alias = "__sm" + pseudorandom(8)
    r1 = ResolverResult(f"[[{alias}.multiMatchValue]]", null_fallback, after_build=not_)
    r2 = ResolverResult(other.identifier, params=dict(other.params))
    where = build_resolvers_expr(r2, op, r1) if inverse else build_resolvers_expr(r1, op, r2)
    q = sub.build()
    return Expr(f"NOT EXISTS (SELECT 1 FROM ({q.sql}) {{{{{alias}}}}} WHERE {where.sql})", _merge(q.params, where.params))


@lru_cache(maxsize=500)
def _parse_cached(text: str) -> tuple[ExprGroup, ...]:
    return tuple(parse(text))


def _replace_placeholders(text: str, params: dict[str, Any]) -> str:
    """Substitute ``{:key}`` in one pass (like strings.NewReplacer), quoting non-numeric values."""

    def render(value: Any) -> str:
        if value is None:
            return "null"
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (int, float)):
            return str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)
        if not isinstance(value, str):
            value = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return json.dumps(value, ensure_ascii=False)

    keys = sorted(params, key=len, reverse=True)
    if not keys:
        return text
    pattern = re.compile("|".join(re.escape("{:" + k + "}") for k in keys))
    return pattern.sub(lambda m: render(params[m.group(0)[2:-1]]), text)


def build_filter(
    text: str,
    resolver: FieldResolver,
    params: dict[str, Any] | None = None,
    max_expressions: int = DEFAULT_FILTER_EXPR_LIMIT,
) -> Expr:
    """Parse and build a filter. Raises ``FexprError``/``FilterError`` (and resolver errors) on bad input."""
    if params:
        text = _replace_placeholders(text, params)
    groups = list(_parse_cached(text))
    budget = [max_expressions]
    return _build_groups(groups, resolver, budget)


def _build_groups(groups: list[ExprGroup], resolver: FieldResolver, budget: list[int]) -> Expr:
    if not groups:
        raise FexprError("empty filter expression")
    parts: list[str] = []
    params: dict[str, Any] = {}
    for group in groups:
        if isinstance(group.item, FExpr):
            if budget[0] <= 0:
                raise FilterError("max filter expressions limit reached")
            budget[0] -= 1
            left = _resolve_operand(group.item.left, resolver, "left")
            right = _resolve_operand(group.item.right, resolver, "right")
            expr = build_resolvers_expr(left, group.item.op, right)
        else:
            expr = _build_groups(group.item, resolver, budget)
        if parts:
            parts.append("OR" if group.join == "||" else "AND")
        parts.append(expr.sql)
        params |= expr.params
    sql_parts = [p for p in parts if p]
    if len(sql_parts) == 1 and " AND " not in sql_parts[0].upper() and " OR " not in sql_parts[0].upper():
        return Expr(sql_parts[0], params)
    return Expr("(" + " ".join(sql_parts) + ")", params)


def _resolve_operand(token: Token, resolver: FieldResolver, side: str) -> ResolverResult:
    try:
        result = resolve_token(token, resolver)
    except Exception as err:
        raise FilterError(f"invalid {side} operand {token.literal!r} - {err}") from err
    if not result.identifier:
        raise FilterError(f"invalid {side} operand {token.literal!r} - <nil>")
    return result

