"""`/api/logs`: who may use it, what it answers, and that it doesn't fill the log itself."""

import sqlite3
from types import SimpleNamespace

import pytest
from conftest import make_auth

URL = "/api/logs"


def add(app, level=0, message="a message", **data):
    app.logs.add(level, message, {"type": "app"} | data)
    app.logs.flush()


def insert(app, created, level=0, message="old", data="{}"):
    with app.logs.db.write() as tx:
        tx.execute("INSERT INTO _logs (level, message, data, created) VALUES (?, ?, ?, ?)", (level, message, data, created))


def stored(app):
    app.logs.flush()
    return app.logs.db.reader().execute("SELECT message FROM _logs ORDER BY rowid").fetchall()


@pytest.mark.parametrize(
    "method,path",
    [("GET", URL), ("GET", f"{URL}/stats"), ("GET", f"{URL}/anything"), ("DELETE", URL)],
)
def test_only_a_superuser_gets_in(client, app, su, method, path):
    assert client.request(method, path).status_code == 401
    assert client.request(method, path, headers=make_auth(app, "users")).status_code == 403
    assert client.request(method, path, headers=su).status_code in (200, 204, 404)


def test_the_list_has_the_usual_shape(client, app, su):
    add(app, 4, "careful", shop="north")
    body = client.get(URL, headers=su).json()
    assert {k: body[k] for k in ("page", "perPage", "totalItems", "totalPages")} == {"page": 1, "perPage": 30, "totalItems": 1, "totalPages": 1}
    item = body["items"][0]
    assert sorted(item) == ["created", "data", "id", "level", "message"]
    assert (item["level"], item["message"], item["data"]) == (4, "careful", {"type": "app", "shop": "north"})


def test_filter_sort_and_paging(client, app, su):
    add(app, 0, "one", shop="north")
    add(app, 8, "two", shop="south", nested={"deep": 7})
    add(app, 8, "three", shop="north")

    def messages(**params):
        r = client.get(URL, headers=su, params=params)
        assert r.status_code == 200, r.text
        return [i["message"] for i in r.json()["items"]]

    assert messages(filter="level = 8", sort="message") == ["three", "two"]
    assert messages(filter='data.shop = "north"', sort="-message") == ["three", "one"]
    assert messages(filter="data.nested.deep = 7") == ["two"]
    assert messages(sort="message", perPage=1, page=2) == ["three"]
    assert client.get(URL, headers=su, params={"skipTotal": 1}).json()["totalItems"] == -1


@pytest.mark.parametrize("params", [{"filter": "nope = 1"}, {"filter": "level ="}, {"sort": "nope"}, {"filter": "secret.x = 1"}, {"filter": "level = 1 || " * 400}])
def test_a_bad_query_is_a_400(client, su, params):
    assert client.get(URL, headers=su, params=params).status_code == 400


def test_a_filter_cannot_inject_sql(client, app, su):
    add(app, 0, "kept")
    r = client.get(URL, headers=su, params={"filter": "message = \"x' OR '1'='1\""})
    assert r.status_code == 200 and r.json()["totalItems"] == 0
    r = client.get(URL, headers=su, params={"filter": "data.x') OR 1=1 -- = 1"})
    assert r.status_code == 400


def test_stats_count_per_hour(client, app, su):
    insert(app, "2026-01-31 11:15:00.000Z", 8)
    insert(app, "2026-01-31 11:45:00.000Z", 0)
    insert(app, "2026-01-31 12:00:00.000Z", 8)
    assert client.get(f"{URL}/stats", headers=su).json() == [
        {"total": 2, "date": "2026-01-31 11:00:00.000Z"},
        {"total": 1, "date": "2026-01-31 12:00:00.000Z"},
    ]
    assert client.get(f"{URL}/stats", headers=su, params={"filter": "level = 8"}).json() == [
        {"total": 1, "date": "2026-01-31 11:00:00.000Z"},
        {"total": 1, "date": "2026-01-31 12:00:00.000Z"},
    ]


def test_stats_refuse_a_bad_filter(client, su):
    r = client.get(f"{URL}/stats", headers=su, params={"filter": "nope = 1"})
    assert (r.status_code, r.json()["message"]) == (400, "Invalid filter format.")


def test_stats_without_entries_are_an_empty_list(client, su):
    assert client.get(f"{URL}/stats", headers=su).json() == []


def test_view_one(client, app, su):
    add(app, 0, "found")
    found = client.get(URL, headers=su).json()["items"][0]
    assert client.get(f"{URL}/{found['id']}", headers=su).json() == found
    assert client.get(f"{URL}/missing", headers=su).status_code == 404


def test_broken_data_does_not_break_the_list(client, app, su):
    insert(app, "2026-01-31 11:15:00.000Z", data="not json")
    assert client.get(URL, headers=su).json()["items"][0]["data"] == {}


def test_reading_the_logs_is_not_stored(client, app, su):
    assert client.get(URL, headers=su).status_code == 200
    assert client.get(f"{URL}/stats", headers=su).status_code == 200
    assert stored(app) == []


def test_failed_requests_to_the_logs_are_stored(client, app, su):
    client.get(URL)  # a stranger tries
    client.get(f"{URL}/missing", headers=su)
    client.get(URL, headers=su, params={"filter": "nope = 1"})
    messages = [r["message"] for r in stored(app)]
    assert messages[:2] == ["GET /api/logs", "GET /api/logs/missing"]
    assert len(messages) == 3 and messages[2].startswith("GET /api/logs?filter=")


def test_other_requests_are_still_stored(client, app):
    client.get("/api/health")
    assert [r["message"] for r in stored(app)] == ["GET /api/health"]


def test_clear_deletes_everything_and_leaves_a_trace(client, app, su):
    superuser = app.records("_superusers").all()[0]
    add(app, 0, "old")
    app.logs.add(0, "still waiting", {})  # not written yet
    assert client.delete(URL, headers=su).status_code == 204
    app.logs.flush()
    items = client.get(URL, headers=su).json()["items"]
    assert [(i["level"], i["message"], i["data"]["authId"]) for i in items] == [(4, "the logs were cleared", superuser.id)]


def test_clear_gives_the_disk_space_back(client, app, su):
    big = "x" * 4000
    for i in range(3000):
        app.logs.add(0, f"{i} {big}", {})
    app.logs.flush()
    def on_disk():  # the WAL file counts: VACUUM writes a whole copy there first
        return sum(f.stat().st_size for f in app.data_dir.glob("auxiliary.db*"))

    before = on_disk()
    assert client.delete(URL, headers=su).status_code == 204
    assert on_disk() < before / 10


def test_a_failed_vacuum_only_warns(client, app, su, monkeypatch, caplog):
    def fail():
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(app.logs.db, "vacuum", fail)
    add(app, 0, "old")
    assert client.delete(URL, headers=su).status_code == 204
    assert "can't make" in caplog.text


def test_the_answer_is_a_400_when_the_log_database_is_gone(client, app, su):
    db, app.logs.db = app.logs.db, None
    try:
        assert client.get(URL, headers=su).status_code == 400
        assert client.delete(URL, headers=su).status_code == 400
    finally:
        app.logs.db = db


def test_vacuum_is_refused_inside_a_transaction(app):
    with app.db.write(), pytest.raises(RuntimeError):
        app.db.vacuum()


def test_vacuum_leaves_a_nearly_full_disk_alone(app, monkeypatch):
    add(app, message="x" * 5000)
    monkeypatch.setattr("shutil.disk_usage", lambda path: SimpleNamespace(free=50_000))
    with pytest.raises(sqlite3.OperationalError, match="too little room"):
        app.logs.db.vacuum()


def test_the_logs_can_be_cleared_on_a_nearly_full_disk(client, app, su, monkeypatch, caplog):
    for _ in range(300):
        add(app, message="x" * 5000)
    monkeypatch.setattr("shutil.disk_usage", lambda path: SimpleNamespace(free=1 << 20))
    assert client.delete(URL, headers=su).status_code == 204
    assert (app.data_dir / "auxiliary.db").stat().st_size < 100_000 and "can't make" not in caplog.text
