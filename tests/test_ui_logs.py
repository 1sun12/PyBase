"""The dashboard's logs, in a real browser."""

import json

import pytest
from conftest import refused
from playwright.sync_api import expect

HOSTILE = "<img src=x onerror=window.hacked=1>"


@pytest.fixture
def entries(app):
    """Log entries in the database that the server reads too."""
    rows = [
        (0, "GET /api/a", {"type": "request", "status": 200, "url": "/api/a"}, "2026-01-31 10:15:00.000Z"),
        (4, "careful now", {"type": "app", "logger": "pybase.shop"}, "2026-01-31 10:45:00.000Z"),
        (8, "GET /api/missing", {"type": "request", "status": 404, "url": "/api/missing"}, "2026-01-31 12:00:00.000Z"),
        (8, f"GET /{HOSTILE}", {"type": "request", "status": 400, "url": f"/{HOSTILE}", "userAgent": HOSTILE}, "2026-01-31 12:30:00.000Z"),
    ]
    with app.logs.db.write() as tx:
        tx.execute("DELETE FROM _logs")
        tx.executemany("INSERT INTO _logs (level, message, data, created) VALUES (?, ?, ?, ?)", [(a, b, json.dumps(c), d) for a, b, c, d in rows])


def rows(tab):
    return tab.get_by_role("region", name="Log entries").locator("tbody tr")


def opened(tab, address="#/logs"):
    tab.goto(address)
    expect(tab.get_by_role("heading", level=1)).to_have_text("Logs")


def test_the_newest_come_first(tab, entries):
    opened(tab)
    expect(rows(tab)).to_have_count(4)
    expect(rows(tab).nth(1).locator("td")).to_have_text(["2026-01-31 12:00:00.000", "error", "404", "GET /api/missing"])
    expect(rows(tab).last).to_contain_text("info")
    expect(tab.get_by_role("link", name="Logs", exact=True)).to_have_attribute("aria-current", "page")


def test_what_a_visitor_sent_is_only_text(tab, client, app):
    with app.logs.db.write() as tx:
        tx.execute("DELETE FROM _logs")
    client.get(f"/{HOSTILE}", headers={"User-Agent": HOSTILE, "Referer": HOSTILE})  # a real request, through the real log
    app.logs.flush()
    opened(tab)
    tab.get_by_role("link", name=HOSTILE).click()
    expect(tab.get_by_role("heading", level=1)).to_have_text(f"GET /{HOSTILE}")
    expect(tab.locator("pre")).to_contain_text(f'"userAgent": "{HOSTILE}"')
    assert tab.locator("img").count() == 0 and tab.evaluate("window.hacked") is None
    tab.get_by_role("link", name="All logs").click()
    expect(tab.get_by_role("heading", level=1)).to_have_text("Logs")


def test_an_entry_can_be_copied(tab, entries):
    tab.context.grant_permissions(["clipboard-read", "clipboard-write"])
    opened(tab)
    tab.get_by_role("link", name="GET /api/missing").click()
    tab.get_by_role("button", name="Copy all data").click()
    expect(tab.locator("#message")).to_have_text("Copied.")
    assert json.loads(tab.evaluate("navigator.clipboard.readText()"))["data"]["status"] == 404


def test_filter_and_errors_stay_in_the_address(tab, entries):
    opened(tab)
    tab.get_by_label("Filter").fill('message ~ "careful" || message ~ "missing" // a comment')
    tab.get_by_role("button", name="Filter").click()
    expect(rows(tab)).to_have_count(2)
    tab.get_by_label("Only errors").check()
    expect(rows(tab)).to_have_count(1)  # the || stays inside
    expect(rows(tab)).to_contain_text("GET /api/missing")
    tab.reload()
    expect(tab.get_by_label("Only errors")).to_be_checked()
    expect(rows(tab)).to_have_count(1)


def test_a_bad_filter_is_explained_next_to_it(tab, entries):
    opened(tab)
    tab.get_by_label("Filter").fill("nope = 1")
    tab.get_by_role("button", name="Filter").click()
    expect(tab.get_by_label("Filter")).to_have_attribute("aria-invalid", "true")
    expect(tab.locator(".filter .error")).to_contain_text("The names are id, created")
    refused(tab)


def test_a_bar_of_the_chart_shows_its_hour(tab, entries):
    opened(tab)
    bars = tab.get_by_role("group", name="Entries per hour").get_by_role("button")
    expect(bars).to_have_count(48)
    assert [b for b in bars.evaluate_all("nodes => nodes.filter((n) => !n.disabled).map((n) => n.ariaLabel)")] == [
        "2026-01-31 10:00, 2 entries", "2026-01-31 12:00, 2 entries",
    ]  # fmt: skip
    tab.get_by_role("button", name="2026-01-31 10:00").click()
    expect(rows(tab)).to_have_count(2)
    expect(rows(tab).first).to_contain_text("careful now")
    chosen = tab.get_by_role("button", name="2026-01-31 10:00")
    expect(chosen).to_have_attribute("aria-pressed", "true")
    chosen.focus()
    tab.keyboard.press("Enter")
    expect(rows(tab)).to_have_count(4)


def test_deleting_asks_first(tab, entries):
    opened(tab)
    tab.get_by_role("button", name="Delete all logs").click()
    dialog = tab.get_by_role("alertdialog")
    dialog.get_by_role("button", name="Cancel").click()
    expect(rows(tab)).to_have_count(4)
    expect(tab.get_by_role("button", name="Delete all logs")).to_be_focused()
    tab.get_by_role("button", name="Delete all logs").click()
    dialog.get_by_role("button", name="Delete all logs").click()
    expect(tab.locator("#message")).to_have_text("The logs are deleted.")
    expect(tab.get_by_text("GET /api/missing")).to_have_count(0)


def test_deleting_does_not_leave_a_page_opened_meanwhile(tab, entries):
    opened(tab)
    waiting = []
    tab.route("**/api/logs", lambda route: waiting.append(route))
    tab.get_by_role("button", name="Delete all logs").click()
    tab.get_by_role("alertdialog").get_by_role("button", name="Delete all logs").click()
    tab.get_by_role("link", name="Jobs", exact=True).click()
    expect(tab.get_by_role("heading", level=1)).to_have_text("Jobs")
    waiting[0].continue_()
    expect(tab.locator("#message")).to_have_text("The logs are deleted.")
    expect(tab.get_by_role("heading", level=1)).to_have_text("Jobs")
    assert tab.url.endswith("#/jobs")


def test_a_failed_delete_says_so(tab, entries):
    opened(tab)
    tab.route("**/api/logs", lambda route: route.fulfill(status=400, json={"message": "Failed to clear the logs."}))
    tab.get_by_role("button", name="Delete all logs").click()
    tab.get_by_role("alertdialog").get_by_role("button", name="Delete all logs").click()
    expect(tab.get_by_role("alert")).to_have_text("Failed to clear the logs.")
    refused(tab)


def test_pages(app, tab):
    with app.logs.db.write() as tx:
        tx.execute("DELETE FROM _logs")
        tx.executemany("INSERT INTO _logs (message, created) VALUES (?, '2026-01-31 13:00:00.000Z')", [(f"m{i}",) for i in range(51)])
    opened(tab)
    expect(tab.get_by_text("1–50 of 51 entries")).to_be_visible()
    tab.get_by_role("button", name="Next").click()
    expect(rows(tab)).to_have_count(1)
    expect(tab.get_by_role("button", name="Next")).to_be_disabled()
    tab.get_by_role("button", name="Previous").click()
    expect(rows(tab)).to_have_count(50)
