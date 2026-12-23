"""``/api/backups``, superusers only (``apis/backup.go``)."""

from __future__ import annotations

from collections.abc import Callable

from starlette.responses import FileResponse, Response

from pybase.apis.errors import bad_request, forbidden, not_found
from pybase.apis.middlewares import SUPERUSERS, require_superuser
from pybase.apis.record_email import form
from pybase.apis.router import RequestEvent, Router
from pybase.core.backups import BackupError
from pybase.core.tokens import find_auth_record_by_token
from pybase.tools.validation import ValidationError, ValidationErrors

__all__ = ["UPLOAD", "bind_backup_api", "check_upload"]

UPLOAD = "/api/backups/upload"


def check_upload(e: RequestEvent) -> None:
    """Runs before the body is read, because a backup can have any size."""
    require_superuser(e)
    if not e.request.headers.get("content-type", "").lower().startswith("multipart/form-data"):  # others would be read into memory
        raise bad_request("The backup must be sent as multipart/form-data.")


def _try(action: Callable[[], object], field: str, message: str) -> None:
    try:
        action()
    except ValidationError as err:
        raise bad_request(message, ValidationErrors({field: err})) from None
    except BackupError as err:
        raise bad_request(str(err)) from None


def bind_backup_api(router: Router) -> None:
    @router.get("/api/backups")
    def list_backups(e: RequestEvent) -> Response:
        require_superuser(e)
        return e.json(200, e.app.backups.list())

    @router.post("/api/backups")
    def create(e: RequestEvent) -> Response:
        require_superuser(e)
        (name,) = form(e, "name")
        _try(lambda: e.app.backups.create(name), "name", "An error occurred while validating the submitted data.")
        return e.no_content()

    @router.post(UPLOAD)
    def upload(e: RequestEvent) -> Response:
        require_superuser(e)
        if e.form_error is not None or not e.files.get("file"):
            raise bad_request("Missing or invalid backup file.")
        file = e.files["file"][0]
        _try(lambda: e.app.backups.upload(file.stream, file.original_name), "file", "An error occurred while validating the submitted data.")
        return e.no_content()

    @router.get("/api/backups/{key}")
    def download(e: RequestEvent) -> Response:
        # a browser sends no Authorization header with a link, so it doesn't count here
        auth = find_auth_record_by_token(e.app, e.request.query_params.get("token", ""), "file")
        if auth is None or auth.collection["name"] != SUPERUSERS:
            raise forbidden("Insufficient permissions to access the resource.")
        path = e.app.backups.path(e.request.path_params["key"])
        if path is None:
            raise not_found()
        return FileResponse(path, media_type="application/zip", filename=path.name, headers={"Cache-Control": "no-store"})

    @router.post("/api/backups/{key}/restore")
    def restore(e: RequestEvent) -> Response:
        require_superuser(e)
        # this stops the server, which finishes the open requests first: also this one
        _try(lambda: e.app.backups.restore(e.request.path_params["key"]), "key", "")
        return e.no_content()

    @router.delete("/api/backups/{key}")
    def delete(e: RequestEvent) -> Response:
        require_superuser(e)
        _try(lambda: e.app.backups.delete(e.request.path_params["key"]), "key", "")
        return e.no_content()
