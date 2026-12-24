"""The API rules and view queries in the dashboard's form, in a real browser."""

import pytest
from conftest import refused
from playwright.sync_api import expect


def part(tab):
    return tab.get_by_role("region", name="API rules", exact=True)


def save(tab, opens=False):
    if opens:
        tab.get_by_role("button", name="Save collection").click()
        expect(tab.get_by_role("alertdialog", name="Open this to everyone?")).to_contain_text("Anyone on the internet can do this")
    with tab.expect_response(lambda r: r.request.method == "PATCH") as answer:
        tab.get_by_role("button", name="Save anyway" if opens else "Save collection").click()
    assert answer.value.status == 200, answer.value.text()
    expect(tab.locator("#message")).to_have_text("Saved.")


def test_the_form_shows_the_three_kinds_of_rule(tab, app):
    tab.goto("#/collections/owned/edit")
    rules = part(tab)
    expect(rules.get_by_label("Who can list records")).to_have_value("filter")
    expect(rules.get_by_label("Filter").first).to_have_value("owner = @request.auth.id")
    tab.goto("#/collections/closed/edit")
    expect(part(tab).get_by_label("Who can list records")).to_have_value("null")
    tab.goto("#/collections/public/edit")
    expect(part(tab).get_by_label("Who can delete records")).to_have_value("")


def test_change_every_rule(tab, app):
    tab.goto("#/collections/closed/edit")
    rules = part(tab)
    rules.get_by_label("Who can list records").select_option("")
    expect(tab.get_by_role("complementary")).to_contain_text("Anyone on the internet can do this")
    rules.get_by_label("Who can view a record").select_option("filter")
    expect(rules.get_by_label("Filter")).to_be_focused()
    rules.get_by_label("Filter").fill("@request.auth.id != ''")
    rules.get_by_label("Who can create records").select_option("")
    save(tab, opens=True)
    col = app.find_collection("closed")
    assert col["listRule"] == "" and col["viewRule"] == "@request.auth.id != ''" and col["createRule"] == ""
    assert col["updateRule"] is None and col["deleteRule"] is None
    expect(part(tab).get_by_label("Who can view a record")).to_have_value("filter")


def test_opening_a_rule_to_everyone_can_be_cancelled(tab, app):
    tab.goto("#/collections/owned/edit")
    part(tab).get_by_label("Who can list records").select_option("")
    expect(part(tab).locator(".everyone")).to_have_count(1)
    tab.get_by_role("button", name="Save collection").click()
    tab.get_by_role("alertdialog").get_by_role("button", name="Cancel").click()
    assert app.find_collection("owned")["listRule"] == "owner = @request.auth.id"


def test_back_to_only_superusers(tab, app):
    tab.goto("#/collections/public/edit")
    part(tab).get_by_label("Who can list records").select_option("null")
    expect(tab.get_by_role("complementary")).to_contain_text("Who can list records: only superusers")
    save(tab)
    assert app.find_collection("public")["listRule"] is None


def test_choosing_a_filter_without_writing_one_changes_nothing(tab, app):
    tab.goto("#/collections/closed/edit")
    part(tab).get_by_label("Who can list records").select_option("filter")
    expect(tab.get_by_role("complementary")).to_contain_text("Nothing yet.")
    expect(part(tab).get_by_label("Filter")).to_have_attribute("required", "")
    assert app.find_collection("closed")["listRule"] is None


def test_a_filter_that_does_not_work_is_shown_next_to_it(tab, app):
    tab.goto("#/collections/closed/edit")
    rules = part(tab)
    rules.get_by_label("Who can list records").select_option("filter")
    rules.get_by_label("Filter").fill("no_such_field = 1")
    tab.get_by_role("button", name="Save collection").click()
    expect(rules.get_by_label("Filter")).to_have_attribute("aria-invalid", "true")
    expect(rules.locator(".error")).not_to_be_empty()
    assert app.find_collection("closed")["listRule"] is None
    refused(tab)


def test_a_new_collection_with_rules(tab, app):
    tab.goto("#/new-collection")
    tab.get_by_label("Name", exact=True).fill("notes")
    part(tab).get_by_label("Who can list records").select_option("")
    expect(tab.get_by_role("complementary")).to_contain_text("Anyone on the internet can do this")
    tab.get_by_role("button", name="Create collection").click()
    expect(tab.locator("#message")).to_have_text("notes is created.")
    col = app.find_collection("notes")
    assert col["listRule"] == "" and col["viewRule"] is None


def test_a_new_closed_collection_says_so(tab):
    tab.goto("#/new-collection")
    tab.get_by_label("Name", exact=True).fill("notes")
    tab.get_by_role("button", name="Create collection").click()
    expect(tab.locator("#message")).to_contain_text("Only superusers can use it")


def test_a_view_has_two_rules_and_no_others(tab, app):
    tab.goto("#/new-collection")
    tab.get_by_label("What it holds").select_option("view")
    rules = part(tab)
    expect(rules.get_by_label("Who can list records")).to_be_visible()
    expect(rules.get_by_label("Who can view a record")).to_be_visible()
    expect(rules.get_by_label("Who can create records")).to_have_count(0)
    tab.get_by_label("Name", exact=True).fill("titles")
    tab.get_by_label("SQL query").fill("SELECT id, title FROM public")
    rules.get_by_label("Who can list records").select_option("")
    tab.get_by_role("button", name="Create collection").click()
    expect(tab.get_by_role("heading", level=1)).to_have_text("titles")
    assert app.find_collection("titles")["listRule"] == ""


def test_the_rules_of_superusers_are_locked(tab):
    tab.goto("#/collections/_superusers/edit")
    rules = part(tab)
    expect(rules).to_contain_text("This can't be changed.")
    for label in ("Who can list records", "Who can delete records"):
        expect(rules.get_by_label(label)).to_be_disabled()


def test_the_login_rules_still_work(tab, app):
    tab.goto("#/collections/users/edit")
    rules = tab.get_by_role("region", name="Who can log in", exact=True)
    rules.get_by_label("Who can log in").select_option("filter")
    rules.get_by_label("Filter").fill("verified = true")
    save(tab)
    assert app.find_collection("users")["options"]["authRule"] == "verified = true"


def test_try_a_query_without_saving(tab, app):
    tab.goto("#/new-collection")
    tab.get_by_label("What it holds").select_option("view")
    tab.get_by_label("SQL query").fill("SELECT id, title FROM public")
    tab.get_by_role("button", name="Try the query").click()
    result = tab.locator(".query-result")
    expect(result.get_by_role("status")).to_contain_text("It works. Fields: id")
    expect(result).to_contain_text("title (text)")
    expect(result.locator("pre")).to_contain_text('"title": "public"')
    expect(tab.get_by_role("button", name="Try the query")).to_be_focused()
    with pytest.raises(LookupError):
        app.find_collection("titles")


def test_a_bad_query_says_why(tab):
    tab.goto("#/new-collection")
    tab.get_by_label("What it holds").select_option("view")
    tab.get_by_label("SQL query").fill("SELECT id, nope FROM public")
    tab.get_by_role("button", name="Try the query").click()
    expect(tab.locator(".query-result").get_by_role("alert")).to_contain_text("Invalid view query")
    tab.get_by_label("SQL query").fill("SELECT id, password FROM users")
    with tab.expect_response(lambda r: "dry-run-view" in r.url) as answer:
        tab.get_by_role("button", name="Try the query").click()
    assert answer.value.status == 400
    expect(tab.locator(".query-result").get_by_role("alert")).not_to_contain_text("nope")
    refused(tab)


def test_the_text_of_a_record_in_the_sample_is_not_read_as_html(tab, app, targets):
    app.records("public").update(targets["public"].id, {"title": "<img src=x onerror=window.hacked=1>"})
    tab.goto("#/new-collection")
    tab.get_by_label("What it holds").select_option("view")
    tab.get_by_label("SQL query").fill("SELECT id, title FROM public")
    tab.get_by_role("button", name="Try the query").click()
    expect(tab.locator(".query-result pre")).to_contain_text("<img")
    assert tab.locator(".query-result img").count() == 0 and tab.evaluate("window.hacked") is None
