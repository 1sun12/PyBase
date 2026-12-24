"""Scheduled jobs. The time is set by the test, never waited for."""

import logging
import threading
from datetime import UTC, datetime, timedelta, timezone

import pytest

from pybase.tools.cron import Cron, parse


def at(*args):
    return datetime(*args, tzinfo=UTC)


def wait(cron):
    cron.stop()
    cron._halted.clear()


@pytest.mark.parametrize(("expression", "due", "not_due"), [
    ("* * * * *", [at(2026, 1, 1, 0, 0)], []),
    ("*/15 8-10 * * *", [at(2026, 1, 1, 9, 45)], [at(2026, 1, 1, 9, 40), at(2026, 1, 1, 11, 0)]),
    ("0 0 1,15 2-12/2 *", [at(2026, 4, 15)], [at(2026, 3, 15), at(2026, 4, 14)]),
    ("0 0 13 * 5", [at(2026, 2, 13)], [at(2026, 1, 13), at(2026, 2, 6)]),  # all five parts must match
    ("@weekly", [at(2026, 1, 4)], [at(2026, 1, 5)]),
    ("@daily", [datetime(2026, 1, 1, 2, 0, tzinfo=timezone(timedelta(hours=2)))], [at(2026, 1, 1, 2, 0)]),  # UTC
])  # fmt: skip
def test_schedules(expression, due, not_due):
    cron = Cron()
    cron.add("j", expression, lambda: None)
    (job,) = cron.jobs()
    assert all(job.is_due(t) for t in due) and not any(job.is_due(t) for t in not_due)


@pytest.mark.parametrize("expression", [
    "", "* * * *", "* * * * * *", "60 * * * *", "* 24 * * *", "* * 0 * *", "* * * 13 *", "* * * * 7", "5-1 * * * *", "*/0 * * * *",
    "1/2 * * * *", "a * * * *", "*  * * * *", "@secondly", "-1 * * * *", "1- * * * *", "1,,2 * * * *",
])  # fmt: skip
def test_invalid_schedules(expression):
    with pytest.raises(ValueError):
        parse(expression)


def test_add_replace_remove_and_order():
    cron = Cron()
    for job_id in ("__pb_own", "b", "a"):
        cron.add(job_id, "@daily", lambda: None)
    cron.add("b", "@hourly", lambda: None)
    assert [(j.id, j.expression) for j in cron.jobs()] == [("a", "0 0 * * *"), ("b", "0 * * * *"), ("__pb_own", "0 0 * * *")]
    cron.remove("b")
    cron.remove("missing")
    assert [j.id for j in cron.jobs()] == ["a", "__pb_own"]

    async def later():
        pass

    with pytest.raises(TypeError):
        cron.add("x", "@daily", later)
    with pytest.raises(ValueError):
        cron.add("x", "nope", lambda: None)


def test_a_failing_job_is_logged_and_stops_nothing(caplog):
    cron, ran = Cron(), []
    cron.add("bad", "* * * * *", lambda: 1 / 0)
    cron.add("good", "* * * * *", lambda: ran.append(1))
    cron.add("later", "0 3 * * *", lambda: ran.append(2))
    cron.tick(at(2026, 1, 1, 0, 0))
    wait(cron)
    assert ran == [1]
    assert any(r.levelno == logging.ERROR and r.exc_info for r in caplog.records)


def test_a_running_job_is_not_started_twice_and_stop_waits_for_it(caplog):
    cron, release, ran = Cron(), threading.Event(), []
    cron.add("slow", "* * * * *", lambda: (release.wait(5), ran.append(1)))
    assert cron.run("slow") and cron.run("slow") and not cron.run("missing")
    assert "hasn't finished" in caplog.text
    cron.stop(timeout=0.05)  # gives up on it
    assert ran == []
    release.set()
    cron.stop()
    assert ran == [1]
    cron.run("slow")  # stopped: nothing new starts
    cron.stop()
    assert ran == [1]


def test_the_api(client, app, su, user_auth):
    ran = threading.Event()
    app.cron.add("cleanup", "@daily", ran.set)
    assert client.get("/api/crons", headers=su).json()[0] == {"id": "cleanup", "expression": "0 0 * * *"}
    for headers, status in (({}, 401), (user_auth, 403)):
        assert client.get("/api/crons", headers=headers).status_code == status
        assert client.post("/api/crons/cleanup", headers=headers).status_code == status
    assert not ran.is_set()
    assert client.post("/api/crons/cleanup", headers=su).status_code == 204 and ran.wait(5)
    r = client.post("/api/crons/missing", headers=su)
    assert (r.status_code, r.json()["message"]) == (404, "Missing or invalid cron job.")


def test_serve_starts_and_stops_the_jobs(app, monkeypatch):
    from pybase.apis import serve

    seen = []
    monkeypatch.setattr(serve.uvicorn, "run", lambda *a, **k: seen.append(app.cron._ticker.is_alive()))
    serve.serve(app, None, "127.0.0.1:0")
    assert seen == [True] and app.cron._ticker is None and app.cron._halted.is_set()


def test_jobs_go_on_after_the_clock_was_set_back(monkeypatch):
    cron, ticks = Cron(), []
    # one minute after the other, then a second back over the edge of a minute, then half an hour back
    clock = [600.0, 660.0, 659.5, 720.0, 661.0 - 1800, 720.0 - 1800]
    monkeypatch.setattr("pybase.tools.cron.time.time", lambda: clock[0])
    monkeypatch.setattr(cron, "tick", lambda moment: ticks.append(moment.timestamp()))

    def wait(_seconds):
        clock.pop(0)
        return not clock

    monkeypatch.setattr(cron._halted, "wait", wait)
    cron._loop()
    assert ticks == [660.0, 720.0, 661.0 - 1800, 720.0 - 1800]
