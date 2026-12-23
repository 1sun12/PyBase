"""Realtime: the SSE connect, the subscription request, broadcasts and auth sync."""

import json
import secrets
from urllib.parse import quote

import pytest

from pybase.core.records import RecordError
from pybase.core.tokens import find_auth_record_by_token
from pybase.tools.hook import Handler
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
    # a client may move between addresses (mobile networks); the same-login check is what protects it
    other = Recorder(ip="10.0.0.9")
    app.subscriptions.register(other)
    assert client.post(url, json={"clientId": other.id}).status_code == 204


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


def test_a_cascade_delete_respects_rules_about_the_parent(app, client, su):
    parents = client.post("/api/collections", headers=su, json={"name": "parents", "fields": [{"type": "bool", "name": "secret"}]}).json()
    r = client.post("/api/collections", headers=su, json={"name": "children", "listRule": "parent.secret != true", "fields": [
        {"type": "relation", "name": "parent", "collectionId": parents["id"], "maxSelect": 1, "cascadeDelete": True}]})  # fmt: skip
    assert r.status_code == 200, r.text
    guest = watch(app, "children/*")
    parent = app.records("parents").create({"secret": True})
    app.records("children").create({"parent": parent.id})
    app.records("parents").delete(parent.id)
    assert guest.sent == []
    shown = app.records("parents").create({"secret": False})
    child = app.records("children").create({"parent": shown.id})
    app.records("parents").delete(shown.id)
    assert [(d["action"], d["record"]["id"]) for _, d in guest.sent] == [("create", child.id), ("delete", child.id)]


def test_a_delete_in_a_transaction_respects_the_rules_from_before_it(app, posts):
    guest = watch(app, "posts/*")
    hidden = app.records("posts").create({"title": "secret", "public": False})
    with app.db.write():  # like a batch
        app.records("posts").update(hidden.id, {"public": True})
        app.records("posts").delete(hidden.id)
    assert guest.sent == []
    shown = app.records("posts").create({"title": "old", "public": True})
    with app.db.write():
        app.records("posts").update(shown.id, {"title": "never committed", "public": False})
        app.records("posts").delete(shown.id)
    assert [(d["action"], d["record"]["title"]) for _, d in guest.sent] == [("create", "old"), ("delete", "old")]


def test_failed_delete_is_not_broadcast(app, posts, su, client):
    client.post("/api/collections", headers=su, json={
        "name": "comments", "fields": [{"type": "relation", "name": "post", "collectionId": posts["id"], "required": True}],
    })  # fmt: skip
    p = app.records("posts").create({"title": "x", "public": True})
    app.records("comments").create({"post": p.id})
    w = watch(app, "posts/*")
    with pytest.raises(RecordError):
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


def test_access_is_checked_on_the_version_that_is_sent(app, posts):
    """A save that makes a record public must not release the private version saved just before it."""
    w = watch(app, "posts/*")
    raced = []

    def race(e):  # runs after the first commit and before its broadcast, like a faster second request
        if not raced:
            raced.append(1)
            app.records("posts").update(e.record.id, {"title": "cleaned", "public": True})
        return e.next()

    rec = app.records("posts").create({"title": "draft", "public": False})
    app.hooks.record_after_update_success.bind(Handler(race, priority=-200))
    app.records("posts").update(rec.id, {"title": "secret"})
    assert raced and w.sent
    assert {d["record"]["title"] for _, d in w.sent} == {"cleaned"}


def test_record_deleted_before_its_broadcast_is_skipped(app, posts):
    w = watch(app, "posts/*")
    app.hooks.record_after_create_success.bind(Handler(lambda e: (app.records("posts").delete(e.record.id), e.next()), priority=-200))
    app.records("posts").create({"title": "gone", "public": True})
    assert [d["action"] for _, d in w.sent] == ["delete"]


def test_late_auth_update_does_not_restore_an_older_login(app, client):
    rec = app.records("users").create({"email": f"{secrets.token_hex(6)}@example.com", "password": secrets.token_hex(8), "verified": True})
    c = watch(app, auth=rec)
    raced = []

    def race(e):
        if not raced:
            raced.append(1)
            app.records("users").update(rec.id, {"verified": False})
        return e.next()

    app.hooks.record_after_update_success.bind(Handler(race, priority=-200))
    app.records("users").update(rec.id, {"name": "n"})
    assert raced and c.auth.get("verified") is False


def test_auth_is_dropped_after_a_rename(app, client, su):
    # client.auth holds the collection as it was at login; a rename must not hide it from the cleanup
    rec = app.records("users").create({"email": f"{secrets.token_hex(6)}@example.com", "password": secrets.token_hex(8)})
    c = watch(app, "users/*", auth=rec)
    assert client.patch("/api/collections/users", headers=su, json={"name": "members"}).status_code == 200
    client.patch("/api/collections/members", headers=su, json={"authToken": {"secret": secrets.token_hex(25)}})
    assert c.auth is None
    c.auth = rec  # still the old name
    assert client.delete("/api/collections/members", headers=su).status_code == 204
    assert c.auth is None


def test_superusers_can_filter_by_hidden_fields(app, client, su, user_auth):
    r = client.post("/api/collections", headers=su, json={"name": "notes", "listRule": "", "viewRule": "", "fields": [
        {"type": "text", "name": "title"}, {"type": "text", "name": "secret", "hidden": True}]})  # fmt: skip
    assert r.status_code == 200, r.text
    boss = watch(app, "notes/*" + opts(filter='secret = "s"'), auth=find_auth_record_by_token(app, su["Authorization"]))
    user = watch(app, "notes/*" + opts(filter='secret = "s"'), auth=find_auth_record_by_token(app, user_auth["Authorization"]))
    app.records("notes").create({"title": "a", "secret": "s"})
    assert [d["record"]["title"] for _, d in boss.sent] == ["a"]
    assert user.sent == []  # still hidden from everyone else


def test_a_stream_that_connects_while_the_server_stops_ends(app, client):
    app.subscriptions.close()
    with client.stream("GET", "/api/realtime") as r:
        assert "event:PB_CONNECT" in list(r.iter_lines())  # hangs if the stream stays open


def test_the_server_stops_while_a_stream_is_open(server):
    import http.client

    process, port = server
    stream = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    stream.request("GET", "/api/realtime")
    assert stream.getresponse().readline().startswith(b"id:")
    process.terminate()
    process.wait(5)


def test_a_client_that_stops_reading_is_disconnected(app, monkeypatch):
    import asyncio

    monkeypatch.setattr("pybase.tools.subscriptions.MAX_WAITING", 100)

    async def run():
        c = Client()
        c.loop = asyncio.get_running_loop()
        app.subscriptions.register(c)
        c.send("t", "x" * 1000)  # one large event is fine
        await asyncio.sleep(0)
        assert await c.next() == ("t", "x" * 1000)
        for _ in range(3):  # and so is a client that keeps up
            c.send("t", "x" * 60)
            await asyncio.sleep(0)
            assert await c.next() == ("t", "x" * 60)
        assert app.subscriptions.client(c.id) is c
        for _ in range(3):
            c.send("t", "x" * 60)
        await asyncio.sleep(0)
        assert app.subscriptions.client(c.id) is None
        assert await c.next() is None and c.queue.empty()

    asyncio.run(run())


def test_clients_with_costly_subscriptions_are_disconnected(app, posts, su, monkeypatch, caplog):
    boss = find_auth_record_by_token(app, su["Authorization"])
    cheap = watch(app, "posts/*", posts["id"])
    costly, rich = (watch(app, "posts/*" + opts(filter="title != ''"), auth=auth) for auth in (None, boss))
    app.records("posts").create({"title": "a", "public": True})
    assert [len(c.sent) for c in (cheap, costly, rich)] == [2, 1, 1]
    monkeypatch.setattr("pybase.apis.realtime.CLIENT_SECONDS", 0)
    app.records("posts").create({"title": "b", "public": True})
    app.records("posts").create({"title": "c", "public": True})
    # the first few rules are free, so clients without options are never too costly, and neither are superusers
    assert [len(c.sent) for c in (cheap, costly, rich)] == [6, 2, 3]
    assert app.subscriptions.clients() == [cheap, rich] and caplog.text.count("disconnected a realtime client") == 1


def test_streams_of_one_address_share_their_time(app, posts):
    first, second = (watch(app, "posts/*" + opts(n=1)) for _ in range(2))
    elsewhere = watch(app, "posts/*" + opts(n=1))
    elsewhere.ip = "10.0.0.9"
    app.subscriptions.budget.spend("", 1.1)
    app.records("posts").create({"title": "a", "public": True})
    assert (first.sent, second.sent, len(elsewhere.sent)) == ([], [], 1)
    assert app.subscriptions.clients() == [elsewhere]
