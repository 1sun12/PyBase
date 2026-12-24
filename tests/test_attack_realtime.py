"""Attacks on realtime: seeing other people's records, keeping an old login, and wearing the server out."""

import http.client
import json
import os
import secrets
import socket
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

import pytest

from pybase.apis import realtime
from pybase.tools.subscriptions import Client

URL = "/api/realtime"


def opts(**query):
    return "?options=" + quote(json.dumps({"query": query}))


@pytest.fixture
def listen(app, client, visitors):
    """``listen(visitor, *topics)``: subscribes through the API, and returns the list of ``(topic, event)`` it's sent."""

    def start(visitor, *topics):
        c = Client("testclient")
        c.sent = []
        c.send = lambda name, data: c.sent.append((name, json.loads(data)))
        app.subscriptions.register(c)
        r = client.post(URL, json={"clientId": c.id, "subscriptions": topics}, headers=visitors[visitor])
        assert r.status_code == 204, r.text
        return c.sent

    return start


# --- seeing too much ---------------------------------------------------------------------------

READERS = {"closed": {"superuser"}, "owned": {"owner", "superuser"}, "public": {"guest", "owner", "other", "staff", "superuser"}}


@pytest.mark.parametrize("name", READERS)
def test_events_follow_the_rules(app, visitors, targets, listen, name):
    rec = targets[name]
    topics = [f"{key}{rest}" for key in (name, rec.collection["id"]) for rest in ("", "/*", f"/{rec.id}")]
    sent = {who: listen(who, *topics) for who in visitors}
    app.records(name).update(rec.id, {"title": "changed"})
    new = app.records(name).create({"title": "new", "secret": rec.get("secret"), "owner": "user00000000001"})
    app.records(name).delete(new.id)
    for who, events in sent.items():
        # the topics of one record only match the update
        expected = {"update": 6, "create": 4, "delete": 4} if who in READERS[name] else {}
        actions = [e["action"] for _, e in events]
        assert {a: actions.count(a) for a in actions} == expected, who
        assert (rec.get("secret") in json.dumps(events)) == (who == "superuser"), who


def test_the_list_rule_does_not_open_single_records_and_the_other_way_round(app, client, visitors, targets, listen):
    for name, rules in {"closed": {"listRule": ""}, "public": {"listRule": None}}.items():
        assert client.patch(f"/api/collections/{name}", headers=visitors["superuser"], json=rules).status_code == 200
        rec = targets[name]
        sent = listen("guest", name, f"{name}/*", f"{name}/{rec.id}")
        app.records(name).update(rec.id, {"title": "changed"})
        assert {topic for topic, _ in sent} == ({"closed", "closed/*"} if name == "closed" else {f"public/{rec.id}"})


def test_an_option_cannot_replace_a_real_header(app, client, visitors, targets, listen):
    rule = '@request.headers.x_zone = "office"'
    assert client.patch("/api/collections/public", headers=visitors["superuser"], json={"listRule": rule}).status_code == 200
    visitors |= {"inside": {"X-Zone": "office"}, "outside": {"X-Zone": "internet"}}
    topic = "public/*?options=" + quote(json.dumps({"headers": {"X-Zone": "office"}}))
    sent = {who: listen(who, "public/*", topic) for who in ("inside", "outside")}
    app.records("public").update(targets["public"].id, {"title": "changed"})
    assert {who: len(events) for who, events in sent.items()} == {"inside": 2, "outside": 0}


def test_options_do_not_show_more(app, visitors, targets, listen):
    secret = targets["public"].get("secret")
    names = ["secret", "*,secret", "id,secret,next", "expand.next.secret", "secret:excerpt(9)", "expand.next.expand.next.title"]
    topics = ["public/*" + opts(expand="next,next.next,owner", fields=f) for f in ["", *names]]
    topics += ["public/*" + opts(expand="next")]  # a path that fails takes its beginning with it, so this one comes alone
    topics += ["public/*" + opts(filter=f'secret {op} "{secret}"') for op in ("=", "!=", "~")]
    topics += ["public/*" + opts(filter=f) for f in ("next.secret != ''", "secret:length > 0", "@collection.closed.id != ''", "@request.auth.id = ''")]
    topics += ["public/*?options=" + quote(json.dumps({"query": {}, "headers": visitors["superuser"], "auth": {"id": "x"}}))]
    sent = {who: listen(who, *topics) for who in ("guest", "owner", "other", "staff")}
    app.records("public").update(targets["public"].id, {"title": "changed"})
    for who, events in sent.items():
        text = json.dumps(events)
        assert not any(t.get("secret") in text for t in targets.values()), who
        assert '"title": "closed"' not in text, who
        assert ("@example.com" in text) == (who == "owner"), who  # their own address
        assert ('"title": "owned"' in text) == (who == "owner"), who
        assert len(events) == 9, who  # none of those with a filter


def test_a_filter_does_not_show_the_hash_of_a_password_field(app, client, visitors, listen):
    r = client.post("/api/collections", headers=visitors["superuser"], json={"name": "doors", "listRule": "", "fields": [
        {"type": "text", "name": "title"}, {"type": "password", "name": "pin"}]})  # fmt: skip
    assert r.status_code == 200, r.text
    door = app.records("doors").create({"title": "front", "pin": "12345678"})
    right, wrong, open_field = ("doors/*" + opts(filter=f) for f in ('pin ~ "$2%"', 'pin ~ "$3%"', 'title = "front"'))
    sent = {who: listen(who, right, wrong, open_field) for who in ("guest", "superuser")}
    app.records("doors").update(door.id, {"title": "front"})
    assert [topic for topic, _ in sent["guest"]] == [open_field]
    assert {topic for topic, _ in sent["superuser"]} == {right, open_field}


def test_odd_topics_match_nothing(app, targets, listen):
    odd = ["owned/%", "%", "*", "*/*", "/*", "OWNED/*", "owned /*", "owned/*/", "owned/**", "closed,owned/*", "owned/*#", "closed\0/*"]
    odd += [f"public/{targets['owned'].id}", "owned/*?", "owned/*?options=", "owned/*?options={", "owned/*?options=[]", "owned/*?options=null"]
    sent = listen("guest", *odd)
    app.records("owned").update(targets["owned"].id, {"title": "changed"})
    assert sent == []


def test_private_parts_of_accounts_stay_private(app, client, visitors, listen):
    assert client.patch("/api/collections/users", headers=visitors["superuser"], json={"listRule": "", "viewRule": ""}).status_code == 200
    sent = {who: listen(who, "users/*", "users/*" + opts(fields="*,email,tokenKey,password")) for who in visitors}
    rec = app.records("users").update("user00000000001", {"name": "changed"})
    for who, events in sent.items():
        assert len(events) == 2, who
        text = json.dumps([e for _, e in events])
        assert rec.get("tokenKey") not in text and "password" not in text, who
        assert (rec.get("email") in text) == (who in ("owner", "superuser")), who


def by_request(app, client, su, rec):
    client.patch(f"/api/collections/owned/records/{rec.id}", headers=su, json={"title": "changed"})


def by_batch(app, client, su, rec):
    app.save_settings({"batch": {"enabled": True}})
    url = "/api/collections/owned/records"
    r = client.post("/api/batch", headers=su, json={"requests": [
        {"method": "PATCH", "url": f"{url}/{rec.id}", "body": {"title": "changed"}},
        {"method": "POST", "url": url, "body": {"title": "new", "owner": "user00000000001"}},
        {"method": "PATCH", "url": f"/api/collections/public/records/{client.get('/api/collections/public/records').json()['items'][0]['id']}", "body": {"title": "x"}},
        {"method": "DELETE", "url": f"{url}/{rec.id}"},
    ]})  # fmt: skip
    assert r.status_code == 200, r.text


def by_cascade(app, client, su, rec):
    fields = client.get("/api/collections/owned", headers=su).json()["fields"]
    fields = [f | {"cascadeDelete": True} if f["name"] == "next" else f for f in fields]
    assert client.patch("/api/collections/owned", headers=su, json={"fields": fields}).status_code == 200
    app.records("closed").delete(rec.get("next"))


def by_hook(app, client, su, rec):
    @app.on_record_after_create_success("public")
    def follow(e):
        app.records("owned").update(rec.id, {"title": "changed"})
        return e.next()

    assert client.post("/api/collections/public/records", json={"title": "from a guest"}).status_code == 200


@pytest.mark.parametrize("change", [by_request, by_batch, by_cascade, by_hook])
def test_the_rules_hold_however_the_record_changed(app, client, su, visitors, targets, listen, change):
    sent = {who: listen(who, "owned/*", f"owned/{targets['owned'].id}") for who in visitors}
    change(app, client, su, targets["owned"])
    assert {who for who, events in sent.items() if events} == READERS["owned"]


def test_a_stricter_rule_counts_at_once(app, client, su, targets, listen):
    sent = listen("guest", "public/*")
    assert client.patch("/api/collections/public", headers=su, json={"listRule": None}).status_code == 200
    app.records("public").update(targets["public"].id, {"title": "changed"})
    assert sent == []


# --- someone else's stream, and logins that ended ----------------------------------------------


def test_nobody_takes_over_a_logged_in_stream(app, client, visitors, targets):
    c = Client("testclient")
    app.subscriptions.register(c)
    body = {"clientId": c.id, "subscriptions": ["owned/*"]}
    assert client.post(URL, json=body, headers=visitors["owner"]).status_code == 204
    for who in ("guest", "other", "staff", "superuser"):
        r = client.post(URL, json={"clientId": c.id, "subscriptions": ["public/*"]}, headers=visitors[who])
        assert r.status_code == 403, who
    assert client.post(URL, json=body, headers={"Authorization": "x"}).status_code == 401
    assert (list(c.subscriptions), c.auth.id) == (["owned/*"], "user00000000001")
    for guess in (c.id[:-1], c.id.lower(), c.id + " ", "%", [c.id], {"a": c.id}, None):
        assert client.post(URL, json=body | {"clientId": guess}, headers=visitors["owner"]).status_code in (400, 404), guess


def end_login(app, client, su, how, rec):
    if how == "password":
        app.records("_superusers").update(rec.id, {"password": secrets.token_hex(8)})
    elif how == "deleted":
        app.records("_superusers").create({"email": f"{secrets.token_hex(6)}@example.com", "password": secrets.token_hex(8)})
        app.records("_superusers").delete(rec.id)
    else:
        r = client.patch("/api/collections/_superusers", headers=su, json={"authToken": {"secret": secrets.token_hex(25)}})
        assert r.status_code == 200, r.text


@pytest.mark.parametrize("how", ["password", "deleted", "secret"])
def test_no_events_after_a_login_ended(app, client, su, targets, listen, how):
    boss = app.records("_superusers").all()[0]
    sent = listen("superuser", "closed/*")
    app.records("closed").update(targets["closed"].id, {"title": "one"})
    end_login(app, client, su, how, boss)
    app.records("closed").update(targets["closed"].id, {"title": "two"})
    assert [e["record"]["title"] for _, e in sent] == ["one"]


@pytest.mark.parametrize("how", ["password", "deleted", "secret"])
def test_a_subscription_that_started_before_a_login_ended_does_not_bring_it_back(app, client, su, targets, monkeypatch, listen, how):
    """The token is checked first. Its login ends before the subscription is stored."""
    boss = app.records("_superusers").all()[0]
    real = realtime.bind_body

    def slow(e, message):
        monkeypatch.setattr(realtime, "bind_body", real)
        end_login(app, client, su, how, boss)
        return real(e, message)

    c = Client("testclient")
    c.sent = []
    c.send = lambda name, data: c.sent.append(data)
    app.subscriptions.register(c)
    monkeypatch.setattr(realtime, "bind_body", slow)
    client.post(URL, json={"clientId": c.id, "subscriptions": ["closed/*"]}, headers=su)
    assert realtime.bind_body is real
    app.records("closed").update(targets["closed"].id, {"title": "changed"})
    assert c.sent == []


# --- wearing the server out --------------------------------------------------------------------


def send(port, method, path, body=None):
    """The status of a request and how long it took."""
    start = time.monotonic()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    conn.request(method, path, json.dumps(body) if body else None, {"Content-Type": "application/json"})
    status = conn.getresponse().status
    conn.close()
    return status, time.monotonic() - start


@contextmanager
def streams(port, count, topics):
    """Streams that subscribe to ``topics`` and are never read after that."""
    opened = []
    try:
        for _ in range(count):
            s = socket.socket()
            opened.append(s)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            s.settimeout(10)
            s.connect(("127.0.0.1", port))
            s.sendall(b"GET /api/realtime HTTP/1.1\r\nHost: x\r\n\r\n")
            data = b""
            while b"clientId" not in data or not data.endswith(b"\n\n\r\n"):
                data += s.recv(4096)
            client_id = data.split(b'"clientId":"')[1][:40].decode()
            if topics:
                assert send(port, "POST", URL, {"clientId": client_id, "subscriptions": topics})[0] == 204
        yield
    finally:
        for s in opened:
            s.close()


RECORDS = "/api/collections/public/records"
COSTLY = " || ".join(f"title ~ 'b{i}'" for i in range(60))


def memory(process):
    return int(Path(f"/proc/{process.pid}/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")


@pytest.mark.skipif(not Path("/proc/self/statm").exists(), reason="reads the memory use from /proc")
def test_a_client_that_never_reads_takes_little_memory(server):
    process, port = server
    with streams(port, 1, ["public/*" + opts(n=i) for i in range(1000)]):
        assert send(port, "POST", RECORDS, {"title": "x"})[0] == 200
        before = memory(process)
        for _ in range(10):
            assert send(port, "POST", RECORDS, {"title": "x" * 5000})[0] == 200
        assert memory(process) - before < 20_000_000  # 47 MB without a limit


def test_costly_subscriptions_do_not_slow_down_saves(server):
    port = server[1]
    with streams(port, 1, ["public/*" + opts(filter=f"id = '{i}' || {COSTLY}") for i in range(1000)]):
        # one of two, so that a busy machine doesn't fail it. Without a limit each takes 1 to 5 seconds
        assert any(send(port, "POST", RECORDS, {"title": "a"})[1] < 0.5 for _ in range(2))


def test_others_get_answers_while_costly_subscriptions_are_checked(server):
    port = server[1]
    with streams(port, 1, ["public/*" + opts(filter=f"id = '{i}' || {COSTLY}") for i in range(200)]):
        saves = [threading.Thread(target=send, args=(port, "POST", RECORDS, {"title": "a"})) for _ in range(3)]
        for t in saves:
            t.start()
        time.sleep(0.1)
        assert any(t.is_alive() for t in saves)
        for path in ("/api/health", RECORDS):
            status, seconds = send(port, "GET", path)
            assert status == 200 and seconds < 2, path
        for t in saves:
            t.join()


def test_many_streams_from_one_address_leave_room_for_others(server):
    port = server[1]
    with streams(port, 200, []):
        for method, path, body in (("GET", "/api/health", None), ("GET", RECORDS, None), ("POST", RECORDS, {"title": "a"})):
            status, seconds = send(port, method, path, body)
            assert status == 200 and seconds < 2, path
