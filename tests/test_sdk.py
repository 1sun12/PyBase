"""Runs tests/sdk/smoke.mjs (the official JS SDK) against a live PyBase server."""

import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from pybase.apis import new_asgi
from pybase.core import collection as C
from pybase.core.app import App

SDK_DIR = Path(__file__).parent / "sdk"

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None or not (SDK_DIR / "node_modules" / "pocketbase").exists(),
    reason="needs node and `npm ci --prefix tests/sdk`",
)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def server(tmp_path):
    app = App(tmp_path / "pb_data")
    app.bootstrap()
    with app.db.write() as tx:
        notes = C.new_collection("base", "notes")
        C.bind(notes, {
            "listRule": "", "viewRule": "", "createRule": "", "updateRule": "", "deleteRule": "",
            "fields": [
                {"type": "text", "name": "title", "required": True},
                {"type": "number", "name": "rank"},
                {"type": "select", "name": "tags", "values": ["a", "b"], "maxSelect": 2},
            ],
        })  # fmt: skip
        C.save(tx, notes, auto_id=True)
        locked = C.new_collection("base", "locked")
        C.save(tx, locked, auto_id=True)
    port = free_port()
    srv = uvicorn.Server(uvicorn.Config(new_asgi(app), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    while not srv.started:
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    thread.join(5)
    app.close()


def test_sdk_smoke(server):
    result = subprocess.run(["node", "smoke.mjs", server], cwd=SDK_DIR, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "sdk smoke: ok" in result.stdout
