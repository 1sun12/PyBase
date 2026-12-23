"""Restoring a backup, mostly with a real server process that restarts itself."""

import errno
import io
import json
import os
import secrets
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile

import pytest

from pybase.cli import superuser_upsert
from pybase.core.app import App
from pybase.core.backups import FAILED, RESTORE_DIR, TEMP_DIR, BackupError
from pybase.core.tokens import new_auth_token
from pybase.tools.filesystem import File

FILES = {"type": "file", "name": "doc"}


class Server:
    """``pybase serve`` as a process of its own, with an app file."""

    def __init__(self, folder, main=""):
        self.folder, self.data = folder, folder / "pb_data"
        self.email, self.password = f"{secrets.token_hex(6)}@example.com", secrets.token_hex(8)
        (folder / "main.py").write_text("from pybase import PyBase\n\napp = PyBase()\n" + main)
        app = App(self.data)
        app.bootstrap()
        app.save_settings({"rateLimits": {"enabled": False}})
        self.token = new_auth_token(superuser_upsert(app, self.email, self.password))
        app.close()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.log = (folder / "out.txt").open("wb")
        args = [sys.executable, "-m", "pybase.cli", "serve", "--http", f"127.0.0.1:{self.port}"]
        self.process = subprocess.Popen(args, cwd=folder, stdout=self.log, stderr=self.log)
        self.wait()

    def output(self):
        return (self.folder / "out.txt").read_text()

    def starts(self):
        return self.output().count("Server started")

    def wait(self, starts=1):
        for _ in range(200):
            if self.starts() >= starts:
                try:
                    return self.ask("GET", "/api/health")
                except OSError:
                    pass
            assert self.process.poll() is None, self.output()
            time.sleep(0.05)
        pytest.fail("the server didn't start: " + self.output())

    def ask(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data, {"Authorization": self.token}, method=method)
        if data:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=30) as r:
                text = r.read()
                return r.status, (json.loads(text) if r.headers["content-type"] == "application/json" else text)
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read())

    def stop(self):
        self.process.terminate()
        code = self.process.wait(20)
        self.log.close()
        return code


@pytest.fixture
def serving(tmp_path):
    servers = []

    def start(main=""):
        servers.append(Server(tmp_path, main))
        return servers[-1]

    yield start
    for s in servers:
        s.process.kill()
        s.process.wait()
        s.log.close()


@pytest.fixture
def main_with_files():
    """An app file with a route that saves a file, so that these tests need no multipart body."""
    return """
from pybase.tools.filesystem import File

@app.router.post("/save/{text}")
def save(e):
    text = e.request.path_params["text"]
    rec = app.records("posts").create({"title": text, "doc": File.from_bytes(text.encode(), "a.txt")})
    return e.json(200, {"id": rec.id, "doc": rec.get("doc")})
"""


def posts(server):
    return sorted(p["title"] for p in server.ask("GET", "/api/collections/posts/records")[1]["items"])


def prepare(server):
    """A backup with one post, and then other data."""
    fields = [{"type": "text", "name": "title"}, FILES]
    assert server.ask("POST", "/api/collections", {"name": "posts", "viewRule": "", "fields": fields})[0] == 200
    first = server.ask("POST", "/save/first")[1]
    assert server.ask("POST", "/api/backups", {"name": "a.zip"})[0] == 204
    assert server.ask("PATCH", f"/api/collections/posts/records/{first['id']}", {"title": "changed", "doc": None})[0] == 200
    second = server.ask("POST", "/save/second")[1]
    return first, second


def nothing_left(data):
    for _ in range(100):  # the old data is deleted in the background
        if not list((data / TEMP_DIR).glob("*/old")):
            break
        time.sleep(0.05)
    return not (data / RESTORE_DIR).exists() and not list((data / TEMP_DIR).glob("*/old"))


def test_a_restore_brings_records_and_files_back(serving, main_with_files):
    server = serving(main_with_files)
    first, second = prepare(server)
    file = "/api/files/posts/{id}/{doc}".format
    assert server.ask("GET", file(**first))[0] == 404 and server.ask("GET", file(**second)) == (200, b"second")
    assert server.ask("POST", "/api/backups/a.zip/restore")[0] == 204
    server.wait(starts=2)
    assert server.process.poll() is None  # the same process
    assert posts(server) == ["first"]
    assert server.ask("GET", file(**first)) == (200, b"first") and server.ask("GET", file(**second))[0] == 404
    assert [b["key"] for b in server.ask("GET", "/api/backups")[1]] == ["a.zip"]  # the backups stay
    assert nothing_left(server.data)
    assert server.ask("POST", "/save/third")[0] == 200
    assert server.ask("POST", "/api/backups/a.zip/restore")[0] == 204  # and once more
    server.wait(starts=3)
    assert posts(server) == ["first"]
    assert server.stop() == 0


def rebuilt(source, target, change):
    """A copy of a backup with another data.db."""
    db = target.with_suffix(".db")
    with zipfile.ZipFile(source) as z, zipfile.ZipFile(target, "w") as out:
        for name in z.namelist():
            if name == "data.db":
                db.write_bytes(z.read(name))
                conn = sqlite3.connect(db, autocommit=True)
                conn.execute(change)
                conn.close()
                out.write(db, name)
                db.unlink()
            else:
                out.writestr(name, z.read(name))


@pytest.mark.parametrize("how", ["error", "exit", "killed"])
def test_the_old_data_comes_back_if_the_start_fails(serving, main_with_files, how):
    ends = {"exit": "sys.exit(4)", "killed": "os.kill(os.getpid(), 9)", "error": "pass"}[how]
    server = serving(main_with_files + f"""
import os, sys

@app.on_serve()
def picky(e):
    if app.settings["meta"]["appName"] == "Broken":
        {ends}
    e.next()
""")  # fmt: skip
    _, second = prepare(server)
    backups = server.data / "backups"
    change = {
        "error": "DELETE FROM _migrations WHERE file LIKE '1778828400%'",  # looks like an older data format
    }.get(how, "UPDATE _params SET value = json_set(value, '$.meta.appName', 'Broken')")  # see picky()
    rebuilt(backups / "a.zip", backups / "bad.zip", change)
    assert server.ask("POST", "/api/backups/bad.zip/restore")[0] == 204
    if how == "killed":  # then systemd or Docker starts it again
        assert server.process.wait(20) == -9
        args = [sys.executable, "-m", "pybase.cli", "serve", "--http", f"127.0.0.1:{server.port}"]
        server.process = subprocess.Popen(args, cwd=server.folder, stdout=server.log, stderr=server.log)
    server.wait(starts=2)
    assert posts(server) == ["changed", "second"]
    assert server.ask("GET", f"/api/files/posts/{second['id']}/{second['doc']}") == (200, b"second")
    assert nothing_left(server.data)
    assert server.stop() == 0
    conn = sqlite3.connect(server.data / "auxiliary.db")
    messages = [m for (m,) in conn.execute("SELECT message FROM _logs WHERE level = 8")]
    conn.close()
    assert any("the old data is back" in m for m in messages)


def test_a_stop_during_a_restore_is_not_ignored(serving, main_with_files):
    server = serving(main_with_files + """
import time

@app.router.get("/slow")
def slow(e):
    time.sleep(1.5)
    return e.json(200, {})
""")
    prepare(server)
    with socket.create_connection(("127.0.0.1", server.port)) as s:  # keeps the server from stopping at once
        s.sendall(b"GET /slow HTTP/1.1\r\nHost: x\r\n\r\n")
        time.sleep(0.2)
        assert server.ask("POST", "/api/backups/a.zip/restore")[0] == 204
        server.process.send_signal(signal.SIGTERM)
        assert s.recv(100).startswith(b"HTTP/1.1 200")  # open requests are finished
    assert server.process.wait(20) == 0
    app = App(server.data)
    app.backups.resume()  # as the next start does
    assert app.backups.on_trial
    app.bootstrap()
    assert [p.get("title") for p in app.records("posts").all()] == ["first"]
    app.close()


# --- the steps, without a process --------------------------------------------------------------


@pytest.fixture
def ready(app, client, su):
    """``app`` with a backup of one record, one more record since then, and a server that can stop."""
    r = client.post("/api/collections", headers=su, json={"name": "posts", "fields": [{"type": "text", "name": "title"}, FILES]})
    assert r.status_code == 200
    app.records("posts").create({"title": "old", "doc": File.from_bytes(b"old", "old.txt")})
    app.backups.create("a.zip")
    app.records("posts").create({"title": "new", "doc": File.from_bytes(b"new", "new.txt")})
    app.stopped = []
    app.backups.stop_server = lambda: app.stopped.append(True)
    return app


def state_of(data):
    """The titles, after a start on this folder."""
    app = App(data)
    app.backups.resume()
    app.bootstrap()
    try:
        records = app.records("posts").all()
        assert all(app.storage.exists(f"{r.files_path}/{r.get('doc')}") for r in records)
        assert len(list(app.storage.root.glob("*/*"))) == len(records)
        return sorted(r.get("title") for r in records)
    finally:
        app.backups.keep()
        app.close()


def test_a_cut_off_at_any_point_is_repaired(ready, monkeypatch):
    """Ends the swap after every single step, like a power cut would."""
    data = ready.data_dir
    ready.logs.close()
    ready.logs = None
    real, seen, step = os.replace, set(), 0

    class PowerCut(BaseException):
        pass

    while True:
        ready.backups.busy = None
        ready.backups.restore("a.zip")
        ready.db.close()
        left = step

        def replace(a, b):
            nonlocal left
            if left == 0:
                raise PowerCut
            left -= 1
            real(a, b)

        monkeypatch.setattr(os, "replace", replace)
        try:
            ready.backups.swap()
            complete = True
        except PowerCut:
            complete = False
        monkeypatch.setattr(os, "replace", real)
        ready.backups._pending = None
        found = tuple(state_of(data))
        os.environ.pop(FAILED, None)
        seen.add(found)
        ready.bootstrap()
        if complete:
            break
        assert found == ("new", "old"), step
        step += 1
    assert step >= 6 and seen == {("new", "old"), ("old",)}


def test_a_cut_off_while_going_back_is_repaired(ready, monkeypatch):
    data = ready.data_dir
    ready.backups.restore("a.zip")
    ready.close()
    assert ready.backups.swap()
    real, cuts = os.replace, 0

    while True:
        moved = []

        def replace(a, b, moved=moved):
            if moved:  # one step further each time
                raise KeyboardInterrupt
            moved.append(a)
            real(a, b)

        monkeypatch.setattr(os, "replace", replace)
        try:
            ready.backups.give_up(RuntimeError("test"))
            break
        except KeyboardInterrupt:
            cuts += 1
        finally:
            monkeypatch.setattr(os, "replace", real)
    os.environ.pop(FAILED)
    assert cuts >= 2 and state_of(data) == ["new", "old"]


def test_every_step_is_on_the_disk_before_the_next_one(ready, monkeypatch):
    """A power cut can lose what was written since the last sync, in any order."""
    steps, real = [], os.replace

    def replace(a, b):
        steps.append("state" if str(b).endswith("state") else "move")
        real(a, b)

    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(os, "sync", lambda: steps.append("sync"))
    ready.backups.restore("a.zip")
    ready.close()
    ready.backups.swap()
    ready.backups.give_up(RuntimeError("test"))
    os.environ.pop(FAILED)
    order = [s for i, s in enumerate(steps) if i == 0 or s != steps[i - 1]]
    swap = ["sync", "state", "move", "sync", "state", "move", "sync", "state"]
    assert order == [*swap, "sync", "state", "move", "sync"]


def test_a_failed_swap_keeps_the_data(ready, monkeypatch):
    ready.backups.restore("a.zip")
    ready.close()
    real = os.replace

    def replace(a, b):
        if str(a).endswith("new/storage"):
            raise OSError(errno.EACCES, "no")
        real(a, b)

    monkeypatch.setattr(os, "replace", replace)
    assert ready.backups.swap()  # so the server starts again
    monkeypatch.setattr(os, "replace", real)
    assert "no" in os.environ.pop(FAILED)
    assert state_of(ready.data_dir) == ["new", "old"]


def test_only_one_at_a_time(ready, client, su):
    ready.backups.restore("a.zip")
    assert ready.stopped == [True]
    for call in (lambda: ready.backups.restore("a.zip"), lambda: ready.backups.create("b.zip"), lambda: ready.backups.delete("a.zip")):
        with pytest.raises(BackupError):
            call()


def archive(entries):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, content in entries:
            z.writestr(name, content)
    return out.getvalue()


def link(name):
    entry = zipfile.ZipInfo(name)
    entry.create_system, entry.external_attr = 3, (stat.S_IFLNK | 0o777) << 16
    return entry


def test_bad_backups_are_refused(ready, client, su, tmp_path):
    folder = ready.backups.folder
    with zipfile.ZipFile(folder / "a.zip") as z:
        data = z.read("data.db")
    sqlite3.connect(tmp_path / "other.db").execute("CREATE TABLE x (y)").connection.close()
    broken = data[:8192] + b"\xff" * 20000 + data[28192:]
    good = ("data.db", data)
    bad = {
        "missing": None,
        "text": b"not a zip",
        "cut": (folder / "a.zip").read_bytes()[:-200],
        "nodata": archive([("storage/x/y/z.txt", b"")]),
        "empty": archive([("data.db", b"")]),
        "garbage": archive([("data.db", b"x" * 5000)]),
        "broken": archive([("data.db", broken)]),
        "other": archive([("data.db", (tmp_path / "other.db").read_bytes())]),
        "up": archive([good, ("storage/../../evil.txt", b"x")]),
        "absolute": archive([good, ("/tmp/evil.txt", b"x")]),
        "drive": archive([good, ("C:/evil.txt", b"x")]),
        "backslash": archive([good, ("storage\\..\\evil.txt", b"x")]),
        "link": archive([good, (link("storage/x"), b"/etc")]),
        "linkdata": archive([(link("data.db"), b"/etc/passwd")]),
        "twice": archive([good, ("storage/a", b"1"), ("storage/b", b"2")]).replace(b"storage/b", b"storage/a"),
        "conflict": archive([good, ("storage/a", b"1"), ("storage/a/b", b"2")]),
    }
    before = sorted(p for p in ready.data_dir.rglob("*") if TEMP_DIR not in p.parts and "backups" not in p.parts)
    for name, content in bad.items():
        if content is not None:
            (folder / f"{name}.zip").write_bytes(content)
        r = client.post(f"/api/backups/{name}.zip/restore", headers=su)
        assert r.status_code == 400 and r.json()["message"], name
        assert ready.backups.busy is None and not list((ready.data_dir / TEMP_DIR).glob("*")), name
    after = sorted(p for p in ready.data_dir.rglob("*") if TEMP_DIR not in p.parts and "backups" not in p.parts)
    assert ready.stopped == [] and before == after
    assert client.get("/api/collections/posts/records", headers=su).json()["totalItems"] == 2


def test_too_little_space_is_refused(ready, client, su, monkeypatch):
    monkeypatch.setattr("pybase.core.backups.shutil.disk_usage", lambda path: type("Usage", (), {"free": 1000})())
    r = client.post("/api/backups/a.zip/restore", headers=su)
    assert r.status_code == 400 and "1000 left" in r.json()["message"] and ready.stopped == []


def test_who_and_where(ready, client, su, user_auth, monkeypatch):
    url = "/api/backups/a.zip/restore"
    assert client.post(url).status_code == 401 and client.post(url, headers=user_auth).status_code == 403
    monkeypatch.setattr("pybase.core.backups.sys.platform", "win32")
    r = client.post(url, headers=su)
    assert r.status_code == 400 and "Windows" in r.json()["message"]
    monkeypatch.undo()
    ready.backups.stop_server = None
    r = client.post(url, headers=su)
    assert r.status_code == 400 and "can't restart itself" in r.json()["message"]


def test_a_backup_of_another_compatible_server(ready, tmp_path):
    """It has the -wal files, and more files that aren't ours. Its logs are missing, so the current ones stay."""
    other = App(tmp_path / "other")
    other.bootstrap()
    other.save_settings({"meta": {"appName": "From the wal"}})
    files = [(name, (other.data_dir / name).read_bytes()) for name in ("data.db", "data.db-wal")]
    assert files[1][1]
    other.close()
    (ready.backups.folder / "other.zip").write_bytes(archive([*files, ("types.d.ts", b"x"), ("backups/x.zip", b"x"), ("storage/", b"")]))
    ready.backups.restore("other.zip")
    ready.close()
    assert ready.backups.swap()
    again = App(ready.data_dir)
    again.backups.resume()
    again.bootstrap()
    again.backups.keep()
    assert again.settings["meta"]["appName"] == "From the wal"
    assert not (ready.data_dir / "types.d.ts").exists() and not (ready.data_dir / "backups" / "x.zip").exists()
    assert not again.storage.root.exists() or not list(again.storage.root.iterdir())
    assert again.logs.db.reader().execute("SELECT COUNT(*) FROM _logs WHERE message LIKE '%/api/collections'").fetchone()[0] == 1
    again.close()
