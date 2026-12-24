"""File downloads and file tokens (``apis/file.go``)."""

from __future__ import annotations

import logging
import re
import sys
from dataclasses import replace
from typing import Any

from starlette.responses import FileResponse, Response

from pybase.apis.errors import not_found
from pybase.apis.middlewares import file_token_auth, require_auth
from pybase.apis.record_crud import run_request_hook
from pybase.apis.record_helpers import auth_export, request_info
from pybase.apis.router import DEFAULT_MAX_BODY_SIZE, RequestEvent, Router
from pybase.core import collection as C
from pybase.core import records, view
from pybase.core.events import FileDownloadRequestEvent, FileTokenRequestEvent
from pybase.core.fields import DEFAULT_FILE_SIZE, to_bool, to_files
from pybase.core.record_field_resolver import can_access_record
from pybase.core.tokens import new_token

__all__ = ["bind_file_api", "body_limit"]

log = logging.getLogger("pybase.files")

_RECORDS = re.compile(r"/api/collections/([^/]+)/records(?:/[^/]+)?")
_THUMB_TYPES = {"image/png", "image/jpg", "image/jpeg", "image/gif", "image/webp"}
# Everything else is sent as a download, so an uploaded page or script never runs on this origin.
_INLINE_TYPES = _THUMB_TYPES | {
    "image/x-icon", "image/bmp", "video/webm", "video/mp4", "video/3gpp", "video/quicktime", "video/x-ms-wmv",
    "audio/basic", "audio/aiff", "audio/mpeg", "audio/midi", "audio/mp3", "audio/wave", "audio/wav", "audio/x-wav",
    "audio/x-mpeg", "audio/x-m4a", "audio/aac", "application/pdf", "application/x-pdf",
}  # fmt: skip
_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; media-src 'self'; style-src 'unsafe-inline'; sandbox",
    "Cache-Control": "max-age=2592000, stale-while-revalidate=86400",
}
_PRIVATE = {"Cache-Control": "private, no-store"}  # a kept copy would outlive the file token


def body_limit(app: Any, method: str, path: str) -> int:
    """The body size a route accepts: 32 MiB, plus what the file fields allow, or the batch setting. A backup has no limit."""
    if method == "POST" and path == "/api/batch":
        return app.settings["batch"]["maxBodySize"] or 128 << 20
    if method == "POST" and path == "/api/backups/upload":
        return sys.maxsize  # only superusers get this far: check_upload
    m = _RECORDS.fullmatch(path) if method in ("POST", "PATCH") else None
    col = C.find(app.db.reader(), m[1]) if m else None
    files = [f for f in col["fields"] if f["type"] == "file"] if col else []
    return DEFAULT_MAX_BODY_SIZE + sum((f.get("maxSize") or DEFAULT_FILE_SIZE) * max(f.get("maxSelect") or 1, 1) for f in files)


def _can_view_protected(e: RequestEvent, rec: Any) -> bool:
    """The view rule, as the owner of the file token."""
    info = replace(request_info(e), context="protectedFile", auth=auth_export(file_token_auth(e)))
    try:
        return can_access_record(e.app.db.conn(), rec.collection, rec.id, info, rec.collection["viewRule"])
    except Exception:  # noqa: BLE001 - a broken rule means no access
        return False


def bind_file_api(router: Router) -> None:
    @router.post("/api/files/token")
    def token(e: RequestEvent) -> Response:
        require_auth(e)

        def respond(ev: FileTokenRequestEvent) -> None:
            ev.response = e.json(200, {"token": ev.token})

        return run_request_hook(e.app.hooks.file_token_request, FileTokenRequestEvent(e, e.auth, new_token(e.auth, "file")), respond)

    @router.get("/api/files/{collection}/{record}/{filename}")
    def download(e: RequestEvent) -> Response:
        params, storage = e.request.path_params, e.app.storage
        col = C.find(e.app.db.reader(), params["collection"])
        if col is None:
            raise not_found()
        rec = records.find_by_id(e.app, col, params["record"])  # a miss is a 404
        name = params["filename"]
        # only names the record holds are served, so the path can't be anything else
        field = next((f for f in col["fields"] if f["type"] == "file" and name in to_files(rec.get_raw(f["name"]))), None)
        if field is None or (field.get("protected") and not _can_view_protected(e, rec)):
            raise not_found()
        folder = view.files_path(e.app.db.conn(), col, field["name"], name) if col["type"] == "view" else rec.files_path
        if folder is None:
            raise not_found()
        original = f"{folder}/{name}"
        if not storage.exists(original):
            raise not_found()

        path, served = original, name
        size = e.request.query_params.get("thumb", "")
        if size and (size == "100x100" or size in (field.get("thumbs") or [])) and storage.content_type(original) in _THUMB_TYPES:
            thumb = f"{folder}/thumbs_{name}/{size}_{name}"
            try:
                if not storage.exists(thumb):
                    storage.create_thumb(original, thumb, size)
                path, served = thumb, f"{size}_{name}"
            except Exception:  # noqa: BLE001 - a broken image is served as it is
                log.warning("failed to create the thumb %s", thumb, exc_info=True)

        def respond(ev: FileDownloadRequestEvent) -> None:
            if not storage.exists(ev.served_path):
                raise not_found()
            mime = storage.content_type(ev.served_path)
            inline = mime in _INLINE_TYPES and not to_bool(e.request.query_params.get("download", ""))
            ev.response = FileResponse(
                # a script tag runs a download too, unless its type says that it's no script
                storage.path(ev.served_path), headers=_HEADERS | (_PRIVATE if field.get("protected") else {}), media_type="text/plain" if mime == "text/javascript" else mime,
                filename=ev.served_name, content_disposition_type="inline" if inline else "attachment",
            )  # fmt: skip

        event = FileDownloadRequestEvent(e, col, rec, field, path, served)
        return run_request_hook(e.app.hooks.file_download_request, event, respond)
