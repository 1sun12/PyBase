"""The `pybase` command."""

import secrets

import pytest

from pybase.cli import main
from pybase.core.app import App


def test_superuser_upsert(tmp_path, capsys):
    data = tmp_path / "pb_data"
    email, first, second = f"{secrets.token_hex(6)}@example.com", secrets.token_hex(8), secrets.token_hex(8)
    assert main(["--dir", str(data), "superuser", "upsert", email, first]) == 0
    assert main(["--dir", str(data), "superuser", "upsert", email, second]) == 0  # same email: an update
    assert f'Successfully saved superuser "{email}"!' in capsys.readouterr().out
    app = App(data)
    app.bootstrap()
    found = app.records("_superusers").all()
    app.close()
    assert len(found) == 1 and found[0].validate_password(second)


def test_superuser_upsert_errors(tmp_path, capsys):
    args = ["--dir", str(tmp_path / "pb_data"), "superuser", "upsert"]
    assert main([*args, "not-an-email", secrets.token_hex(8)]) == 1
    assert "missing or invalid email address" in capsys.readouterr().err
    assert main([*args, f"{secrets.token_hex(6)}@example.com", "short"]) == 1  # passwords need 8+ characters
    assert "failed to upsert superuser account" in capsys.readouterr().err


HOOKS_FILE = '''
from pybase import PyBase

app = PyBase()
calls = []

@app.on_bootstrap()
def booted(e):
    e.next()
    calls.append("bootstrap")

@app.on_serve()
def serving(e):
    calls.append("serve")
    e.router.get("/api/late")(lambda e: e.json(200, {"late": True}))
    e.next()

@app.router.get("/api/hello/{name}")
def hello(e):
    return e.json(200, {"hello": e.request.path_params["name"], "auth": e.auth is not None})
'''


def test_serve_loads_hooks_file(tmp_path, monkeypatch, capsys):
    import sys

    from starlette.testclient import TestClient

    import pybase.apis.serve as serve_mod

    ran = {}

    def fake_run(asgi, host, port, log_level, proxy_headers):
        ran.update(host=host, port=port)
        with TestClient(asgi) as c:
            ran["hello"] = c.get("/api/hello/ann").json()
            ran["late"] = c.get("/api/late").json()
            ran["health"] = c.get("/api/health").status_code

    monkeypatch.setattr(serve_mod.uvicorn, "run", fake_run)
    hooks = tmp_path / "hooks.py"
    hooks.write_text(HOOKS_FILE)
    data = tmp_path / "data"
    assert main(["serve", "--dir", str(data), "--app", str(hooks), "--http", "127.0.0.1:9999"]) == 0
    assert ran == {"host": "127.0.0.1", "port": 9999, "hello": {"hello": "ann", "auth": False}, "late": {"late": True}, "health": 200}
    assert sys.modules["main"].calls == ["bootstrap", "serve"]
    assert (data / "data.db").exists()  # --dir overrides the hooks file's default
    out = capsys.readouterr().out
    assert "Server started at http://127.0.0.1:9999" in out
    assert "pybase superuser upsert EMAIL PASS" in out  # no superuser yet


def test_serve_without_hooks_file(tmp_path, monkeypatch, capsys):
    import pybase.apis.serve as serve_mod

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(serve_mod.uvicorn, "run", lambda *a, **k: None)
    email = f"{secrets.token_hex(6)}@example.com"
    assert main(["superuser", "upsert", email, secrets.token_hex(8)]) == 0
    capsys.readouterr()
    assert main(["serve"]) == 0
    assert (tmp_path / "pb_data" / "data.db").exists()
    assert "superuser upsert" not in capsys.readouterr().out  # a superuser exists: no hint


@pytest.mark.xfail(strict=True, reason="0015: a missing app variable goes unnoticed")
def test_an_app_file_without_an_app_is_an_error(tmp_path, monkeypatch, capsys):
    import contextlib

    import pybase.apis.serve as serve_mod

    started = []
    monkeypatch.setattr(serve_mod.uvicorn, "run", lambda *a, **k: started.append(True))
    hooks = tmp_path / "hooks.py"
    hooks.write_text("from pybase import PyBase\n\nmy_app = PyBase()\n")
    code = None
    with contextlib.suppress(SystemExit):
        code = main(["serve", "--dir", str(tmp_path / "data"), "--app", str(hooks)])
    assert not started and code != 0
    assert "app" in capsys.readouterr().err
