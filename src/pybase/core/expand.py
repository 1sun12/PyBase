"""Relation expansion (``core/record_query_expand.go``).

``expand_records(app, recs, ["author", "comments_via_post.user"], fetch)`` loads the related
records through ``fetch(field, collection, ids)`` (which applies access rules) and stores them on
``rec.expand``: a single record for single relations, a list for multiple ones.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from typing import Any

from pybase.core import collection as C
from pybase.core.fields import is_multiple
from pybase.core.record import Record
from pybase.tools.dbutils import find_single_column_unique_index
from pybase.tools.dbx import time_limit

__all__ = ["expand_records"]

MAX_DEPTH = 6
MAX_BACK = 1000  # back relations of one record
_VIA = re.compile(r"^(\w+)_via_(\w+)$")
_VIA_OLD = re.compile(r"^(\w+)\((\w+)\)$")

# fetch(relation field, related collection, ids); for a back-relation the field is the one pointing back
Fetch = Callable[[dict[str, Any], dict[str, Any], list[str]], list[Record]]


def _tree(paths: list[str]) -> dict[str, Any]:
    """``["a.b", "a.c"]`` as ``{"a": {"b": {}, "c": {}}}``, without spaces, stray dots and what is below ``MAX_DEPTH``."""
    tree: dict[str, Any] = {}
    for path in paths:
        path = path.replace(" ", "").strip(".")
        node = tree
        for part in path.split(".", MAX_DEPTH)[:MAX_DEPTH] if path else []:
            node = node.setdefault(part, {})
    return tree


def expand_records(app: Any, recs: list[Record], expands: list[str], fetch: Fetch) -> dict[str, Exception]:
    """Expand every path; returns the ones that failed (they never abort the others).

    Paths that start the same way share their lookups, and all lookups share one time limit.
    """
    failed: dict[str, Exception] = {}
    with time_limit(app.db.conn()) as deadline:
        _expand(app, recs, _tree(expands), fetch, deadline, "", failed)
    return failed


def _ids(value: Any) -> list[str]:
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str) and v]
    return [value] if isinstance(value, str) and value else []


def _expand(app: Any, recs: list[Record], tree: dict[str, Any], fetch: Fetch, deadline: float, prefix: str, failed: dict[str, Exception]) -> bool:
    """Expand each branch of ``tree`` on ``recs``. False if none of them worked."""
    worked = False
    for head, below in tree.items() if recs else ():
        path = prefix + head
        try:
            if time.monotonic() > deadline:  # the limit itself only ends SQL
                raise TimeoutError("expanding took too long")
            _expand_one(app, recs, head, below, fetch, deadline, path, failed)
            worked = True
        except Exception as err:  # noqa: BLE001 - reported per path, like the reference server
            failed[path] = err
    return worked


def _back_ids(conn: sqlite3.Connection, table: str, field: dict[str, Any], ids: list[str]) -> list[list[str]]:
    """For each of ``ids``, up to ``MAX_BACK`` records of ``table`` that point at it. One query for all of them."""
    name, wanted = field["name"], json.dumps(ids)
    multiple = is_multiple(field)
    point_at = f"SELECT `id` FROM `{table}` WHERE `{name}` = "
    plan = [] if multiple else conn.execute(f"EXPLAIN QUERY PLAN {point_at}?", ("",)).fetchall()
    if plan and not any("SCAN" in row["detail"] for row in plan):  # an index finds them without reading the others
        sql = f"SELECT (SELECT json_group_array(`id`) FROM ({point_at} je.value LIMIT {MAX_BACK})) FROM json_each(?) je ORDER BY je.key"
        return [json.loads(row[0]) for row in conn.execute(sql, (wanted,))]
    if multiple:
        sql = f"SELECT je.value, `{table}`.`id` FROM `{table}`, json_each(`{table}`.`{name}`) je WHERE je.value"
    else:
        sql = f"SELECT `{name}`, `id` FROM `{table}` WHERE `{name}`"
    found: dict[str, dict[str, None]] = {i: {} for i in ids}
    unfinished = len(found)
    with closing(conn.execute(f"{sql} IN (SELECT value FROM json_each(?))", (wanted,))) as rows:
        for target, rid in rows:
            back = found.get(target)  # None if a view's column compares without upper and lower case
            if back is not None and len(back) < MAX_BACK:
                back[rid] = None
                if len(back) == MAX_BACK:
                    unfinished -= 1
                    if not unfinished:
                        break
    return [list(found[i]) for i in ids]


def _expand_one(
    app: Any, recs: list[Record], head: str, below: dict[str, Any], fetch: Fetch, deadline: float, path: str, failed: dict[str, Exception]
) -> None:
    main = recs[0].collection
    conn = app.db.conn()
    via = _VIA.match(head) or _VIA_OLD.match(head)
    if via:
        rel_col = C.find(conn, via[1])
        if rel_col is None:
            raise LookupError(f"couldn't find back-related collection {via[1]!r}")
        back = next((f for f in rel_col["fields"] if f["name"] == via[2] and f["type"] == "relation"), None)
        if back is None or back.get("collectionId") != main["id"]:
            raise LookupError(f"couldn't find back-relation field {via[2]!r} in collection {rel_col['name']!r}")
        for rec, ids in zip(recs, _back_ids(conn, rel_col["name"], back, [r.id for r in recs]), strict=True):
            if ids:
                rec.set_raw(head, ids)
        multiple = find_single_column_unique_index(rel_col["indexes"], back["name"]) is None
        field = back
    else:
        field = next((f for f in main["fields"] if f["name"] == head and f["type"] == "relation"), None)
        if field is None:
            raise LookupError(f"couldn't find relation field {head!r} in collection {main['name']!r}")
        rel_col = C.find(conn, field["collectionId"])
        if rel_col is None:
            raise LookupError(f"couldn't find related collection {field['collectionId']!r}")
        multiple = is_multiple(field)

    wanted = list(dict.fromkeys(i for rec in recs for i in _ids(rec.get_raw(head))))
    rels = fetch(field, rel_col, wanted) if wanted else []
    if below and rels and not _expand(app, rels, below, fetch, deadline, path + ".", failed):
        raise LookupError("nothing below it could be expanded")
    by_id = {r.id: r for r in rels}
    for rec in recs:
        if rec.expand is None:
            rec.expand = {}
        valid = [by_id[i] for i in _ids(rec.get_raw(head)) if i in by_id]
        if not valid:
            continue
        old = rec.expand.get(head)
        for o in old if isinstance(old, list) else [old] if old is not None else []:
            for r in valid:
                if r.id == o.id and o.expand:
                    _merge(r, o.expand)
        rec.expand[head] = valid if multiple else valid[0]


def _merge(rec: Record, expand: dict[str, Any]) -> None:
    """``MergeExpand``: combine two expansions of the same record (``a.b`` plus ``a.c``)."""
    if rec.expand is None:
        rec.expand = dict(expand)
        return
    for key, new in expand.items():
        old = rec.expand.get(key)
        if not isinstance(old, (Record, list)) or not isinstance(new, (Record, list)):
            if not isinstance(old, (Record, list)):
                rec.expand[key] = new
            continue
        olds = old if isinstance(old, list) else [old]
        news = new if isinstance(new, list) else [new]
        indexed = {o.id: o for o in olds}
        for n in news:
            if n.id in indexed:
                _merge(indexed[n.id], n.expand or {})
            else:
                olds.append(n)
        rec.expand[key] = olds if isinstance(old, list) or isinstance(new, list) or not olds else olds[0]
