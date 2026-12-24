"""Attack suite: false addresses, secrets in settings, system collections, other sites and crashes."""

import secrets
import signal
import subprocess
import sys

import pytest
from starlette.responses import Response
from starlette.testclient import TestClient

from pybase.apis import new_asgi, new_router
from pybase.core import collection as C
from pybase.core.app import App

LIMIT = {"rateLimits": {"enabled": True, "rules": [{"label": "/api/health", "duration": 60, "maxRequests": 1}]}}


def health(client, forwarded=()):
    return client.get("/api/health", headers=[("X-Forwarded-For", v) for v in forwarded]).status_code


@pytest.mark.parametrize("forwarded", [("198.51.100.1",), ("127.0.0.1",), ("198.51.100.1", "198.51.100.2"), ("198.51.100.1, 127.0.0.1",), ("nonsense",)])
def test_without_a_trusted_proxy_a_visitor_cannot_choose_the_address(client, app, forwarded):
    app.save_settings(LIMIT)
    app.save_settings({"rateLimits": {"excludedIPs": ["127.0.0.1", "198.51.100.0/24"]}})
    assert [health(client, forwarded), health(client, forwarded)] == [200, 429]


def test_behind_a_proxy_only_what_the_proxy_added_counts(client, app):
    app.save_settings(LIMIT | {"trustedProxy": {"headers": ["X-Forwarded-For"]}})
    # the proxy appends the real address, to the last header
    assert health(client, ("203.0.113.7",)) == 200
    for forged in (("10.0.0.1, 203.0.113.7",), ("10.0.0.2", "203.0.113.7"), ("nonsense, 203.0.113.7",), ("::ffff:203.0.113.7",)):
        assert health(client, forged) == 429, forged
    assert health(client, ("nonsense",)) == 200  # falls back to the connection's address
    assert health(client, ("also nonsense",)) == 429


def test_secrets_are_not_in_answers_and_survive_saving_them_again(client, app, su):
    secret = {k: secrets.token_hex(12) for k in ("smtp", "oauth2")}
    app.save_settings({"smtp": {"password": secret["smtp"]}})
    provider = {"name": "google", "clientId": "id", "clientSecret": secret["oauth2"]}
    r = client.patch("/api/collections/users", headers=su, json={"oauth2": {"enabled": True, "providers": [provider]}})
    assert r.status_code == 200, r.text
    before = app.find_collection("users")["options"]
    token_secrets = [v["secret"] for v in before.values() if isinstance(v, dict) and "secret" in v]
    answers = [client.get(url, headers=su).text for url in ("/api/settings", "/api/collections?perPage=200", "/api/collections/users")]
    for value in [*secret.values(), *token_secrets]:
        assert all(value not in a for a in answers)
    assert client.patch("/api/settings", headers=su, json=client.get("/api/settings", headers=su).json()).status_code == 200
    assert client.patch("/api/collections/users", headers=su, json=client.get("/api/collections/users", headers=su).json()).status_code == 200
    assert app.settings["smtp"]["password"] == secret["smtp"]
    assert app.find_collection("users")["options"] == before


def test_a_stored_superuser_address_list_is_not_ignored(client, app):
    password = secrets.token_hex(8)
    app.records("_superusers").create({"email": "root@example.com", "password": password})
    with app.db.write() as tx:  # a database made elsewhere
        tx.execute("UPDATE `_params` SET `value` = json_set(`value`, '$.superuserIPs', json('[\"203.0.113.1\"]')) WHERE `id` = 'settings'")
    app.bootstrap()
    r = client.post("/api/collections/_superusers/auth-with-password", json={"identity": "root@example.com", "password": password})
    assert r.status_code == 403


SYSTEM = ["_superusers", "users", "_externalAuths", "_mfas", "_otps", "_authOrigins"]


@pytest.mark.parametrize("name", SYSTEM)
@pytest.mark.parametrize("way", ["update", "import"])
def test_what_logins_depend_on_cannot_be_removed(client, app, su, name, way):
    before = app.find_collection(name)
    fields = [f for f in before["fields"] if f.get("system")]
    if not fields or not (before["system"] or before["type"] == "auth"):
        pytest.skip("nothing of the system here")
    attempts = [{"indexes": []}] + [{"fields": [f for f in before["fields"] if f["name"] != gone["name"]]} for gone in fields]
    for change in attempts:
        if way == "update":
            client.patch(f"/api/collections/{name}", headers=su, json=change)
        else:
            body = client.get(f"/api/collections/{name}", headers=su).json() | change
            client.put("/api/collections/import", headers=su, json={"collections": [body], "deleteMissing": False})
        after = C.find(app.db.reader(), name)
        assert {f["name"] for f in fields} <= {f["name"] for f in after["fields"]}, change
        unique = lambda col: {i for i in col["indexes"] if "UNIQUE" in i.upper()}  # noqa: E731
        assert len(unique(after)) >= len(unique(before)), change


@pytest.mark.parametrize(("method", "url", "kwargs"), [
    ("GET", "/api/health", {}), ("GET", "/nope", {}), ("DELETE", "/api/health", {}), ("GET", "/api/settings", {}),
    ("POST", "/api/collections/users/records", {"content": b"{"}), ("POST", "/api/batch", {"headers": {"Content-Length": str(1 << 40)}}),
    ("OPTIONS", "/api/settings", {}),
])  # fmt: skip
def test_every_answer_has_the_headers_and_none_shares_logins(client, method, url, kwargs):
    headers = {"Origin": "https://evil.example"} | kwargs.pop("headers", {})
    r = client.request(method, url, headers=headers, **kwargs)
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "SAMEORIGIN"
    assert "access-control-allow-credentials" not in r.headers and "set-cookie" not in r.headers
    if method != "OPTIONS":
        assert r.headers["content-security-policy"] == "default-src 'none'; frame-ancestors 'none'"
        assert url == "/nope" or r.headers["cache-control"] == "no-store"


def test_a_route_of_the_app_may_allow_caching(app):
    router = new_router()

    @router.get("/api/prices")
    def prices(e):
        return Response("[]", headers={"Cache-Control": "max-age=60"})

    with TestClient(new_asgi(app, router)) as c:
        assert c.get("/api/prices").headers.get_list("cache-control") == ["max-age=60"]


CHILD = """
import os, signal, sys
from pybase.core import collection, settings
from pybase.core.app import App
from pybase.tools.filesystem import File, LocalStorage

data, point = sys.argv[1], sys.argv[2]

def die_after(owner, name, calls=1):
    real, seen = getattr(owner, name), []
    def run(*args, **kwargs):
        result = real(*args, **kwargs)
        seen.append(1)
        if len(seen) == calls:
            os.kill(os.getpid(), signal.SIGKILL)
        return result
    setattr(owner, name, run)

if point == "first-start":
    die_after(settings, "save")  # inside the transaction that stores the settings
app = App(data)
app.bootstrap()
if point == "before-commit":
    die_after(LocalStorage, "write")
    app.records("docs").create({"doc": File.from_bytes(b"x", "a.txt")})
if point == "after-commit":
    app.on_record_after_create_success()(lambda e: os.kill(os.getpid(), signal.SIGKILL))
    app.records("docs").create({"doc": File.from_bytes(b"x", "a.txt")})
if point == "import":
    die_after(collection, "_write", 2)  # the second collection
    with app.db.write() as tx:
        collection.import_all(tx, [{"name": n, "fields": [{"name": "a", "type": "text"}]} for n in ("one", "two", "three")])
"""


def crash(data_dir, point):
    result = subprocess.run([sys.executable, "-c", CHILD, str(data_dir), point], capture_output=True, text=True, timeout=60)
    assert result.returncode == -signal.SIGKILL, result.stderr


def test_killed_during_the_first_start_it_starts_again(tmp_path):
    crash(tmp_path / "data", "first-start")
    app = App(tmp_path / "data")
    app.bootstrap()
    try:
        assert app.find_collection("users") and app.settings["meta"]["appName"]
    finally:
        app.close()


@pytest.mark.parametrize(("point", "records"), [("before-commit", 0), ("after-commit", 1)])
def test_killed_during_a_save_the_record_and_its_file_go_together(tmp_path, point, records):
    app = App(tmp_path / "data")
    app.bootstrap()
    with app.db.write() as tx:
        C.import_all(tx, [{"name": "docs", "fields": [{"name": "doc", "type": "file"}]}])
    app.close()
    crash(tmp_path / "data", point)
    app.bootstrap()
    try:
        rows = app.records("docs").all()
        assert len(rows) == records
        for r in rows:  # a record never points at a file that isn't there; a leftover file is harmless
            assert (app.data_dir / "storage" / r.collection["id"] / r.id / r.get("doc")).read_bytes() == b"x"
    finally:
        app.close()


def test_killed_during_an_import_nothing_of_it_is_kept(tmp_path):
    crash(tmp_path / "data", "import")
    app = App(tmp_path / "data")
    app.bootstrap()
    try:
        names = {r[0] for r in app.db.reader().execute("SELECT name FROM sqlite_master UNION SELECT name FROM _collections")}
        assert not names & {"one", "two", "three"}
    finally:
        app.close()
