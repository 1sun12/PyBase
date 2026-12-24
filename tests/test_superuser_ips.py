"""The ``superuserIPs`` setting: where superusers may come from."""

import secrets

import pytest
from starlette.requests import Request

from pybase import cli
from pybase.apis.record_auth import auth_response
from pybase.apis.router import RequestEvent
from pybase.core.app import App
from pybase.core.tokens import find_auth_record_by_token, new_token
from test_realtime import Recorder

HOME, AWAY = "203.0.113.7", "198.51.100.1"
LOGIN = "/api/collections/_superusers"
REFUSED = "Superusers aren't allowed from this IP address."


def at(ip, headers=None):
    return {"X-Forwarded-For": ip} | (headers or {})


@pytest.fixture
def limited(app):
    app.save_settings({"trustedProxy": {"headers": ["X-Forwarded-For"]}, "superuserIPs": [HOME, "10.0.0.0/8", "2001:db8::/32"]})


@pytest.fixture
def root(app, su):
    return find_auth_record_by_token(app, su["Authorization"])


@pytest.mark.parametrize(("ip", "status"), [
    (HOME, 200), ("10.1.2.3", 200), ("::ffff:10.1.2.3", 200), ("2001:db8::5", 200), (AWAY, 403), ("2001:db9::5", 403), (f"{HOME}, {AWAY}", 403), ("nonsense", 403),
])  # fmt: skip
def test_a_token_works_only_from_the_list(client, su, limited, ip, status):
    assert client.get("/api/settings", headers=at(ip, su)).status_code == status


def test_every_route_checks_a_superusers_token(client, su, limited):
    for method, url in (("GET", "/api/health"), ("POST", "/api/files/token"), ("POST", "/api/realtime"), ("POST", "/api/backups/upload"),
                        ("POST", "/api/batch"), ("POST", f"{LOGIN}/auth-refresh")):  # fmt: skip
        assert client.request(method, url, headers=at(AWAY, su)).status_code == 403, url


def test_every_login_is_refused_even_with_a_wrong_password(client, app, root, limited):
    password = secrets.token_hex(8)
    root.set("password", password)
    app.save(root)
    body = {"identity": root.get("email"), "password": password}
    assert client.post(f"{LOGIN}/auth-with-password", headers=at(HOME), json=body).status_code == 200
    for sent in (body, body | {"password": "wrong"}):
        assert client.post(f"{LOGIN}/auth-with-password", headers=at(AWAY), json=sent).status_code == 403
    for route in ("request-otp", "auth-with-otp", "auth-with-oauth2", "request-password-reset", "confirm-password-reset"):
        refused = [REFUSED in client.post(f"{LOGIN}/{route}", headers=at(ip), json={}).text for ip in (HOME, AWAY)]
        assert refused == [False, True], route


def test_an_apps_own_login_route_is_refused(app, root, limited):
    scope = {"type": "http", "method": "POST", "path": "/", "query_string": b"", "headers": [(b"x-forwarded-for", AWAY.encode())]}
    with pytest.raises(Exception, match="IP address"):
        auth_response(RequestEvent(app, Request(scope), b""), root)


def test_file_tokens(client, app, su, root, limited):
    r = client.patch("/api/collections/users", headers=at(HOME, su), json={"fields": [
        *app.find_collection("users")["fields"], {"type": "file", "name": "doc", "protected": True, "maxSelect": 1},
    ]})  # fmt: skip
    assert r.status_code == 200, r.text
    r = client.post(
        "/api/collections/users/records", headers=at(HOME, su), files={"doc": ("a.txt", b"hi")},
        data={"email": "a@example.com", "password": "x" * 12, "passwordConfirm": "x" * 12},
    )  # fmt: skip
    assert r.status_code == 200, r.text
    assert client.post("/api/backups", headers=at(HOME, su), json={"name": "a.zip"}).status_code == 204
    for url in (f"/api/files/users/{r.json()['id']}/{r.json()['doc']}", "/api/backups/a.zip"):
        params = {"token": new_token(root, "file")}
        assert [client.get(url, headers=at(ip), params=params).status_code for ip in (HOME, AWAY)] == [200, 403], url


def test_others_are_not_affected(client, user_auth, limited):
    assert client.get("/api/health", headers=at(AWAY)).status_code == 200
    assert client.post("/api/files/token", headers=at(AWAY, user_auth)).status_code == 200
    r = client.post("/api/collections/users/auth-with-password", headers=at(AWAY), json={"identity": "a@example.com", "password": "wrong"})
    assert r.status_code == 400


def test_realtime_stops_for_a_superuser_elsewhere(client, app, root, limited):
    clients = [Recorder(ip) for ip in (HOME, AWAY)]
    for c in clients:
        c.auth = root
        c.subscribe("users/*")
        app.subscriptions.register(c)
    app.records("users").create({"email": "a@example.com", "password": secrets.token_hex(8)})
    assert [len(c.sent) for c in clients] == [1, 0]


def test_the_api_does_not_let_you_lock_yourself_out(client, app, su):
    app.save_settings({"trustedProxy": {"headers": ["X-Forwarded-For"]}})
    before = app.settings
    r = client.patch("/api/settings", headers=at(HOME, su), json={"superuserIPs": [AWAY], "meta": {"appName": "Changed"}})
    assert r.status_code == 400 and r.json()["data"]["superuserIPs"]["code"] == "validation_own_ip_missing" and HOME in r.text
    assert app.settings == before
    assert client.patch("/api/settings", headers=at(HOME, su), json={"superuserIPs": [HOME]}).status_code == 200
    # without the proxy's header, the address would be another one
    assert client.patch("/api/settings", headers=at(HOME, su), json={"trustedProxy": {"headers": []}}).status_code == 400
    app.bootstrap()  # nothing of what was refused is stored
    assert (app.settings["superuserIPs"], app.settings["trustedProxy"]["headers"]) == ([HOME], ["X-Forwarded-For"])
    assert client.patch("/api/settings", headers=at(HOME, su), json={"superuserIPs": []}).status_code == 200


def test_the_command_sets_and_clears_the_list(tmp_path, capsys):
    data = tmp_path / "pb_data"

    def stored():
        app = App(data)
        app.bootstrap()
        app.close()
        return app.settings["superuserIPs"]

    command = ["--dir", str(data), "superuser", "ips"]
    assert cli.main([*command, HOME, "10.0.0.0/8"]) == 0 and stored() == [HOME, "10.0.0.0/8"]
    assert cli.main([*command, "nonsense"]) == 1 and stored() == [HOME, "10.0.0.0/8"]
    assert "Invalid IP or subnet" in capsys.readouterr().err
    assert cli.main(command) == 0 and stored() == []
    assert "every address" in capsys.readouterr().out
