"""Realtime: the SSE connect, the subscription request, broadcasts and auth sync."""

import json
import secrets
from urllib.parse import quote

import pytest

from pybase.tools.subscriptions import Client


class Recorder(Client):
    """A client that records what it is sent instead of streaming it."""

    def __init__(self, ip=""):
        super().__init__(ip)
        self.sent = []

    def send(self, name, data):
        self.sent.append((name, json.loads(data)))


@pytest.fixture
def posts(client, su):
    r = client.post("/api/collections", headers=su, json={
        "name": "posts", "listRule": "public = true", "viewRule": "",
        "fields": [{"type": "text", "name": "title"}, {"type": "bool", "name": "public"}],
    })  # fmt: skip
    assert r.status_code == 200, r.text
    return r.json()


def watch(app, *subs, auth=None):
    c = Recorder()
    c.subscribe(*subs)
    c.auth = auth
    app.subscriptions.register(c)
    return c


def opts(**query):
    return "?options=" + quote(json.dumps({"query": query}))


def test_connect_sends_pb_connect(client, app):
    with client.stream("GET", "/api/realtime") as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        assert r.headers["cache-control"] == "no-store"
        lines = []
        for line in r.iter_lines():
            if not line:
                break
            lines.append(line)
    client_id = lines[0].removeprefix("id:")
    assert len(client_id) == 40
    assert lines[1:] == ["event:PB_CONNECT", f'data:{{"clientId":"{client_id}"}}']


def test_set_subscriptions(client, app, user_auth):
    c = Recorder(ip="testclient")
    app.subscriptions.register(c)
    url = "/api/realtime"
    r = client.post(url, json={"clientId": c.id, "subscriptions": ["posts/*", "posts/abc"]}, headers=user_auth)
    assert r.status_code == 204
    assert set(c.subscriptions) == {"posts/*", "posts/abc"}
    assert c.auth.id == "user00000000001"
    client.post(url, json={"clientId": c.id, "subscriptions": ["other"]}, headers=user_auth)
    assert set(c.subscriptions) == {"other"}  # each request replaces the whole set
    r = client.post(url, json={"clientId": c.id, "subscriptions": []})
    assert (r.status_code, r.json()["message"]) == (403, "The current and the previous request authorization don't match.")


def test_set_subscriptions_errors(client, app):
    url = "/api/realtime"
    r = client.post(url, json={"subscriptions": ["x" * 2501]})
    assert r.status_code == 400
    assert r.json()["data"]["clientId"]["code"] == "validation_required"
    assert r.json()["data"]["subscriptions"]["0"]["code"] == "validation_length_too_long"
    r = client.post(url, json={"clientId": "missing"})
    assert (r.status_code, r.json()["message"]) == (404, "Missing or invalid client id.")
    other = Recorder(ip="10.0.0.9")
    app.subscriptions.register(other)
    r = client.post(url, json={"clientId": other.id})
    assert (r.status_code, r.json()["message"]) == (400, "Invalid realtime client.")


def test_broadcast_rules(app, posts):
    guest_list = watch(app, "posts/*")
    guest_bare = watch(app, posts["id"])  # the legacy bare topic, by collection id
    rec = app.records("posts").create({"title": "hidden", "public": False})
    guest_view = watch(app, f"posts/{rec.id}")
    app.records("posts").update(rec.id, {"title": "still hidden"})
    assert guest_list.sent == [] and guest_bare.sent == []  # the list rule needs public = true
    assert [(n, d["action"], d["record"]["title"]) for n, d in guest_view.sent] == [(f"posts/{rec.id}", "update", "still hidden")]
    pub = app.records("posts").create({"title": "hi", "public": True})
    assert [(n, d["action"]) for n, d in guest_list.sent] == [("posts/*", "create")]
    assert guest_list.sent[0][1]["record"]["collectionName"] == "posts"
    assert [n for n, _ in guest_bare.sent] == [posts["id"]]
    app.records("posts").delete(pub.id)
    assert [d["action"] for _, d in guest_list.sent] == ["create", "delete"]


def test_broadcast_options(app, posts):
    picky = watch(app, "posts/*" + opts(filter="title = 'b'", fields="id,title"))
    sneaky = watch(app, "posts/*" + opts(filter="@request.auth.id = ''"))
    app.records("posts").create({"title": "a", "public": True})
    app.records("posts").create({"title": "b", "public": True})
    assert len(picky.sent) == 1
    name, data = picky.sent[0]
    assert name.startswith("posts/*?options=")  # the event name is the full subscription
    assert set(data["record"]) == {"id", "title"}
    assert sneaky.sent == []  # @request filters are for superusers only


def test_failed_delete_is_not_broadcast(app, posts, su, client):
    client.post("/api/collections", headers=su, json={
        "name": "comments", "fields": [{"type": "relation", "name": "post", "collectionId": posts["id"], "required": True}],
    })  # fmt: skip
    p = app.records("posts").create({"title": "x", "public": True})
    app.records("comments").create({"post": p.id})
    w = watch(app, "posts/*")
    with pytest.raises(Exception):
        app.records("posts").delete(p.id)  # a required reference blocks it
    assert w.sent == []


def test_auth_sync(app, client, su):
    rec = app.records("users").create({"email": f"{secrets.token_hex(6)}@example.com", "password": secrets.token_hex(8)})
    c = watch(app, "users/*", auth=rec)
    app.records("users").update(rec.id, {"name": "renamed"})
    assert c.auth is not None and c.auth.get("name") == "renamed"  # same tokenKey: auth refreshed
    app.records("users").update(rec.id, {"password": secrets.token_hex(8)})
    assert c.auth is None  # tokenKey rotated
    c.auth = app.records("users").get(rec.id)
    client.patch("/api/collections/users", headers=su, json={"authToken": {"secret": secrets.token_hex(25)}})
    assert c.auth is None  # collection secret rotated
    c.auth = app.records("users").get(rec.id)
    app.records("users").delete(rec.id)
    assert c.auth is None
