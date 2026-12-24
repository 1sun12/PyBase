"""Shared record API helpers: request info, request data, the upsert form and enrich.

Ports ``apis/record_helpers.go`` and ``forms/record_upsert.go``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from typing import Any

from pybase.apis.router import RequestEvent, bind_body
from pybase.core import records
from pybase.core.events import RecordEnrichEvent
from pybase.core.expand import expand_records
from pybase.core.fields import to_unique_strings
from pybase.core.record import PasswordValue, Record
from pybase.core.record_field_resolver import RecordFieldResolver, RequestInfo, snakecase
from pybase.tools.dbx import Expr, SelectQuery, compile, time_limit
from pybase.tools.filesystem import File
from pybase.tools.search.provider import columnify
from pybase.tools.security import random_string
from pybase.tools.search.filter import build_filter
from pybase.tools.validation import ValidationError, ValidationErrors

log = logging.getLogger("pybase.apis")

__all__ = ["Form", "RuleTarget", "auth_export", "enrich", "has_manage_access", "is_superuser", "record_data", "request_info"]


def is_superuser(e: RequestEvent) -> bool:
    return e.auth is not None and e.auth.collection["name"] == "_superusers"


def auth_export(auth: Any) -> dict[str, Any] | None:
    """The auth record as rules see it: every field visible, email included."""
    if auth is None:
        return None
    clone = auth.clone()
    clone.unhide(*(f["name"] for f in auth.collection["fields"]))
    clone.ignore_email_visibility = True
    return clone.public_export()


def _for_rules(value: Any) -> Any:
    """Rules see a new file as ``{name, originalName, size}``."""
    if isinstance(value, list):
        return [_for_rules(v) for v in value]
    return value.export() if isinstance(value, File) else value


def request_info(e: RequestEvent, body: dict[str, Any] | None = None) -> RequestInfo:
    """``RequestInfo``: of a repeated query parameter or header, the last value counts; header names are snake_cased."""
    query = {k: e.request.query_params.get(k, "") for k in e.request.query_params}
    headers = {snakecase(k): v for k, v in e.request.headers.items()}
    body = {k: _for_rules(v) for k, v in (body or e.body_data or {}).items()}
    return RequestInfo(e.info_context, e.request.method, query, headers, body, auth_export(e.auth))


def record_data(e: RequestEvent, rec: Record, superuser: bool) -> dict[str, Any]:
    """``recordDataFromRequest``: the body (JSON or multipart) with modifiers resolved and hidden fields dropped."""
    from pybase.apis.errors import bad_request

    body = bind_body(e, "Failed to read the submitted data.")
    if not isinstance(body, dict):
        raise bad_request("Failed to read the submitted data.")
    data = rec.replace_modifiers(body)
    uploads: dict[str, Any] = {}
    for f in rec.collection["fields"]:
        if f["type"] == "file":
            for key in (f["name"], "+" + f["name"], f["name"] + "+"):
                if files := e.files.get(key):
                    # names sent next to the uploads are files to keep
                    kept = to_unique_strings(body.get(key)) if key == f["name"] else []
                    uploads[key] = [*kept, *files]
    if uploads:
        data = rec.replace_modifiers(data | uploads)
    if not superuser:
        is_auth = rec.collection["type"] == "auth"
        for f in rec.collection["fields"]:
            if f.get("hidden") and not (is_auth and f["name"] == "password"):
                data.pop(f["name"], None)
    return data


class Form:
    """``forms.RecordUpsert``: loads request data into a record and checks the auth-only fields."""

    def __init__(self, app: Any, rec: Record, superuser: bool, manage: bool = False) -> None:
        self.app, self.rec, self.superuser, self.manage = app, rec, superuser, manage
        self.password = self.confirm = self.old = ""

    def load(self, data: dict[str, Any]) -> None:
        rec = self.rec
        is_auth = rec.collection["type"] == "auth"
        for key, value in data.items():
            if key == "expand":
                continue
            if is_auth and key in ("passwordConfirm", "oldPassword"):
                setattr(self, "confirm" if key == "passwordConfirm" else "old", str(value or ""))
                continue
            if is_auth and key == "password":
                self.password = str(value or "")
            rec.set_if_field_exists(key, value)
        if not self.superuser:
            original = rec.original_copy()
            for f in rec.collection["fields"]:
                if f.get("hidden") and not (is_auth and f["name"] == "password"):
                    rec.set_raw(f["name"], original.get_raw(f["name"]))

    def validate(self) -> None:
        rec = self.rec
        if rec.collection["type"] != "auth":
            return
        original = rec.original_copy()
        raw = rec.get_raw("password")
        pv = raw if isinstance(raw, PasswordValue) else PasswordValue(hash=str(raw or ""))
        disabled = (pv.plain != "" and pv.plain != self.password) or (pv.plain == "" and pv.hash != "" and rec.is_new)
        errors: dict[str, ValidationError] = {}
        mismatch = ValidationError("validation_values_mismatch", "Values don't match.")
        blank = ValidationError("validation_required", "cannot be blank")
        if not rec.is_new and not self.manage and rec.get_raw("email") != original.get_raw("email"):
            errors["email"] = mismatch
        if not self.manage and bool(rec.get_raw("verified")) != bool(original.get_raw("verified") if not rec.is_new else False):
            errors["verified"] = mismatch
        if not disabled:
            if (rec.is_new or self.confirm or self.old) and not self.password:
                errors["password"] = blank
            if (rec.is_new or self.password or self.old) and not self.confirm:
                errors["passwordConfirm"] = blank
            elif self.confirm != self.password:
                errors["passwordConfirm"] = mismatch
            if not rec.is_new and not self.manage and (self.password or self.confirm):
                if not self.old:
                    errors["oldPassword"] = blank
                elif not original.validate_password(self.old):
                    errors["oldPassword"] = ValidationError("validation_invalid_old_password", "Missing or invalid old password.")
        if errors:
            raise ValidationErrors(errors)  # pyright: ignore[reportArgumentType]

    def submit(self) -> None:
        self.validate()
        records.save(self.app, self.rec)


@dataclass
class RuleTarget:
    """A single row a rule is checked against: a saved record, or the create-rule CTE dummy."""

    collection: dict[str, Any]  # what the resolver sees (the dummy collection for creates)
    where: Expr | None = None
    prefix: str = ""  # a WITH clause
    params: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def saved(cls, collection: dict[str, Any], record_id: str) -> RuleTarget:
        name = collection["name"]
        return cls(collection, Expr(f"[[{name}.id]] = {{:rid}}", {"rid": record_id}))

    @classmethod
    def dummy(cls, rec: Record) -> RuleTarget:
        """``WITH {{name+rp}} AS (SELECT {:p} AS [[col]], ...)`` holding the record about to be created."""
        rp = "__pb_create__" + random_string(6)
        dummy = rec.clone()
        if not dummy.id:
            dummy.id = "__temp_id__" + rp
        if rec.collection["type"] == "auth":
            dummy.set_raw("verified", False)
        export = dummy.db_export()
        params, selects = {}, []
        for k, v in export.items():
            col = columnify(k)
            params["__pb_create__" + col] = v
            selects.append(f"{{:__pb_create__{col}}} AS [[{col}]]")
        coll = rec.collection | {"id": rec.collection["id"] + rp, "name": rec.collection["name"] + columnify(rp)}
        return cls(coll, None, f"WITH {{{{{coll['name']}}}}} as (SELECT {', '.join(selects)}) ", params)

    def matches(self, app: Any, rule: str, info: RequestInfo) -> bool:
        """Whether ``rule`` holds for the target row. Rule errors, and a rule that takes too long, count as no match."""
        conn = app.db.conn()
        resolver = RecordFieldResolver(conn, self.collection, info, True)
        try:
            expr = build_filter(rule, resolver)
            q = SelectQuery(self.collection["name"], select=["(1)"])
            q.and_where(self.where)
            resolver.update_query(q)
            q.and_where(expr)
            q.limit = 1
            sql, params = q.build()
            prefix, prefix_params = compile(self.prefix, self.params)
            with time_limit(conn):
                return conn.execute(prefix + sql, params | prefix_params).fetchone() is not None
        except Exception:
            return False


def has_manage_access(app: Any, collection: dict[str, Any], info: RequestInfo, target: RuleTarget) -> bool:
    """``hasAuthManageAccess``: an auth collection whose manage rule matches the target record."""
    rule = (collection.get("options") or {}).get("manageRule")
    if collection["type"] != "auth" or not rule or info.auth is None:
        return False
    return target.matches(app, rule, info)


def enrich(app: Any, records_list: list[Record], info: RequestInfo, expand: bool = True) -> None:
    """``EnrichRecords``: the record_enrich hook, visibility flags for the requester, then
    ``?expand`` (each related record goes through the related collection's view rule)."""
    for rec in records_list:
        app.hooks.record_enrich.trigger(RecordEnrichEvent(app, rec, info))
    _resolve_flags(app, records_list, info)
    if expand and records_list and info.query.get("expand"):
        failed = expand_records(app, records_list, info.query["expand"].split(","), _expand_fetch(app, info))
        if failed:
            log.warning("failed to expand records: %s", failed)


def _expand_fetch(app: Any, info: RequestInfo) -> Any:
    """``expandFetch``: load related records under their view rule, then enrich them (without expand)."""
    info = replace(info, context="expand")

    def fetch(field: dict[str, Any], col: dict[str, Any], ids: list[str]) -> list[Record]:
        # nothing, not an error: an error would leave the path out, and so show that there are ids to expand
        if not info.is_superuser() and (field.get("hidden") or col["viewRule"] is None):
            log.warning("only superusers can expand field %r to the records of %r", field["name"], col["name"])
            return []
        q = records.record_query(col)
        names = {f"e{i}": rid for i, rid in enumerate(ids)}
        q.and_where(Expr(f"[[{col['name']}.id]] IN ({', '.join('{:' + n + '}' for n in names)})", names))
        if not info.is_superuser() and col["viewRule"]:
            resolver = RecordFieldResolver(app.db.conn(), col, info, True)
            try:
                q.and_where(build_filter(col["viewRule"], resolver))
            except ValueError as err:
                log.warning("nothing of %r can be expanded, because its viewRule doesn't work: %s", col["name"], err)
                return []
            resolver.update_query(q)
        found = records.find_many(app, col, q)
        enrich(app, found, info, expand=False)
        return found

    return fetch


def _resolve_flags(app: Any, records_list: list[Record], info: RequestInfo) -> None:
    """``autoResolveRecordsFlags``: superusers see everything that no hook has hidden; owners and managers see emails."""
    if info.is_superuser():
        for rec in records_list:
            # only a hook can have hidden a field of this record, and that counts for superusers too
            rec.unhide(*(f["name"] for f in rec.collection["fields"] if rec.visibility.get(f["name"], True)))
            rec.ignore_email_visibility = True
        return
    if not records_list or records_list[0].collection["type"] != "auth":
        return
    auth_id = (info.auth or {}).get("id")
    for rec in records_list:
        if auth_id and rec.id == auth_id:
            rec.ignore_email_visibility = True
    col = records_list[0].collection
    rule = (col.get("options") or {}).get("manageRule")
    if rule and info.auth is not None:
        conn = app.db.conn()
        q = records.record_query(col)
        q.select = [f"[[{col['name']}.id]]"]
        names = {f"m{i}": r.id for i, r in enumerate(records_list)}
        q.and_where(Expr(f"[[{col['name']}.id]] IN ({', '.join('{:' + n + '}' for n in names)})", names))
        resolver = RecordFieldResolver(conn, col, info, True)
        try:
            q.and_where(build_filter(rule, resolver))
            resolver.update_query(q)
            managed = {row[0] for row in q.all(conn)}
        except Exception:
            managed = set()
        for rec in records_list:
            if rec.id in managed:
                rec.ignore_email_visibility = True
