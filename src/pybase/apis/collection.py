"""The collections API, superusers only (``apis/collection.go``)."""

from __future__ import annotations

import copy
import sqlite3
from typing import Any

from starlette.responses import Response

from pybase.apis.errors import bad_request, not_found
from pybase.apis.middlewares import require_superuser
from pybase.apis.realtime import unset_clients_auth
from pybase.apis.router import RequestEvent, Router, bind_body
from pybase.core import collection as C
from pybase.core import records
from pybase.core import view as view_queries
from pybase.tools.dbx import SelectQuery
from pybase.tools.search.provider import Provider, SimpleFieldResolver
from pybase.tools.security import random_string
from pybase.tools.validation import ValidationError, ValidationErrors, collect, length, required

__all__ = ["bind_collection_api"]

_LIST_KEYS = ("id", "created", "updated", "name", "system", "type")


def _find(e: RequestEvent, id_or_name: str) -> dict[str, Any]:
    col = C.find(e.app.db.reader(), id_or_name)
    if col is None:
        raise not_found()
    return col


def _save(e: RequestEvent, col: dict[str, Any], action: str, *, auto_id: bool = False) -> Response:
    try:
        if col["type"] == "view":  # run its query before taking the write lock, so a slow one doesn't hold up other saves
            C.check(e.app.db.reader(), copy.deepcopy(col), auto_id=auto_id)
        with e.app.db.write() as tx:
            C.save(tx, col, auto_id=auto_id, tried=True)
    except ValidationErrors as err:
        raise bad_request(f"Failed to {action} collection.", err) from None
    except (ValueError, LookupError, sqlite3.Error) as err:
        raise bad_request(f"Failed to {action} collection. Raw error: \n{err}") from None
    return e.json(200, C.to_json(col))


def _follow_rename(e: RequestEvent, old: str, new: str) -> None:
    """Rate limit rules for a collection keep working when it's renamed."""
    rules = e.app.settings["rateLimits"]["rules"]
    moved = [r | {"label": new + r["label"][len(old) :]} if r["label"].startswith(old + ":") else r for r in rules]
    if old != new and moved != rules:
        e.app.save_settings({"rateLimits": {"rules": moved}})


def _secret(col: dict) -> str | None:
    return col["options"]["authToken"]["secret"] if col["type"] == "auth" else None


def bind_collection_api(router: Router) -> None:
    @router.get("/api/collections")
    def list_collections(e: RequestEvent) -> Response:
        require_superuser(e)
        provider = Provider(SimpleFieldResolver(*_LIST_KEYS), SelectQuery("_collections"))
        try:
            rows, meta = provider.parse(e.request.query_params).exec(e.app.db.reader())
        except Exception:
            raise bad_request() from None
        return e.json(200, {"items": [C.to_json(C.from_row(r)) for r in rows], **meta})

    @router.get("/api/collections/meta/scaffolds")
    def scaffolds(e: RequestEvent) -> Response:
        require_superuser(e)
        out = {}
        for type in ("auth", "base", "view"):
            col = C.new_collection(type, "", random_string(10))
            col["id"] = ""
            out[type] = C.to_json(col)
        return e.json(200, out)

    @router.post("/api/collections/meta/dry-run-view")
    def dry_run_view(e: RequestEvent) -> Response:
        require_superuser(e)
        message = "An error occurred while loading the submitted data."
        body = bind_body(e, message)
        query = body.get("query") or "" if isinstance(body, dict) else None
        if not isinstance(query, str):
            raise bad_request(message)
        errs = collect({"query": lambda: (required(query), length(query, 0, 5000))})
        if errs:
            raise bad_request("An error occurred while validating the submitted data.", errs)
        try:
            fields, sample = view_queries.dry_run(e.app.db.reader(), query)
        except view_queries.ViewError as err:
            raise bad_request(f"Invalid view query. Raw error: \n{err}") from None
        return e.json(200, {"fields": fields, "sample": [r.public_export() for r in sample]})

    @router.put("/api/collections/import")
    def import_collections(e: RequestEvent) -> Response:
        require_superuser(e)
        message = "An error occurred while loading the submitted data."
        body = bind_body(e, message)
        items = body.get("collections") or [] if isinstance(body, dict) else None
        delete_missing = body.get("deleteMissing") or False if isinstance(body, dict) else None
        if not isinstance(items, list) or not all(isinstance(i, dict) for i in items) or not isinstance(delete_missing, bool):
            raise bad_request(message)
        errs = collect({"collections": lambda: required(items)})
        if errs:
            raise bad_request("An error occurred while validating the submitted data.", errs)
        before = C.find_all(e.app.db.reader())
        tried = {c["options"].get("viewQuery") for c in before}  # those are saved already
        for query in (i.get("viewQuery") for i in items):
            if isinstance(query, str) and query not in tried:
                try:  # before taking the write lock, so a slow query doesn't hold up other saves
                    view_queries.dry_run(e.app.db.reader(), query)
                    tried.add(query)
                except view_queries.ViewError:
                    pass  # it may use a collection of this import, so the import tries it again
        try:
            with e.app.db.write() as tx:
                for col in C.import_all(tx, items, delete_missing, tried):
                    e.app.db.after_commit(lambda col=col: e.app.storage.delete_dir(col["id"]))
        except (ValidationErrors, ValueError, LookupError, sqlite3.Error) as err:
            failed = ValidationError("validation_collections_import_failure", f"Failed to import the collections configuration. Raw error:\n{err}")
            raise bad_request("Failed to import collections.", ValidationErrors({"collections": failed})) from None
        after = {c["id"]: c for c in C.find_all(e.app.db.reader())}
        for old in before:
            new = after.get(old["id"])
            if new is not None:
                _follow_rename(e, old["name"], new["name"])
            if old["type"] == "auth" and (new is None or _secret(new) != _secret(old)):
                unset_clients_auth(e.app, old["id"])
        return e.no_content()

    @router.get("/api/collections/{collection}")
    def view(e: RequestEvent) -> Response:
        require_superuser(e)
        return e.json(200, C.to_json(_find(e, e.request.path_params["collection"])))

    @router.post("/api/collections")
    def create(e: RequestEvent) -> Response:
        require_superuser(e)
        body = bind_body(e, "Failed to load the collection type data due to invalid formatting.")
        if not isinstance(body, dict) or not isinstance(body.get("type", ""), str) or not isinstance(body.get("name", ""), str):
            raise bad_request("Failed to load the collection type data due to invalid formatting.")
        col = C.new_collection(body.get("type", ""), body.get("name", ""))
        try:
            C.bind(col, body)
        except C.BindError:
            raise bad_request("Failed to load the submitted data due to invalid formatting.") from None
        return _save(e, col, "create", auto_id="id" not in body)

    @router.patch("/api/collections/{collection}")
    def update(e: RequestEvent) -> Response:
        require_superuser(e)
        col = _find(e, e.request.path_params["collection"])
        old_name, old_secret = col["name"], _secret(col)
        body = bind_body(e, "Failed to load the submitted data due to invalid formatting.")
        try:
            C.bind(col, body)
        except C.BindError:
            raise bad_request("Failed to load the submitted data due to invalid formatting.") from None
        except ValidationErrors as err:
            raise bad_request("Failed to update collection.", err) from None
        response = _save(e, col, "update")
        _follow_rename(e, old_name, col["name"])
        if old_secret is not None and _secret(col) != old_secret:
            unset_clients_auth(e.app, col["id"])  # rotated secret: realtime clients must re-authenticate
        return response

    @router.delete("/api/collections/{collection}")
    def delete(e: RequestEvent) -> Response:
        require_superuser(e)
        col = _find(e, e.request.path_params["collection"])
        try:
            with e.app.db.write() as tx:
                C.delete(tx, col)
                e.app.db.after_commit(lambda: e.app.storage.delete_dir(col["id"]))
            if col["type"] == "auth":
                unset_clients_auth(e.app, col["id"])
        except ValueError as err:
            refs = C.references(e.app.db.reader(), col)
            suffix = f" probably due to existing reference in {', '.join(refs)}" if refs else ""
            if "existing view" in str(err):
                suffix = f". Raw error: \n{err}"
            raise bad_request("Failed to delete collection" + suffix) from None
        return e.no_content()

    @router.delete("/api/collections/{collection}/truncate")
    def truncate(e: RequestEvent) -> Response:
        require_superuser(e)
        col = _find(e, e.request.path_params["collection"])
        if col["type"] == "view":
            raise bad_request("View collections cannot be truncated since they don't store their own records.")
        try:
            with e.app.db.write() as tx:
                # record by record, so hooks run and relations cascade
                for row in tx.execute(f"SELECT `id` FROM `{col['name']}`").fetchall():
                    try:
                        records.delete(e.app, records.find_by_id(e.app, col, row[0], tx))
                    except LookupError:
                        pass  # already removed by a cascade
        except Exception:
            raise bad_request("Failed to truncate collection (most likely due to required cascade delete record references).") from None
        return e.no_content()
