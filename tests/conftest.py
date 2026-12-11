"""Shared fixtures. Accounts are made per test with random emails and passwords: the repo holds no credentials."""

import secrets

import pytest
from starlette.testclient import TestClient

from pybase.apis import new_asgi
from pybase.core.app import App
from pybase.core.tokens import new_auth_token

@pytest.fixture
def app(tmp_path):
    a = App(tmp_path / "pb_data")
    a.bootstrap()
    a.save_settings({"rateLimits": {"enabled": False}})  # tests send many requests from one address
    yield a
    a.close()


@pytest.fixture
def client(app):
    with TestClient(new_asgi(app)) as c:
        yield c


def make_auth(app, collection, **data):
    """A fresh auth record with a random email and password, and its Authorization header."""
    rec = app.records(collection).create({"email": f"{secrets.token_hex(6)}@example.com", "password": secrets.token_hex(8), **data})
    return {"Authorization": new_auth_token(rec)}


@pytest.fixture
def su(app):
    return make_auth(app, "_superusers")


@pytest.fixture
def user_auth(app):
    return make_auth(app, "users", id="user00000000001")
