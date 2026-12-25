"""The log database: what is stored, what never is, and that requests don't depend on it."""

import json
import logging
import secrets
import signal
import sqlite3
import threading
import time

import pytest

from pybase.apis.errors import ApiError
from pybase.core import logs as logs_module
from pybase.core.app import App
from pybase.core.logs import hide_tokens
from pybase.core.tokens import new_token

HEALTH = "/api/health"


def rows(path):
    conn = sqlite3.connect(path)
    try:
        found = conn.execute("SELECT id, level, message, data, created FROM _logs ORDER BY rowid").fetchall()
    finally:
        conn.close()
    return [{"id": i, "level": lv, "message": m, "data": json.loads(d), "created": c} for i, lv, m, d, c in found]


def stored(app):
    app.logs.flush()
    return rows(app.data_dir / "auxiliary.db")


def last(app):
    return stored(app)[-1]


def test_a_request_is_stored(client, app, user_auth):
    r = client.get(f"{HEALTH}?a=b%20c", headers=user_auth | {"User-Agent": "agent", "Referer": "https://example.com/page?x=1"})
    assert r.status_code == 200
    entry = last(app)
    data = entry["data"]
    assert len(entry["id"]) == 15 and entry["created"].endswith("Z") and entry["level"] == 0
    assert entry["message"] == f"GET {HEALTH}?a=b c"
    assert data.pop("execTime") > 0
    assert data == {
        "type": "request", "method": "GET", "url": f"{HEALTH}?a=b%20c", "status": 200, "auth": "users",
        "userIP": "testclient", "remoteIP": "testclient", "userAgent": "agent", "referer": "https://example.com/page?x=1",
    }  # fmt: skip


def test_failed_requests_are_stored_with_their_error(client, app, su):
    assert client.get("/nope").status_code == 404
    entry = last(app)
    assert (entry["level"], entry["data"]["status"], entry["data"]["error"]) == (8, 404, "The requested resource wasn't found.")
    assert client.post(HEALTH, headers={"Content-Length": str(1 << 40)}).status_code == 413
    assert last(app)["data"]["status"] == 413
    assert client.post("/api/collections", headers=su, json={"name": "", "type": "base"}).status_code == 400
    data = last(app)["data"]
    assert data["error"] == "Failed to create collection." and "name" in data["details"]


def test_an_error_in_a_custom_route_is_stored_twice(app):
    from starlette.testclient import TestClient

    from pybase.apis import new_asgi, new_router

    router = new_router()

    @router.get("/broken")
    def broken(e):
        raise KeyError("oops")

    @router.get("/odd")
    def odd(e):
        raise ApiError(400, "odd", {"x": float("nan"), "y": {1, 2}})

    with TestClient(new_asgi(app, router), raise_server_exceptions=False) as c:
        assert c.get("/broken").status_code == 500
        message, request = stored(app)[-2:]
        assert message["data"]["logger"] == "pybase" and "KeyError: 'oops'" in message["data"]["traceback"]
        assert request["data"]["error"] == "KeyError: 'oops'" and request["data"]["status"] == 500
        c.get("/odd")
        assert last(app)["message"] == "GET /odd"  # data that isn't JSON doesn't lose the entry


def test_a_preflight_is_not_stored(client, app):
    client.options(HEALTH, headers={"Origin": "https://example.com"})
    assert stored(app) == []


def test_ip_and_account_id_follow_the_settings(client, app, user_auth):
    app.save_settings({"logs": {"logIP": False, "logAuthId": True}, "trustedProxy": {"headers": ["X-Real-IP"]}})
    client.get(HEALTH, headers=user_auth | {"X-Real-IP": "203.0.113.9"})
    entry = last(app)
    assert entry["data"]["authId"] == "user00000000001"
    assert "203.0.113.9" not in str(entry) and "remoteIP" not in entry["data"]
    app.save_settings({"logs": {"logIP": True, "logAuthId": False}})
    client.get(HEALTH, headers=user_auth | {"X-Real-IP": "203.0.113.9"})
    data = last(app)["data"]
    assert (data["userIP"], data["remoteIP"]) == ("203.0.113.9", "testclient") and "authId" not in data


def test_tokens_never_reach_the_log(client, app, user_auth):
    user = app.records("users").get("user00000000001")
    token = new_token(user, "file")
    for url in (f"/api/files/a/b/c.txt?token={token}", f"/api/files/a/b/c.txt?x=1&%74oken={token}&y=2", f"/confirm/{token}", f"/?token={token}&n={'x' * 5000}"):
        client.get(url, headers=user_auth | {"Referer": f"https://example.com/x?token={token}"})
    client.get("/", headers={"Authorization": "Bearer opaque-secret", "Referer": f"https://example.com/{token}"})
    client.get("/api/oauth2-redirect?state=opaque-secret&code=opaque-secret")
    client.get("/?token=opaque-secret")
    logging.getLogger("pybase.test").warning("failed with %s", token)
    entries = stored(app)
    assert len(entries) == 9  # one request was redirected
    signature, login = token.split(".")[2], user_auth["Authorization"].split(".")[2]
    text = json.dumps(entries)
    assert "opaque-secret" not in text and signature not in text and login not in text
    assert entries[1]["data"]["url"] == "/api/files/a/b/c.txt?x=1&%74oken=***&y=2"


def test_hide_tokens_leaves_the_rest_alone():
    for url in ("/a?code=DE&state=open", "/a?tokens=5&token=&&b", "/eyjafjall.example.com/x", "/a?filter=(a='b'%26%26c=1)", ""):
        assert hide_tokens(url) == url


@pytest.mark.parametrize("text", ["eyJ" * 20000, "eyJa." * 12000, "eyJa." + "eyJ" * 20000, "eyJ" * 60 + "a." + "a" * 60000])
def test_a_long_text_takes_little_time(text):
    started = time.perf_counter()
    for _ in range(10):  # on the event loop
        logs_module.request_message("GET", hide_tokens(f"/{text}?a={text}"))
    assert time.perf_counter() - started < 0.1
    started = time.perf_counter()
    logs_module._row("", 0, text, {"a": text}, 1000)  # on the log thread
    assert time.perf_counter() - started < 1


def test_messages_of_the_pybase_loggers_are_stored(app):
    app.save_settings({"logs": {"minLevel": -4}})
    logger = logging.getLogger("pybase.mine")
    for level in ("debug", "info", "warning", "error", "critical"):
        getattr(logger, level)("a %s", level)
    logging.getLogger("other").error("not ours")
    app.logs.add_record(logging.LogRecord("pybase.mine", logging.WARNING, "", 0, "wrong %d", ("format",), None))
    entries = stored(app)
    assert [(e["level"], e["message"]) for e in entries] == [
        (-4, "a debug"), (0, "a info"), (4, "a warning"), (8, "a error"), (8, "a critical"), (4, "wrong %d"),
    ]  # fmt: skip
    assert entries[0]["data"] == {"type": "app", "logger": "pybase.mine"}


def test_warnings_are_still_printed(tmp_path, capfd):
    """A logger with a handler loses Python's own printing of warnings."""
    import subprocess
    import sys

    code = """if 1:
        import logging, sys
        from pybase.core.app import App
        a, b = App(sys.argv[1] + "/a"), App(sys.argv[1] + "/b")
        a.bootstrap(); b.bootstrap()
        log = logging.getLogger("pybase.x")
        log.info("quiet"); log.warning("once")
        logging.basicConfig(format="own %(message)s")
        log.warning("twice")
        a.close(); b.close()
        assert logging.getLogger("pybase").level == logging.NOTSET and not logging.getLogger("pybase").handlers
    """
    assert subprocess.run([sys.executable, "-c", code, str(tmp_path)]).returncode == 0
    assert capfd.readouterr().err.split("\n") == ["once", "own twice", ""]
    assert [e["message"] for e in rows(tmp_path / "a" / "auxiliary.db")] == ["quiet", "once", "twice"]


def test_a_level_that_the_app_set_stays(tmp_path):
    logger = logging.getLogger("pybase")
    logger.setLevel(logging.ERROR)
    try:
        app = App(tmp_path / "pb_data")
        app.bootstrap()
        logging.getLogger("pybase.x").warning("hidden")
        assert stored(app) == [] and logger.level == logging.ERROR
        app.close()
        assert logger.level == logging.ERROR
    finally:
        logger.setLevel(logging.NOTSET)


def test_min_level_and_max_days(client, app):
    app.save_settings({"logs": {"minLevel": 8}})
    client.get(HEALTH)
    logging.getLogger("pybase").warning("too low")
    client.get("/nope")
    assert [e["message"] for e in stored(app)] == ["GET /nope"]
    app.save_settings({"logs": {"minLevel": 0, "maxDays": 0}})
    client.get("/nope")
    logging.getLogger("pybase").error("nothing")
    assert stored(app) == []  # maxDays 0 also deletes what was there


@pytest.mark.parametrize("size", [0, 300, 1])
def test_max_data_size(client, app, size):
    app.save_settings({"logs": {"maxDataSize": size}})
    app.logs.add(0, "m" * 20000, {"method": "GET", "a": "é\n" * 20000, "b": {"c": "x" * 20000}, "status": 200})
    entry = last(app)
    data = entry["data"]
    assert len(entry["message"]) == 8000
    assert data.pop("__pb_truncated__") is True
    if size == 1:
        assert data == {}
        return
    assert set(data) == {"method", "a", "status"} and data["a"].startswith("é\né")
    limit = size or 16 << 10
    assert limit / 2 < len(json.dumps(data, ensure_ascii=False).encode()) <= limit


def test_the_schema_is_the_reference_servers(app):
    conn = app.logs.db.reader()
    columns = [(c["name"], c["type"], c["notnull"], c["pk"]) for c in conn.execute("PRAGMA table_info(_logs)")]
    assert columns == [("id", "TEXT", 1, 1), ("level", "INTEGER", 1, 0), ("message", "TEXT", 1, 0), ("data", "JSON", 1, 0), ("created", "TEXT", 1, 0)]
    indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = '_logs' AND sql IS NOT NULL")}
    assert indexes == {"idx_logs_level", "idx_logs_message", "idx_logs_created_hour"}
    with app.logs.db.write() as tx:
        tx.execute("INSERT INTO _logs DEFAULT VALUES")
    row = conn.execute("SELECT * FROM _logs").fetchone()
    assert len(row["id"]) == 15 and row["created"][:2] == "20" and row["data"] == "{}"


def test_a_missing_table_or_file_is_made_again(client, app):
    with app.logs.db.write() as tx:
        tx.execute("DROP TABLE _logs")
    client.get(HEALTH)
    assert len(stored(app)) == 1
    app.close()
    for file in app.data_dir.glob("auxiliary.db*"):
        file.unlink()
    app.bootstrap()  # data.db lists the migration as applied
    assert stored(app) == []


def test_requests_never_wait_for_a_locked_log_database(client, app):
    app.logs.flush()
    other = sqlite3.connect(app.data_dir / "auxiliary.db", autocommit=True)
    other.execute("BEGIN IMMEDIATE")
    try:
        started = time.monotonic()
        for _ in range(logs_module.BATCH + 50):  # enough to start the writer
            assert client.get(HEALTH).status_code == 200
        assert time.monotonic() - started < 5
    finally:
        other.execute("ROLLBACK")
        other.close()
    assert len(stored(app)) == logs_module.BATCH + 50


@pytest.mark.parametrize("broken", ["folder", "garbage"])
def test_requests_work_without_a_log_database(tmp_path, caplog, broken):
    from starlette.testclient import TestClient

    from pybase.apis import new_asgi

    app = App(tmp_path / "pb_data")
    app.data_dir.mkdir()
    file = app.data_dir / "auxiliary.db"
    if broken == "folder":
        file.mkdir()
    else:
        file.write_bytes(b"not a database" * 1000)
    app.bootstrap()
    with TestClient(new_asgi(app)) as c:
        for _ in range(3):
            assert c.get(HEALTH).status_code == 200
            app.logs.flush()
        assert len([r for r in caplog.records if "can't write the logs" in r.message]) == 1  # said once
        if broken == "folder":
            file.rmdir()
            c.get(HEALTH)
            assert len(stored(app)) == 1  # it recovers without a restart
    app.close()


def test_a_full_queue_drops_entries(app, monkeypatch, caplog):
    monkeypatch.setattr(logs_module, "MAX_WAITING", 3)
    monkeypatch.setattr(logs_module, "WAIT", 60)
    with app.logs._writing:
        for i in range(5):
            app.logs.add(0, str(i), {})
    assert [e["message"] for e in stored(app)] == ["0", "1", "2"]
    assert "2 log entries were dropped" in caplog.text


def test_entries_are_written_in_the_background_and_on_close(app, monkeypatch):
    monkeypatch.setattr(logs_module, "WAIT", 0.05)
    names = []
    write = app.logs._write
    monkeypatch.setattr(app.logs, "_write", lambda entries: (names.append(threading.current_thread().name), write(entries)))
    app.logs.add(0, "first", {})
    for _ in range(200):
        if rows(app.data_dir / "auxiliary.db"):
            break
        time.sleep(0.02)
    assert names == ["pybase-logs"]
    monkeypatch.setattr(logs_module, "WAIT", 60)
    app.logs.add(0, "second", {})
    app.close()
    assert [e["message"] for e in rows(app.data_dir / "auxiliary.db")] == ["first", "second"]


def test_stopping_the_server_writes_the_rest(server, app):
    import http.client

    process, port = server
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    connection.request("GET", "/api/last-one")
    connection.getresponse().read()
    connection.close()
    process.send_signal(signal.SIGTERM)
    assert process.wait(20) == 0
    assert rows(app.data_dir / "auxiliary.db")[-1]["message"] == "GET /api/last-one"


def test_the_log_says_which_account_a_login_was_for(client, app, su):
    url = "/api/collections/{}/auth-with-password"

    def login(name, identity, password):
        client.post(url.format(name), json={"identity": identity, "password": password})
        return last(app)["data"].get("loginId")

    for name in ("users", "_superusers"):
        email, password = f"{secrets.token_hex(6)}@example.com", secrets.token_hex(8)
        rec = app.records(name).create({"email": email, "password": password})
        assert login(name, email, "wrong-guess") == rec.id
        assert login(name, email, password) == (rec.id if name == "_superusers" else None)  # logAuthId is off
    assert login("users", "nobody@example.com", "wrong-guess") is None


def test_the_log_says_which_superuser_made_a_change(client, app, su):
    assert client.patch("/api/settings", headers=su, json={"meta": {"appName": "New"}}).status_code == 200
    assert last(app)["data"]["authId"] == app.records("_superusers").all()[0].id
