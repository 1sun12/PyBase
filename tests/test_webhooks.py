"""Webhooks. The receivers run on this machine, which a webhook may only reach because the tests allow it."""

import base64
import hashlib
import hmac
import json
import logging
import queue
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from pybase import PyBase
from pybase.core import settings as S
from pybase.core import webhooks
from pybase.core.app import App
from pybase.tools import web

ALL = ["create", "update", "delete"]


@pytest.fixture
def receiver(app):
    """A server that keeps what it gets in `requests`. `answer` is the status, or a function of the handler."""

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            server.requests.put((self.path, self.headers, body))
            if callable(server.answer):
                server.answer(self)
            else:
                self.send_response(server.answer)
                self.end_headers()
                self.wfile.write(b"private answer")

        do_GET = do_POST

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
    server.daemon_threads = True
    server.requests, server.answer = queue.Queue(), 204
    server.host = f"127.0.0.1:{server.server_port}"
    server.url = f"http://{server.host}/hook"
    app.webhooks.hosts = webhooks._allowed([server.host])
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def posts(client, su):
    fields = [{"type": "text", "name": "title"}, {"type": "text", "name": "secret", "hidden": True}, {"type": "password", "name": "pin"}]
    r = client.post("/api/collections", headers=su, json={"name": "posts", "fields": fields})
    assert r.status_code == 200, r.text


def add(app, url, **webhook):
    """Add a webhook to the ones that are there, and return it."""
    new = {"name": "test", "url": url, "collections": ["posts"], "events": ALL} | webhook
    return app.save_settings({"webhooks": [*app.settings["webhooks"], new]})[1]["webhooks"][-1]


def received(receiver):
    _, _, body = receiver.requests.get(timeout=5)
    event = json.loads(body)
    return event["type"], event["data"]


def idle(app):
    """Wait until nothing is waiting to be sent."""
    with app.webhooks._changed:
        assert app.webhooks._changed.wait_for(lambda: not app.webhooks._waiting, 5)


# --- what is sent ------------------------------------------------------------------------------


def test_every_change_is_sent_and_signed(app, posts, receiver):
    webhook = add(app, receiver.url)
    rec = app.records("posts").create({"title": "a", "secret": "hidden value", "pin": "1234 pin"})
    app.records("posts").update(rec.id, {"title": "b"})
    app.records("posts").delete(rec.id)
    ids = set()
    for kind, title in (("create", "a"), ("update", "b"), ("delete", "b")):
        path, headers, body = receiver.requests.get(timeout=5)
        event = json.loads(body)
        assert (path, headers["Content-Type"], event["type"], event["data"]["collection"]) == ("/hook", "application/json", f"record.{kind}", "posts")
        record = event["data"]["record"]
        assert (record["id"], record["title"], record["collectionName"]) == (rec.id, title, "posts")
        assert "secret" not in record and "pin" not in record and b"hidden value" not in body
        assert event["timestamp"][10] == "T" and event["timestamp"].endswith("Z")
        # https://github.com/standard-webhooks/standard-webhooks/blob/main/spec/standard-webhooks.md
        signed = f"{headers['webhook-id']}.{headers['webhook-timestamp']}.".encode() + body
        key = base64.b64decode(webhook["secret"].removeprefix("whsec_"))
        assert headers["webhook-signature"] == "v1," + base64.b64encode(hmac.digest(key, signed, hashlib.sha256)).decode()
        assert abs(int(headers["webhook-timestamp"]) - time.time()) < 10
        ids.add(headers["webhook-id"])
    assert len(ids) == 3


def test_accounts_are_sent_without_their_secrets(app, client, receiver):
    add(app, receiver.url, collections=["users"], events=["create"])
    password = secrets.token_hex(8)
    for visible in (False, True):
        rec = app.records("users").create({"email": f"{visible}@example.com", "password": password, "emailVisibility": visible})
        _, _, body = receiver.requests.get(timeout=5)
        record = json.loads(body)["data"]["record"]
        assert record.get("email") == (rec.get("email") if visible else None)
        for secret in (password, rec.get("password:hash"), rec.get("tokenKey"), "tokenKey", "password"):
            assert secret.encode() not in body


def test_only_the_chosen_collections_and_events_are_sent(app, posts, receiver):
    add(app, receiver.url, events=["update"])
    add(app, receiver.url, enabled=False)
    rec = app.records("posts").create({"title": "a"})
    app.records("users").create({"email": "a@example.com", "password": secrets.token_hex(8)})
    app.records("posts").update(rec.id, {"title": "b"})
    assert received(receiver)[0] == "record.update"
    idle(app)
    assert receiver.requests.empty()


def test_a_rolled_back_change_sends_nothing(app, client, su, posts, receiver):
    add(app, receiver.url)
    with pytest.raises(RuntimeError), app.db.write():
        app.records("posts").create({"title": "gone"})
        raise RuntimeError
    app.save_settings({"batch": {"enabled": True}})
    url = "/api/collections/posts/records"
    batch = [{"method": "POST", "url": url, "body": {"title": "gone too"}}, {"method": "POST", "url": url, "body": {"id": "x"}}]
    assert client.post("/api/batch", headers=su, json={"requests": batch}).status_code == 400
    with app.db.write():
        rec = app.records("posts").create({"title": "first"})
        app.records("posts").update(rec.id, {"title": "second"})
        time.sleep(0.1)
        assert receiver.requests.empty()  # not before the commit
    # each event has the record as that change left it
    assert [(kind, data["record"]["title"]) for kind, data in (received(receiver), received(receiver))] == [("record.create", "first"), ("record.update", "second")]
    idle(app)
    assert receiver.requests.empty()


def test_a_failing_after_hook_does_not_lose_the_event(app, client, su, posts, receiver):
    add(app, receiver.url)

    @app.on_record_after_create_success("posts", priority=-200)
    def fail(e):
        raise RuntimeError

    assert client.post("/api/collections/posts/records", headers=su, json={"title": "a"}).status_code == 400
    assert received(receiver)[1]["record"]["title"] == "a"


def test_cascaded_deletes_are_sent_too(app, client, su, posts, receiver):
    fields = [{"type": "relation", "name": "post", "collectionId": app.find_collection("posts")["id"], "cascadeDelete": True}]
    assert client.post("/api/collections", headers=su, json={"name": "comments", "fields": fields}).status_code == 200
    add(app, receiver.url, collections=["posts", "comments"], events=["delete"])
    post = app.records("posts").create({"title": "a"})
    app.records("comments").create({"post": post.id})
    app.records("posts").delete(post.id)
    assert {received(receiver)[1]["collection"] for _ in range(2)} == {"posts", "comments"}


# --- settings ----------------------------------------------------------------------------------


def test_the_secret_is_shown_once(app, client, su, posts):
    def save(*items):
        r = client.patch("/api/settings", headers=su, json={"webhooks": list(items)})
        assert r.status_code == 200, r.text
        return r.json()["webhooks"]

    (first,) = save({"name": "a", "url": "https://example.com/a", "collections": ["posts"], "events": ["delete", "create"]})
    secret = first.pop("secret")
    assert secret.startswith("whsec_") and len(base64.b64decode(secret[6:])) == 32
    assert first == {
        "id": first["id"], "name": "a", "url": "https://example.com/a", "enabled": True,
        "collections": [app.find_collection("posts")["id"]], "events": ["create", "delete"],
    }  # fmt: skip
    assert client.get("/api/settings", headers=su).json()["webhooks"] == [first]
    # sent back, changed and next to a new one, it keeps its secret and doesn't show it
    changed, second = save({"id": first["id"], "enabled": False, "secret": "mine"}, first | {"id": "unknown", "secret": "mine"})
    assert changed == first | {"enabled": False}
    assert second["id"] not in ("unknown", first["id"]) and second["secret"] not in (secret, "mine")
    assert app.settings["webhooks"][0]["secret"] == secret
    with app.db.write() as tx:
        assert S.load(tx) == app.settings  # and after a restart
    r = client.patch("/api/settings", headers=su, json={"meta": {"appName": "x"}})
    assert "whsec_" not in r.text and len(r.json()["webhooks"]) == 2
    assert save() == []


def test_a_renamed_collection_keeps_its_webhook(app, client, su, posts, receiver):
    add(app, receiver.url)
    assert client.patch("/api/collections/posts", headers=su, json={"name": "articles"}).status_code == 200
    app.records("articles").create({"title": "a"})
    assert received(receiver)[1]["collection"] == "articles"


@pytest.mark.parametrize(("change", "field", "code"), [
    ({"name": " "}, "name", "validation_required"),
    ({"events": []}, "events", "validation_required"),
    ({"events": ["create", "read"]}, "events", "validation_in_invalid"),
    ({"collections": []}, "collections", "validation_required"),
    ({"collections": ["nope"]}, "collections", "validation_invalid_collection"),
    ({"collections": ["a_view"]}, "collections", "validation_invalid_collection"),
    *(({"url": url}, "url", "validation_is_url") for url in (
        "nope", "ftp://example.com", "file:///etc/passwd", "http://", "http://user@example.com", "https://a:b@example.com",
        "http://example.com:x", "http://example.com:99999", "http://exam\nple.com", "http://example.com/a b", "http://[::1",
    )),
    *(({"url": f"http://{host}"}, "url", "validation_internal_address") for host in (
        "127.0.0.1", "localhost", "LOCALHOST.:80", "app.localhost", "10.0.0.1:8080", "192.168.1.1", "169.254.169.254", "[::1]", "[::ffff:10.0.0.1]", "[fd00::1]",
    )),
])  # fmt: skip
def test_invalid_webhooks_are_refused(client, su, posts, change, field, code):
    view = {"name": "a_view", "type": "view", "viewQuery": "select id from posts"}
    assert client.post("/api/collections", headers=su, json=view).status_code == 200
    webhook = {"name": "a", "url": "https://example.com", "collections": ["posts"], "events": ["create"]} | change
    r = client.patch("/api/settings", headers=su, json={"webhooks": [webhook]})
    assert (r.status_code, r.json()["data"]["webhooks"]["0"][field]["code"]) == (400, code)


def test_limits_and_wrong_types(client, su, posts):
    webhook = {"name": "a", "url": "https://example.com", "collections": ["posts"], "events": ["create"]}
    for number, status in ((20, 200), (21, 400)):
        assert client.patch("/api/settings", headers=su, json={"webhooks": [webhook] * number}).status_code == status
    for bad in ("x", ["x"], [webhook | {"enabled": "yes"}], [webhook | {"collections": [1]}], [webhook | {"events": "create"}]):
        assert client.patch("/api/settings", headers=su, json={"webhooks": bad}).status_code == 400


def test_a_deleted_collection_does_not_block_other_settings(app, client, su, posts):
    add(app, "https://example.com")
    assert client.delete("/api/collections/posts", headers=su).status_code == 204
    shown = client.get("/api/settings", headers=su).json()
    assert client.patch("/api/settings", headers=su, json=shown).status_code == 200


def test_changes_are_logged_with_the_superuser(app, client, su, posts, caplog):
    caplog.set_level(logging.INFO, "pybase")
    superuser = app.records("_superusers").all()[0].id
    webhook = {"name": "a", "url": "https://example.com/path-key", "collections": ["posts"], "events": ["create"]}
    r = client.patch("/api/settings", headers=su, json={"webhooks": [webhook]})
    webhook_id = r.json()["webhooks"][0]["id"]
    client.patch("/api/settings", headers=su, json={"webhooks": [{"id": webhook_id, "url": "https://example.org"}]})
    client.patch("/api/settings", headers=su, json={"meta": {"appName": "x"}})
    client.patch("/api/settings", headers=su, json={"webhooks": []})
    lines = [r.getMessage() for r in caplog.records if "webhook" in r.getMessage()]
    assert [line.split()[2] for line in lines] == ["added", "changed", "deleted"]
    assert all(superuser in line and webhook_id in line for line in lines)
    assert "path-key" not in caplog.text and "whsec_" not in caplog.text


# --- where it's sent ---------------------------------------------------------------------------


def test_the_app_file_allows_hosts():
    hosts = ["Tasks.lan:3000", "10.0.0.5", "[::1]:80", "fd00::1"]
    assert PyBase(webhook_hosts=hosts).webhooks.hosts == {"tasks.lan:3000", "10.0.0.5:80", "10.0.0.5:443", "[::1]:80", "[fd00::1]:80", "[fd00::1]:443"}
    with pytest.raises(TypeError):
        PyBase(webhook_hosts="tasks.lan")
    for bad in ("http://tasks.lan", "tasks.lan/x", "", "a@b", "tasks.lan:x"):
        with pytest.raises(ValueError):
            PyBase(webhook_hosts=[bad])


def test_the_api_cannot_allow_hosts(app, client, su, posts, receiver):
    app.webhooks.hosts = frozenset()
    r = client.patch("/api/settings", headers=su, json={"webhook_hosts": [receiver.host], "webhookHosts": [receiver.host]})
    assert r.status_code == 200 and app.webhooks.hosts == frozenset() and "127.0.0.1" not in r.text


@pytest.mark.parametrize("host", ["innocent.example.com", "2130706433", "0x7f000001", "127.1"])
def test_a_name_that_leads_inside_is_refused_when_sending(app, client, su, posts, receiver, monkeypatch, host):
    real = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", lambda name, *args, **kw: real("127.0.0.1", *args, **kw))
    webhook = add(app, f"http://{host}:{receiver.server_port}/")
    r = client.post("/api/settings/test/webhook", headers=su, json={"id": webhook["id"]})
    assert r.status_code == 400 and "the address isn't public" in r.json()["message"]
    app.records("posts").create({"title": "a"})
    idle(app)
    assert receiver.requests.empty()


def test_the_request_goes_to_the_address_that_was_checked(app, receiver, monkeypatch):
    real, lookups, checked = socket.getaddrinfo, [], []
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *args, **kw: lookups.append(host) or real("127.0.0.1", *args, **kw))
    monkeypatch.setattr(web, "is_public", lambda ip: checked.append(ip) or True)
    webhook = add(app, f"http://innocent.example.com:{receiver.server_port}/", collections=["users"])
    lookups.clear()
    checked.clear()
    assert app.webhooks.send_test(webhook["id"]) == 204
    assert lookups.count("innocent.example.com") == 1 and checked == ["127.0.0.1"]


def test_the_public_address_of_this_machine_is_refused(monkeypatch):
    class Connection:
        closed = False

        def getsockname(self):
            return ("1.1.1.1", 50000)

        def close(self):
            self.closed = True

    connection = Connection()
    monkeypatch.setattr(socket, "create_connection", lambda *args: connection)
    with pytest.raises(OSError, match="isn't public"):
        web.opener(1, public=True).open("http://1.1.1.1/")
    assert connection.closed


def test_ipv4_written_as_ipv6_is_seen_through():
    for ip in ("::ffff:10.0.0.1", "64:ff9b::a00:1", "2002:a00:1::", "::a00:1", "fec0::1"):
        assert not web.is_public(ip), ip
    assert web.is_public("64:ff9b::808:808") and web.is_public("::ffff:1.1.1.1")


def test_redirects_and_proxies_are_not_followed(app, receiver, monkeypatch):
    def redirect(handler):
        handler.send_response(307)
        handler.send_header("Location", "/elsewhere")
        handler.end_headers()

    receiver.answer = redirect
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.delenv("no_proxy")
    webhook = add(app, receiver.url, collections=["users"])
    assert app.webhooks.send_test(webhook["id"]) == 307
    assert receiver.requests.qsize() == 1


# --- the test request --------------------------------------------------------------------------


def test_a_test_request_shows_the_status_and_nothing_else(app, client, su, user_auth, posts, receiver, caplog):
    webhook = add(app, receiver.url, enabled=False)
    url, body = "/api/settings/test/webhook", {"id": webhook["id"]}
    assert client.post(url, json=body).status_code == 401
    assert client.post(url, headers=user_auth, json=body).status_code == 403
    assert receiver.requests.empty()
    receiver.answer = 418
    r = client.post(url, headers=su, json=body)
    assert (r.status_code, r.json()) == (200, {"status": 418})
    assert received(receiver) == ("webhook.test", {})
    receiver.answer = lambda handler: handler.wfile.write(b"private banner\r\n\r\n")
    r = client.post(url, headers=su, json=body)
    assert r.status_code == 400 and "private" not in r.text + caplog.text
    r = client.post(url, headers=su, json={"id": "nope"})
    assert (r.status_code, r.json()["data"]["id"]["code"]) == (400, "validation_invalid_webhook")


# --- slow receivers ----------------------------------------------------------------------------


def test_a_slow_receiver_holds_up_nobody(app, posts, receiver, caplog):
    release = threading.Event()
    webhook = add(app, receiver.url.replace("/hook", "/slow"))
    add(app, receiver.url)
    receiver.answer = lambda handler: (release.wait(5) if handler.path == "/slow" else None, handler.send_response(500), handler.end_headers())
    started = time.monotonic()
    for i in range(3):
        app.records("posts").create({"title": str(i)})
    paths = [receiver.requests.get(timeout=5)[0] for _ in range(4)]
    assert time.monotonic() - started < 3
    assert sorted(paths) == ["/hook", "/hook", "/hook", "/slow"]
    app.save_settings({"webhooks": [{"id": webhook["id"], "enabled": False}]})  # what waits for it isn't sent any more
    release.set()
    idle(app)
    assert receiver.requests.empty()
    assert "answered with 500" in caplog.text


def test_a_dripping_receiver_is_given_up(app, receiver, monkeypatch):
    monkeypatch.setattr(webhooks, "SECONDS", 0.5)
    stop = threading.Event()

    def drip(handler):
        while not stop.wait(0.05):
            handler.wfile.write(b"H")

    receiver.answer = drip
    webhook = add(app, receiver.url, collections=["users"])
    started = time.monotonic()
    with pytest.raises(webhooks.WebhookError):
        app.webhooks.send_test(webhook["id"])
    stop.set()
    assert time.monotonic() - started < 2


def test_a_name_lookup_that_hangs_is_given_up(app, monkeypatch):
    monkeypatch.setattr(webhooks, "SECONDS", 0.2)
    stop = threading.Event()
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kw: stop.wait(5))
    webhook = add(app, "http://example.com", collections=["users"])
    started = time.monotonic()
    with pytest.raises(webhooks.WebhookError, match="lookup"):
        app.webhooks.send_test(webhook["id"])
    stop.set()
    assert time.monotonic() - started < 2


@pytest.mark.parametrize(("name", "value"), [("MAX_WAITING", 3), ("MAX_WAITING_BYTES", 3000)])
def test_the_queue_has_a_limit(app, posts, receiver, monkeypatch, caplog, name, value):
    monkeypatch.setattr(webhooks, name, value)
    release = threading.Event()
    receiver.answer = lambda handler: (release.wait(5), handler.send_response(204), handler.end_headers())
    add(app, receiver.url)
    for _ in range(10):
        app.records("posts").create({"title": "x" * 800})
    release.set()
    idle(app)
    assert receiver.requests.qsize() <= 3
    assert caplog.text.count("queue is full") == 1


def test_a_stop_waits_for_what_is_waiting_but_not_forever(tmp_path, receiver, monkeypatch, caplog):
    app = App(tmp_path / "other", webhook_hosts=[receiver.host])
    app.bootstrap()
    webhook = {"name": "test", "url": receiver.url, "collections": ["_otps", "users"], "events": ALL}
    app.save_settings({"webhooks": [webhook]})
    for i in range(3):
        app.records("users").create({"email": f"{i}@example.com", "password": secrets.token_hex(8)})
    app.close()
    assert receiver.requests.qsize() == 3
    app.bootstrap()
    release = threading.Event()
    receiver.answer = lambda handler: release.wait(5)
    monkeypatch.setattr(webhooks, "CLOSE_SECONDS", 0.2)
    app.records("users").create({"email": "last@example.com", "password": secrets.token_hex(8)})
    app.close()
    release.set()
    assert "1 webhook requests weren't delivered" in caplog.text
