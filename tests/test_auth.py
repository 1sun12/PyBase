"""Auth tokens, the auth middleware and the auth routes."""

import secrets
import time

import pytest

from pybase.core.tokens import find_auth_record_by_token, new_auth_token
from pybase.tools.security import new_jwt, parse_unverified_jwt

URL = "/api/collections/users"


@pytest.fixture
def account(app):
    """A users record plus its plain password, both random."""
    email, password = f"{secrets.token_hex(6)}@example.com", secrets.token_hex(8)
    rec = app.records("users").create({"email": email, "password": password})
    return rec, email, password


def login(client, identity, password, collection="users", **extra):
    return client.post(f"/api/collections/{collection}/auth-with-password", json={"identity": identity, "password": password, **extra})


def test_token_claims_and_lookup(app, account):
    rec = account[0]
    token = new_auth_token(rec)
    claims = parse_unverified_jwt(token)
    assert {k: claims[k] for k in ("id", "type", "collectionId", "refreshable")} == {
        "id": rec.id, "type": "auth", "collectionId": "_pb_users_auth_", "refreshable": True,
    }  # fmt: skip
    assert claims["exp"] - time.time() == pytest.approx(432000, abs=5)
    assert find_auth_record_by_token(app, token).id == rec.id


@pytest.mark.parametrize("mangle", ["tamper", "expired", "wrong_type", "garbage", "rotated"])
def test_invalid_tokens_are_guests(app, account, mangle):
    rec = account[0]
    token = new_auth_token(rec)
    if mangle == "tamper":
        token = token[:-2] + ("AA" if token[-2:] != "AA" else "BB")
    elif mangle == "expired":
        token = new_jwt({"id": rec.id, "type": "auth", "collectionId": rec.collection["id"]}, "x" * 32, -10)
    elif mangle == "wrong_type":
        key = rec.get("tokenKey") + rec.collection["options"]["authToken"]["secret"]
        token = new_jwt({"id": rec.id, "type": "file", "collectionId": rec.collection["id"]}, key, 60)
    elif mangle == "garbage":
        token = "not.a.jwt"
    else:  # a password change rotates tokenKey, which kills earlier tokens
        app.records("users").update(rec.id, {"password": secrets.token_hex(8)})
    assert find_auth_record_by_token(app, token) is None


@pytest.mark.parametrize("table", ["_superusers", "_superusers` WHERE 1=1 AND ?1=?1 --"])
def test_token_cannot_supply_its_own_collection(client, app, su, table):
    """The claims are read before the signature is checked, so only plain string ids may be looked up."""
    key = secrets.token_hex(32)
    forged = {
        "id": "x", "name": table, "type": "auth", "fields": [{"id": "x", "name": "id", "type": "text"}],
        "indexes": [], "options": {"authToken": {"secret": key, "duration": 60}},
    }  # fmt: skip
    rec_id = app.records("_superusers").all()[0].id
    token = new_jwt({"id": rec_id, "type": "auth", "collectionId": forged}, key, 60)
    assert client.get("/api/collections", headers={"Authorization": token}).status_code == 401


def test_bearer_prefix_and_guest_fallback(client, app):
    su = app.records("_superusers").create({"email": f"{secrets.token_hex(6)}@example.com", "password": secrets.token_hex(8)})
    token = new_auth_token(su)
    assert client.get("/api/collections", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    assert client.get("/api/collections", headers={"Authorization": token + "x"}).status_code == 401  # guest, not an error


def test_auth_with_password(client, account):
    rec, email, password = account
    r = login(client, email, password)
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {"record", "token"}
    assert body["record"]["id"] == rec.id
    assert body["record"]["email"] == email  # always visible to its owner
    assert "password" not in body["record"] and "tokenKey" not in body["record"]
    me = client.get(f"{URL}/records/{rec.id}", headers={"Authorization": body["token"]})
    assert me.status_code == 200  # the users view rule is "id = @request.auth.id"


@pytest.mark.parametrize("case", ["bad_password", "unknown", "not_email"])
def test_auth_with_password_failures(client, account, case):
    _, email, password = account
    identity, pw = {"bad_password": (email, "x" + password), "unknown": ("no-" + email, password), "not_email": ("nope", password)}[case]
    r = login(client, identity, pw)
    assert (r.status_code, r.json()["message"]) == (400, "Failed to authenticate.")


def test_auth_with_password_validation(client):
    r = client.post(f"{URL}/auth-with-password", json={"identityField": "username"})
    assert (r.status_code, r.json()["message"]) == (400, "An error occurred while validating the submitted data.")
    assert {k: v["code"] for k, v in r.json()["data"].items()} == {
        "identity": "validation_required", "password": "validation_required", "identityField": "validation_in_invalid",
    }  # fmt: skip
    r = client.post(f"{URL}/auth-with-password", content=b"{", headers={"Content-Type": "application/json"})
    assert (r.status_code, r.json()["message"]) == (400, "An error occurred while loading the submitted data.")


@pytest.mark.xfail(strict=True, reason="0028: bcrypt refuses more than 72 bytes")
def test_a_password_over_72_bytes_works(client):
    email, password = f"{secrets.token_hex(6)}@example.com", "é" * 40
    body = {"email": email, "password": password, "passwordConfirm": password}
    assert client.post("/api/collections/users/records", json=body).status_code == 200
    assert login(client, email, password).status_code == 200
    assert login(client, email, "é" * 30).status_code == 400


def test_auth_collection_context(client, su):
    client.post("/api/collections", headers=su, json={"name": "posts"})
    r = client.get("/api/collections/posts/auth-methods")
    assert (r.status_code, r.json()["message"]) == (404, "Missing or invalid auth collection context.")
    r = client.get("/api/collections/missing/auth-methods")
    assert (r.status_code, r.json()["message"]) == (404, "Missing or invalid collection context.")


def test_auth_rule_and_disabled_password(client, su, account):
    _, email, password = account
    client.patch(URL, headers=su, json={"authRule": "verified = true"})
    r = login(client, email, password)
    assert (r.status_code, r.json()["message"]) == (403, "The request doesn't satisfy the collection requirements to authenticate.")
    client.patch(URL, headers=su, json={"passwordAuth": {"enabled": False}})
    r = login(client, email, password)
    assert (r.status_code, r.json()["message"]) == (403, "The collection is not configured to allow password authentication.")


def test_auth_refresh(client, app, account, su):
    rec = account[0]
    old = new_auth_token(rec)
    r = client.post(f"{URL}/auth-refresh", headers={"Authorization": old})
    assert r.status_code == 200
    assert r.json()["record"]["id"] == rec.id and r.json()["token"] != ""
    assert find_auth_record_by_token(app, r.json()["token"]).id == rec.id
    static = new_auth_token(rec, refreshable=False)
    assert client.post(f"{URL}/auth-refresh", headers={"Authorization": static}).json()["token"] == static
    r = client.post(f"{URL}/auth-refresh")
    assert (r.status_code, r.json()["message"]) == (401, "The request requires valid record authorization token.")
    r = client.post(f"{URL}/auth-refresh", headers=su)
    assert (r.status_code, r.json()["message"]) == (403, "The request requires auth record from _superusers collection.")


def test_auth_methods(client):
    assert client.get(f"{URL}/auth-methods").json() == {
        "password": {"enabled": True, "identityFields": ["email"]},
        "oauth2": {"enabled": False, "providers": []},
        "mfa": {"enabled": False, "duration": 0},
        "otp": {"enabled": False, "duration": 0},
        "authProviders": [],
        "usernamePassword": False,
        "emailPassword": True,
    }


def test_auth_hooks(client, app, account):
    rec, email, password = account
    seen = []

    @app.on_record_auth_with_password_request("users")
    def swap(e):
        seen.append(("password", e.identity))
        e.next()

    @app.on_record_auth_request("users")
    def stamp(e):
        seen.append(("auth", e.auth_method))
        e.next()

    assert login(client, email, password).status_code == 200
    assert seen == [("password", email), ("auth", "password")]


def test_an_unknown_token_is_refused_everywhere(client, app):
    # so clients notice at once that a session ended, e.g. after a password change on another device
    for headers in ({"Authorization": "not.a.jwt"}, {"Authorization": "Bearer not.a.jwt"}):
        assert client.get("/api/health", headers=headers).status_code == 401
        r = client.post("/api/collections/users/auth-with-password", json={"identity": "a@x.com", "password": "x" * 8}, headers=headers)
        assert (r.status_code, r.json()["message"]) == (401, "Missing or invalid authentication.")
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/health", headers={"Authorization": ""}).status_code == 200


def test_a_custom_auth_loader_still_works(app):
    from starlette.testclient import TestClient

    from pybase.apis import new_asgi

    su = app.records("_superusers").create({"email": f"{secrets.token_hex(6)}@example.com", "password": secrets.token_hex(8)})
    loader = lambda e: setattr(e, "auth", su if e.request.headers.get("authorization") == "my-own-scheme" else None)  # noqa: E731
    with TestClient(new_asgi(app, load_auth=loader)) as c:
        assert c.get("/api/collections", headers={"Authorization": "my-own-scheme"}).status_code == 200
        assert c.get("/api/collections", headers={"Authorization": "other"}).status_code == 401


def test_own_routes_outside_api_may_use_their_own_authorization(app):
    # e.g. a webhook sender that signs in with Basic auth
    from starlette.testclient import TestClient

    from pybase.apis import new_asgi

    from pybase.apis import new_router

    router = new_router()
    router.post("/webhooks/payments")(lambda e: e.json(200, {"got": e.request.headers["authorization"]}))
    with TestClient(new_asgi(app, router)) as c:
        assert c.post("/webhooks/payments", headers={"Authorization": "Basic dXNlcjpwYXNz"}).json() == {"got": "Basic dXNlcjpwYXNz"}
        assert c.get("/api/health", headers={"Authorization": "Basic dXNlcjpwYXNz"}).status_code == 401
