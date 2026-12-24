"""The details that only a superuser gets from `GET /api/health`."""

import pytest
from conftest import make_auth


def test_a_guest_and_a_user_get_no_details(client, app):
    headers = {"X-Forwarded-For": "203.0.113.9"}
    assert client.get("/api/health", headers=headers).json()["data"] == {}
    assert client.get("/api/health", headers=headers | make_auth(app, "users")).json()["data"] == {}


def test_a_superuser_gets_the_details(client, su):
    assert client.get("/api/health", headers=su).json() == {
        "message": "API is healthy.",
        "code": 200,
        "data": {"canBackup": True, "realIP": "testclient", "possibleProxyHeader": ""},
    }


def test_head_has_no_body_for_a_superuser_either(client, su):
    r = client.head("/api/health", headers=su)
    assert r.status_code == 200 and r.content == b""


def test_can_backup_is_false_while_a_backup_is_made(client, app, su):
    app.backups.busy = "pb_backup.zip"
    assert client.get("/api/health", headers=su).json()["data"]["canBackup"] is False


@pytest.mark.parametrize("header", ["CF-Connecting-IP", "Fly-Client-IP", "X-Forwarded-For"])
def test_a_common_proxy_header_is_named_without_being_trusted(client, su, header):
    data = client.get("/api/health", headers=su | {header: "203.0.113.9"}).json()["data"]
    assert data["possibleProxyHeader"] == header
    assert data["realIP"] == "testclient"


def test_a_trusted_header_comes_first_and_gives_the_real_ip(client, app, su):
    app.save_settings({"trustedProxy": {"headers": ["X-Real-IP"]}})
    data = client.get("/api/health", headers=su | {"X-Forwarded-For": "198.51.100.1", "X-Real-IP": "203.0.113.9"}).json()["data"]
    assert data == {"canBackup": True, "realIP": "203.0.113.9", "possibleProxyHeader": "X-Real-IP"}


def test_an_empty_header_does_not_count(client, su):
    assert client.get("/api/health", headers=su | {"X-Forwarded-For": ""}).json()["data"]["possibleProxyHeader"] == ""
