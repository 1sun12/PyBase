"""Record CRUD routes (``apis/record_crud.go``).

Rule semantics: a nil rule means superusers only (403); a rule that
doesn't match on view, update or delete is a 404; a create rule miss is a 400.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from starlette.responses import Response

from pybase.apis.errors import ApiError, bad_request, forbidden, not_found
from pybase.apis.record_helpers import Form, RuleTarget, auth_export, enrich, has_manage_access, is_superuser, record_data, request_info
from pybase.apis.router import RequestEvent, Router, bind_body
from pybase.core import collection as C
from pybase.core import records
from pybase.core.events import RecordRequestEvent, RecordsListRequestEvent
from pybase.core.fields import to_unique_strings
from pybase.core.record import Record
from pybase.core.record_field_resolver import RecordFieldResolver
from pybase.tools.dbx import Expr, time_limit
from pybase.tools.search.filter import build_filter, pseudorandom
from pybase.tools.search.provider import Provider
from pybase.tools.security import random_string
from pybase.tools.validation import ValidationErrors

__all__ = ["bind_record_crud_api", "run_request_hook"]

RECHECK_SECONDS = 3  # nobody else can write while a rule is checked again
_SUPERUSERS_ONLY = "Only superusers can perform this action."


def _collection(e: RequestEvent) -> dict[str, Any]:
    col = C.find(e.app.db.reader(), e.request.path_params["collection"])
    if col is None:
        # create and update look the collection up earlier, in the body limit middleware, with other wording
        writes = e.request.method in ("POST", "PATCH")
        raise not_found("Missing or invalid collection context." if writes else "Missing collection context.")
    return col


def _find_with_rule(e: RequestEvent, col: dict[str, Any], record_id: str, rule: str | None, superuser: bool, info: Any) -> Record:
    """``FindRecordById`` with the rule ANDed in for non-superusers. Any miss is a 404."""
    if not record_id:
        raise not_found()
    conn = e.app.db.conn()
    q = records.record_query(col)
    q.and_where(Expr(f"[[{col['name']}.id]] = {{:rid}}", {"rid": record_id}))
    if not superuser and rule:
        resolver = RecordFieldResolver(conn, col, info, True)
        try:
            q.and_where(build_filter(rule, resolver))
            resolver.update_query(q)
        except Exception:
            raise not_found() from None
    q.limit = 1
    found = records.find_many(e.app, col, q, conn)
    if not found:
        raise not_found()
    return found[0]


def _still_allowed(e: RequestEvent, col: dict[str, Any], rule: str | None, target: RuleTarget, manage: bool, data: dict[str, Any] | None = None) -> bool:
    """Check the rule again under the write lock, with the caller's record as it is now.

    Requests that run at the same time all pass the first check, before any of them has changed what the rule looks at.
    ``manage`` is whether the request relies on the manage rule too. Not for superusers.
    """
    info = request_info(e, data)
    if e.auth is not None:
        try:
            info = replace(info, auth=auth_export(records.find_by_id(e.app, e.auth.collection, e.auth.id)))
        except LookupError:
            return False  # the account was deleted
    with time_limit(e.app.db.conn(), RECHECK_SECONDS):
        return (not rule or target.matches(e.app, rule, info)) and (not manage or has_manage_access(e.app, col, info, target))


def run_request_hook(hook: Any, event: Any, respond: Any) -> Response:
    """Trigger a request hook. The response is whatever the final handler stored on the event,
    so user hooks only need to call ``e.next()``; a hook that stops the chain may return its own."""
    event.response = None
    result = hook.trigger(event, respond)
    return event.response or result or Response(status_code=204)


def bind_record_crud_api(router: Router) -> None:
    base = "/api/collections/{collection}/records"

    @router.get(base)
    def list_records(e: RequestEvent) -> Response:
        col = _collection(e)
        superuser = is_superuser(e)
        info = request_info(e)
        if col["listRule"] is None and not superuser:
            raise forbidden(_SUPERUSERS_ONLY)
        if not superuser:
            for key in ("filter", "sort"):
                value = e.query.get(key, "")
                for prefix in ("@collection.", "@request."):
                    if prefix in value:
                        raise forbidden(f"Only superusers can filter by {prefix}")
        conn = e.app.db.reader()
        q = records.record_query(col)
        if not superuser and col["listRule"]:
            rule_resolver = RecordFieldResolver(conn, col, info, True)
            try:
                q.and_where(build_filter(col["listRule"], rule_resolver))
                rule_resolver.update_query(q)
            except Exception as err:
                raise bad_request() from err
        # joins of its own (the suffix), because the rule sees records that the filter must not see
        resolver = RecordFieldResolver(conn, col, info, superuser, alias_suffix=pseudorandom(8))
        try:
            rows, meta = Provider(resolver, q).parse(e.query).exec(conn)
        except Exception:
            raise bad_request() from None
        items = [Record.from_row(col, row) for row in rows]
        result = {"items": items, **meta}
        event = RecordsListRequestEvent(e, col, items, result)

        def respond(ev: RecordsListRequestEvent) -> None:
            enrich(e.app, ev.records, info)
            ev.response = e.json(200, {**ev.result, "items": [r.public_export() for r in ev.records]})

        return run_request_hook(e.app.hooks.records_list_request, event, respond)

    @router.get(base + "/{id}")
    def view_record(e: RequestEvent) -> Response:
        col = _collection(e)
        superuser = is_superuser(e)
        info = request_info(e)
        if col["viewRule"] is None and not superuser:
            raise forbidden(_SUPERUSERS_ONLY)
        rec = _find_with_rule(e, col, e.request.path_params["id"], col["viewRule"], superuser, info)

        def respond(ev: RecordRequestEvent) -> None:
            enrich(e.app, [ev.record], info)
            ev.response = e.json(200, ev.record.public_export())

        return run_request_hook(e.app.hooks.record_view_request, RecordRequestEvent(e, col, rec), respond)

    @router.post(base)
    def create_record(e: RequestEvent) -> Response:
        col = _collection(e)
        if col["type"] == "view":
            raise bad_request("Unsupported collection type.")
        superuser = is_superuser(e)
        if col["createRule"] is None and not superuser:
            raise forbidden(_SUPERUSERS_ONLY)
        rec = Record(col)
        data = record_data(e, rec, superuser)
        random_password = e.info_context == "oauth2" and col["type"] == "auth" and not data.get("password")
        if random_password:
            data["password"] = data["passwordConfirm"] = random_string(30)
        info = request_info(e, data)
        form = Form(e.app, rec, superuser)
        form.load(data)
        if random_password:
            rec.get_raw("password").plain = ""  # nobody chose it, so the field's own rules don't apply
        target = None if superuser else RuleTarget.dummy(rec)
        if target:
            if col["createRule"] and not target.matches(e.app, col["createRule"], info):
                raise bad_request("Failed to create record")
            form.manage = has_manage_access(e.app, col, info, target)
        else:
            form.manage = True

        def respond(ev: RecordRequestEvent) -> None:
            try:
                with e.app.db.write():
                    if target and not _still_allowed(e, col, col["createRule"], target, form.manage, data):
                        raise bad_request("Failed to create record")
                    form.submit()
            except ApiError:
                raise
            except ValidationErrors as err:
                raise bad_request("Failed to create record", err) from None
            except Exception as err:
                raise bad_request("Failed to create record") from err
            enrich(e.app, [ev.record], info)
            ev.response = e.json(200, ev.record.public_export())

        return run_request_hook(e.app.hooks.record_create_request, RecordRequestEvent(e, col, rec), respond)

    @router.patch(base + "/{id}")
    def update_record(e: RequestEvent) -> Response:
        from pybase.apis.record_auth import check_own_password  # local import: record_auth imports this module

        col = _collection(e)
        if col["type"] == "view":
            raise bad_request("Unsupported collection type.")
        superuser = is_superuser(e)
        if col["updateRule"] is None and not superuser:
            raise forbidden(_SUPERUSERS_ONLY)
        record_id = e.request.path_params["id"]
        try:
            current = records.find_by_id(e.app, col, record_id)
        except LookupError:
            current = Record(col)  # _find_with_rule answers 404, after the same checks of the body as for a closed record
        data = record_data(e, current, superuser)
        info = request_info(e, data)  # rules see the body with modifiers already resolved
        rec = _find_with_rule(e, col, record_id, col["updateRule"], superuser, info)
        manage = superuser or has_manage_access(e.app, col, info, RuleTarget.saved(col, rec.id))
        form = Form(e.app, rec, superuser, manage, lambda original, old: check_own_password(e, original, old))
        form.load(data)

        def respond(ev: RecordRequestEvent) -> None:
            try:
                form.validate()  # bcrypt for oldPassword: outside the write lock
                with e.app.db.write():
                    latest = data | _reapply_modifiers(e, ev.record, data)
                    if not superuser and not _still_allowed(e, col, col["updateRule"], RuleTarget.saved(col, rec.id), form.manage, latest):
                        raise not_found()
                    records.save(e.app, ev.record)
            except ApiError:
                raise
            except ValidationErrors as err:
                raise bad_request("Failed to update record.", err) from None
            except Exception as err:
                raise bad_request("Failed to update record.") from err
            enrich(e.app, [ev.record], info)
            ev.response = e.json(200, ev.record.public_export())

        return run_request_hook(e.app.hooks.record_update_request, RecordRequestEvent(e, col, rec), respond)

    @router.delete(base + "/{id}")
    def delete_record(e: RequestEvent) -> Response:
        col = _collection(e)
        if col["type"] == "view":
            raise bad_request("Unsupported collection type.")
        superuser = is_superuser(e)
        if col["deleteRule"] is None and not superuser:
            raise forbidden(_SUPERUSERS_ONLY)
        info = request_info(e)
        rec = _find_with_rule(e, col, e.request.path_params["id"], col["deleteRule"], superuser, info)

        def respond(ev: RecordRequestEvent) -> None:
            try:
                with e.app.db.write():
                    if not superuser and not _still_allowed(e, col, col["deleteRule"], RuleTarget.saved(col, rec.id), False):
                        raise not_found()
                    records.delete(e.app, ev.record)
            except ApiError:
                raise
            except Exception as err:
                raise bad_request("Failed to delete record. Make sure that the record is not part of a required relation reference.") from err
            ev.response = e.no_content()

        return run_request_hook(e.app.hooks.record_delete_request, RecordRequestEvent(e, col, rec), respond)


def _reapply_modifiers(e: RequestEvent, rec: Any, data: dict[str, Any]) -> dict[str, Any]:
    """Resolve "n+"-style keys again against the latest row, under the write lock, so no step and no file is lost.

    Not for a field that a hook has changed since, or that the body also sets as a whole. Returns the new values.
    """
    body = bind_body(e, "")
    if not isinstance(body, dict):
        return {}
    files = {f["name"] for f in rec.collection["fields"] if f["type"] == "file"}
    body = dict(body)
    for key, uploads in e.files.items():
        if key.strip("+-") in files:
            body[key] = [*to_unique_strings(body.get(key)), *uploads]
    keys = {k: v for k, v in body.items() if isinstance(k, str) and (k[:1] == "+" or k[-1:] in ("+", "-")) and k.strip("+-") not in body}
    if not keys:
        return {}
    applied: dict[str, Any] = {}
    latest = records.find_by_id(e.app, rec.collection, rec.id)
    for name, value in latest.replace_modifiers(keys).items():
        if name in data and rec.get(name) == data[name]:  # hidden fields stay dropped for non-superusers
            rec.set_if_field_exists(name, value)
            applied[name] = value
            rec.original[name] = latest.original[name]  # what the save compares with, to know what to write and which files to delete
    return applied
