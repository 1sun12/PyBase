"""``/api/settings`` and ``/api/batch``."""

import json
import secrets
from types import SimpleNamespace

import pytest

URL = "/api/batch"


@pytest.fixture
def posts(client, su):
    client.post("/api/collections", headers=su, json={
        "name": "posts", "listRule": "", "viewRule": "", "createRule": "@request.auth.id != ''", "updateRule": "@request.auth.id != ''",
        "fields": [{"type": "text", "name": "title", "required": True}, {"type": "file", "name": "doc"}],
    })  # fmt: skip
    r = client.patch("/api/settings", headers=su, json={"batch": {"enabled": True, "maxRequests": 5}})
    assert r.status_code == 200, r.text
    return "/api/collections/posts/records"


def titles(client):
    return sorted(i["title"] for i in client.get("/api/collections/posts/records").json()["items"])


def test_settings(client, su, user_auth, app):
    assert client.get("/api/settings").status_code == 401
    assert client.get("/api/settings", headers=user_auth).status_code == 403
    body = client.get("/api/settings", headers=su).json()
    assert body["batch"] == {"enabled": False, "maxRequests": 50, "timeout": 3, "maxBodySize": 0}
    r = client.patch("/api/settings", headers=su, json={"meta": {"appName": "Mine"}, "smtp": {"password": "x" * 12}, "unknown": 1})
    assert (r.json()["meta"]["appName"], r.json()["meta"]["appURL"]) == ("Mine", "http://localhost:8090")
    assert "x" * 12 not in r.text and "x" * 12 not in client.get("/api/settings", headers=su).text
    assert app.settings["smtp"]["password"] == "x" * 12
    app.bootstrap()  # stored, not only in memory
    assert (app.settings["meta"]["appName"], app.settings["smtp"]["password"]) == ("Mine", "x" * 12)


@pytest.mark.parametrize("body, path", [
    ({"meta": {"appName": ""}}, ("meta", "appName")), ({"batch": {"enabled": True, "maxRequests": 0}}, ("batch", "maxRequests")),
    ({"meta": {"senderAddress": "nope"}}, ("meta", "senderAddress")), ({"rateLimits": {"rules": [{"label": "x y"}]}}, ("rateLimits", "rules", "0", "label")),
    ({"s3": {"enabled": True}}, ("s3", "enabled")), ({"backups": {"s3": {"enabled": True}}}, ("backups", "s3", "enabled")),
    ({"superuserIPs": ["10.0.0.0/8", "10.0.0.0/33"]}, ("superuserIPs", "1")),
])  # fmt: skip
def test_settings_validation(client, su, body, path):
    r = client.patch("/api/settings", headers=su, json=body)
    assert (r.status_code, r.json()["message"]) == (400, "An error occurred while saving the new settings.")
    data = r.json()["data"]
    for key in path:
        data = data[key]
    assert data["code"].startswith("validation_")


def test_settings_bad_shape(client, su):
    r = client.patch("/api/settings", headers=su, json={"batch": {"enabled": "yes"}})
    assert (r.status_code, r.json()["message"]) == (400, "An error occurred while loading the submitted data.")


def test_batch_is_off_by_default(client, su):
    r = client.post(URL, headers=su, json={"requests": []})
    assert (r.status_code, r.json()["message"]) == (403, "Batch requests are not allowed.")


def test_batch(client, posts, user_auth):
    first = client.post(posts, headers=user_auth, json={"title": "old"}).json()
    r = client.post(URL, headers=user_auth, json={"requests": [
        {"method": "POST", "url": posts + "?fields=title", "body": {"title": "a"}},
        {"method": "patch", "url": f"{posts}/{first['id']}", "body": {"title": "new"}},
        {"method": "PUT", "url": posts, "body": {"id": first["id"], "title": "upserted"}},
        {"method": "PUT", "url": posts, "body": {"id": "newrecord000001", "title": "created"}},
    ]})  # fmt: skip
    assert r.status_code == 200, r.text
    assert [(i["status"], i["body"].get("title")) for i in r.json()] == [(200, "a"), (200, "new"), (200, "upserted"), (200, "created")]
    assert r.json()[0]["body"] == {"title": "a"}
    assert titles(client) == ["a", "created", "upserted"]


def test_batch_rolls_back_everything(client, app, posts, user_auth):
    events = []

    @app.on_record_after_create_success("posts")
    def seen(e):
        events.append(e.record.get("title"))
        e.next()

    items = [{"method": "POST", "url": posts, "body": {"title": t}} for t in ("a", "")]
    data = {"@jsonPayload": (None, json.dumps({"requests": items})), "requests.0.doc": ("a.txt", b"x"), "requests[0].doc": ("b.txt", b"y")}
    r = client.post(URL, headers=user_auth, files=data)
    assert (r.status_code, r.json()["message"]) == (400, "Batch transaction failed.")
    failed = r.json()["data"]["requests"]
    assert list(failed) == ["1"] and failed["1"]["code"] == "batch_request_failed"
    assert failed["1"]["response"]["data"]["title"]["code"] == "validation_required"
    assert titles(client) == [] and events == []
    assert not [p for p in app.storage.root.rglob("*") if p.is_file()]


def test_batch_uses_the_callers_login_and_rules(client, su, posts, user_auth):
    item = {"method": "POST", "url": posts, "body": {"title": "a"}, "headers": su}
    r = client.post(URL, json={"requests": [item]})  # a guest can't borrow a login through an item's headers
    assert r.json()["data"]["requests"]["0"]["response"]["status"] == 400
    client.patch("/api/collections/posts", headers=su, json={"deleteRule": None, "createRule": "@request.context = 'batch' && @request.headers.x_a = 'b'"})
    assert client.post(posts, headers=user_auth, json={"title": "a"}).status_code == 400
    r = client.post(URL, headers=user_auth, json={"requests": [item | {"headers": {"X-A": "b"}}]})
    assert r.status_code == 200, r.text
    r = client.post(URL, headers=user_auth, json={"requests": [{"method": "DELETE", "url": f"{posts}/{r.json()[0]['body']['id']}"}]})
    assert r.json()["data"]["requests"]["0"]["response"]["status"] == 403


@pytest.mark.parametrize("method, url", [
    ("GET", "/api/collections/posts/records"), ("DELETE", "/api/collections/posts"), ("POST", "/api/collections"), ("PATCH", "/api/settings"),
    ("DELETE", "/api/collections/posts/truncate"), ("POST", "/api/collections/users/auth-with-password"), ("DELETE", "/api/collections/posts/records"),
    ("POST", "/api/collections/posts/records/abc"), ("POST", "/api/batch"), ("", ""),
])  # fmt: skip
def test_batch_only_runs_record_writes(client, su, posts, method, url):
    r = client.post(URL, headers=su, json={"requests": [{"method": method, "url": url}]})
    assert (r.status_code, r.json()["data"]["requests"]["0"]["response"]["status"]) == (400, 400)


def test_batch_limits(client, su, posts):
    item = {"method": "POST", "url": posts, "body": {"title": "a"}}
    r = client.post(URL, headers=su, json={"requests": [item] * 6})
    assert (r.status_code, r.json()["data"]["requests"]["code"]) == (400, "validation_length_too_long")
    assert client.post(URL, headers=su, json={"requests": []}).json()["data"]["requests"]["code"] == "validation_required"
    for bad in ({"requests": "x"}, {"requests": ["x"]}, {"requests": [{"method": 1, "url": posts}]}, {"requests": [{"method": "POST", "url": posts, "body": [1]}]}):
        assert client.post(URL, headers=su, json=bad).json()["message"] == "Failed to read the submitted batch data."


def test_batch_timeout(client, app, su, posts, monkeypatch):
    from pybase.apis import batch

    clock = iter(range(0, 100, 2))  # two seconds pass between the checks
    monkeypatch.setattr(batch, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    r = client.post(URL, headers=su, json={"requests": [{"method": "POST", "url": posts, "body": {"title": "a"}}] * 3})
    assert (r.status_code, r.json()["message"]) == (400, "Batch transaction failed.")
    assert titles(client) == []


def test_batch_timeout_stops_a_slow_request(client, app, su, posts):
    import time

    @app.on_record_create("posts")
    def slow(e):  # a slow query, like a heavy rule, runs until the batch's time is up
        e.app.db.conn().execute("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 3e7) SELECT count(*) FROM c")
        return e.next()

    client.patch("/api/settings", headers=su, json={"batch": {"enabled": True, "maxRequests": 5, "timeout": 1}})
    start = time.monotonic()
    r = client.post(URL, headers=su, json={"requests": [{"method": "POST", "url": posts, "body": {"title": "a"}}]})
    assert (r.status_code, r.json()["message"]) == (400, "Batch transaction failed.")
    assert time.monotonic() - start < 3
    assert titles(client) == []


def test_a_timed_out_batch_writes_nothing_even_if_a_hook_ignores_the_error(client, app, su, posts):
    import sqlite3

    @app.on_record_create("posts")
    def hook(e):
        if e.record.get("title") == "b":
            try:  # a slow side write, interrupted at the timeout: SQLite rolls back the whole transaction
                with e.app.db.write() as tx:
                    tx.execute("CREATE TEMP TABLE IF NOT EXISTS junk(x)")
                    tx.execute("INSERT INTO junk WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 3e7) SELECT x FROM c")
            except sqlite3.Error:
                pass
        return e.next()

    client.patch("/api/settings", headers=su, json={"batch": {"enabled": True, "maxRequests": 5, "timeout": 1}})
    r = client.post(URL, headers=su, json={"requests": [{"method": "POST", "url": posts, "body": {"title": t}} for t in "ab"]})
    assert (r.status_code, r.json()["message"]) == (400, "Batch transaction failed.")
    assert titles(client) == []


def test_a_hook_that_ignores_the_timeout_cannot_write_raw_sql_either(client, app, su, posts):
    import sqlite3

    with app.db.write() as tx:
        tx.execute("CREATE TABLE side (x)")

    @app.on_record_create("posts")
    def hook(e):
        tx = e.app.db.conn()
        try:
            tx.execute("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 3e7) INSERT INTO side SELECT x FROM c WHERE x < 0")
        except sqlite3.Error:
            pass
        try:  # the transaction is gone: this would be saved on its own
            tx.execute("INSERT INTO side VALUES (1)")
        except sqlite3.Error:
            pass
        return e.next()

    client.patch("/api/settings", headers=su, json={"batch": {"enabled": True, "maxRequests": 5, "timeout": 1}})
    r = client.post(URL, headers=su, json={"requests": [{"method": "POST", "url": posts, "body": {"title": "a"}}]})
    assert r.status_code == 400
    assert app.db.reader().execute("SELECT count(*) FROM side").fetchone()[0] == 0
    assert titles(client) == []


def test_delete_and_recreate_the_same_id_keeps_the_new_files(client, posts, su, app):
    old = client.post(posts, headers=su, data={"title": "old"}, files={"doc": ("a.txt", b"old")}).json()
    payload = {"requests": [
        {"method": "DELETE", "url": f"{posts}/{old['id']}"},
        {"method": "POST", "url": posts, "body": {"id": old["id"], "title": "new"}},
    ]}  # fmt: skip
    r = client.post(URL, headers=su, data={"@jsonPayload": json.dumps(payload)}, files={"requests.1.doc": ("b.txt", b"new")})
    assert r.status_code == 200, r.text
    new = r.json()[1]["body"]
    assert client.get(f"/api/files/posts/{new['id']}/{new['doc']}").content == b"new"
    assert client.get(f"/api/files/posts/{old['id']}/{old['doc']}").status_code == 404


def test_recreating_an_account_keeps_the_new_files(client, posts, su, app):
    users = "/api/collections/users/records"
    login = {"email": "a@example.com", "password": secrets.token_hex(8)}
    login["passwordConfirm"] = login["password"]
    old = client.post(users, headers=su, json=login).json()
    payload = {"requests": [
        {"method": "DELETE", "url": f"{users}/{old['id']}"},
        {"method": "POST", "url": users, "body": {"id": old["id"], **login}},
    ]}  # fmt: skip
    r = client.post(URL, headers=su, data={"@jsonPayload": json.dumps(payload)}, files={"requests.1.avatar": ("b.png", b"\x89PNG\r\n\x1a\n")})
    assert r.status_code == 200, r.text
    new = r.json()[1]["body"]
    assert client.get(f"/api/files/users/{new['id']}/{new['avatar']}").status_code == 200


def test_a_batch_cannot_fake_the_clients_address(client, app, posts, su):
    limit = {"label": "*:create", "audience": "", "duration": 60, "maxRequests": 3}
    app.save_settings({"trustedProxy": {"headers": ["X-Forwarded-For"]}, "rateLimits": {"enabled": True, "rules": [limit]}})
    client.patch("/api/collections/posts", headers=su, json={"createRule": ""})
    items = [{"method": "POST", "url": posts, "body": {"title": "x"}, "headers": {"x-forwarded-For": f"198.51.100.{i}"}} for i in range(4)]
    r = client.post(URL, headers={"X-Forwarded-For": "203.0.113.9"}, json={"requests": items})
    assert r.status_code == 400, r.text
    assert r.json()["data"]["requests"]["3"]["response"]["status"] == 429
