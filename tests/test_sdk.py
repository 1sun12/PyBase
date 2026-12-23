"""Runs tests/sdk/smoke.mjs (the official JS SDK) against a live PyBase server."""

import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from pybase.cli import superuser_upsert
from pybase.core.app import App

SDK_DIR = Path(__file__).parent / "sdk"

# Skipped locally without Node or the SDK. CI sets PYBASE_REQUIRE_SDK=1 so a broken Node setup fails loudly.
_MISSING = shutil.which("node") is None or not (SDK_DIR / "node_modules" / "pocketbase").exists()
if _MISSING and os.environ.get("PYBASE_REQUIRE_SDK"):
    raise RuntimeError("PYBASE_REQUIRE_SDK is set but node or tests/sdk/node_modules is missing")
pytestmark = pytest.mark.skipif(_MISSING, reason="needs node and `npm ci --prefix tests/sdk`")


def test_node_supports_realtime():
    """The SDK's realtime needs a global EventSource: Node 22.3+ with --experimental-eventsource."""
    out = subprocess.run(
        ["node", "--experimental-eventsource", "-p", "[process.versions.node, typeof EventSource].join(' ')"],
        capture_output=True, text=True, timeout=30,
    )  # fmt: skip
    version, kind = out.stdout.split()
    assert tuple(map(int, version.split(".")[:2])) >= (22, 3), version
    assert kind == "function"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def server(tmp_path):
    """`pybase serve` as its own process, because restoring a backup restarts it."""
    app = App(tmp_path / "pb_data")
    app.bootstrap()
    app.save_settings({"rateLimits": {"enabled": False}})
    creds = {"SU_EMAIL": f"{secrets.token_hex(6)}@example.com", "SU_PASSWORD": secrets.token_hex(8)}
    superuser_upsert(app, creds["SU_EMAIL"], creds["SU_PASSWORD"])
    app.close()
    (tmp_path / "main.py").write_text('from pybase import PyBase\n\napp = PyBase()\napp.cron.add("sdk_smoke", "@yearly", lambda: None)\n')
    port = free_port()
    process = subprocess.Popen([sys.executable, "-m", "pybase.cli", "serve", "--http", f"127.0.0.1:{port}"], cwd=tmp_path)
    try:
        for _ in range(200):
            try:
                socket.create_connection(("127.0.0.1", port), 1).close()
                break
            except OSError:
                time.sleep(0.05)
        yield f"http://127.0.0.1:{port}", creds
    finally:
        process.terminate()
        process.wait(20)


def test_sdk_smoke(server):
    url, creds = server
    env = os.environ | creds
    result = subprocess.run(["node", "--experimental-eventsource", "smoke.mjs", url], cwd=SDK_DIR, env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "sdk smoke: ok" in result.stdout
