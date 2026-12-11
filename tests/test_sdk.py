"""Runs tests/sdk/smoke.mjs (the official JS SDK) against a live PyBase server."""

import os
import secrets
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from pybase.apis import new_asgi
from pybase.cli import superuser_upsert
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
    creds = {"SU_EMAIL": f"{secrets.token_hex(6)}@example.com", "SU_PASSWORD": secrets.token_hex(8)}
    superuser_upsert(app, creds["SU_EMAIL"], creds["SU_PASSWORD"])
    port = free_port()
    srv = uvicorn.Server(uvicorn.Config(new_asgi(app), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    while not srv.started:
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}", creds
    srv.should_exit = True
    thread.join(5)
    app.close()


def test_sdk_smoke(server):
    url, creds = server
    env = os.environ | creds
    result = subprocess.run(["node", "--experimental-eventsource", "smoke.mjs", url], cwd=SDK_DIR, env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "sdk smoke: ok" in result.stdout
