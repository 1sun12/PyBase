"""The dashboard's webhooks, in a real browser."""

import re

from conftest import refused
from playwright.sync_api import expect


def stored(tab):
    token = tab.evaluate("JSON.parse(sessionStorage.getItem('pybase-login')).token")
    return tab.request.get("../api/settings", headers={"Authorization": token}).json()["webhooks"]


def add(tab, name="Search", url="https://example.com/hook"):
    part = tab.get_by_role("region", name="Add a webhook")
    part.get_by_label("Name").fill(name)
    part.get_by_label("Address").fill(url)
    part.get_by_label("public").check()
    part.get_by_role("button", name="Add the webhook").click()


def opened(tab):
    tab.goto("#/webhooks")
    expect(tab.get_by_role("heading", level=1)).to_have_text("Webhooks")


def test_add_one_and_see_its_secret_once(tab):
    opened(tab)
    expect(tab.get_by_text("No webhooks yet.")).to_be_visible()
    add(tab)
    secret = tab.locator(".secret")
    expect(secret).to_contain_text("Search is added")
    expect(secret.locator("pre")).to_contain_text("whsec_")
    tab.context.grant_permissions(["clipboard-read", "clipboard-write"])
    secret.get_by_role("button", name="Copy").click()
    expect(tab.locator("#message")).to_have_text("Copied.")
    assert tab.evaluate("navigator.clipboard.readText()") == secret.locator("pre").inner_text()
    secret.get_by_role("button", name="I have saved it").click()
    expect(tab.locator(".secret")).to_have_count(0)
    expect(tab.locator(".webhook h2")).to_have_text("Search")
    expect(tab.locator(".webhook")).to_contain_text("create, update, delete in public")
    assert "whsec_" not in tab.locator(".view").inner_text()
    assert stored(tab)[0]["name"] == "Search" and "secret" not in stored(tab)[0]


def test_other_webhooks_stay_when_one_is_added_or_deleted(tab):
    opened(tab)
    add(tab, "One")
    tab.get_by_role("button", name="I have saved it").click()
    expect(tab.locator(".webhook")).to_have_count(1)
    add(tab, "Two", "https://example.org/hook")
    tab.get_by_role("button", name="I have saved it").click()
    expect(tab.locator(".webhook")).to_have_count(2)
    one, two = stored(tab)
    assert (one["name"], two["name"]) == ("One", "Two") and one["id"] != two["id"]

    tab.get_by_role("button", name="Delete One").click()
    tab.get_by_role("alertdialog").get_by_role("button", name="Delete webhook").click()
    expect(tab.locator(".webhook")).to_have_count(1)
    assert [w["id"] for w in stored(tab)] == [two["id"]]


def test_a_second_one_added_while_the_secret_is_shown_keeps_the_first(tab):
    opened(tab)
    add(tab, "One")
    expect(tab.locator(".secret")).to_contain_text("One is added")
    add(tab, "Two", "https://example.org/hook")
    expect(tab.locator(".secret")).to_contain_text("Two is added")
    assert [w["name"] for w in stored(tab)] == ["One", "Two"]


def test_a_page_that_is_out_of_date_deletes_nothing(tab):
    opened(tab)
    add(tab, "One")
    tab.get_by_role("button", name="I have saved it").click()
    expect(tab.locator(".webhook")).to_have_count(1)
    token = tab.evaluate("JSON.parse(sessionStorage.getItem('pybase-login')).token")
    other = {"name": "Elsewhere", "url": "https://example.net/hook", "collections": ["public"], "events": ["create"]}
    r = tab.request.patch("../api/settings", headers={"Authorization": token}, data={"webhooks": [{"id": stored(tab)[0]["id"]}, other]})
    assert r.ok, r.text()
    tab.get_by_role("button", name="Switch One off").click()
    expect(tab.get_by_role("button", name="Switch One on")).to_be_visible()
    assert [(w["name"], w["enabled"]) for w in stored(tab)] == [("One", False), ("Elsewhere", True)]


def test_a_webhook_that_was_deleted_elsewhere_is_not_saved(tab):
    opened(tab)
    add(tab, "One")
    tab.get_by_role("button", name="I have saved it").click()
    tab.get_by_text("Edit One").click()
    token = tab.evaluate("JSON.parse(sessionStorage.getItem('pybase-login')).token")
    assert tab.request.patch("../api/settings", headers={"Authorization": token}, data={"webhooks": []}).ok
    card = tab.locator(".webhook")
    card.get_by_label("Name").fill("Mine")
    card.get_by_role("button", name="Save the webhook").click()
    expect(card.get_by_role("alert")).to_contain_text("This webhook was deleted in the meantime. Nothing was saved.")
    expect(card.get_by_label("Name")).to_have_value("Mine")
    tab.get_by_role("button", name="Switch One off").click()
    expect(card.locator("p.error").first).to_contain_text("This webhook was deleted")
    assert stored(tab) == []


def test_a_bad_address_is_shown_next_to_its_input(tab):
    opened(tab)
    add(tab, url="http://127.0.0.1:9/hook")
    address = tab.get_by_role("region", name="Add a webhook").get_by_label("Address")
    expect(address).to_have_attribute("aria-invalid", "true")
    expect(tab.locator(".error")).to_contain_text("webhook_hosts")
    assert stored(tab) == []
    refused(tab)


def test_it_needs_a_collection(tab):
    opened(tab)
    part = tab.get_by_role("region", name="Add a webhook")
    part.get_by_label("Name").fill("x")
    part.get_by_label("Address").fill("https://example.com/hook")
    part.get_by_role("button", name="Add the webhook").click()
    expect(part.locator(".error").first).to_be_visible()
    assert stored(tab) == []
    refused(tab)


def test_switch_off_and_on(tab):
    opened(tab)
    add(tab)
    tab.get_by_role("button", name="I have saved it").click()
    tab.get_by_role("button", name="Switch Search off").click()
    expect(tab.get_by_role("button", name="Switch Search on")).to_be_visible()
    assert stored(tab)[0]["enabled"] is False
    tab.get_by_role("button", name="Switch Search on").click()
    expect(tab.get_by_role("button", name="Switch Search off")).to_be_visible()
    assert stored(tab)[0]["enabled"] is True


def test_edit_one(tab):
    opened(tab)
    add(tab)
    tab.get_by_role("button", name="I have saved it").click()
    before = stored(tab)[0]
    tab.get_by_text("Edit Search").click()
    edit = tab.locator(".webhook details")
    edit.get_by_label("Name").fill("Index")
    edit.get_by_label("delete").uncheck()
    edit.get_by_role("button", name="Save the webhook").click()
    expect(tab.locator(".webhook h2")).to_have_text("Index")
    after = stored(tab)[0]
    assert after["id"] == before["id"] and after["events"] == ["create", "update"]


def test_views_and_system_collections_are_not_offered(tab, client, su):
    r = client.post("/api/collections", headers=su, json={"name": "titles", "type": "view", "viewQuery": "SELECT id, title FROM public"})
    assert r.status_code == 200, r.text
    opened(tab)
    part = tab.get_by_role("region", name="Add a webhook")
    expect(part.get_by_label("public")).to_be_visible()
    expect(part.get_by_label("titles")).to_have_count(0)
    expect(part.get_by_label("_otps")).to_have_count(0)
    expect(part.get_by_label("_superusers")).to_have_count(0)


def test_a_test_says_how_it_went(tab):
    """The answers are made up here, because the server process may not reach another host."""
    opened(tab)
    add(tab)
    tab.get_by_role("button", name="I have saved it").click()
    tab.route("**/api/settings/test/webhook", lambda route: route.fulfill(status=200, json={"status": 204}))
    tab.get_by_role("button", name="Send a test to Search").click()
    expect(tab.locator(".webhook [role=status]")).to_have_text("The receiver answered with 204.")
    tab.unroute("**/api/settings/test/webhook")
    tab.route("**/api/settings/test/webhook", lambda route: route.fulfill(status=400, json={"status": 400, "message": "Failed to send the test webhook: timed out.", "data": {}}))
    tab.get_by_role("button", name="Send a test to Search").click()
    expect(tab.locator(".webhook .error")).to_have_text("Failed to send the test webhook: timed out.")
    refused(tab)


def test_the_history_and_sending_one_again(app, tab):
    opened(tab)
    add(tab)
    tab.get_by_role("button", name="I have saved it").click()
    expect(tab.locator(".webhook")).to_have_count(1)
    webhook = stored(tab)[0]["id"]
    html = "<img src=x onerror=window.hacked=1>"
    rows = [
        ("msg_a", webhook, "waiting", 500, html, "2026-01-31 13:01:00.000Z", b"{}"),
        ("msg_b", webhook, "delivered", 204, "", "2026-01-31 13:02:00.000Z", None),
        ("msg_c", webhook, "failed", 0, "timed out", "2026-01-31 13:03:00.000Z", None),
        ("msg_d", "another", "failed", 0, "timed out", "2026-01-31 13:04:00.000Z", None),
    ]
    with app.logs.db.write() as tx:
        tx.executemany(
            "INSERT INTO _webhookDeliveries (id, webhook, event, state, status, error, tries, created, updated, nextTry, body) "
            "VALUES (?1, ?2, 'record.create', ?3, ?4, ?5, 1, ?6, ?6, ?6, ?7)", rows)  # fmt: skip
    tab.get_by_role("button", name="History of Search").click()
    table = tab.get_by_role("region", name="Deliveries").locator("tbody tr")
    expect(table).to_have_count(3)
    expect(table.nth(0)).to_contain_text("timed out, given up")
    expect(table.nth(1)).to_contain_text("delivered, answered with 204")
    expect(table.nth(2)).to_contain_text(f"{html}, next try at 2026-01-31 13:01:00")
    expect(tab.get_by_role("button", name="Send again")).to_have_count(1)  # only the one whose content is still there
    assert tab.locator(".webhook img").count() == 0 and tab.evaluate("window.hacked") is None

    # made up, because the server may not reach another host in the tests
    tab.route(re.compile("deliveries/msg_a/retry$"), lambda route: route.fulfill(json={"state": "waiting", "error": "answered with 503"}))
    tab.get_by_role("button", name="Send again").click()
    expect(tab.locator(".webhook [role=status]")).to_have_text("It failed again: answered with 503")


def test_editing_keeps_a_system_collection_that_was_chosen_over_the_api(app, tab):
    hook = {"name": "Logins", "url": "https://example.com/hook", "collections": ["public", "_externalAuths"], "events": ["create"]}
    opened(tab)
    token = tab.evaluate("JSON.parse(sessionStorage.getItem('pybase-login')).token")
    assert tab.request.patch("../api/settings", headers={"Authorization": token}, data={"webhooks": [hook]}).ok
    tab.reload()
    tab.get_by_text("Edit Logins").click()
    edit = tab.locator(".webhook details")
    expect(edit.get_by_label("_externalAuths")).to_be_checked()
    edit.get_by_label("Name").fill("Renamed")
    edit.get_by_role("button", name="Save the webhook").click()
    expect(tab.locator(".webhook h2")).to_have_text("Renamed")
    assert sorted(stored(tab)[0]["collections"]) == sorted(app.find_collection(name)["id"] for name in hook["collections"])


def test_half_typed_input_stays_when_another_webhook_changes(tab):
    opened(tab)
    cards, part = tab.locator(".webhook"), tab.get_by_role("region", name="Add a webhook")
    for number, name in enumerate(("One", "Two", "Three"), 1):
        add(tab, name)
        tab.get_by_role("button", name="I have saved it").click()
        expect(cards).to_have_count(number)
    tab.get_by_text("Edit One").click()
    cards.first.get_by_label("Name").fill("Half typed")
    part.get_by_label("Name").fill("Also half typed")

    for state in ("off", "on"):  # its own switch, and the one of another
        for name in ("One", "Two"):
            tab.get_by_role("button", name=f"Switch {name} {state}").click()
            expect(tab.get_by_role("button", name=f"Switch {name} {'on' if state == 'off' else 'off'}")).to_be_focused()
    tab.get_by_text("Edit Two").click()
    cards.nth(1).get_by_label("Name").fill("Second")
    cards.nth(1).get_by_role("button", name="Save the webhook").click()
    expect(cards.nth(1).locator("h2")).to_have_text("Second")
    expect(cards.nth(1).locator("summary")).to_be_focused()
    tab.get_by_role("button", name="Delete Three").click()
    tab.get_by_role("alertdialog").get_by_role("button", name="Delete webhook").click()
    expect(cards).to_have_count(2)

    expect(cards.first.get_by_label("Name")).to_have_value("Half typed")
    expect(part.get_by_label("Name")).to_have_value("Also half typed")
    assert [(w["name"], w["enabled"]) for w in stored(tab)] == [("One", True), ("Second", True)]
