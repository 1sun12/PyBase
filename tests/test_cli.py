"""The `pybase` command."""

import secrets

import pytest

from pybase.apis.serve import serve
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


def test_superusers_cannot_have_a_common_password(tmp_path, capsys, app):
    for password in ("password", "Password123"):
        assert main(["--dir", str(tmp_path / "new"), "superuser", "upsert", "admin@example.com", password]) == 1
        assert "most common passwords" in capsys.readouterr().err
    app.records("users").create({"email": "user@example.com", "password": "password"})  # other accounts choose for themselves


def test_superuser_upsert_errors(tmp_path, capsys):
    args = ["--dir", str(tmp_path / "pb_data"), "superuser", "upsert"]
    assert main([*args, "not-an-email", secrets.token_hex(8)]) == 1
    assert "missing or invalid email address" in capsys.readouterr().err
    assert main([*args, f"{secrets.token_hex(6)}@example.com", "short"]) == 1  # passwords need 8+ characters
    assert "failed to upsert superuser account" in capsys.readouterr().err


def test_the_app_file_can_import_its_neighbours(tmp_path, monkeypatch):
    import sys

    from pybase.cli import load_app

    monkeypatch.setattr(sys, "path", list(sys.path))
    (tmp_path / "pybase_test_neighbour.py").write_text("NAME = 'x'")
    (tmp_path / "main.py").write_text("import pybase_test_neighbour\nfrom pybase import PyBase\n\napp = PyBase()\n")
    try:
        load_app(str(tmp_path / "main.py"), None)
    finally:
        sys.modules.pop("pybase_test_neighbour", None)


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

    def fake_run(asgi, host, port, **_):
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
    assert "Server started at http://127.0.0.1:9999" in out and "http://127.0.0.1:9999/_/" in out
    assert "pybase superuser upsert EMAIL PASS" in out  # no superuser yet


def test_superuser_uses_the_data_folder_of_the_app_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "main.py").write_text('from pybase import PyBase\n\napp = PyBase("my_data")\n')
    assert main(["superuser", "upsert", f"{secrets.token_hex(6)}@example.com", secrets.token_hex(8)]) == 0
    assert (tmp_path / "my_data" / "data.db").exists() and not (tmp_path / "pb_data").exists()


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


def test_an_error_in_the_app_file_keeps_its_traceback(tmp_path, monkeypatch):
    import pybase.apis.serve as serve_mod

    monkeypatch.setattr(serve_mod.uvicorn, "run", lambda *a, **k: None)
    hooks = tmp_path / "hooks.py"
    hooks.write_text('TIMEOUT = int("ten")\n')
    with pytest.raises(ValueError, match="invalid literal"):
        main(["serve", "--dir", str(tmp_path / "data"), "--app", str(hooks)])
    with pytest.raises(ValueError, match="invalid literal"):
        main(["superuser", "otp", "nobody@example.com", "--dir", str(tmp_path / "data"), "--app", str(hooks)])


SLOW_MAIL = """
import time
from types import SimpleNamespace

from pybase import PyBase

app = PyBase()

def note(line):
    with open("log.txt", "a") as f:
        f.write(line + "\\n")

def send(app, record):
    time.sleep(1)
    note("sent")

@app.on_serve()
def queue(e):
    for i in range(12):  # four are sent at a time
        app.send_in_background("test", SimpleNamespace(id=str(i), collection={"id": "x"}), send)
    e.next()

close = app.close
app.close = lambda: (close(), note("closed"))
"""


def test_sigterm_sends_the_waiting_emails(tmp_path):
    import socket
    import subprocess
    import sys
    import time

    (tmp_path / "main.py").write_text(SLOW_MAIL)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = subprocess.Popen([sys.executable, "-m", "pybase.cli", "serve", "--http", f"127.0.0.1:{port}"], cwd=tmp_path)
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), 1).close()
                break
            except OSError:
                time.sleep(0.1)
        server.terminate()
        assert server.wait(20) == 0
    finally:
        server.kill()
        server.wait()
    assert (tmp_path / "log.txt").read_text().split() == ["sent"] * 12 + ["closed"]


@pytest.mark.parametrize("http, host, url", [
    ("[::1]:8090", "::1", "http://[::1]:8090"), (":8090", "127.0.0.1", "http://127.0.0.1:8090"), ("8090", "127.0.0.1", "http://127.0.0.1:8090"),
    ("0.0.0.0:80", "0.0.0.0", "http://0.0.0.0:80"),
])  # fmt: skip
def test_the_address_to_listen_on(tmp_path, monkeypatch, capsys, http, host, url):
    used = {}
    monkeypatch.setattr("uvicorn.run", lambda asgi, **options: used.update(options))
    serve(App(tmp_path / "pb_data", tmp_path / "migrations"), http=http)
    assert used["host"] == host and used["port"] == int(url.rpartition(":")[2])
    assert f"Server started at {url}\n" in capsys.readouterr().out


def test_an_address_without_a_port_is_refused_before_the_start(tmp_path):
    with pytest.raises(ValueError, match="host:port, not 'localhost'"):
        serve(App(tmp_path / "pb_data"), http="localhost")
    assert not (tmp_path / "pb_data").exists()
