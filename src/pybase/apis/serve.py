"""Running the HTTP server (``apis/serve.go``)."""

from __future__ import annotations

import signal
import threading
from typing import Any

import uvicorn
from uvicorn.protocols.http.auto import AutoHTTPProtocol

from pybase.apis import new_asgi, new_router
from pybase.apis.router import Router
from pybase.core import migrations
from pybase.core.events import AppEvent

__all__ = ["serve"]


def serve(app: Any, router: Router | None = None, http: str = "127.0.0.1:8090") -> None:
    """Bootstrap ``app`` and serve it on ``http`` (host:port) until interrupted.

    One process only: realtime clients live in this process's memory.
    """
    host, _, port = http.rpartition(":")
    app.bootstrap()
    app.backups.clean()
    router = router or new_router()

    class Protocol(AutoHTTPProtocol):
        def shutdown(self) -> None:  # uvicorn calls this on every connection when it stops, and then waits for them to end
            app.cron.halt()  # no new jobs while the last requests finish
            app.subscriptions.close()
            super().shutdown()  # pyright: ignore[reportAttributeAccessIssue]

    def run(e: AppEvent) -> None:
        asgi = new_asgi(app, e.router)  # built last, so on_serve handlers can still add routes
        base = f"http://{host}:{port}"
        print(f"Server started at {base}\n├─ REST API:  {base}/api/\n└─ Dashboard: {base}/_/", flush=True)
        if not app.db.reader().execute("SELECT 1 FROM `_superusers` LIMIT 1").fetchone():
            print("You can create your first superuser by running: pybase superuser upsert EMAIL PASS", flush=True)
        app.cron.start()
        uvicorn.run(
            asgi,
            host=host or "127.0.0.1",
            port=int(port),
            log_level="warning",
            proxy_headers=False,  # see RequestEvent.ip
            http=Protocol,
            timeout_graceful_shutdown=10,  # for requests that never finish, e.g. a stalled upload
        )

    # uvicorn stops cleanly, then raises the signal again. By default SIGTERM would end the process there, before app.close()
    if threading.current_thread() is threading.main_thread() and signal.getsignal(signal.SIGTERM) is signal.SIG_DFL:
        signal.signal(signal.SIGTERM, signal.default_int_handler)  # the same as Ctrl+C
    try:
        migrations.up(app)
        app.hooks.serve.trigger(AppEvent(app, router), run)
    finally:
        app.cron.stop()  # before app.close(), which running jobs may still need
        app.close()
