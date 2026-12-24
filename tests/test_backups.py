"""Backups: what is in them, who may use them, and that the server goes on meanwhile."""

# ruff: noqa: F811 - the fixtures are imported from test_files

import errno
import json
import logging
import os
import re
import shutil
import socket
import sqlite3
import threading
import time
import zipfile
from functools import partial
from types import SimpleNamespace

import pytest

from pybase.core.backups import TEMP_DIR, Backups
from pybase.core.logs import MIN_FREE
from pybase.core.tokens import new_auth_token, new_token

from test_files import URL, docs, get, up  # noqa: F401 - docs is a fixture

BACKUPS = "/api/backups"


def make(client, su, name="a.zip"):
    r = client.post(BACKUPS, headers=su, json={"name": name})
    assert r.status_code == 204, r.text
    return name


def token(app, su):
    """A file token of the superuser."""
    from pybase.core.tokens import find_auth_record_by_token

    return new_token(find_auth_record_by_token(app, su["Authorization"]), "file")


def opened(app, name, tmp_path):
    """The backup's file names, and its data.db."""
    target = tmp_path / "opened"
    with zipfile.ZipFile(app.backups.folder / name) as z:
        assert z.testzip() is None
        z.extractall(target)
        return z.namelist(), sqlite3.connect(target / "data.db")


def during(monkeypatch, action):
    """Run ``action`` right after data.db is copied, before the files are."""
    copy = Backups._copy_database

    def patched(self, name, target):
        copy(self, name, target)
        if name == "data.db":
            action()

    monkeypatch.setattr(Backups, "_copy_database", patched)


def nothing_left(app):
    return not list((app.data_dir / TEMP_DIR).glob("*")) and app.backups.busy is None and app.backups.held is None


def test_a_backup_has_the_databases_and_the_files(client, app, su, docs, tmp_path):
    rec = up(client, ("title", "é"), ("one", ("a.txt", b"content"))).json()
    make(client, su, "first.zip")
    make(client, su, "second.zip")  # the first isn't in it
    names, db = opened(app, "second.zip", tmp_path)
    file = f"storage/{docs['id']}/{rec['id']}/{rec['one']}"
    assert sorted(names) == ["auxiliary.db", "data.db", file, f"{file}.attrs"]
    assert (tmp_path / "opened" / file).read_bytes() == b"content"
    assert db.execute("SELECT title FROM docs").fetchall() == [("é",)]
    assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    logs = sqlite3.connect(tmp_path / "opened" / "auxiliary.db")
    assert logs.execute("SELECT COUNT(*) FROM _logs WHERE message = 'POST /api/backups'").fetchone() == (1,)  # waiting ones too
    assert nothing_left(app)


def on_two_disks(monkeypatch, folder):
    """Files can't be renamed out of ``folder``, as if it were a link to another disk."""

    def refuse(real, source, target):
        if str(folder) in str(source) and str(folder) not in str(target):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real(source, target)

    for name in ("rename", "replace"):
        monkeypatch.setattr(os, name, partial(refuse, getattr(os, name)))


@pytest.mark.parametrize("two_disks", [False, True])
def test_files_deleted_meanwhile_are_still_in_the_backup(client, app, su, docs, tmp_path, monkeypatch, two_disks):
    if two_disks:
        on_two_disks(monkeypatch, app.storage.root)
    a, b, c = (up(client, ("title", t), ("one", (f"{t}.txt", t.encode()))).json() for t in ("aaa", "bbb", "ccc"))
    other = client.post("/api/collections", headers=su, json={"name": "other", "createRule": "", "fields": [{"type": "file", "name": "one"}]}).json()
    up(client, ("one", ("ddd.txt", b"ddd")), url="/api/collections/other/records")

    def change():
        assert client.delete(f"{URL}/{a['id']}").status_code == 204
        assert up(client, ("one", ("new.txt", b"new")), url=f"{URL}/{b['id']}", method="PATCH").status_code == 200
        assert client.delete("/api/collections/other", headers=su).status_code == 204
        again = up(client, ("id", a["id"]), ("one", ("again.txt", b"again"))).json()  # the same folder
        assert get(client, again, again["one"]).content == b"again"
        assert get(client, b, b["one"]).status_code == 404  # gone for everyone else

    during(monkeypatch, change)
    make(client, su)
    names, db = opened(app, "a.zip", tmp_path)
    for collection, table in ((docs, "docs"), (other, "other")):
        rows = db.execute(f"SELECT id, one FROM {table}").fetchall()
        assert len(rows) == (3 if table == "docs" else 1)
        for record_id, name in rows:
            assert f"storage/{collection['id']}/{record_id}/{name}" in names
    assert len(set(names)) == len(names)
    assert (tmp_path / "opened/storage" / docs["id"] / b["id"] / b["one"]).read_bytes() == b"bbb"
    monkeypatch.undo()
    assert nothing_left(app)
    client.delete(f"{URL}/{c['id']}")  # and deleting works as before
    assert not (app.storage.root / docs["id"] / c["id"]).exists() and not (app.storage.root / other["id"]).exists()


def test_others_read_and_save_while_a_backup_is_made(client, app, su, docs, monkeypatch):
    reached, go_on, answers = threading.Event(), threading.Event(), []
    during(monkeypatch, lambda: (reached.set(), go_on.wait(10)))
    thread = threading.Thread(target=lambda: answers.append(client.post(BACKUPS, headers=su, json={"name": "slow.zip"})))
    thread.start()
    try:
        assert reached.wait(10)
        assert up(client, ("title", "meanwhile")).status_code == 200
        assert client.get(URL).json()["totalItems"] == 1
        for r in (client.post(BACKUPS, headers=su, json={}), client.delete(f"{BACKUPS}/slow.zip", headers=su)):
            assert r.status_code == 400, r.text
        assert client.get(BACKUPS, headers=su).json() == []  # not there until it's complete
    finally:
        go_on.set()
        thread.join()
    assert answers[0].status_code == 204
    make(client, su, "next.zip")


def test_names(client, app, su):
    bad = ["a", "a.zip.txt", "A.zip", "a b.zip", "../a.zip", "a/b.zip", "é.zip", ".zip", "@auto_x.zip", "a.zip\n", "x" * 147 + ".zip"]
    for name in bad:
        r = client.post(BACKUPS, headers=su, json={"name": name})
        assert r.status_code == 400 and "name" in r.json()["data"], name
    make(client, su, "x" * 146 + ".zip")
    r = client.post(BACKUPS, headers=su, json={"name": "x" * 146 + ".zip"})
    assert r.json()["data"]["name"]["code"] == "validation_backup_name_exists"
    app.save_settings({"meta": {"appName": "Mein Café! " + "x" * 100}})
    assert client.post(BACKUPS, headers=su).status_code == 204
    assert re.fullmatch(r"pb_backup_mein_caf_x{41}_\d{14}\.zip", app.backups.list()[0]["key"])
    app.save_settings({"meta": {"appName": "日本"}})
    assert re.fullmatch(r"pb_backup_\d{14}\.zip", app.backups.new_name())


def test_list_and_delete(client, app, su):
    assert client.get(BACKUPS, headers=su).json() == []
    for name in ("b.zip", "a.zip"):
        make(client, su, name)
    (app.backups.folder / "@auto_pb_backup_x.zip").write_bytes(b"12345")  # from another compatible server
    (app.backups.folder / "notes.txt").write_text("mine")
    (app.backups.folder / "dir.zip").mkdir()
    found = client.get(BACKUPS, headers=su).json()
    assert [b["key"] for b in found] == ["@auto_pb_backup_x.zip", "a.zip", "b.zip"]
    assert found[0]["size"] == 5 and re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3}Z", found[0]["modified"])
    assert client.delete(f"{BACKUPS}/a.zip", headers=su).status_code == 204
    for key in ("a.zip", "notes.txt", "dir.zip"):
        assert client.delete(f"{BACKUPS}/{key}", headers=su).status_code == 400
    assert len(client.get(BACKUPS, headers=su).json()) == 2


def test_download_needs_a_superusers_file_token(client, app, su, user_auth):
    make(client, su)
    user = app.records("users").get("user00000000001")
    good = token(app, su)
    r = client.get(f"{BACKUPS}/a.zip", params={"token": good})
    assert r.status_code == 200 and r.content == (app.backups.folder / "a.zip").read_bytes()
    assert r.headers["content-type"] == "application/zip" and "attachment" in r.headers["content-disposition"]
    for bad in ("", "x", new_token(user, "file"), new_auth_token(user), su["Authorization"]):
        assert client.get(f"{BACKUPS}/a.zip", params={"token": bad}, headers=su).status_code == 403
    assert client.get(f"{BACKUPS}/missing.zip", params={"token": good}).status_code == 404


def test_no_key_leads_outside_the_folder(client, app, su):
    make(client, su)
    good = token(app, su)
    shutil.copy(app.backups.folder / "a.zip", app.data_dir / "outside.zip")
    for key in ("..%2foutside.zip", "%2e%2e%2foutside.zip", "..%5coutside.zip", "..%2fdata.db", "a.zip%00", "a.zip%2f..%2f..%2foutside.zip"):
        assert client.get(f"{BACKUPS}/{key}?token={good}").status_code == 404, key
        assert client.delete(f"{BACKUPS}/{key}", headers=su).status_code in (400, 404), key
    assert (app.data_dir / "outside.zip").exists() and (app.data_dir / "data.db").exists()


def test_everything_is_for_superusers_only(client, app, su, user_auth):
    make(client, su)
    for headers, status in (({}, 401), (user_auth, 403)):
        assert client.get(BACKUPS, headers=headers).status_code == status
        assert client.post(BACKUPS, headers=headers, json={"name": "x.zip"}).status_code == status
        assert client.post(f"{BACKUPS}/upload", headers=headers, files={"file": ("x.zip", b"x")}).status_code == status
        assert client.delete(f"{BACKUPS}/a.zip", headers=headers).status_code == status
    assert [b["key"] for b in app.backups.list()] == ["a.zip"]


def upload(client, su, name, content, field="file"):
    return client.post(f"{BACKUPS}/upload", headers=su, files={field: (name, content)})


def test_upload(client, app, su, monkeypatch):
    monkeypatch.setattr("pybase.apis.router.DEFAULT_MAX_BODY_SIZE", 1000)
    make(client, su)
    content = (app.backups.folder / "a.zip").read_bytes()
    assert len(content) > 1000
    assert upload(client, su, "b.zip", content).status_code == 204
    assert (app.backups.folder / "b.zip").read_bytes() == content
    for name, data, code in (
        ("b.zip", content, "validation_backup_name_exists"), ("../c.zip", content, "validation_match_invalid"),
        ("C.zip", content, "validation_match_invalid"), ("c.zip", b"not a zip", "validation_invalid_mime_type"),
    ):  # fmt: skip
        r = upload(client, su, name, data)
        assert (r.status_code, r.json()["data"]["file"]["code"]) == (400, code), name
    assert upload(client, su, "c.zip", content, field="other").status_code == 400
    assert client.post(f"{BACKUPS}/upload", headers=su | {"Content-Type": "application/zip"}, content=content[:500]).status_code == 400
    assert [b["key"] for b in app.backups.list()] == ["a.zip", "b.zip"] and nothing_left(app)


@pytest.mark.parametrize("who, status", [("guest", 401), ("owner", 403)])
def test_an_upload_is_refused_before_its_body_arrives(server, visitors, who, status):
    login = "".join(f"{k}: {v}\r\n" for k, v in visitors[who].items())
    with socket.create_connection(("127.0.0.1", server[1]), 10) as s:
        s.sendall(
            f"POST {BACKUPS}/upload HTTP/1.1\r\nHost: x\r\n{login}Content-Type: multipart/form-data; boundary=b\r\n"
            f"Content-Length: {50 << 30}\r\n\r\n--b\r\n".encode()
        )
        assert int(s.recv(1000).split()[1]) == status


@pytest.mark.parametrize("step", ["_copy_database", "_publish"])
def test_a_failed_backup_leaves_nothing_behind(client, app, su, docs, monkeypatch, step):
    up(client, ("one", ("a.txt", b"a")))

    def full(*args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Backups, step, full)
    r = client.post(BACKUPS, headers=su, json={"name": "a.zip"})
    assert r.status_code == 400 and "No space left" in r.json()["message"]
    assert app.backups.list() == [] and nothing_left(app)
    monkeypatch.undo()
    make(client, su)


def test_a_broken_log_database_does_not_stop_backups(client, app, su, tmp_path, caplog):
    app.logs.close()
    (app.data_dir / "auxiliary.db").write_bytes(b"garbage" * 1000)
    app.logs = None
    make(client, su)
    names, _ = opened(app, "a.zip", tmp_path)
    assert names == ["data.db"]
    assert any(r.levelno == logging.WARNING and "aren't in the backup" in r.message for r in caplog.records)


def test_the_server_start_removes_what_a_crash_left(app, monkeypatch):
    from pybase.apis import serve

    left = app.data_dir / TEMP_DIR / "x" / "backup.zip"
    left.parent.mkdir(parents=True)
    left.write_bytes(b"half")
    monkeypatch.setattr(serve.uvicorn, "run", lambda *a, **k: None)
    serve.serve(app, None, "127.0.0.1:0")
    assert not (app.data_dir / TEMP_DIR).exists()


def test_a_backup_of_a_busy_database_is_whole(client, app, su, docs, tmp_path):
    """Every transaction is in it completely, or not at all."""
    stop = threading.Event()

    def write():
        while not stop.is_set():
            with app.db.write():
                for _ in range(2):
                    app.records("docs").create({"title": json.dumps("x" * 500)})

    thread = threading.Thread(target=write)
    thread.start()
    try:
        time.sleep(0.3)
        make(client, su)
    finally:
        stop.set()
        thread.join()
    _, db = opened(app, "a.zip", tmp_path)
    count = db.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
    assert count and count % 2 == 0 and db.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def test_a_backup_that_could_fill_the_disk_is_refused(client, app, su, monkeypatch):
    """Else no record could be saved until it ends."""
    folder = app.storage.root / "a" / "b"
    folder.mkdir(parents=True)
    (folder / "large").write_bytes(bytes(30 << 20))
    free = MIN_FREE + (30 << 20)
    monkeypatch.setattr("shutil.disk_usage", lambda path: SimpleNamespace(free=free))
    r = client.post(BACKUPS, headers=su, json={"name": "a.zip"})
    assert r.status_code == 400 and "200 MB of them stay free" in r.json()["message"]
    assert app.backups.list() == [] and app.backups.busy is None
    free += 10 << 20
    assert client.post(BACKUPS, headers=su, json={"name": "a.zip"}).status_code == 204
