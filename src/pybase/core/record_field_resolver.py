"""Resolves filter and rule identifiers against a collection's records.

It turns names such as
``title``, ``author.name``, ``comments_via_post.text``, ``tags:length``,
``@request.auth.id`` or ``@collection.posts.title`` into SQL, registering the joins
it needs. Without ``allow_hidden``, a joined record that its collection's list rule hides
counts as if it didn't exist, and hidden fields are refused.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from pybase.core import collection as C
from pybase.core.fields import is_multiple, prepare_value, to_string, to_unique_strings
from pybase.tools.dbutils import find_single_column_unique_index
from pybase.tools.dbx import Expr, SelectQuery, and_
from pybase.tools.search.filter import (
    NULL_FALLBACK_DISABLED,
    JoinSpec,
    MultiMatchSubquery,
    ResolverResult,
    build_filter,
    pseudorandom,
)
from pybase.tools.search.provider import columnify

__all__ = ["RecordFieldResolver", "RequestInfo", "ResolveError", "can_access_record", "is_one_of", "json_each", "json_extract"]

MAX_NESTED_RELS = 6
MULTI_VALUE_TYPES = ("select", "relation", "file")
MODIFIERS = ("isset", "each", "length", "lower", "changed")
PLAIN_AUTH_FIELDS = {f"@request.auth.{f}" for f in ("id", "collectionId", "collectionName", "email", "emailVisibility", "verified")}
_ALLOWED = [
    re.compile(p)
    for p in (
        r"^\w+[\w\.\:]*$",
        r"^\@request\.context$",
        r"^\@request\.method$",
        r"^\@request\.auth\.[\w\.\:]*\w+$",
        r"^\@request\.body\.[\w\.\:]*\w+$",
        r"^\@request\.query\.[\w\.\:]*\w+$",
        r"^\@request\.headers\.[\w\.\:]*\w+$",
        r"^\@collection\.\w+(\:\w+)?\.[\w\.\:]*\w+$",
    )
]
_VIA = re.compile(r"^(\w+)_via_(\w+)$")


class ResolveError(ValueError):
    pass


@dataclass
class RequestInfo:
    """What rules can read from the request (``core.RequestInfo``).

    ``auth`` is the authenticated record's export with every field visible, or None.
    Header names are snake_cased (``X-Token`` → ``x_token``).
    """

    context: str = "default"
    method: str = "GET"
    query: dict[str, str] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    body: dict[str, Any] = field(default_factory=dict)
    auth: dict[str, Any] | None = None

    def is_superuser(self) -> bool:
        return bool(self.auth) and self.auth.get("collectionName") == "_superusers"  # type: ignore[union-attr]


def snakecase(name: str) -> str:
    return "_".join(p.lower() for p in re.split(r"[\W_]+", name) if p)


def json_extract(column: str, path: str) -> str:
    if path and not path.startswith("["):
        path = "." + path
    return (
        f"(CASE WHEN json_valid([[{column}]]) THEN JSON_EXTRACT([[{column}]], '${path}') "
        f"ELSE JSON_EXTRACT(json_object('pb', [[{column}]]), '$.pb{path}') END)"
    )


def json_each(column: str) -> str:
    return (
        f"json_each(CASE WHEN iif(json_valid([[{column}]]), json_type([[{column}]])='array', FALSE) "
        f"THEN [[{column}]] ELSE json_array([[{column}]]) END)"
    )


def json_array_length(column: str) -> str:
    return (
        f"json_array_length(CASE WHEN iif(json_valid([[{column}]]), json_type([[{column}]])='array', FALSE) "
        f"THEN [[{column}]] ELSE (CASE WHEN [[{column}]] = '' OR [[{column}]] IS NULL THEN json_array() "
        f"ELSE json_array([[{column}]]) END) END)"
    )


def is_one_of(column: str, values: list[str]) -> Expr:
    """``column`` is in ``values``, as one parameter: SQLite takes quadratic time for many named ones."""
    name = "p" + pseudorandom(10)
    if len(values) == 1:
        return Expr(f"[[{column}]]={{:{name}}}", {name: values[0]})
    return Expr(f"[[{column}]] IN (SELECT value FROM json_each({{:{name}}}))", {name: json.dumps(values)})


def _split_modifier(prop: str) -> tuple[str, str]:
    parts = prop.split(":")
    if len(parts) != 2:
        return prop, ""
    if parts[1] not in MODIFIERS:
        raise ResolveError(f"unknown modifier in {prop!r}")
    return parts[0], parts[1]


def _field(col: dict[str, Any], name: str) -> dict[str, Any] | None:
    return next((f for f in col["fields"] if f["name"] == name), None)


class RecordFieldResolver:
    def __init__(
        self,
        conn: sqlite3.Connection,
        base: dict[str, Any],
        info: RequestInfo | None = None,
        allow_hidden: bool = False,
        *,
        alias_suffix: str = "",
        base_alias: str = "",
    ) -> None:
        self.conn = conn
        self.base = base
        self.info = info
        self.allow_hidden = allow_hidden
        self.suffix = alias_suffix
        self.base_alias = base_alias
        self.joins: dict[str, JoinSpec] = {}  # by alias; a dict, because a repeated join must stay ahead of the ones that need it
        self.static: dict[str, Any] = {}
        if info is not None:
            self.static = {
                "context": info.context,
                "method": info.method,
                "query": info.query,
                "headers": info.headers,
                "body": info.body,
                "auth": info.auth,
            }

    def load_collection(self, name_or_id: str) -> dict[str, Any] | None:
        if name_or_id in (self.base["name"], self.base["id"]):
            return self.base
        return C.find(self.conn, name_or_id)

    def join_spec(self, table: str, alias: str, on: Expr | None = None) -> JoinSpec:
        """A join that, without ``allow_hidden``, only finds the records that the list rule of ``table`` shows."""
        c = self.load_collection(table) if not self.allow_hidden and "(" not in table else None
        if c is None or c["listRule"] == "":
            return JoinSpec(table, alias, on)
        if c["listRule"] is None:
            raise ResolveError(f"{c['name']!r} fields can be accessed only when allowHiddenFields is enabled or by superusers")
        row = "__lr-" + pseudorandom(8)
        clone = RecordFieldResolver(self.conn, c, self.info, True, alias_suffix=pseudorandom(8), base_alias=row)
        try:
            rule = build_filter(c["listRule"], clone)
        except Exception as err:
            raise ResolveError(f"failed to build {c['name']!r} ListRule join subquery filter expression: {err}") from err
        # the rule of the one row that is joined; a subquery, because the rule may need joins of its own
        sub = MultiMatchSubquery(alias, table, row, f"({rule.sql})", list(clone.joins.values()), rule.params).build()
        return JoinSpec(table, alias, and_(on, Expr(f"1 IN ({sub.sql})", sub.params)))

    def register_join(self, table: str, alias: str, on: Expr | None) -> None:
        self.joins[alias] = self.join_spec(table, alias, on)

    def resolve(self, name: str) -> ResolverResult:
        if not any(p.match(name) for p in _ALLOWED):
            raise ResolveError(f"failed to resolve field {name!r}")
        return _Runner(self, name).run()

    def update_query(self, q: SelectQuery) -> None:
        if self.joins:
            q.distinct = True
            for j in self.joins.values():
                q.join("LEFT JOIN", j.table, j.alias, j.on)


class _Runner:
    def __init__(self, resolver: RecordFieldResolver, name: str) -> None:
        self.r = resolver
        self.name = name
        self.props = name.split(".")
        self.collection = resolver.base
        self.alias = resolver.base_alias or columnify(resolver.base["name"])
        self.nullify = self.props[0] == "@request"
        self.mm_alias = "__mm-" + self.alias
        self.mm = MultiMatchSubquery(self.alias, columnify(resolver.base["name"]), self.mm_alias, "")
        self.with_mm = False

    # --- dispatch ---------------------------------------------------------------------------

    def run(self) -> ResolverResult:
        props = self.props
        if props[0] == "@collection":
            return self.collection_field()
        if props[0] == "@request":
            if self.r.info is None:
                return ResolverResult("NULL")
            if self.name.startswith("@request.auth."):
                return self.auth_field()
            if self.name.startswith("@request.body.") and len(props) > 2:
                name, mod = _split_modifier(props[2])
                f = _field(self.r.base, name)
                if f is not None:
                    if f["type"] == "relation" and len(props) > 3:
                        return self.body_relation(f)
                    if len(props) == 3 and mod in ("each", "length", "lower", "changed"):
                        return getattr(self, f"body_{mod}")(f)
            return self.static(props[1:])
        return self.active_props()

    def static(self, path: list[str]) -> ResolverResult:
        path = list(path)
        last, mod = _split_modifier(path[-1])
        path[-1] = last
        value: Any = self.r.static
        ok = True
        for key in path:
            if isinstance(value, str) and value[:1] in "[{":
                try:
                    value = json.loads(value)
                except ValueError:
                    pass
            if isinstance(value, dict) and key in value:
                value = value[key]
            elif isinstance(value, list) and key.isdigit() and int(key) < len(value):
                value = value[int(key)]
            else:
                ok = False
                break
        if mod == "isset":
            return ResolverResult("TRUE" if ok else "FALSE")
        if not ok:
            value = None
        f = _field(self.r.base, last)
        if isinstance(value, str):
            if f is not None and f["type"] == "number":
                try:
                    value = float(value)
                except ValueError:
                    pass
        elif value is not None and not isinstance(value, (bool, int, float)):
            value = (
                json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)  # the form that fields are stored in
                if isinstance(value, (dict, list))
                else to_string(value)
            )
        if mod not in ("", "lower"):
            raise ResolveError(f"invalid modifier sequence {last}:{mod}")
        if value is None:
            return ResolverResult("NULL")
        ph = "f" + pseudorandom(10)
        return ResolverResult(f"LOWER({{:{ph}}})" if mod == "lower" else f"{{:{ph}}}", params={ph: value})

    # --- @request ---------------------------------------------------------------------------

    def auth_field(self) -> ResolverResult:
        auth = self.r.info.auth if self.r.info else None
        coll = C.find(self.r.conn, auth.get("collectionId", "")) if auth else None
        if auth is None or coll is None:
            return ResolverResult("NULL")
        if self.name in PLAIN_AUTH_FIELDS:
            return self.static(self.props[1:])
        self.collection = coll
        self.alias = "__auth-" + columnify(coll["name"]) + self.r.suffix
        ph = "p" + pseudorandom(10)
        self.r.register_join(columnify(coll["name"]), self.alias, Expr(f"[[{self.alias}.id]]={{:{ph}}}", {ph: auth["id"]}))
        self.mm_alias = "__mm-" + self.alias
        ph2 = "p" + pseudorandom(10)
        self.mm.joins.append(self.r.join_spec(columnify(coll["name"]), self.mm_alias, Expr(f"[[{self.mm_alias}.id]]={{:{ph2}}}", {ph2: auth["id"]})))
        self.props = self.props[2:]
        return self.active_props()

    def body_relation(self, f: dict[str, Any]) -> ResolverResult:
        rel = self.r.load_collection(f.get("collectionId", ""))
        if rel is None:
            raise ResolveError(f"failed to load collection {f.get('collectionId')!r} from data field {f['name']!r}")
        ids = to_unique_strings(self.r.info.body.get(f["name"]))  # type: ignore[union-attr]
        if not ids:
            return ResolverResult("NULL")
        self.alias = columnify(f"__data-{rel['name']}-{f['name']}") + self.r.suffix
        self.r.register_join(rel["name"], self.alias, is_one_of(f"{self.alias}.id", ids))
        if is_multiple(f):
            self.with_mm = True
        self.mm_alias = "__mm-" + self.alias
        self.mm.joins.append(self.r.join_spec(rel["name"], self.mm_alias, is_one_of(f"{self.mm_alias}.id", ids)))
        self.collection = rel
        self.props = self.props[3:]
        return self.active_props()

    def _body_items(self, f: dict[str, Any]) -> list[Any]:
        if f["type"] not in MULTI_VALUE_TYPES:
            raise ResolveError(f"field {f['name']!r} doesn't support multivalue operations")
        v = self.r.info.body.get(f["name"])  # type: ignore[union-attr]
        return [] if v is None else (list(v) if isinstance(v, (list, tuple)) else [v])

    def body_each(self, f: dict[str, Any]) -> ResolverResult:
        raw = json.dumps(self._body_items(f))
        ph = "dataEach" + pseudorandom(8)
        alias = "__dataEach_je-" + columnify(f["name"]) + self.r.suffix
        self.r.register_join(f"json_each({{:{ph}}})", alias, None)
        result = ResolverResult(f"[[{alias}.value]]", params={ph: raw})
        if is_multiple(f) or self.with_mm:
            ph2 = "mm" + ph
            self.mm.joins.append(JoinSpec(f"json_each({{:{ph2}}})", "__mm-" + alias))
            self.mm.params[ph2] = raw
            self.mm.value_identifier = f"[[__mm-{alias}.value]]"
            result.multi_match = self.mm
        return result

    def body_length(self, f: dict[str, Any]) -> ResolverResult:
        return ResolverResult(str(len(self._body_items(f))))

    def body_lower(self, f: dict[str, Any]) -> ResolverResult:
        ph = "infoLower" + columnify(f["name"]) + pseudorandom(8)
        return ResolverResult(f"LOWER({{:{ph}}})", params={ph: to_string(self.r.info.body.get(f["name"]))})  # type: ignore[union-attr]

    def body_changed(self, f: dict[str, Any]) -> ResolverResult:
        n = f["name"]
        sub = build_filter(f"@request.body.{n}:isset = true && @request.body.{n} != {n}", self.r)
        if f["type"] == "json" and n in self.r.info.body:  # type: ignore[union-attr]
            # the filter compares a sent "abc", with its quotes, to a stored abc; here both are JSON
            col, value = f"[[{self.alias}.{columnify(n)}]]", "v" + pseudorandom(10)
            stored = f"ifnull(iif(json_valid({col}), json({col}), {col}), 'null')"
            # the first comparison also finds equal numbers, because the column stores them as numbers
            sub = Expr(
                f"({col} IS NOT {{:{value}}} AND {stored} IS NOT json({{:{value}}}))",
                {value: prepare_value(f, self.r.info.body[n]) or "null"},  # type: ignore[union-attr]
            )
        ph = f"@changed@{n}{pseudorandom(8)}"

        def replace(expr: Expr) -> Expr:
            return Expr(expr.sql.replace(ph, sub.sql), expr.params | sub.params)

        return ResolverResult(ph, NULL_FALLBACK_DISABLED, after_build=replace)

    # --- @collection ------------------------------------------------------------------------

    def collection_field(self) -> ResolverResult:
        if len(self.props) < 3:
            raise ResolveError(f"invalid @collection field path in {self.name!r}")
        name, _, alias = self.props[1].partition(":")
        coll = self.r.load_collection(name)
        if coll is None:
            raise ResolveError(f"failed to load collection {self.props[1]!r} from field path {self.name!r}")
        self.alias = columnify(f"__collection_alias-{alias}" if alias else f"__collection-{coll['name']}") + self.r.suffix
        self.with_mm = True
        self.r.register_join(columnify(coll["name"]), self.alias, None)
        self.mm_alias = "__mm-" + self.alias
        self.mm.joins.append(self.r.join_spec(columnify(coll["name"]), self.mm_alias))
        self.collection = coll
        self.props = self.props[2:]
        return self.active_props()

    # --- field paths ------------------------------------------------------------------------

    def _null_or(self, message: str) -> ResolverResult:
        if self.nullify:
            return ResolverResult("NULL")
        raise ResolveError(message)

    def active_props(self) -> ResolverResult:
        for i, prop in enumerate(self.props):
            coll = self.collection
            if i == len(self.props) - 1:
                return self.finalize(coll, prop)
            f = _field(coll, prop)
            if f is not None and f.get("hidden") and not self.r.allow_hidden:
                raise ResolveError(f"non-filterable field {prop!r}")

            if f is not None and f["type"] in ("json", "geoPoint"):
                parts = self.props[i + 1 :]
                path = "".join(
                    f"[{columnify(p)}]" if p.isdigit() else (("." if j > 0 else "") + columnify(p)) for j, p in enumerate(parts)
                )
                result = ResolverResult(json_extract(f"{self.alias}.{columnify(prop)}", path), NULL_FALLBACK_DISABLED)
                if self.with_mm:
                    self.mm.value_identifier = json_extract(f"{self.mm_alias}.{columnify(prop)}", path)
                    result.multi_match = self.mm
                return result

            if i >= MAX_NESTED_RELS:
                raise ResolveError(f"max nested relations reached for field {prop!r}")

            if f is None:
                m = _VIA.match(prop)
                if not m:
                    return self._null_or(f"failed to resolve field {prop!r}")
                back = self.r.load_collection(m[1])
                if back is None:
                    return self._null_or(f"failed to load back relation field {prop!r} collection")
                bf = _field(back, m[2])
                if bf is None:
                    return self._null_or(f"missing back relation field {prop!r}")
                if bf["type"] != "relation":
                    return self._null_or(f"invalid back relation field {prop!r}")
                if bf.get("collectionId") != coll["id"]:
                    return self._null_or(f"invalid collection reference of a back relation field {prop!r}")
                if bf.get("hidden") and not self.r.allow_hidden:
                    raise ResolveError(f"non-filterable back relation field {prop!r}")
                new_alias = f"{self.alias}-{columnify(prop)}{self.r.suffix}"
                new_mm = f"{self.mm_alias}-{columnify(prop)}{self.r.suffix}"
                back_table = columnify(back["name"])
                bname = columnify(bf["name"])
                if is_multiple(bf):
                    self.r.register_join(back_table, new_alias, Expr(
                        f"[[{self.alias}.id]] IN (SELECT [[__je-{new_alias}.value]] FROM {json_each(f'{new_alias}.{bname}')} {{{{__je-{new_alias}}}}})"
                    ))  # fmt: skip
                    self.mm.joins.append(self.r.join_spec(back_table, new_mm, Expr(
                        f"[[{self.mm_alias}.id]] IN (SELECT [[__je-{new_mm}.value]] FROM {json_each(f'{new_mm}.{bname}')} {{{{__je-{new_mm}}}}})"
                    )))  # fmt: skip
                    self.with_mm = True
                else:
                    self.r.register_join(back_table, new_alias, Expr(f"[[{new_alias}.{bname}]] = [[{self.alias}.id]]"))
                    self.mm.joins.append(self.r.join_spec(back_table, new_mm, Expr(f"[[{new_mm}.{bname}]] = [[{self.mm_alias}.id]]")))
                    if not self.with_mm:
                        self.with_mm = find_single_column_unique_index(back["indexes"], bf["name"]) is None
                self.collection, self.alias, self.mm_alias = back, new_alias, new_mm
                continue

            if f["type"] != "relation":
                raise ResolveError(f"field {prop!r} is not a valid relation")
            rel = self.r.load_collection(f.get("collectionId", ""))
            if rel is None:
                raise ResolveError(f"failed to load field {prop!r} collection")
            if not is_multiple(f) and i == len(self.props) - 2 and self.props[i + 1] == "id":
                return self.finalize(coll, prop)  # rel.id is the relation column itself, no join needed
            name = columnify(prop)
            new_alias = f"{self.alias}-{name}{self.r.suffix}"
            new_mm = f"{self.mm_alias}-{name}"
            rel_table = columnify(rel["name"])
            if is_multiple(f):
                self.r.register_join(json_each(f"{self.alias}.{name}"), f"__je-{new_alias}", None)
                self.r.register_join(rel_table, new_alias, Expr(f"[[{new_alias}.id]] = [[__je-{new_alias}.value]]"))
                je_mm = f"{self.mm_alias}-{name}-je"
                self.mm.joins.append(JoinSpec(json_each(f"{self.mm_alias}.{name}"), je_mm))
                self.mm.joins.append(self.r.join_spec(rel_table, new_mm, Expr(f"[[{new_mm}.id]] = [[{je_mm}.value]]")))
                self.with_mm = True
            else:
                self.r.register_join(rel_table, new_alias, Expr(f"[[{new_alias}.id]] = [[{self.alias}.{name}]]"))
                self.mm.joins.append(self.r.join_spec(rel_table, new_mm, Expr(f"[[{new_mm}.id]] = [[{self.mm_alias}.{name}]]")))
            self.collection, self.alias, self.mm_alias = rel, new_alias, new_mm
        raise ResolveError(f"failed to resolve field {self.name!r}")

    def finalize(self, coll: dict[str, Any], prop: str) -> ResolverResult:
        name, mod = _split_modifier(prop)
        f = _field(coll, name)
        if f is None:
            return self._null_or(f"unknown field {name!r}")
        # a password is never in an answer, but comparing it would show its hash, one character at a time
        if (f.get("hidden") or f["type"] == "password") and not self.r.allow_hidden:
            raise ResolveError(f"non-filterable field {name!r}")
        col = f"{self.alias}.{columnify(name)}"
        mm_col = f"{self.mm_alias}.{columnify(name)}"

        if mod == "length" and f["type"] in MULTI_VALUE_TYPES:
            result = ResolverResult(json_array_length(col))
            if self.with_mm:
                self.mm.value_identifier = json_array_length(mm_col)
                result.multi_match = self.mm
            return result

        if mod == "each" and f["type"] in MULTI_VALUE_TYPES:
            je = f"__je-{self.alias}-{columnify(name)}{self.r.suffix}"
            self.r.register_join(json_each(col), je, None)
            result = ResolverResult(f"[[{je}.value]]")
            if is_multiple(f):
                self.with_mm = True
            if self.with_mm:
                je_mm = f"__je-{self.mm_alias}-{columnify(name)}{self.r.suffix}"
                self.mm.joins.append(JoinSpec(json_each(mm_col), je_mm))
                self.mm.value_identifier = f"[[{je_mm}.value]]"
                result.multi_match = self.mm
            return result

        value, mm_value = f"[[{col}]]", f"[[{mm_col}]]"
        if name == "email" and not self.r.allow_hidden and coll["type"] == "auth":
            # empty in the value itself, so that no comparison, function or sort can see a hidden email
            value = f"iif([[{self.alias}.emailVisibility]] = TRUE, {value}, '')"
            mm_value = f"iif([[{self.mm_alias}.emailVisibility]] = TRUE, {mm_value}, '')"
        result = ResolverResult(value)
        if self.with_mm:
            self.mm.value_identifier = mm_value
            result.multi_match = self.mm
        if f["type"] == "json":
            result.null_fallback = NULL_FALLBACK_DISABLED
            result.identifier = json_extract(col, "")
            if self.with_mm:
                self.mm.value_identifier = json_extract(mm_col, "")
        if mod == "lower":
            result.identifier = f"LOWER({result.identifier})"
            if self.with_mm:
                self.mm.value_identifier = f"LOWER({self.mm.value_identifier})"
        return result


def can_access_record(
    conn: sqlite3.Connection, collection: dict[str, Any], record_id: str, info: RequestInfo | None, rule: str | None
) -> bool:
    """``CanAccessRecord``: superusers always; a nil rule never; an empty rule always; else run the rule."""
    if info is not None and info.is_superuser():
        return True
    if rule is None:
        return False
    if rule == "":
        return True
    name = collection["name"]
    q = SelectQuery(name, select=["(1)"])
    q.and_where(Expr(f"[[{name}.id]] = {{:rid}}", {"rid": record_id}))
    resolver = RecordFieldResolver(conn, collection, info, True)
    expr = build_filter(rule, resolver)
    resolver.update_query(q)
    q.and_where(expr)
    q.limit = 1
    return bool(q.all(conn))
