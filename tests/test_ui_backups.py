"""The dashboard's backups and jobs, in a real browser."""

import logging
import zipfile

import pytest
from conftest import refused
from playwright.sync_api import expect


def make_zip(path):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("data.db", "x")
    return path


def opened(tab):
    tab.goto("#/backups")
    expect(tab.get_by_role("heading", level=1)).to_have_text("Backups")


def crons(tab):
    token = tab.evaluate("JSON.parse(sessionStorage.getItem('pybase-login')).token")
    return tab.request.get("../api/crons", headers={"Authorization": token}).text()


def confirm(tab, action, key):
    dialog = tab.get_by_role("alertdialog")
    dialog.get_by_role("textbox").fill(key)
    dialog.get_by_role("button", name=action).click()


def test_make_one_with_a_name_and_without(app, tab):
    opened(tab)
    expect(tab.get_by_text("No backups yet.")).to_be_visible()
    tab.get_by_label("Name").fill("first.zip")
    tab.get_by_role("button", name="Make a backup").click()
    expect(tab.get_by_role("button", name="Delete first.zip")).to_be_visible(timeout=20_000)
    expect(tab.locator("#message")).to_have_text("The backup is made.")
    tab.get_by_role("button", name="Make a backup").click()
    expect(tab.locator("tbody tr")).to_have_count(2, timeout=20_000)
    assert {b["key"] for b in app.backups.list()} >= {"first.zip"}


def test_a_bad_name_is_shown_next_to_its_input(tab):
    opened(tab)
    tab.get_by_label("Name").fill("Not Valid!")
    tab.get_by_role("button", name="Make a backup").click()
    expect(tab.get_by_label("Name")).to_have_attribute("aria-invalid", "true")
    refused(tab)


def test_download(app, tab):
    app.backups.create("get.zip")
    opened(tab)
    with tab.expect_download() as download:
        tab.get_by_role("button", name="Download get.zip").click()
    assert download.value.suggested_filename == "get.zip"
    assert zipfile.is_zipfile(download.value.path())
    assert "token=" in download.value.url


def test_upload(app, tab, tmp_path):
    opened(tab)
    tab.get_by_label("Zip file").set_input_files(make_zip(tmp_path / "mine.zip"))
    tab.get_by_role("button", name="Upload the backup").click()
    expect(tab.get_by_role("button", name="Delete mine.zip")).to_be_visible()
    assert "mine.zip" in [b["key"] for b in app.backups.list()]


def test_upload_refuses_what_is_not_a_zip(tab, tmp_path):
    (tmp_path / "fake.zip").write_text("not a zip")
    opened(tab)
    tab.get_by_label("Zip file").set_input_files(tmp_path / "fake.zip")
    tab.get_by_role("button", name="Upload the backup").click()
    expect(tab.get_by_label("Zip file")).to_have_attribute("aria-invalid", "true")
    tab.errors.clear()


def test_delete_needs_the_name(app, tab):
    app.backups.create("old.zip")
    opened(tab)
    tab.get_by_role("button", name="Delete old.zip").click()
    dialog = tab.get_by_role("alertdialog")
    dialog.get_by_role("textbox").fill("wrong")
    dialog.get_by_role("button", name="Delete backup").click()
    expect(dialog).to_be_visible()  # the name doesn't fit
    dialog.get_by_role("button", name="Cancel").click()
    assert [b["key"] for b in app.backups.list()] == ["old.zip"]
    tab.get_by_role("button", name="Delete old.zip").click()
    confirm(tab, "Delete backup", "old.zip")
    expect(tab.get_by_text("No backups yet.")).to_be_visible()


def test_a_scheduled_backup_can_be_confirmed_with_its_name(app, tab):
    app.backups.folder.mkdir(exist_ok=True)
    make_zip(app.backups.folder / "@auto_pb_backup_x.zip")
    opened(tab)
    expect(tab.locator("tbody")).to_contain_text("scheduled")
    tab.get_by_role("button", name="Delete @auto_pb_backup_x.zip").click()
    confirm(tab, "Delete backup", "@auto_pb_backup_x.zip")
    expect(tab.get_by_text("No backups yet.")).to_be_visible()


def test_restore_brings_the_old_data_back(app, tab):
    """The server restarts and keeps its port, so this also shows that the page finds it again."""
    record = app.records("public").create({"title": "before"})
    opened(tab)
    tab.get_by_label("Name").fill("snap.zip")
    tab.get_by_role("button", name="Make a backup").click()
    expect(tab.get_by_role("button", name="Restore snap.zip")).to_be_visible(timeout=20_000)
    app.records("public").update(record.id, {"title": "after"})
    tab.get_by_role("button", name="Restore snap.zip").click()
    confirm(tab, "Replace all data", "snap.zip")
    expect(tab.locator("#message")).to_contain_text("The backup is restored", timeout=60_000)
    tab.errors[:] = [e for e in tab.errors if "ERR_" not in e and "Failed to load" not in e]
    row = tab.request.get(f"../api/collections/public/records/{record.id}")
    assert row.json()["title"] == "before"


def test_the_schedule_is_saved(app, tab):
    opened(tab)
    schedule = tab.get_by_role("region", name="Schedule", exact=True)
    expect(schedule.get_by_label("When, as a cron expression")).to_be_hidden()
    schedule.get_by_label("Make backups").select_option("0 2 * * *")
    schedule.get_by_label("How many to keep").fill("7")
    schedule.get_by_role("button", name="Save the schedule").click()
    expect(tab.locator("#message")).to_have_text("The schedule is saved.")
    assert "__pbAutoBackup__" in crons(tab)
    expect(schedule.get_by_label("Make backups")).to_have_value("0 2 * * *")
    expect(schedule.get_by_label("How many to keep")).to_have_value("7")

    schedule.get_by_label("Make backups").select_option("")
    with tab.expect_response(lambda r: r.request.method == "PATCH"):
        schedule.get_by_role("button", name="Save the schedule").click()
    assert "__pbAutoBackup__" not in crons(tab)


def test_another_time_needs_a_valid_expression(tab):
    opened(tab)
    schedule = tab.get_by_role("region", name="Schedule", exact=True)
    schedule.get_by_label("Make backups").select_option("custom")
    expression = schedule.get_by_label("When, as a cron expression")
    expression.fill("nonsense")
    schedule.get_by_role("button", name="Save the schedule").click()
    expect(expression).to_have_attribute("aria-invalid", "true")
    refused(tab)
    expression.fill("15 3 * * *")
    schedule.get_by_role("button", name="Save the schedule").click()
    expect(tab.locator("#message")).to_have_text("The schedule is saved.")
    assert "15 3 * * *" in crons(tab)
    expect(schedule.get_by_label("Make backups")).to_have_value("custom")


def test_another_time_cannot_be_empty(tab):
    opened(tab)
    schedule = tab.get_by_role("region", name="Schedule", exact=True)
    schedule.get_by_label("Make backups").select_option("custom")
    schedule.get_by_role("button", name="Save the schedule").click()
    assert schedule.get_by_label("When, as a cron expression").evaluate("node => node.validity.valueMissing") is True
    expect(tab.locator("#message")).not_to_have_text("The schedule is saved.")


def test_a_backup_that_ends_later_leaves_another_page_alone(tab, app):
    opened(tab)
    release = []
    tab.route("**/api/backups", lambda route: release.append(route) if route.request.method == "POST" else route.continue_())
    tab.get_by_role("button", name="Make a backup").click()
    tab.wait_for_timeout(100)
    tab.get_by_role("link", name="Settings").click()
    name = tab.get_by_role("region", name="Application").get_by_label("Name", exact=True)
    name.fill("Typed but not saved")
    release[0].fulfill(status=204)
    expect(tab.locator("#message")).to_have_text("The backup is made.")
    expect(name).to_have_value("Typed but not saved")


def answer_after_restore(tab, app, logs, restore=lambda route: route.fulfill(status=204)):
    """Pretend that a restore has happened. `logs` handles the requests for the logs, which the page waits for."""
    app.backups.create("snap.zip")
    tab.add_init_script("const real = window.setTimeout; window.setTimeout = (f, ms, ...a) => real(f, ms === 500 ? 1 : ms, ...a)")
    opened(tab)
    tab.route("**/api/backups/snap.zip/restore", restore)
    tab.route("**/api/logs?*", logs)
    tab.get_by_role("button", name="Restore snap.zip").click()
    confirm(tab, "Replace all data", "snap.zip")


def test_a_restore_whose_server_stays_away_says_so(tab, app):
    answer_after_restore(tab, app, lambda route: route.abort())
    expect(tab.locator(".links .error")).to_contain_text("hasn't answered for 2 minutes", timeout=20_000)
    assert all("ERR_FAILED" in e for e in tab.errors)
    tab.errors.clear()


def test_a_restore_that_failed_says_so(tab, app):
    message = "the backup wasn't restored, the old data is back: RuntimeError: broken"
    answer_after_restore(tab, app, lambda route: route.fulfill(json={"items": [{"message": message}]}))
    expect(tab.locator(".links .error")).to_contain_text("The restore failed, and the old data is back.")


@pytest.mark.parametrize("worked", [True, False])
def test_addresses_that_visitors_ask_for_dont_change_the_result(tab, app, client, worked):
    said = ["the server runs with the restored data", "the backup wasn't restored, the old data is back: RuntimeError: broken"]

    def restore(route):
        logging.getLogger("pybase").warning(said[0] if worked else said[1])
        client.get(f"/api/{said[1] if worked else said[0]}")
        app.logs.flush()  # they are written up to 3 seconds later, and this page doesn't wait that long
        route.fulfill(status=204)

    answer_after_restore(tab, app, lambda route: route.fallback(), restore)
    if worked:
        expect(tab.locator("#message")).to_contain_text("The backup is restored")
    else:
        expect(tab.locator(".links .error")).to_contain_text("The restore failed, and the old data is back.")


def test_the_jobs_are_listed_and_can_be_started(tab):
    tab.goto("#/jobs")
    jobs = tab.get_by_role("region", name="Scheduled jobs")
    expect(jobs.get_by_role("row", name="__pbLogsCleanup__")).to_contain_text("0 */6 * * *")
    jobs.get_by_role("button", name="Start __pbOTPCleanup__ now").click()
    expect(tab.locator("#message")).to_contain_text("__pbOTPCleanup__ was started")
