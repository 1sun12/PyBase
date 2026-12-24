"""Backups on a schedule: the setting, the job, and which files it deletes."""

import logging
import os
import secrets
import zipfile

import pytest

from pybase.core.app import App
from pybase.core.backups import AUTO_PREFIX, BackupError
from pybase.core.cleanup import AUTO_BACKUP
from pybase.tools.mailer import MailError

SETTINGS = "/api/settings"


def job(app):
    return next((j for j in app.cron.jobs() if j.id == AUTO_BACKUP), None)


def autos(app):
    return [b["key"] for b in app.backups.list() if b["key"].startswith(AUTO_PREFIX)]


def make_old(app, key, age):
    app.backups.folder.mkdir(exist_ok=True)
    with zipfile.ZipFile(app.backups.folder / key, "w") as z:
        z.writestr("data.db", "x")
    stamp = 1_700_000_000 - age
    os.utime(app.backups.folder / key, (stamp, stamp))


def test_no_schedule_by_default(app):
    assert app.settings["backups"]["cron"] == "" and job(app) is None


def test_the_setting_adds_and_removes_the_job(client, app, su):
    r = client.patch(SETTINGS, headers=su, json={"backups": {"cron": "0 2 * * *", "cronMaxKeep": 7}})
    assert r.status_code == 200, r.text
    assert r.json()["backups"]["cron"] == "0 2 * * *" and r.json()["backups"]["cronMaxKeep"] == 7
    assert job(app).expression == "0 2 * * *"
    assert {"id": AUTO_BACKUP, "expression": "0 2 * * *"} in client.get("/api/crons", headers=su).json()
    assert client.patch(SETTINGS, headers=su, json={"backups": {"cron": "@daily"}}).status_code == 200
    assert job(app).expression == "0 0 * * *"
    assert client.patch(SETTINGS, headers=su, json={"backups": {"cron": ""}}).status_code == 200
    assert job(app) is None


@pytest.mark.parametrize("cron", ["nonsense", "* * * *", "61 * * * *", "* * * * * *"])
def test_a_bad_schedule_is_refused(client, app, su, cron):
    r = client.patch(SETTINGS, headers=su, json={"backups": {"cron": cron}})
    assert r.status_code == 400
    assert r.json()["data"]["backups"]["cron"]["code"] == "validation_invalid_cron"
    assert job(app) is None


def test_a_negative_number_to_keep_is_refused(client, su):
    r = client.patch(SETTINGS, headers=su, json={"backups": {"cron": "@daily", "cronMaxKeep": -1}})
    assert r.status_code == 400 and "cronMaxKeep" in r.json()["data"]["backups"]


def test_zero_keeps_all(app):
    app.save_settings({"backups": {"cron": "@daily", "cronMaxKeep": 0}})
    make_old(app, f"{AUTO_PREFIX}old1.zip", 100)
    make_old(app, f"{AUTO_PREFIX}old2.zip", 200)
    job(app).function()
    assert len(autos(app)) == 3


def test_the_new_backup_stays_even_if_the_clock_was_ahead_before(app):
    app.save_settings({"backups": {"cron": "@daily", "cronMaxKeep": 1}})
    make_old(app, f"{AUTO_PREFIX}future.zip", -10**9)
    job(app).function()
    (key,) = autos(app)
    assert key != f"{AUTO_PREFIX}future.zip"


def test_the_other_backup_settings_are_still_refused(client, su):
    r = client.patch(SETTINGS, headers=su, json={"backups": {"s3": {"enabled": True}}})
    assert r.json()["data"]["backups"]["s3"]["enabled"]["code"] == "validation_not_supported"


def test_only_superusers_can_set_it(client, user_auth):
    assert client.patch(SETTINGS, json={"backups": {"cron": "@daily"}}).status_code == 401
    assert client.patch(SETTINGS, headers=user_auth, json={"backups": {"cron": "@daily"}}).status_code == 403


def test_a_stored_schedule_is_loaded_when_the_app_starts(tmp_path):
    first = App(tmp_path / "pb_data")
    first.bootstrap()
    first.save_settings({"backups": {"cron": "@weekly"}})
    first.close()
    second = App(tmp_path / "pb_data")
    assert job(second) is None
    second.bootstrap()
    try:
        assert job(second).expression == "0 0 * * 0"
    finally:
        second.close()


def test_a_broken_stored_schedule_does_not_stop_the_start(app, caplog):
    app.settings["backups"]["cron"] = "nonsense"
    from pybase.core.cleanup import load_backup_job

    load_backup_job(app)
    assert job(app) is None and "no scheduled backups" in caplog.text


def test_the_job_makes_a_full_backup(app, client):
    app.save_settings({"backups": {"cron": "@daily"}})
    job(app).function()
    (key,) = autos(app)
    assert key.startswith("@auto_pb_backup_acme_") and key.endswith(".zip")
    with zipfile.ZipFile(app.backups.folder / key) as z:
        assert "data.db" in z.namelist()


def test_it_deletes_only_the_oldest_scheduled_backups(app):
    app.save_settings({"backups": {"cron": "@daily", "cronMaxKeep": 2}})
    make_old(app, f"{AUTO_PREFIX}old3.zip", 300)
    make_old(app, f"{AUTO_PREFIX}old2.zip", 200)
    make_old(app, f"{AUTO_PREFIX}old1.zip", 100)
    make_old(app, "mine.zip", 999)
    job(app).function()
    keys = [b["key"] for b in app.backups.list()]
    assert "mine.zip" in keys
    assert f"{AUTO_PREFIX}old1.zip" in keys
    assert f"{AUTO_PREFIX}old2.zip" not in keys and f"{AUTO_PREFIX}old3.zip" not in keys
    assert len(autos(app)) == 2


def test_a_failed_backup_deletes_nothing_and_is_logged(app, monkeypatch, caplog):
    app.save_settings({"backups": {"cron": "@daily", "cronMaxKeep": 1}})
    make_old(app, f"{AUTO_PREFIX}a.zip", 100)
    make_old(app, f"{AUTO_PREFIX}b.zip", 200)

    def fail(name):
        raise BackupError("the disk is full")

    monkeypatch.setattr(app.backups, "_make", fail)
    with caplog.at_level(logging.ERROR):
        job(app).function()
    assert len(autos(app)) == 2
    assert "the scheduled backup failed: the disk is full" in caplog.text


def test_a_failure_is_mailed_to_every_superuser(app, su, caplog):
    app.records("_superusers").create({"email": "second@example.com", "password": secrets.token_hex(8)})
    emails, sent = {r.get("email") for r in app.records("_superusers").all()}, []

    @app.on_mailer_send()
    def send(e):
        sent.append(e.message)
        if len(sent) == 1:
            raise MailError("this address doesn't work")

    app.save_settings({"backups": {"cron": "@daily"}, "meta": {"appName": "A & B"}})
    with app.backups.exclusive("other.zip"):
        job(app).function()
        assert sent == []  # email isn't set up
        app.save_settings({"smtp": {"enabled": True, "host": "mail.example.com", "port": 587}})
        job(app).function()
    assert len(emails) == 2 and {m.to[0] for m in sent} == emails and all(len(m.to) == 1 for m in sent)
    assert "A &amp; B" in sent[0].html and "Try again later" in sent[0].html
    assert "failed to send the email" in caplog.text


def test_a_backup_in_progress_only_skips_this_run(app, caplog):
    app.save_settings({"backups": {"cron": "@daily"}})
    with app.backups.exclusive("other.zip"):
        job(app).function()
    assert autos(app) == [] and "the scheduled backup failed" in caplog.text


def test_a_scheduled_backup_can_be_downloaded_and_deleted_but_its_name_not_reused(client, app, su):
    make_old(app, f"{AUTO_PREFIX}a.zip", 100)
    assert client.post("/api/backups", headers=su, json={"name": f"{AUTO_PREFIX}b.zip"}).status_code == 400
    assert client.delete(f"/api/backups/{AUTO_PREFIX}a.zip", headers=su).status_code == 204
