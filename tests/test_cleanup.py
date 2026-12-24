"""PyBase's own scheduled jobs: what they delete, and what they leave alone."""

import sqlite3
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest

from pybase.core import cleanup
from pybase.core import collection as C

JOBS = {"__pbLogsCleanup__": "0 */6 * * *", "__pbOTPCleanup__": "0 * * * *", "__pbMFACleanup__": "0 * * * *", "__pbDBOptimize__": "0 */12 * * *", "__pbWebhooks__": "* * * * *"}


def age(**delta):
    t = datetime.now(UTC) - timedelta(**delta)
    return t.strftime("%Y-%m-%d %H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


def add_log(app, created, level=0, message="entry"):
    with app.logs.db.write() as tx:
        tx.execute("INSERT INTO _logs (level, message, data, created) VALUES (?, ?, '{}', ?)", (level, message, created))


def messages(app):
    app.logs.flush()
    return [r[0] for r in app.logs.db.reader().execute("SELECT message FROM _logs ORDER BY rowid")]


def run(app, job_id):
    """A job, in this thread, so that the test knows when it's done."""
    next(j for j in app.cron.jobs() if j.id == job_id).function()


def test_the_jobs_are_listed_last(client, app, su):
    app.cron.add("mine", "@daily", lambda: None)
    found = client.get("/api/crons", headers=su).json()
    assert found[0]["id"] == "mine"
    assert {j["id"]: j["expression"] for j in found[1:]} == JOBS


def test_a_job_can_be_removed_or_replaced(app):
    app.cron.remove("__pbOTPCleanup__")
    app.cron.add("__pbDBOptimize__", "@daily", lambda: None)
    found = {j.id: j.expression for j in app.cron.jobs()}
    assert "__pbOTPCleanup__" not in found and found["__pbDBOptimize__"] == "0 0 * * *"


def test_old_logs_are_deleted_and_recent_ones_stay(app):
    app.save_settings({"logs": {"maxDays": 3}})
    add_log(app, age(days=4), message="old")
    add_log(app, age(days=2), message="recent")
    run(app, "__pbLogsCleanup__")
    assert messages(app) == ["recent"]


def test_the_logs_job_vacuums_only_after_many_deletions(app, monkeypatch):
    calls = []
    monkeypatch.setattr(app.logs, "vacuum", lambda: calls.append(1))
    monkeypatch.setattr(cleanup, "VACUUM_AFTER", 3)
    add_log(app, age(days=100))
    add_log(app, age(days=100))
    run(app, "__pbLogsCleanup__")
    assert calls == []
    add_log(app, age(days=100))
    run(app, "__pbLogsCleanup__")
    assert calls == [1]
    add_log(app, age(days=100))
    run(app, "__pbLogsCleanup__")
    assert calls == [1]  # counting starts again


def test_a_lower_max_days_deletes_at_once(app):
    add_log(app, age(days=3), message="old")
    add_log(app, age(hours=1), message="recent")
    app.save_settings({"logs": {"maxDays": 1}})
    assert messages(app) == ["recent"]


def test_max_days_zero_deletes_everything(app):
    add_log(app, age(hours=1))
    app.save_settings({"logs": {"maxDays": 0}})
    assert messages(app) == []


def test_a_higher_min_level_deletes_what_it_would_not_store(app):
    add_log(app, age(hours=1), 0, "info")
    add_log(app, age(hours=1), 8, "error")
    app.save_settings({"logs": {"minLevel": 4}})
    assert messages(app) == ["error"]


def test_other_settings_leave_the_logs_alone(app):
    add_log(app, age(days=100), message="old")
    app.save_settings({"meta": {"appName": "new"}})
    assert messages(app) == ["old"]


def test_a_failing_log_database_does_not_break_the_settings(app, monkeypatch, caplog):
    def fail():
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(app.logs.db, "write", fail)
    app.save_settings({"logs": {"maxDays": 1}})
    assert app.settings["logs"]["maxDays"] == 1
    assert "can't delete old entries" in caplog.text


@pytest.fixture
def record(app):
    return app.records("users").create({"email": "ann@example.com", "password": "a-long-password"})


def insert_row(app, table, record, created, **data):
    with app.db.write() as tx:
        columns = {"id": data.pop("id"), "collectionRef": record.collection["id"], "recordRef": record.id, "created": created, "updated": created} | data
        names = ", ".join(f"`{k}`" for k in columns)
        tx.execute(f"INSERT INTO `{table}` ({names}) VALUES ({', '.join('?' * len(columns))})", tuple(columns.values()))


def ids(app, table):
    return {r[0] for r in app.db.reader().execute(f"SELECT id FROM `{table}`")}


def test_expired_codes_are_deleted_per_collection(app, record):
    insert_row(app, "_otps", record, age(seconds=200), id="expired", password="x")
    insert_row(app, "_otps", record, age(seconds=100), id="valid", password="x")  # 180 seconds is the default
    run(app, "__pbOTPCleanup__")
    assert ids(app, "_otps") == {"valid"}


def test_a_longer_duration_of_the_collection_counts(app, record):
    col = C.find(app.db.reader(), "users")
    col["options"]["otp"]["duration"] = 3600
    with app.db.write() as tx:
        C.save(tx, col)
    insert_row(app, "_otps", record, age(seconds=200), id="valid", password="x")
    run(app, "__pbOTPCleanup__")
    assert ids(app, "_otps") == {"valid"}


def test_expired_mfa_sessions_are_deleted(app, record):
    insert_row(app, "_mfas", record, age(seconds=601), id="expired", method="password")
    insert_row(app, "_mfas", record, age(seconds=500), id="valid", method="password")
    run(app, "__pbMFACleanup__")
    assert ids(app, "_mfas") == {"valid"}


@pytest.mark.parametrize(("table", "option"), [("_otps", "otp"), ("_mfas", "mfa")])
@pytest.mark.parametrize("duration", [10**15, -(10**15)])
def test_an_odd_duration_in_one_collection_stops_no_cleanup(client, app, su, record, table, option, duration):
    """While the feature is off, its duration isn't checked."""
    body = {"name": "aaa", "type": "auth", option: {"duration": duration}}
    assert client.post("/api/collections", headers=su, json=body).status_code == 200
    insert_row(app, table, record, age(days=1), id="expired", **({"password": "x"} if table == "_otps" else {"method": "password"}))
    run(app, "__pbOTPCleanup__" if table == "_otps" else "__pbMFACleanup__")
    assert ids(app, table) == set()


def test_the_mail_limit_of_a_code_survives_the_cleanup(client, app, record):
    """The limits are counted in memory, not in the rows that the job deletes."""
    for _ in range(20):
        assert app.limiter.allow(("otp-mail", record.id), 20, 3600)
    run(app, "__pbOTPCleanup__")
    assert not app.limiter.allow(("otp-mail", record.id), 20, 3600)


def test_optimize_runs_on_both_databases(app, monkeypatch):
    calls = []
    for db in (app.db, app.logs.db):
        for name in ("checkpoint", "optimize"):
            real = getattr(db, name)
            monkeypatch.setattr(db, name, lambda db=db, name=name, real=real: (calls.append((db.path, name)), real()))
    add_log(app, age(hours=1))
    run(app, "__pbDBOptimize__")
    assert sorted(calls) == sorted((db.path, name) for db in (app.db, app.logs.db) for name in ("checkpoint", "optimize"))


def test_a_checkpoint_shortens_the_wal_file(app):
    for i in range(200):
        add_log(app, age(hours=1), message=f"{i}" * 100)
    wal = app.data_dir / "auxiliary.db-wal"
    assert wal.stat().st_size > 0
    app.logs.db.checkpoint()
    assert wal.stat().st_size == 0


def test_a_checkpoint_does_not_hold_up_saves_during_a_long_read(app, record):
    reader = sqlite3.connect(app.data_dir / "data.db")
    reader.execute("BEGIN")
    reader.execute("SELECT count(*) FROM users").fetchall()
    app.records("users").update(record.id, {"name": "a"})
    try:
        started = time.monotonic()
        app.db.checkpoint()
        app.records("users").update(record.id, {"name": "b"})
        assert time.monotonic() - started < 2
    finally:
        reader.close()


@pytest.mark.parametrize("days", [400_000, 730_000, 10**7, 2**53 - 1])  # back to the years 931 and 28, and further than dates go
def test_a_huge_max_days_deletes_nothing_and_breaks_nothing(app, days):
    add_log(app, age(days=100), message="old")
    app.save_settings({"logs": {"maxDays": days}})
    assert app.settings["logs"]["maxDays"] == days
    run(app, "__pbLogsCleanup__")
    assert messages(app) == ["old"]


def test_entries_still_waiting_go_with_the_settings_change(app):
    app.logs.add(0, "waiting", {})
    app.save_settings({"logs": {"maxDays": 0}})
    assert messages(app) == []


def test_optimize_only_warns_when_it_fails(app, monkeypatch, caplog):
    def fail():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(app.db, "optimize", fail)
    run(app, "__pbDBOptimize__")
    assert "can't optimize" in caplog.text


def test_the_jobs_do_nothing_without_open_databases(tmp_path):
    from pybase.core.app import App

    app = App(tmp_path / "pb_data")
    for job in app.cron.jobs():
        job.function()
    assert not (tmp_path / "pb_data").exists()


def test_writes_go_on_after_the_jobs(app, record):
    finished = threading.Event()
    app.cron.add("__pbDBOptimize__", "@daily", lambda: (cleanup.optimize_databases(app), finished.set()))
    assert app.cron.run("__pbDBOptimize__") and finished.wait(10)
    app.cron.stop()
    app.records("users").update(record.id, {"name": "Ann"})
    add_log(app, age(hours=1), message="written")
    assert "written" in messages(app)
