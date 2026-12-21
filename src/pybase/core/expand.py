"""Relation expansion (``core/record_query_expand.go``).

``expand_records(app, recs, ["author", "comments_via_post.user"], fetch)`` loads the related
records through ``fetch(field, collection, ids)`` (which applies access rules) and stores them on
``rec.expand``: a single record for single relations, a list for multiple ones.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from pybase.core import collection as C
from pybase.core.fields import is_multiple
from pybase.core.record import Record
from pybase.tools.dbutils import find_single_column_unique_index

__all__ = ["expand_records", "normalize_expands"]

MAX_DEPTH = 6
_VIA = re.compile(r"^(\w+)_via_(\w+)$")
_VIA_OLD = re.compile(r"^(\w+)\((\w+)\)$")

# fetch(relation field, related collection, ids); for a back-relation the field is the one pointing back
Fetch = Callable[[dict[str, Any], dict[str, Any], list[str]], list[Record]]


def normalize_expands(paths: list[str]) -> list[str]:
    """Strip spaces and stray dots, and drop paths that a longer one already covers."""
    norm = [p.replace(" ", "").strip(".") for p in paths]
    norm = [p for p in norm if p]
    kept = [p for i, p in enumerate(norm) if not any(j != i and q.startswith(p + ".") for j, q in enumerate(norm))]
    return list(dict.fromkeys(kept))


def expand_records(app: Any, recs: list[Record], expands: list[str], fetch: Fetch) -> dict[str, Exception]:
    """Expand every path; returns the paths that failed (they never abort the others)."""
    failed: dict[str, Exception] = {}
    for path in normalize_expands(expands):
        try:
            _expand(app, recs, path, fetch, 1)
        except Exception as err:  # noqa: BLE001 - reported per path, like the reference server
            failed[path] = err
    return failed


def _ids(value: Any) -> list[str]:
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str) and v]
    return [value] if isinstance(value, str) and value else []


def _expand(app: Any, recs: list[Record], path: str, fetch: Fetch, depth: int) -> None:
    if not path or depth > MAX_DEPTH or not recs:
        return
    main = recs[0].collection
    head, _, rest = path.partition(".")
    conn = app.db.conn()
    via = _VIA.match(head) or _VIA_OLD.match(head)
    if via:
        rel_col = C.find(conn, via[1])
        if rel_col is None:
            raise LookupError(f"couldn't find back-related collection {via[1]!r}")
        back = next((f for f in rel_col["fields"] if f["name"] == via[2] and f["type"] == "relation"), None)
        if back is None or back.get("collectionId") != main["id"]:
            raise LookupError(f"couldn't find back-relation field {via[2]!r} in collection {rel_col['name']!r}")
        table, name = rel_col["name"], back["name"]
        if is_multiple(back):
            cond = f"EXISTS (SELECT 1 FROM json_each(`{table}`.`{name}`) je WHERE je.value = ?)"
        else:
            cond = f"`{table}`.`{name}` = ?"
        for rec in recs:
            ids = [r[0] for r in conn.execute(f"SELECT `id` FROM `{table}` WHERE {cond} LIMIT 1000", (rec.id,))]
            if ids:
                rec.set_raw(head, ids)
        multiple = find_single_column_unique_index(rel_col["indexes"], name) is None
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
    if rest:
        _expand(app, rels, rest, fetch, depth + 1)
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
