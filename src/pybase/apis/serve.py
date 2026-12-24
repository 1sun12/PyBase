"""Running the HTTP server (``apis/serve.go``)."""

from __future__ import annotations

import contextlib
import os
import signal
import sys
import threading
from typing import Any

import uvicorn
from uvicorn.protocols.http.auto import AutoHTTPProtocol

from pybase.apis import new_asgi, new_router
from pybase.apis.router import Router
from pybase.core import migrations
from pybase.core.events import AppEvent

__all__ = ["serve"]

MAX_FILES = 65536  # open files and connections, if the system allows that many


def serve(app: Any, router: Router | None = None, http: str = "127.0.0.1:8090") -> None:
    """Bootstrap ``app`` and serve it on ``http`` (host:port) until interrupted.

    One process only: realtime clients live in this process's memory.
    Restoring a backup stops the server, and starts it again in the same process.
    """
    if not http.rpartition(":")[2].isdecimal():
        raise ValueError(f"the address to listen on must be host:port, not {http!r}")
    _allow_more_files()
    app.backups.resume()
    try:
        again = _serve(app, router, http)
    except KeyboardInterrupt:
        if app.backups.on_trial:
            app.backups.try_again_later()
        raise
    except BaseException as err:
        if not app.backups.on_trial:
            raise
        with contextlib.suppress(Exception):
            app.close()
        app.backups.give_up(err)
        again = True
    if again:
        _restart()


def _allow_more_files() -> None:
    """Every connection is an open file. Most systems start a process with only 1024, but let it raise that itself."""
    try:
        import resource
    except ImportError:  # Windows
        return
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    wanted = MAX_FILES if hard == resource.RLIM_INFINITY else min(MAX_FILES, hard)
    if soft != resource.RLIM_INFINITY and soft < wanted:
        with contextlib.suppress(ValueError, OSError):
            resource.setrlimit(resource.RLIMIT_NOFILE, (wanted, hard))


def _restart() -> None:
    """Run the same command again in this process, so systemd or Docker see one that never ended."""
    sys.stdout.flush()
    sys.stderr.flush()
    os.execv(sys.executable, [sys.executable, *sys.orig_argv[1:]])


def _serve(app: Any, router: Router | None, http: str) -> bool:
    """Returns whether to start again, with other data."""
    host, _, port = http.rpartition(":")
    host = host.strip("[]") or "127.0.0.1"
    main_thread = threading.current_thread() is threading.main_thread()
    # uvicorn stops cleanly, then raises the signal again. By default SIGTERM would end the process there, before app.close()
    if main_thread and signal.getsignal(signal.SIGTERM) is signal.SIG_DFL:
        signal.signal(signal.SIGTERM, signal.default_int_handler)  # the same as Ctrl+C
    app.bootstrap()
    app.backups.clean()
    app.backups.report()
    server: uvicorn.Server | None = None
    router = router or new_router()

    class Protocol(AutoHTTPProtocol):
        def shutdown(self) -> None:  # uvicorn calls this on every connection when it stops, and then waits for them to end
            app.cron.halt()  # no new jobs while the last requests finish
            app.subscriptions.close()
            super().shutdown()  # pyright: ignore[reportAttributeAccessIssue]

    def stop() -> None:
        nonlocal server
        # uvicorn.run doesn't give its server away, but the server handles the signals while it runs
        found = getattr(signal.getsignal(signal.SIGTERM), "__self__", None)
        if not isinstance(found, uvicorn.Server):
            raise RuntimeError("the server can't be stopped")
        server = found
        server.should_exit = True

    def run(e: AppEvent) -> None:
        asgi = new_asgi(app, e.router)  # built last, so on_serve handlers can still add routes
        base = f"http://{f'[{host}]' if ':' in host else host}:{port}"
        print(f"Server started at {base}\n├─ REST API:  {base}/api/\n└─ Dashboard: {base}/_/", flush=True)
        if not app.db.reader().execute("SELECT 1 FROM `_superusers` LIMIT 1").fetchone():
            print("You can create your first superuser by running: pybase superuser upsert EMAIL PASS", flush=True)
        app.backups.keep()
        app.backups.stop_server = stop if main_thread else None
        app.cron.start()
        uvicorn.run(
            asgi,
            host=host,
            port=int(port),
            log_level="warning",
            proxy_headers=False,  # see RequestEvent.ip
            http=Protocol,
            timeout_graceful_shutdown=10,  # for requests that never finish, e.g. a stalled upload
        )

    try:
        migrations.up(app)
        app.hooks.serve.trigger(AppEvent(app, router), run)
    finally:
        app.cron.stop(interrupt=app.db.interrupt)  # before app.close(), which running jobs may still need
        app.backups.stop_server = None
        app.close()
    # after Ctrl+C or SIGTERM, it's the next start that uses the restored data
    return app.backups.swap() and not getattr(server, "_captured_signals", None)
