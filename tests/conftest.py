"""Shared fixtures. Until M6 adds real tokens, a test-only stub maps the Authorization header to a record."""

import pytest
from starlette.testclient import TestClient

from pybase.apis import new_asgi
from pybase.core.app import App

STUB_AUTH = {
    "superuser": {"id": "su", "collectionId": "pbc_3142635823", "collectionName": "_superusers"},
    "user": {"id": "user00000000001", "collectionId": "_pb_users_auth_", "collectionName": "users"},
}


def stub_load_auth(e):
    e.auth = STUB_AUTH.get(e.request.headers.get("authorization", ""))


@pytest.fixture
def app(tmp_path):
    a = App(tmp_path / "pb_data")
    a.bootstrap()
    yield a
    a.close()


@pytest.fixture
def client(app):
    with TestClient(new_asgi(app, load_auth=stub_load_auth)) as c:
        yield c


@pytest.fixture
def su():
    return {"Authorization": "superuser"}
