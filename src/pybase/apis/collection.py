"""The collections API, superusers only (``apis/collection.go``)."""

from __future__ import annotations

from typing import Any

from starlette.responses import Response

from pybase.apis.errors import bad_request, not_found
from pybase.apis.middlewares import require_superuser
from pybase.apis.realtime import unset_clients_auth
from pybase.apis.router import RequestEvent, Router, bind_body
from pybase.core import collection as C
from pybase.core import records
from pybase.tools.dbx import SelectQuery
from pybase.tools.search.provider import Provider, SimpleFieldResolver
from pybase.tools.security import random_string
from pybase.tools.validation import ValidationErrors

__all__ = ["bind_collection_api"]

_LIST_KEYS = ("id", "created", "updated", "name", "system", "type")


def _find(e: RequestEvent, id_or_name: str) -> dict[str, Any]:
    col = C.find(e.app.db.reader(), id_or_name)
    if col is None:
        raise not_found()
    return col


def _save(e: RequestEvent, col: dict[str, Any], action: str, *, auto_id: bool = False) -> Response:
    try:
        with e.app.db.write() as tx:
            C.save(tx, col, auto_id=auto_id)
    except ValidationErrors as err:
        raise bad_request(f"Failed to {action} collection.", err) from None
    except (ValueError, LookupError) as err:
        raise bad_request(f"Failed to {action} collection. Raw error: \n{err}") from None
    return e.json(200, C.to_json(col))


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
        if col["name"] != old_name:  # rate limits follow a renamed collection
            rules = e.app.settings["rateLimits"]["rules"]
            moved = [r | {"label": col["name"] + r["label"][len(old_name) :]} if r["label"].startswith(old_name + ":") else r for r in rules]
            if moved != rules:
                e.app.save_settings({"rateLimits": {"rules": moved}})
        if old_secret is not None and _secret(col) != old_secret:
            unset_clients_auth(e.app, old_name)  # rotated secret: realtime clients must re-authenticate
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
                unset_clients_auth(e.app, col["name"])
        except ValueError:
            refs = C.references(e.app.db.reader(), col)
            suffix = f" probably due to existing reference in {', '.join(refs)}" if refs else ""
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
