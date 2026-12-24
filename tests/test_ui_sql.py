"""The dashboard's SQL console, in a real browser."""

import pytest
from conftest import refused
from playwright.sync_api import expect


def opened(tab):
    tab.goto("#/sql")
    expect(tab.get_by_role("heading", level=1)).to_have_text("SQL")


def run(tab, query):
    tab.get_by_label("SQL query").fill(query)
    tab.get_by_role("button", name="Run").click()


def test_a_select_shows_its_rows(tab, targets):
    opened(tab)
    run(tab, "SELECT title, NULL AS blank FROM public")
    rows = tab.locator(".sql tbody tr")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("public")
    expect(rows.first.locator(".muted")).to_have_text("null")
    expect(tab.locator("main [role=status]")).to_contain_text("1 row in")
    expect(tab.locator(".sql thead")).to_contain_text("blank")
    expect(tab.get_by_role("link", name="SQL")).to_have_attribute("aria-current", "page")


def test_values_are_only_text(app, tab, targets):
    app.records("public").update(targets["public"].id, {"title": "<img src=x onerror=window.hacked=1>"})
    opened(tab)
    run(tab, "SELECT title FROM public")
    expect(tab.locator(".sql tbody td")).to_have_text("<img src=x onerror=window.hacked=1>")
    assert tab.locator("main img").count() == 0 and tab.evaluate("window.hacked") is None


def test_a_password_reads_as_null(tab):
    opened(tab)
    run(tab, "SELECT password, tokenKey FROM users LIMIT 1")
    expect(tab.locator(".sql tbody td").first.locator(".muted")).to_have_text("null")


def test_a_change_asks_first(app, tab, targets):
    opened(tab)
    run(tab, "UPDATE public SET title = 'changed'")
    dialog = tab.get_by_role("alertdialog")
    expect(dialog).to_contain_text("Validation, hooks, realtime and webhooks don't run")
    dialog.get_by_role("button", name="Cancel").click()
    assert app.records("public").get(targets["public"].id).get("title") == "public"
    tab.get_by_role("button", name="Run").click()
    tab.get_by_role("alertdialog").get_by_role("button", name="Run it").click()
    expect(tab.locator("main [role=status]")).to_contain_text("1 row changed")
    assert app.records("public").get(targets["public"].id).get("title") == "changed"


def test_a_change_after_a_with_asks_first(app, tab, targets):
    opened(tab)
    run(tab, "WITH x AS (SELECT id FROM public) DELETE FROM public WHERE id IN x")
    dialog = tab.get_by_role("alertdialog")
    expect(dialog).to_contain_text("There is no undo.")
    dialog.get_by_role("button", name="Cancel").click()
    assert len(app.records("public").all()) == 1


@pytest.mark.parametrize("query", ["-- comment\nSELECT 1 AS a", "/* x */ SELECT 1 AS a", "WITH x AS (SELECT 1 AS a) SELECT a FROM x", "SELECT replace('2', '2', '1') AS a"])
def test_a_query_that_only_reads_does_not_ask(tab, query):
    opened(tab)
    run(tab, query)
    expect(tab.locator(".sql tbody td")).to_have_text("1")


def test_a_mistake_and_something_forbidden_say_why(tab):
    opened(tab)
    run(tab, "SELECT nope FROM public")
    expect(tab.get_by_role("alert")).to_contain_text("no such column")
    run(tab, "SELECT * FROM _params")
    expect(tab.get_by_role("alert")).to_contain_text("_params")
    refused(tab)


def test_ctrl_enter_runs_it_and_the_text_survives_another_page(tab):
    opened(tab)
    box = tab.get_by_label("SQL query")
    box.fill("SELECT 7 AS seven")
    box.press("Control+Enter")
    expect(tab.locator(".sql tbody td")).to_have_text("7")
    tab.get_by_role("link", name="Settings").click()
    expect(tab.get_by_role("heading", level=1)).to_have_text("Settings")
    tab.get_by_role("link", name="SQL").click()
    expect(tab.get_by_label("SQL query")).to_have_value("SELECT 7 AS seven")


def test_a_cut_off_answer_says_so(tab):
    opened(tab)
    run(tab, "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 1500) SELECT i FROM n")
    expect(tab.locator(".problem-text")).to_contain_text("the rest is left out")
    expect(tab.locator(".sql tbody tr")).to_have_count(1000)


def test_an_address_never_brings_a_query(tab):
    sent = []
    tab.on("request", lambda r: sent.append(r.url) if r.url.endswith("/api/sql") else None)
    tab.goto("#/sql?query=SELECT%201&run=1")
    expect(tab.get_by_role("heading", level=1)).to_have_text("SQL")
    expect(tab.get_by_label("SQL query")).to_have_value("")
    assert sent == []


def test_earlier_queries_can_be_used_again_and_are_not_stored(tab):
    opened(tab)
    run(tab, "SELECT 1 AS a")
    expect(tab.locator(".sql tbody td")).to_have_text("1")
    run(tab, "SELECT 2 AS a")
    expect(tab.locator(".sql tbody td")).to_have_text("2")
    tab.get_by_text("Earlier queries").click()
    tab.get_by_role("button", name="SELECT 1 AS a").click()
    expect(tab.get_by_label("SQL query")).to_have_value("SELECT 1 AS a")
    expect(tab.locator(".sql tbody td")).to_have_text("2")  # it isn't run by itself
    assert tab.evaluate("JSON.stringify([localStorage, sessionStorage])").count("SELECT") == 0
