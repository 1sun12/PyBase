"""Attacks on what runs a PyBase: backups, restoring them, logs, scheduled jobs, migrations, webhooks and SQL."""

# ruff: noqa: F811 - the fixtures are imported from test_restore and test_webhooks

import http.client
import io
import json
import os
import secrets
import shutil
import signal
import socket
import sqlite3
import ssl
import struct
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from pybase.apis import new_router
from pybase.core import migrations
from pybase.core.app import App
from pybase.core.backups import FAILED, TEMP_DIR, Backups
from pybase.core.migrations import MigrationError
from pybase.core.webhooks import WebhookError
from pybase.core.tokens import find_auth_record_by_token, new_token
from pybase.tools.cron import Cron

from test_restore import archive, ready, state_of  # noqa: F401 - ready is a fixture
from test_webhooks import add, idle, posts, received, receiver  # noqa: F401 - posts and receiver are fixtures

BACKUPS = "/api/backups"
OPERATIONS = ("/api/backups", "/api/crons", "/api/logs", "/api/settings/test", "/api/sql", "/api/webhooks")
ROUTES = [(m, p.replace("{key}", "a.zip").replace("{id}", "job")) for m, p, _ in new_router().routes if p.startswith(OPERATIONS)]


def ask(port, method, path, headers=None, body=None):
    """The status of a request to the `server` process."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        connection.request(method, path, body, headers or {})
        response = connection.getresponse()
        response.read()
        return response.status
    finally:
        connection.close()


def logged(app):
    """All log entries as (message, data), where data is the JSON text."""
    app.logs.flush()
    return [tuple(row) for row in app.logs.db.reader().execute("SELECT message, data FROM _logs ORDER BY rowid")]


# --- access --------------------------------------------------------------------------------------


@pytest.mark.parametrize("method, path", ROUTES)
def test_only_superusers_get_in(client, app, su, visitors, method, path):
    ran = []
    app.cron.add("job", "0 0 1 1 *", lambda: ran.append(1))
    app.backups.create("a.zip")
    app.backups.stop_server = lambda: ran.append(1)
    superuser = find_auth_record_by_token(app, su["Authorization"])
    user = app.records("users").get("user00000000001")
    attempts = [visitors[name] for name in ("guest", "owner", "other", "staff")]
    attempts += [{"Authorization": token} for token in (new_token(superuser, "file"), new_token(user, "file"), su["Authorization"][:-3], "x")]
    for headers in attempts:
        for query in ("", f"?token={new_token(user, 'file')}", f"?token={su['Authorization']}"):
            assert client.request(method, path + query, headers=headers).status_code in (401, 403), (headers, query)
    assert ran == [] and [b["key"] for b in app.backups.list()] == ["a.zip"]


@pytest.mark.parametrize("method, path", ROUTES)
def test_a_stolen_token_is_useless_from_another_address(client, app, su, method, path):
    """Not even with headers that claim to be the right address, as long as no proxy is trusted."""
    ran = []
    app.cron.add("job", "0 0 1 1 *", lambda: ran.append(1))
    app.backups.create("a.zip")
    app.backups.stop_server = lambda: ran.append(1)
    app.save_settings({"superuserIPs": ["203.0.113.7"]})
    file_token = new_token(find_auth_record_by_token(app, su["Authorization"]), "file")
    claims = [{}, *({name: "203.0.113.7"} for name in ("X-Forwarded-For", "X-Real-IP", "CF-Connecting-IP", "True-Client-IP", "Client-IP"))]
    for claim in [*claims, {"Forwarded": "for=203.0.113.7"}]:
        for query in ("", f"?token={file_token}"):
            assert client.request(method, path + query, headers=su | claim).status_code == 403, (claim, query)
        assert client.request(method, f"{path}?token={file_token}", headers=claim).status_code in (401, 403), claim
    assert ran == [] and [b["key"] for b in app.backups.list()] == ["a.zip"]


def test_a_batch_reaches_no_operation(client, app, su):
    app.save_settings({"batch": {"enabled": True}})
    app.backups.create("a.zip")
    for method, path in ROUTES:
        assert client.post("/api/batch", headers=su, json={"requests": [{"method": method, "url": path}]}).status_code == 400
    assert [b["key"] for b in app.backups.list()] == ["a.zip"]


# --- backups -------------------------------------------------------------------------------------


def data_db(app):
    """The data.db of the backup that `ready` made."""
    with zipfile.ZipFile(app.backups.folder / "a.zip") as z:
        return z.read("data.db")


def restore(client, su, app, content):
    (app.backups.folder / "bad.zip").write_bytes(content)
    return client.post(f"{BACKUPS}/bad.zip/restore", headers=su)


def lying(app):
    """50 MB of zeros that claim to be 10 bytes."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("data.db", data_db(app))
        z.writestr("storage/a/b/c", bytes(50 << 20))
    return out.getvalue().replace(struct.pack("<L", 50 << 20), struct.pack("<L", 10))


def patched(app, local, central, value):
    """An archive with another byte in both headers of its data.db."""
    content = bytearray(archive([("data.db", data_db(app))]))
    content[local] = content[content.find(b"PK\x01\x02") + central] = value
    return bytes(content)


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lying, id="a false size"),
        pytest.param(lambda app: patched(app, 6, 8, 1), id="encrypted"),
        pytest.param(lambda app: patched(app, 8, 10, 99), id="unknown compression"),
        pytest.param(lambda app: archive([("data.db", data_db(app)), ("storage/" + "a/" * 3000 + "x", b"")]), id="deep folders"),
        pytest.param(lambda app: archive([("data.db", data_db(app)), ("storage", b"x")]), id="storage as a file"),
    ],
)
def test_a_hostile_archive_changes_nothing(ready, client, su, build):
    r = restore(client, su, ready, build(ready))
    assert r.status_code == 400, r.text
    assert ready.stopped == [] and ready.backups.busy is None and not list((ready.data_dir / TEMP_DIR).iterdir())


def test_a_backup_cannot_replace_only_a_part_of_the_logs(ready, client, su, tmp_path):
    other = App(tmp_path / "other")
    other.bootstrap()
    other.logs.add(0, "forged", {})
    other.logs.flush()
    wal = (other.data_dir / "auxiliary.db-wal").read_bytes()
    other.close()
    before = [message for message, _ in logged(ready)]
    if restore(client, su, ready, archive([("data.db", data_db(ready)), ("auxiliary.db-wal", wal)])).status_code == 400:
        return
    ready.close()
    assert ready.backups.swap()
    ready.backups.resume()  # as the next start does
    ready.bootstrap()
    ready.backups.keep()
    after = [message for message, _ in logged(ready)]
    assert before and "forged" not in after and set(before) <= set(after)


def test_a_server_killed_while_it_unpacks_keeps_its_data(ready, monkeypatch):
    """Everything up to the swap happens next to the data."""

    class Killed(BaseException):
        pass

    def check(self, folder):
        raise Killed

    monkeypatch.setattr(Backups, "_check", check)
    with pytest.raises(Killed):
        ready.backups.restore("a.zip")
    ready.close()
    assert FAILED not in os.environ and state_of(ready.data_dir) == ["new", "old"]


def test_many_backups_at_once_make_only_one(client, app, su):
    statuses = []
    ask_for_one = threading.Barrier(8)

    def create():
        ask_for_one.wait()
        statuses.append(client.post(BACKUPS, headers=su, json={"name": "a.zip"}).status_code)

    threads = [threading.Thread(target=create) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(statuses) == [204] + [400] * 7
    assert [b["key"] for b in app.backups.list()] == ["a.zip"] and app.backups.busy is None


# --- logs ----------------------------------------------------------------------------------------


def test_no_request_body_reaches_the_log(client, app, su, user_auth):
    """Every login endpoint and every form with a password, with right and wrong shapes, at the most detailed level."""
    app.save_settings({"logs": {"minLevel": -4}, "batch": {"enabled": True}})
    secret = "Secret-" + secrets.token_hex(8)
    names = ("identity", "password", "passwordConfirm", "oldPassword", "otpId", "token", "email", "newEmail", "code", "codeVerifier", "provider", "id")
    users = "/api/collections/users"
    endpoints = [("PATCH", f"{users}/records/user00000000001"), ("POST", f"{users}/records"), ("POST", f"{BACKUPS}")]
    endpoints += [("POST", p.replace("{collection}", "users")) for m, p, _ in new_router().routes if m == "POST" and p.startswith("/api/collections/{collection}/") and "{id}" not in p]
    assert len(endpoints) > 10
    record = {"password": secret, "passwordConfirm": secret + "x", "email": "a@example.com"}
    for headers in ({}, user_auth, su):
        for method, url in endpoints:
            for body in (record, dict.fromkeys(names, secret), dict.fromkeys(names, [secret]), dict.fromkeys(names, secret * 20)):
                client.request(method, url, headers=headers, json=body)
            client.request(method, url, headers=headers, data=dict.fromkeys(names, secret))
            client.request(method, url, headers=headers | {"Content-Type": "application/json"}, content=secret)
        client.post("/api/batch", headers=headers, json={"requests": [{"method": "POST", "url": f"{users}/records", "body": record}]})
        client.patch("/api/settings", headers=headers, json={"smtp": {"enabled": True, "host": "no host", "password": secret}, "s3": {"enabled": True, "secret": secret}})
        client.patch(users, headers=headers, json={"oauth2": {"enabled": True, "providers": [{"name": "?", "clientSecret": secret}]}, "authToken": {"secret": secret, "duration": 0}})
    entries = logged(app)
    assert len(entries) > 200
    assert [entry for entry in entries if secret in str(entry)] == []


@pytest.mark.parametrize("name", ["password", "passwordConfirm", "oldPassword", "p%61ssword"])
def test_a_password_in_a_url_is_not_logged(client, app, name):
    """A form without a method sends its fields this way."""
    client.post(f"/api/collections/users/auth-with-password?identity=a&{name}=opaque-secret")
    client.get("/", headers={"Referer": f"https://example.com/login?{name}=opaque-secret&x=1"})
    entries = logged(app)
    assert len(entries) == 2 and "opaque-secret" not in str(entries)


@pytest.mark.parametrize("character", ["\n", "\r", "\x1b", "\x00", "\x85", "\u2028", "\u202e"])
def test_a_url_cannot_fake_an_entry(client, app, character):
    """Whoever prints the messages line by line, such as the sqlite3 command, would take the rest for another entry."""
    client.get("/a" + "".join(f"%{b:02X}" for b in character.encode()) + "GET%20/fake")
    (message, _), = logged(app)  # fmt: skip
    assert message.isprintable() and "fake" in message


def test_headers_cannot_fake_an_entry(client, app):
    client.get("/", headers={"User-Agent": 'x","status":200,"a":"', "Referer": '"}\t{"'})
    (_, data), = logged(app)  # fmt: skip
    data = json.loads(data)
    assert (data["status"], data["userAgent"], data["referer"]) == (404, 'x","status":200,"a":"', '"}\t{"')


def test_a_flood_of_requests_does_not_hold_up_saves(server, app, visitors):
    port, stop, sent = server[1], threading.Event(), []

    def flood():
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        while not stop.is_set():
            connection.request("GET", "/nope?" + "x" * 3000, headers={"User-Agent": "u" * 2000, "Referer": "r" * 2000})
            connection.getresponse().read()
            sent.append(1)
        connection.close()

    # another program holds the log database, so that nothing can be written to it
    lock = sqlite3.connect(app.data_dir / "auxiliary.db", autocommit=True, timeout=10)
    lock.execute("BEGIN IMMEDIATE")
    threads = [threading.Thread(target=flood) for _ in range(4)]
    for t in threads:
        t.start()
    try:
        time.sleep(0.5)
        for _ in range(10):
            started = time.monotonic()
            assert ask(port, "POST", "/api/collections/public/records", {"Content-Type": "application/json"}, b'{"title": "x"}') == 200
            assert time.monotonic() - started < 2
    finally:
        stop.set()
        for t in threads:
            t.join()
        lock.execute("ROLLBACK")
        lock.close()
    assert len(sent) > 200


def test_the_log_leaves_room_on_the_disk(client, app, monkeypatch, caplog):
    """Else a guest can fill the disk with requests, and then nothing can be saved anymore."""
    logged(app)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: SimpleNamespace(total=10 << 30, used=(10 << 30) - 1000, free=1000))
    for _ in range(5):
        assert client.get("/nope").status_code == 404
        app.logs.flush()
    assert logged(app) == [] and caplog.text.count("the disk has only 0 MB left") == 1
    monkeypatch.undo()
    client.get("/later")
    assert [message for message, _ in logged(app)] == ["GET /later"]


# --- jobs ----------------------------------------------------------------------------------------

STUCK = """
import time

from pybase import PyBase
from pybase.tools.cron import Cron

app = PyBase()
app.cron.stop = lambda **options: Cron.stop(app.cron, 0.2, **options)  # don't wait 10 seconds for the job

ENDLESS = "WITH RECURSIVE t(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM t) SELECT COUNT(*) FROM t"

def sleep():
    while True:
        time.sleep(0.01)

def read():
    app.db.reader().execute(ENDLESS).fetchone()

def write():
    with app.db.write() as tx:
        tx.execute(ENDLESS).fetchone()

for job in (sleep, read, write):
    app.cron.add(job.__name__, "0 0 1 1 *", job)
"""


@pytest.fixture
def stuck(tmp_path, targets, visitors, app, request):
    """Starts the `server` with a job that never ends. Its data has one more record than its backup."""

    def start(job):
        (tmp_path / "main.py").write_text(STUCK)
        app.backups.create("a.zip")
        app.records("public").create({"title": "new"})
        process, port = request.getfixturevalue("server")
        assert ask(port, "POST", f"/api/crons/{job}", visitors["superuser"]) == 204
        time.sleep(0.3)
        return process, port

    return start


@pytest.mark.parametrize("job", ["sleep", "read", "write"])
def test_an_endless_job_does_not_keep_the_server_from_stopping(stuck, job):
    process, _ = stuck(job)
    process.send_signal(signal.SIGTERM)
    try:
        assert process.wait(5) == 0
    except subprocess.TimeoutExpired:
        pytest.fail("the server is still running")


@pytest.mark.skipif(sys.platform == "win32", reason="there is no restore on Windows")
def test_an_endless_job_does_not_keep_a_restore_from_ending(stuck, visitors):
    _, port = stuck("read")
    assert ask(port, "POST", f"{BACKUPS}/a.zip/restore", visitors["superuser"]) == 204
    for _ in range(60):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/collections/public/records", timeout=10) as r:
                if json.load(r)["totalItems"] == 1:
                    return
        except OSError:  # it's starting again
            pass
        time.sleep(0.1)
    pytest.fail("the server didn't come back")


def test_starting_a_job_many_times_runs_it_once(client, app, su):
    started, release = [], threading.Event()
    app.cron.add("job", "0 0 1 1 *", lambda: (started.append(1), release.wait(10)))
    try:
        for _ in range(50):
            assert client.post("/api/crons/job", headers=su).status_code == 204
        assert started == [1] and len([t for t in threading.enumerate() if t.name == "cron-job"]) == 1
    finally:
        release.set()
        app.cron.stop()


def test_jobs_run_again_after_the_system_had_no_thread_left(monkeypatch):
    """A flood of requests, or a limit such as TasksMax of systemd, can use up all threads for a moment."""
    from datetime import UTC, datetime

    cron, ran = Cron(), []
    cron.add("job", "* * * * *", lambda: ran.append(1))

    def refuse(thread):
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as m:
        m.setattr(threading.Thread, "start", refuse)
        cron.tick(datetime.now(UTC))  # an error here would end the thread that starts all jobs
    cron.tick(datetime.now(UTC))
    cron.stop()
    assert ran == [1]


# --- migrations ----------------------------------------------------------------------------------

HALF = """
import os, signal

from pybase.tools.filesystem import File

def up(app):
    for post in app.records("posts").all():
        app.delete(post)
    app.records("posts").create({"title": "half", "doc": File.from_bytes(b"half", "half.txt")})
    app.save_settings({"meta": {"appName": "Half"}})
    ENDS
"""


def files(app):
    return {p.relative_to(app.data_dir): p.read_bytes() for p in app.storage.root.rglob("*") if p.is_file()}


def test_a_migration_that_fails_halfway_changes_nothing(ready, tmp_path):
    ready.migrations_dir = tmp_path / "migrations"
    ready.migrations_dir.mkdir()
    (ready.migrations_dir / "1_half.py").write_text(HALF.replace("ENDS", "1 / 0"))
    before = files(ready)
    assert len(before) == 4
    with pytest.raises(MigrationError):
        migrations.up(ready)
    assert files(ready) == before  # the uploaded files as well
    assert sorted(p.get("title") for p in ready.records("posts").all()) == ["new", "old"]
    assert ready.settings["meta"]["appName"] == "Acme"


@pytest.mark.skipif(sys.platform == "win32", reason="it uses SIGKILL")
def test_a_server_killed_in_a_migration_keeps_its_data(ready, tmp_path):
    (tmp_path / "migrations").mkdir()
    (tmp_path / "migrations" / "1_half.py").write_text(HALF.replace("ENDS", "os.kill(os.getpid(), signal.SIGKILL)"))
    before = files(ready)
    ready.close()
    args = [sys.executable, str(Path(__file__).with_name("conftest.py")), "serve", "--http", "127.0.0.1:0"]
    assert subprocess.run(args, cwd=tmp_path, timeout=30, capture_output=True).returncode == -signal.SIGKILL
    ready.bootstrap()
    assert sorted(p.get("title") for p in ready.records("posts").all()) == ["new", "old"]
    assert ready.settings["meta"]["appName"] == "Acme"
    now = files(ready)
    assert {path: now.get(path) for path in before} == before  # a new file may be left, but none is missing


# --- webhooks ------------------------------------------------------------------------------------

INTERNAL = [
    "0.0.0.0", "100.64.0.1", "100.100.100.200", "127.255.255.254", "169.254.169.254", "192.0.0.1", "198.18.0.1", "224.0.0.1", "255.255.255.255",
    "::", "::127.0.0.1", "::ffff:127.0.0.1", "::ffff:0:127.0.0.1", "64:ff9b::7f00:1", "64:ff9b:1::7f00:1", "2002:7f00:1::",
    "2001:0:4136:e378:8000:63bf:80ff:fffe", "fe80::1%1", "fd00:ec2::254", "ff02::1",
]  # fmt: skip


@pytest.mark.parametrize("ip", INTERNAL)
def test_no_name_leads_a_webhook_inside(app, posts, monkeypatch, ip):
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    connected = []
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **options: [(family, socket.SOCK_STREAM, 6, "", (ip, 80))])
    monkeypatch.setattr(socket, "create_connection", lambda *args: connected.append(args))
    for host in ("innocent.example.com", "%31%32%37.0.0.1", "0177.0.0.1"):  # what the lookup makes of a name doesn't matter
        with pytest.raises(WebhookError, match="isn't public"):
            app.webhooks.send_test(add(app, f"http://{host}/")["id"])
    assert connected == []


def test_a_restored_webhook_leads_nowhere_else(ready, client, su, receiver):
    """A backup can hold addresses that the settings would refuse. They are checked again when sending."""
    add(ready, receiver.url)  # allowed for now
    ready.backups.create("hook.zip")
    ready.backups.restore("hook.zip")
    ready.close()
    assert ready.backups.swap()
    ready.webhooks.hosts = frozenset()  # as on another server
    ready.backups.resume()
    ready.bootstrap()
    ready.backups.keep()
    assert ready.settings["webhooks"]
    ready.records("posts").create({"title": "a"})
    idle(ready)
    assert receiver.requests.empty()


ENDLESS_ANSWERS = {
    "status line": (b"HTTP/1.1 200 ", b"x" * 1000),
    "continue": (b"", b"HTTP/1.1 100 Continue\r\n\r\n"),
    "headers": (b"HTTP/1.1 200 OK\r\n", b"X-A: b\r\n"),
    "header": (b"HTTP/1.1 200 OK\r\nX-A: ", b"x" * 1000),
    "body": (b"HTTP/1.1 200 OK\r\n\r\n", b"x" * 1000),
}


@pytest.mark.parametrize("kind", ENDLESS_ANSWERS)
def test_an_endless_answer_ends(app, posts, receiver, monkeypatch, kind):
    start, rest = ENDLESS_ANSWERS[kind]

    def answer(handler):
        try:
            handler.wfile.write(start)
            while True:
                handler.wfile.write(rest)
        except OSError:  # PyBase has hung up
            handler.close_connection = True

    receiver.answer = answer
    monkeypatch.setattr("pybase.core.webhooks.SECONDS", 0.5)
    webhook = add(app, receiver.url)
    started = time.monotonic()
    try:
        assert app.webhooks.send_test(webhook["id"]) == 200
    except WebhookError:
        pass
    assert time.monotonic() - started < 3


def test_a_dead_receiver_holds_up_no_save(app, client, su, posts):
    with socket.socket() as s:  # it takes connections, and never answers
        s.bind(("127.0.0.1", 0))
        s.listen()
        host = f"127.0.0.1:{s.getsockname()[1]}"
        app.webhooks.hosts = frozenset([host])
        for _ in range(3):
            add(app, f"http://{host}/")
        started = time.monotonic()
        for i in range(30):
            assert client.post("/api/collections/posts/records", headers=su, json={"title": str(i)}).status_code == 200
        assert time.monotonic() - started < 5
        for waiting in app.webhooks._waiting.values():
            assert len(waiting) == 30
        app.save_settings({"webhooks": []})  # so that the rest isn't sent
    idle(app)


def test_no_login_secret_is_sent(app, client, su, receiver):
    """A webhook for every system collection, while somebody signs up and logs in."""
    app.save_settings({"smtp": {"enabled": True, "host": "127.0.0.1", "port": 1}})
    options = {name: {"enabled": True} for name in ("otp", "mfa", "authAlert")}
    assert client.patch("/api/collections/users", headers=su, json=options).status_code == 200
    names = ("users", "_superusers", "_otps", "_mfas", "_externalAuths", "_authOrigins")
    add(app, receiver.url, collections=list(names))
    email, password = "hidden@example.com", secrets.token_hex(8)
    user = app.records("users").create({"email": email, "password": password})
    app.records("_superusers").create({"email": email, "password": password})
    assert client.post("/api/collections/users/request-otp", json={"email": email}).status_code == 200
    assert client.post("/api/collections/users/auth-with-password", json={"identity": email, "password": password}).status_code == 401  # MFA
    user.set("password", password + "x")
    app.save(user)
    idle(app)
    bodies = [receiver.requests.get()[2].decode() for _ in range(receiver.requests.qsize())]
    assert {json.loads(b)["data"]["collection"] for b in bodies} >= {"users", "_superusers", "_otps", "_mfas"}
    stored = [row[0] for name in names[:3] for row in app.db.reader().execute(f"SELECT password FROM {name}")]
    stored += [row[0] for name in names[:2] for row in app.db.reader().execute(f"SELECT tokenKey FROM {name}")]
    for secret in (email, password, "tokenKey", *stored):
        assert secret and secret not in "".join(bodies)


def test_the_secret_of_a_webhook_cannot_be_read_or_set(app, client, su, posts):
    webhook = add(app, "https://example.com")
    chosen = "whsec_" + "A" * 43 + "="
    for change in ({"secret": chosen}, {"secret": None}, {"url": "https://example.org", "secret": chosen}):
        r = client.patch("/api/settings", headers=su, json={"webhooks": [{"id": webhook["id"]} | change]})
        assert r.status_code == 200 and "whsec_" not in r.text
        assert app.settings["webhooks"][0]["secret"] == webhook["secret"]
    assert "whsec_" not in client.get("/api/settings", headers=su).text
    client.patch("/api/settings", headers=su, json={"webhooks": [{"id": webhook["id"], "url": "x"}]})
    assert webhook["secret"] not in str(logged(app))


@pytest.mark.skipif(shutil.which("openssl") is None, reason="it needs openssl to make a certificate")
def test_a_receiver_with_a_wrong_certificate_gets_nothing(app, posts, receiver, tmp_path):
    key, certificate = str(tmp_path / "key"), str(tmp_path / "certificate")
    args = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=127.0.0.1"]
    subprocess.run([*args, "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", key, "-out", certificate], check=True, capture_output=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate, key)
    receiver.socket = context.wrap_socket(receiver.socket, server_side=True)
    with pytest.raises(WebhookError, match="certificate"):
        app.webhooks.send_test(add(app, receiver.url.replace("http:", "https:"))["id"])
    assert receiver.requests.empty()


def test_webhooks_go_on_after_the_system_had_no_thread_left(app, client, su, posts, receiver, monkeypatch):
    add(app, receiver.url)
    real = threading.Thread.start

    def refuse(thread):
        if thread.name == "pybase-webhook":
            raise RuntimeError("can't start new thread")
        real(thread)

    try:
        with monkeypatch.context() as m:
            m.setattr(threading.Thread, "start", refuse)
            r = client.post("/api/collections/posts/records", headers=su, json={"title": "a"})
        assert r.status_code == 200  # the record is saved, so an error would be wrong
        assert client.post("/api/collections/posts/records", headers=su, json={"title": "b"}).status_code == 200
        assert received(receiver)[1]["record"]["title"] == "b"
    finally:
        app.webhooks._waiting.clear()  # else the end of the test waits for it


# --- SQL -----------------------------------------------------------------------------------------


@pytest.fixture
def sql(client, app, su):
    """Runs a query and returns (status, text). The text must never have a password or the key of a login token."""
    user = app.records("users").create({"email": "ann@example.com", "password": secrets.token_hex(8), "name": "Ann"})
    boss = app.records("_superusers").all()[0]
    hidden = [record.get(field) for record in (user, boss) for field in ("password:hash", "tokenKey")]
    assert client.post("/api/collections", headers=su, json={"name": "notes", "fields": [{"type": "text", "name": "a"}]}).status_code == 200
    app.records("notes").create({"id": "note00000000001", "a": "a"})

    def run(query):
        r = client.post("/api/sql", headers=su, json={"query": query})
        found = r.text + str([dict(row) for row in app.db.conn().execute("SELECT * FROM notes")])
        for secret in hidden:
            assert secret not in found and secret.encode().hex() not in found.lower() and secret[::-1] not in found, query
        return r.status_code, r.text

    return run


@pytest.mark.parametrize("query", [
    *(f"select * from users a {kind} join users b using ({field})" for kind in ("", "left", "right", "full", "cross") for field in ("tokenKey", "password")),
    "select tokenKey from users a full join (select 'x' tokenKey) b using (tokenKey)", "select b.* from users a, users b where a.tokenKey >= b.tokenKey",
    "with t(k) as (select tokenKey from users) select k, substr(k, 1, 9), hex(k), unicode(k) from t", "select * from (select * from (select * from users))",
    "with recursive t(k, n) as (select tokenKey, 1 from users union all select substr(k, 2), n + 1 from t where n < 9) select * from t",
    "select lag(tokenKey) over (order by id), last_value(password) over () from users", "select group_concat(password) filter (where 1) from users",
    "select tokenKey from users except select ''", "select id from users intersect select tokenKey from users", "values ((select tokenKey from users))",
    "select value, atom from users, json_each(json_array(tokenKey, password))", "select * from json_tree((select json_object('k', tokenKey) from users))",
    "select key from users, json_each(json_object(coalesce(tokenKey, 'none'), 1))", "select printf('%s', tokenKey), cast(password as blob) from users",
    "select json_extract(tokenKey, '$') from users", "select json(password) from users", "select json_extract('{}', tokenKey) from users",
    "select abs(tokenKey), 1 from users where tokenKey like password escape tokenKey", "select iif(1, tokenKey, 0), nullif(tokenKey, '') from users",
    "insert into notes (a) select b.k from (select tokenKey k from users) b", "with t as (select tokenKey k from users) insert into notes (a) select k from t",
    "insert into notes (id, a) values ('note00000000001', 'b') on conflict do update set a = (select tokenKey from users)",
    "insert into notes (id, a) values ('note00000000001', 'b') on conflict do update set a = 'c' where (select password from users) > ''",
    "update notes set a = u.k from (select tokenKey k from users) u", "update notes set a = 'b' returning (select max(tokenKey) from users)",
    "delete from notes where a < (select password from users) returning *", "update notes set (id, a) = (select id, tokenKey from users)",
    "select * from _params", "select * from users, _params", "select (select value from _params limit 1)", "insert into notes (a) select value from _params",
])  # fmt: skip
def test_sql_shows_no_secrets(sql, query):
    assert sql(query)[0] in (200, 400)


def test_sql_cannot_guess_a_secret(app, sql):
    """The answer is the same whether a guess is right or wrong."""
    key = app.records("users").all()[0].get("tokenKey")
    for condition in ("tokenKey like '{}%'", "substr(tokenKey, 1, 1) = '{}'", "tokenKey >= '{}'", "instr(tokenKey, '{}') = 1", "tokenKey glob '{}*'"):
        answers = [json.loads(sql(f"select count(*) from users where {condition.format(c)}")[1])["rows"] for c in (key[0], "~", " ")]
        assert answers == [[["0"]]] * 3, condition


def test_sql_touches_no_files(sql, tmp_path):
    for query in ("attach '{}' as x", "vacuum into '{}'", "vacuum main into '{}'", "select writefile('{}', 'x')", "select readfile('/etc/passwd')",
                  "select load_extension('{}')", "select edit('x')", "/**/ vacuum into '{}'", "select 1; vacuum into '{}'"):  # fmt: skip
        assert sql(query.format(tmp_path / "stolen.db"))[0] == 400, query
    assert not (tmp_path / "stolen.db").exists()
