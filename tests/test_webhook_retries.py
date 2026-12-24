"""Webhooks: the history of what was sent, the further tries of a request that failed, and its content."""

# ruff: noqa: F811 - the fixtures are imported from test_webhooks

import json
import queue
import secrets
import threading
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from conftest import make_auth
from test_webhooks import add, idle, posts, receiver  # noqa: F401 - posts and receiver are fixtures

from pybase.core import webhooks
from pybase.core.app import App

URL = "/api/webhooks/deliveries"


def answers(receiver, *statuses):
    """Answer the requests with these statuses, and with the last one from then on."""
    left = list(statuses)

    def answer(handler):
        handler.send_response(left.pop(0) if len(left) > 1 else left[0])
        handler.end_headers()
        handler.wfile.write(b"private answer")

    receiver.answer = answer


def requests(receiver):
    out = []
    while True:
        try:
            _, headers, body = receiver.requests.get_nowait()
            out.append((headers["webhook-id"], body))
        except queue.Empty:
            return out


def rows(app):
    return [dict(r) for r in app.logs.db.reader().execute("SELECT * FROM _webhookDeliveries ORDER BY rowid")]


def change(app, sql):
    with app.logs.db.write() as tx:
        tx.execute(f"UPDATE _webhookDeliveries SET {sql}")


def next_minute(app, due=True):
    """What the scheduled job does, with every waiting request due unless `due` is off."""
    if due:
        change(app, "nextTry = '2020-01-01 00:00:00.000Z' WHERE state = 'waiting'")
    app.webhooks.retry_due()
    idle(app)


def seconds_until(text):
    return (datetime.fromisoformat(text) - datetime.now(UTC)).total_seconds()


def send_one(app, receiver, *statuses):
    answers(receiver, *statuses)
    webhook = add(app, receiver.url)
    app.records("posts").create({"title": "private title"})
    idle(app)
    return webhook


def test_a_delivered_request_is_noted_without_its_content(app, posts, receiver):
    webhook = send_one(app, receiver, 204)
    (row,) = rows(app)
    assert (row["webhook"], row["event"], row["state"], row["status"], row["tries"]) == (webhook["id"], "record.create", "delivered", 204, 1)
    assert row["body"] is None and row["nextTry"] == ""


def test_a_failed_request_is_tried_three_more_times_with_the_same_id(app, posts, receiver):
    send_one(app, receiver, 500)
    for tries, wait in enumerate(webhooks.RETRY_SECONDS, 1):
        (row,) = rows(app)
        assert (row["state"], row["tries"], row["error"]) == ("waiting", tries, "answered with 500")
        assert wait - 10 < seconds_until(row["nextTry"]) <= wait
        next_minute(app, due=False)
        assert rows(app) == [row]  # not due yet
        next_minute(app)
    (row,) = rows(app)
    assert (row["state"], row["tries"], row["body"], row["nextTry"]) == ("failed", 4, None, "")
    next_minute(app)
    sent = requests(receiver)
    assert len(sent) == 4 and len(set(sent)) == 1


def test_a_later_try_can_work(app, posts, receiver):
    send_one(app, receiver, 503, 404, 200)
    next_minute(app)
    next_minute(app)
    (row,) = rows(app)
    assert (row["state"], row["status"], row["tries"], row["error"], row["body"]) == ("delivered", 200, 3, "", None)


def test_no_answer_is_noted_without_a_status(app, posts):
    app.webhooks.hosts = webhooks._allowed(["127.0.0.1:1"])
    add(app, "http://127.0.0.1:1/hook")
    app.records("posts").create({"title": "a"})
    idle(app)
    (row,) = rows(app)
    assert row["state"] == "waiting" and row["status"] == 0 and row["error"]


def test_each_try_checks_the_address_again(app, posts, receiver):
    send_one(app, receiver, 500, 204)
    app.webhooks.hosts = frozenset()
    next_minute(app)
    (row,) = rows(app)
    assert len(requests(receiver)) == 1 and "isn't public" in row["error"]


def test_a_failed_request_holds_up_no_later_one(app, posts, receiver):
    send_one(app, receiver, 500, 204)
    app.records("posts").create({"title": "second"})
    idle(app)
    assert [r["state"] for r in rows(app)] == ["waiting", "delivered"]


@pytest.mark.parametrize("deleted", [True, False])
def test_a_webhook_that_is_off_or_deleted_stops_its_waiting_requests(client, app, su, posts, receiver, deleted):
    webhook = send_one(app, receiver, 500)
    app.save_settings({"webhooks": [] if deleted else [{"id": webhook["id"], "enabled": False}]})
    delivery = rows(app)[0]["id"]
    assert client.post(f"{URL}/{delivery}/retry", headers=su).status_code == 400
    next_minute(app)
    (row,) = rows(app)
    assert (row["state"], row["body"], row["tries"]) == ("stopped", None, 1) and len(requests(receiver)) == 1


def test_a_waiting_request_survives_a_restart(tmp_path, receiver, monkeypatch, caplog):
    app = App(tmp_path / "other", webhook_hosts=[receiver.host])
    app.bootstrap()
    app.save_settings({"webhooks": [{"name": "test", "url": receiver.url, "collections": ["users"], "events": ["create"]}]})
    answers(receiver, 500)
    app.records("users").create({"email": "failed@example.com", "password": secrets.token_hex(8)})
    idle(app)
    release = threading.Event()
    receiver.answer = lambda handler: release.wait(5)
    monkeypatch.setattr(webhooks, "CLOSE_SECONDS", 0.2)
    for name in ("sending", "queued"):
        app.records("users").create({"email": f"{name}@example.com", "password": secrets.token_hex(8)})
    app.close()
    release.set()
    for thread in threading.enumerate():
        if thread.name == "pybase-webhook":
            thread.join(5)  # else it could note its late failure after the restart
    assert "2 webhook requests weren't delivered before the stop, and are sent after the next start" in caplog.text
    before = {message_id for message_id, _ in requests(receiver)}
    receiver.answer = 204
    app.bootstrap()
    try:
        assert [r["state"] for r in rows(app)] == ["waiting"] * 3
        next_minute(app, due=False)
        assert [r["state"] for r in rows(app)] == ["waiting", "delivered", "delivered"]
        next_minute(app)
        assert len(before & {message_id for message_id, _ in requests(receiver)}) == 2  # the failed one and the one being sent
    finally:
        app.close()


def test_old_entries_are_deleted(app, posts, receiver):
    send_one(app, receiver, 204)
    change(app, f"created = '{webhooks.cutoff(webhooks.KEEP_SECONDS - 60)}'")
    next_minute(app)
    assert len(rows(app)) == 1
    change(app, f"created = '{webhooks.cutoff(webhooks.KEEP_SECONDS + 60)}'")
    next_minute(app)
    assert rows(app) == []


def test_a_full_queue_leaves_the_rest_for_the_next_minute(app, posts, receiver, monkeypatch):
    send_one(app, receiver, 500)
    for _ in range(4):
        app.records("posts").create({"title": "x"})
    idle(app)
    requests(receiver)
    monkeypatch.setattr(webhooks, "MAX_WAITING", 2)
    release = threading.Event()
    receiver.answer = lambda handler: (release.wait(5), handler.send_response(204), handler.end_headers())
    change(app, "nextTry = '2020-01-01 00:00:00.000Z'")
    app.webhooks.retry_due()
    app.webhooks.retry_due()  # the same ones again don't count twice
    release.set()
    idle(app)
    assert sorted(r["state"] for r in rows(app)) == ["delivered"] * 2 + ["waiting"] * 3
    next_minute(app)
    next_minute(app)
    assert {r["state"] for r in rows(app)} == {"delivered"} and len(requests(receiver)) == 5


def test_a_nearly_full_disk_gets_no_content(app, posts, receiver, monkeypatch):
    monkeypatch.setattr("shutil.disk_usage", lambda path: SimpleNamespace(free=1 << 20))
    send_one(app, receiver, 500)
    assert [(r["state"], r["body"], r["tries"]) for r in rows(app)] == [("failed", None, 1)]


def test_the_requests_are_sent_without_a_log_database(app, posts, receiver):
    db, app.logs.db = app.logs.db, None
    try:
        send_one(app, receiver, 500)
        app.webhooks.retry_due()
    finally:
        app.logs.db = db
    assert len(requests(receiver)) == 1 and rows(app) == []


# --- the API ---------------------------------------------------------------------------------


def test_only_superusers_get_in(client, app):
    for headers, status in (({}, 401), (make_auth(app, "users"), 403)):
        assert client.get(URL, headers=headers).status_code == status
        assert client.post(f"{URL}/x/retry", headers=headers).status_code == status


def test_the_list_has_neither_the_record_nor_the_answer(client, app, su, posts, receiver):
    webhook = send_one(app, receiver, 500)
    r = client.get(URL, headers=su, params={"filter": f'webhook = "{webhook["id"]}" && state != "delivered"', "sort": "-created"})
    assert r.status_code == 200 and r.json()["totalItems"] == 1
    (item,) = r.json()["items"]
    assert sorted(item) == ["created", "error", "event", "id", "nextTry", "state", "status", "tries", "updated", "webhook"]
    assert "private" not in r.text and webhook["secret"] not in r.text
    for name in ("body", "retries"):  # a filter could find out what is in it
        assert client.get(URL, headers=su, params={"filter": f'{name} ~ "private"'}).status_code == 400
        assert client.get(URL, headers=su, params={"sort": name}).status_code == 400


def test_send_again_by_hand(client, app, su, posts, receiver):
    send_one(app, receiver, 500, 502, 204)
    before = rows(app)[0]
    again = f"{URL}/{before['id']}/retry"
    r = client.post(again, headers=su)
    assert r.status_code == 200 and (r.json()["state"], r.json()["status"], r.json()["tries"]) == ("waiting", 502, 2)
    after = rows(app)[0]
    assert (after["nextTry"], after["retries"]) == (before["nextTry"], before["retries"])  # the schedule goes on as before
    assert client.post(again, headers=su).json()["state"] == "delivered"
    r = client.post(again, headers=su)
    assert r.status_code == 400 and "content is deleted" in r.json()["message"]
    assert client.post(f"{URL}/missing/retry", headers=su).status_code == 404
    sent = requests(receiver)
    assert len(sent) == 3 and len(set(sent)) == 1


def test_a_test_event_is_neither_stored_nor_sent_again(client, app, su, posts, receiver):
    answers(receiver, 500)
    webhook = add(app, receiver.url)
    assert client.post("/api/settings/test/webhook", headers=su, json={"id": webhook["id"]}).json() == {"status": 500}
    assert rows(app) == [] and len(requests(receiver)) == 1


def test_the_content_is_what_the_change_left(app, posts, receiver):
    send_one(app, receiver, 500, 204)
    rec = app.records("posts").all()[0]
    app.records("posts").update(rec.id, {"title": "changed since"})
    idle(app)
    receiver.requests.queue.clear()
    next_minute(app)
    ((_, body),) = requests(receiver)
    assert json.loads(body)["data"]["record"]["title"] == "private title"
