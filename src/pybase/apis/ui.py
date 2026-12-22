"""The dashboard under ``/_/``, with the pages that the default emails link to."""

from __future__ import annotations

from pathlib import Path

from starlette.responses import FileResponse, Response

from pybase.apis.errors import not_found
from pybase.apis.router import RequestEvent, Router

__all__ = ["bind_ui"]

_DIR = Path(__file__).parent.parent / "ui"
_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-cache",
}


def bind_ui(router: Router) -> None:
    files = {p.name: p for p in _DIR.iterdir() if p.is_file()}

    @router.get("/_/{path:path}")
    def page(e: RequestEvent) -> Response:
        file = files.get(e.request.path_params["path"] or "index.html")
        if file is None:
            raise not_found()
        return FileResponse(file, headers=_HEADERS)
