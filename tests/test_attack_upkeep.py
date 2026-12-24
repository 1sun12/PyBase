"""Attacks on what looks after a PyBase: the logs API, clean-up jobs, scheduled backups, collection snapshots and stored webhook requests."""

# ruff: noqa: F811 - the fixtures are imported from test_webhooks

import json
import threading
import time

import pytest

from pybase.core import collection as C
from pybase.core import migrations
from pybase.core.app import App
from pybase.core.backups import AUTO_PREFIX
from pybase.core.cleanup import AUTO_BACKUP
from pybase.tools import dbx

from test_webhook_retries import next_minute, rows, send_one
from test_webhooks import add, idle, posts, receiver  # noqa: F401 - posts and receiver are fixtures

LOGS, DELIVERIES = "/api/logs", "/api/webhooks/deliveries"
LISTS = (LOGS, f"{LOGS}/stats", DELIVERIES)


def run(app, job_id):
    next(j for j in app.cron.jobs() if j.id == job_id).function()


# --- reading logs and deliveries -----------------------------------------------------------------


def test_no_request_of_a_stranger_breaks_the_logs(client, app, su):
    """Whatever ends up in the log, the list, the numbers and each entry can still be read."""
    urls = ["/api/%00", "/api/%ff%fe", "/api/a%0D%0Ab", "/api/%F0%9F%99%82", "/api/x?" + "%ED%A0%80" * 50, "/" + "a" * 5000, "/api/?filter=" + "(" * 500, "/%s%n{0}"]
    for url in urls:
        client.get(url, headers={"User-Agent": "\"'><{}\\", "Referer": "https://example.com/" + "%00\\u0000" * 300, "X-Forwarded-For": "', 1); --"})
    app.logs.flush()
    r = client.get(LOGS, headers=su, params={"perPage": 500})
    assert r.status_code == 200 and r.json()["totalItems"] >= len(urls)
    assert sum(hour["total"] for hour in client.get(f"{LOGS}/stats", headers=su).json()) == r.json()["totalItems"]
    for item in r.json()["items"]:
        assert client.get(f"{LOGS}/{item['id']}", headers=su).json() == item


@pytest.mark.parametrize("params", [
    {"page": "9" * 30}, {"page": "9" * 5000}, {"perPage": "9" * 30}, {"page": "-1", "perPage": "-1"}, {"sort": "@rowid,@random"}, {"sort": "id,(SELECT 1)"},
    {"sort": "id`; DROP TABLE _logs --"}, {"filter": "@request.auth.id = ''"}, {"filter": "@collection.users.id != ''"}, {"filter": "data.' = 1"},
    {"filter": "data.a']') OR 1=1 --' = 1"}, {"filter": "data..a = 1"}, {"filter": "data.² = 1"}, {"filter": "id = 'x' UNION SELECT * FROM _params"},
    {"filter": "(" * 1000}, {"filter": "id = '" + "x" * 3400 + "'"}, {"filter": "body != ''"}, {"filter": "retries > 0"}, {"filter": "_logs.id != ''"},
])  # fmt: skip
def test_hostile_queries_are_refused_or_harmless(client, app, su, params):
    app.logs.add(0, "kept", {"a": 1})
    app.logs.flush()
    for url in LISTS:
        assert client.get(url, headers=su, params=params).status_code in (200, 400), url
    assert client.get(LOGS, headers=su).json()["totalItems"] == 1


def test_a_slow_filter_ends(client, app, su, monkeypatch):
    with app.logs.db.write() as tx:
        tx.executemany("INSERT INTO _logs (message) VALUES (?)", [("a",)] * 5000)
        tx.executemany("INSERT INTO _webhookDeliveries (id, webhook, event, created, updated) VALUES (?, 'a', 'a', 'a', 'a')", [(str(i),) for i in range(5000)])
    monkeypatch.setattr(dbx, "QUERY_SECONDS", 0)
    for url in LISTS:
        assert client.get(url, headers=su, params={"filter": "id ~ 'x' || id ~ 'y'"}).status_code == 400, url
    monkeypatch.undo()
    assert client.get(LOGS, headers=su).json()["totalItems"] == 5000


# --- scheduled backups ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["../../evil", "/etc/evil", "a\\..\\b", "\0", "@auto_pb_backup_", "é" * 200, "a" * 200, ".zip", "%2e%2e%2f"])
def test_an_app_name_leads_no_scheduled_backup_outside(app, name):
    app.save_settings({"meta": {"appName": name}, "backups": {"cron": "@daily"}})
    before = {p for p in app.data_dir.parent.rglob("*") if app.backups.folder not in p.parents}
    run(app, AUTO_BACKUP)
    (backup,) = app.backups.list()
    assert backup["key"].startswith(AUTO_PREFIX)
    assert {p for p in app.data_dir.parent.rglob("*") if app.backups.folder not in p.parents} - before <= {app.backups.folder, app.data_dir / ".pb_temp_to_delete"}


def test_no_backup_can_pose_as_a_scheduled_one(client, app, su):
    """It would push out a real one."""
    app.backups.create("a.zip")
    content = app.backups.path("a.zip").read_bytes()
    for name in (f"{AUTO_PREFIX}29991231.zip", f"%40{AUTO_PREFIX[1:]}x.zip", f"x/{AUTO_PREFIX}x.zip", f"..\\{AUTO_PREFIX}x.zip"):
        assert client.post("/api/backups", headers=su, json={"name": name}).status_code == 400
        client.post("/api/backups/upload", headers=su, files={"file": (name, content)})
    assert not [b for b in app.backups.list() if b["key"].startswith("@")]


# --- snapshots of the collections ----------------------------------------------------------------


def test_a_snapshot_runs_no_code_from_the_collections(app, tmp_path):
    """The file is Python, and rules, templates and view queries are free texts."""
    code = f"open({str(tmp_path / 'pwned')!r}, 'w')"
    texts = [f"''' + str({code}) + '''", f'""" + str({code}) + """', f"']\n{code}\n#", f"\\'; {code} #", "{0} {} %s {COLLECTIONS}", "\\", "\r\n\u2028\u0085é🙂", f"\\N{{DIGIT ONE}} \\x41 {code}"]
    app.import_collections([
        {"name": "notes", "listRule": f"title != {json.dumps(texts[1])}", "fields": [{"type": "text", "name": "title"}, {"type": "select", "name": "kind", "maxSelect": 1, "values": texts}]},
        {"name": "notes_view", "type": "view", "viewQuery": "SELECT id, title || '''\"\"\"\\' AS t FROM notes"},
        {"name": "people", "type": "auth", "verificationTemplate": {"subject": texts[2], "body": "{APP_URL} {TOKEN}" + "".join(texts)}},
    ])  # fmt: skip
    app.migrations_dir = tmp_path / "migrations"
    file = migrations.snapshot(app)
    other = App(tmp_path / "other")
    other.migrations_dir = app.migrations_dir
    other.bootstrap()
    try:
        assert migrations.up(other) == [file.name]
        assert not (tmp_path / "pwned").exists()
        for name, *path in (("notes", "listRule"), ("notes", "fields"), ("notes_view", "options", "viewQuery"), ("people", "options", "verificationTemplate")):
            found = [C.find(a.db.reader(), name) for a in (app, other)]
            for key in path:
                found = [f[key] for f in found]
            assert found[0] == found[1], (name, path)
    finally:
        other.close()


# --- stored webhook requests ---------------------------------------------------------------------


def test_a_stored_request_has_no_hidden_values(app, posts, receiver):
    receiver.answer = 500
    add(app, receiver.url)
    rec = app.records("posts").create({"title": "seen", "secret": "hidden value", "pin": "1234 pin"})
    stored_hash = rec.get("pin:hash")
    app.records("posts").delete(rec.id)
    idle(app)
    bodies = [bytes(row["body"]) for row in rows(app)]
    assert len(bodies) == 2
    for body in bodies:
        assert b"seen" in body and b"hidden value" not in body and b"1234" not in body and stored_hash.encode() not in body


def test_many_tries_at_once_leave_one_clean_entry(client, app, su, posts, receiver):
    """By hand and by the job, while the receiver is failing."""
    send_one(app, receiver, 500)
    url = f"{DELIVERIES}/{rows(app)[0]['id']}/retry"
    statuses = []
    threads = [threading.Thread(target=lambda: statuses.append(client.post(url, headers=su).status_code)) for _ in range(6)]
    for thread in threads:
        thread.start()
    next_minute(app)
    for thread in threads:
        thread.join(10)
    (row,) = rows(app)
    assert statuses == [200] * 6
    assert (row["state"], row["tries"], row["retries"]) == ("waiting", 8, 2) and row["body"]


def test_a_dead_receiver_holds_up_neither_saves_nor_other_webhooks(app, posts, receiver):
    release = threading.Event()

    def answer(handler):
        if handler.path == "/dead":
            release.wait(10)
        handler.send_response(204)
        handler.end_headers()

    receiver.answer = answer
    add(app, receiver.url.replace("/hook", "/dead"))
    good = add(app, receiver.url)
    try:
        started = time.monotonic()
        for i in range(20):
            app.records("posts").create({"title": str(i)})
        app.webhooks.retry_due()
        while len([r for r in rows(app) if r["webhook"] == good["id"]]) < 20:
            assert time.monotonic() - started < 5
            time.sleep(0.02)
    finally:
        release.set()
    idle(app)
    assert {r["state"] for r in rows(app)} == {"delivered"} and len(rows(app)) == 40


def test_clearing_the_logs_keeps_waiting_requests(client, app, su, posts, receiver):
    send_one(app, receiver, 500, 204)
    assert client.delete(LOGS, headers=su).status_code == 204
    next_minute(app)
    assert [r["state"] for r in rows(app)] == ["delivered"]
