"""The dashboard's pages for collections, in a real browser. Skipped without Playwright and its Chromium."""

import json
import time

import pytest
from conftest import make_auth

sync_api = pytest.importorskip("playwright.sync_api")
expect = sync_api.expect


@pytest.fixture(scope="module")  # not "session": Playwright keeps an event loop in this thread, which would break later tests
def chromium():
    with sync_api.sync_playwright() as p:
        try:
            # no name leads out of this machine
            browser = p.chromium.launch(args=["--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"])
        except sync_api.Error as error:
            if "Executable doesn't exist" not in error.message:
                raise
            pytest.skip("needs a browser: `playwright install chromium`")
        yield browser
        browser.close()


@pytest.fixture
def tab(app, server, chromium):
    """A tab that is logged in as a superuser. `tab.errors` are the errors in its console, which fail the test at its end."""
    context = chromium.new_context(base_url=f"http://127.0.0.1:{server[1]}/_/", viewport={"width": 1360, "height": 1000})
    context.set_default_timeout(10_000)
    errors = []
    context.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    context.on("weberror", lambda e: errors.append(str(e.error)))
    login = {"token": make_auth(app, "_superusers")["Authorization"], "email": "admin@example.com", "time": time.time() * 1000}
    context.add_init_script(f"if (location.hostname) sessionStorage.setItem('pybase-login', {json.dumps(json.dumps(login))})")
    page = context.new_page()
    page.errors = errors
    yield page
    context.close()
    assert not errors, "errors in the browser's console"


def refused(tab):
    """The browser logs every answer with status 400. Call this after one that the test has caused on purpose."""
    assert tab.errors and all("status of 400" in e for e in tab.errors), tab.errors
    tab.errors.clear()


def fields_of(app, name):
    return {f["name"]: f for f in app.find_collection(name)["fields"]}


def edit(tab, field):
    """Open the options of a field, and return them."""
    tab.get_by_role("button", name=f"Edit {field}", exact=True).click()
    return tab.locator("tr.editing").last


def save(tab, lose_data=False):
    if lose_data:
        tab.get_by_role("button", name="Save collection").click()
    with tab.expect_response(lambda r: r.request.method == "PATCH") as answer:
        tab.get_by_role("button", name="Save anyway" if lose_data else "Save collection").click()
    assert answer.value.status == 200, answer.value.text()
    expect(tab.get_by_role("status")).to_have_text("Saved.")
    expect(tab.get_by_text("Nothing yet.")).to_be_visible()  # the page is loaded again


def test_create_a_base_collection(app, tab):
    tab.goto("#/new-collection")
    tab.get_by_label("Name", exact=True).fill("loans")
    tab.get_by_role("button", name="Add field").click()
    editor = tab.locator("tr.editing")
    expect(editor.get_by_label("Name")).to_be_focused()
    editor.get_by_label("Name").fill("state")
    editor.get_by_label("Type").select_option("select")
    editor.get_by_label("Values to choose from").fill("out\n\n back ")
    editor.get_by_label("Required").check()
    tab.get_by_role("button", name="Add index").click()
    indexes = tab.locator("section").last
    indexes.get_by_label("Field").select_option("state")
    expect(indexes.get_by_label("SQL")).to_have_value("CREATE INDEX `idx_loans_state` ON `loans` (`state`)")
    tab.get_by_role("button", name="Create collection").click()

    expect(tab.get_by_role("heading", level=1)).to_have_text("loans")
    expect(tab.get_by_role("link", name="loans", exact=True)).to_have_attribute("aria-current", "page")
    fields = fields_of(app, "loans")
    assert list(fields) == ["id", "created", "updated", "state"]
    assert fields["state"]["values"] == ["out", "back"] and fields["state"]["required"]
    assert fields["updated"]["onUpdate"] and not fields["created"]["onUpdate"]
    assert app.find_collection("loans")["indexes"] == ["CREATE INDEX `idx_loans_state` ON `loans` (`state`)"]


def test_create_an_auth_collection_and_a_view(app, tab):
    tab.goto("#/new-collection")
    tab.get_by_label("Name", exact=True).fill("members")
    tab.get_by_label("What it holds").select_option("auth")
    expect(tab.get_by_label("Name", exact=True)).to_have_value("members")
    tab.get_by_role("button", name="Create collection").click()
    expect(tab.get_by_role("heading", level=1)).to_have_text("members")
    col = app.find_collection("members")
    assert col["type"] == "auth" and all("`members`" in sql for sql in col["indexes"]) and len(col["indexes"]) == 2

    tab.get_by_role("link", name="New collection").click()
    tab.get_by_label("Name", exact=True).fill("titles")
    tab.get_by_label("What it holds").select_option("view")
    tab.get_by_label("SQL query").fill("SELECT id, nothing FROM public")
    tab.get_by_role("button", name="Create collection").click()
    expect(tab.get_by_label("SQL query")).to_have_attribute("aria-invalid", "true")
    expect(tab.get_by_label("SQL query")).to_be_focused()
    refused(tab)
    tab.get_by_label("SQL query").fill("SELECT id, title FROM public")
    tab.get_by_role("button", name="Create collection").click()
    expect(tab.get_by_role("heading", level=1)).to_have_text("titles")
    expect(tab.get_by_role("row", name="title text")).to_be_visible()
    expect(tab.get_by_role("button", name="Empty")).to_have_count(0)
    assert list(fields_of(app, "titles")) == ["id", "title"]


def test_every_type_can_be_saved_with_its_options(app, tab):
    tab.goto("#/collections/public/edit")
    kinds = tab.evaluate("""async () => {
        const text = await (await fetch('collection.js')).text();
        return text.match(/^const OPTIONS = \\{([\\s\\S]*?)^\\};/m)[1].match(/^  \\w+(?=:)/gm).map((s) => s.trim());
    }""")
    assert len(kinds) == 14
    for kind in kinds:
        tab.get_by_role("button", name="Add field").click()
        editor = tab.locator("tr.editing").last
        editor.get_by_label("Name").fill(f"a_{kind}")
        editor.get_by_label("Type").select_option(kind)
        if kind == "select":
            editor.get_by_label("Values to choose from").fill("a\nb")
            editor.get_by_label("Most values").fill("2")
        if kind == "relation":
            editor.get_by_label("Links to records of").select_option(label="owned")
            editor.get_by_label("Delete the record").check()
        if kind == "number":
            editor.get_by_label("Smallest value").fill("-1.5")
            editor.get_by_label("Largest value").fill("0")
        if kind == "date":
            editor.get_by_label("Earliest").fill("2026-01-31T13:45:30")
        if kind == "url":
            editor.get_by_label("Only these domains").fill("example.com\nexample.org")
        if kind == "text":
            editor.get_by_label("Longest length").fill("20")
            editor.get_by_label("Pattern", exact=True).fill("^a+$")
        if kind == "file":
            editor.get_by_label("Sizes of small previews").fill("100x100")
            editor.get_by_label("Protected").check()
    save(tab)
    fields = fields_of(app, "public")
    assert [f["type"] for name, f in fields.items() if name.startswith("a_")] == kinds
    assert fields["a_select"]["values"] == ["a", "b"] and fields["a_select"]["maxSelect"] == 2
    assert fields["a_relation"]["collectionId"] == app.find_collection("owned")["id"] and fields["a_relation"]["cascadeDelete"]
    assert (fields["a_number"]["min"], fields["a_number"]["max"]) == (-1.5, 0)
    assert fields["a_date"]["min"] == "2026-01-31 13:45:30.000Z"
    assert fields["a_url"]["onlyDomains"] == ["example.com", "example.org"]
    assert fields["a_text"]["max"] == 20 and fields["a_text"]["pattern"] == "^a+$"
    assert fields["a_file"]["thumbs"] == ["100x100"] and fields["a_file"]["protected"]


def test_rename_a_field_and_the_collection_keeps_the_data(app, targets, tab):
    tab.goto("#/collections/public/edit")
    tab.get_by_role("button", name="Add index").click()
    tab.locator("section").last.get_by_label("Field").select_option("title")
    save(tab)
    edit(tab, "title").get_by_label("Name").fill("headline")
    tab.get_by_role("button", name="Rename").click()
    tab.get_by_label("Name", exact=True).first.fill("posts")
    changes = tab.get_by_role("complementary")
    expect(changes).to_contain_text("title is renamed to headline")
    expect(changes).to_contain_text("public is renamed to posts")
    save(tab)
    expect(tab.get_by_role("link", name="posts", exact=True)).to_be_visible()
    assert tab.url.endswith("#/collections/posts/edit")
    assert app.records("posts").get(targets["public"].id).get("headline") == "public"
    assert app.find_collection("posts")["indexes"] == ["CREATE INDEX `idx_public_title` ON `posts` (`headline`)"]


def test_the_summary_lists_what_is_lost_and_saving_asks(app, targets, tab):
    tab.goto("#/collections/public/edit")
    edit(tab, "secret").get_by_role("button", name="Remove").click()
    expect(tab.get_by_role("button", name="Put back secret")).to_be_focused()
    edit(tab, "title").get_by_label("Type").select_option("number")
    changes = tab.get_by_role("complementary")
    expect(changes).to_contain_text("secret is removedIts values are lost in 1 record.")
    expect(changes).to_contain_text("title changes from text to number")

    tab.get_by_role("button", name="Save collection").click()
    dialog = tab.get_by_role("alertdialog")
    expect(dialog).to_contain_text("secret is removed")
    dialog.get_by_role("button", name="Cancel").click()
    assert fields_of(app, "public")["title"]["type"] == "text"

    tab.get_by_role("button", name="Put back secret").click()
    tab.get_by_role("button", name="Save collection").click()
    expect(dialog).not_to_contain_text("secret")
    dialog.get_by_role("button", name="Save anyway").click()
    expect(tab.get_by_role("status")).to_have_text("Saved.")
    assert fields_of(app, "public")["title"]["type"] == "number"
    record = app.records("public").get(targets["public"].id)
    assert record.get("title") == 0 and record.get("secret") == targets["public"].get("secret")


def test_a_single_value_loses_the_others(app, client, su, tab):
    fields = [*app.find_collection("public")["fields"], {"name": "tags", "type": "select", "values": ["a", "b"], "maxSelect": 2}]
    assert client.patch("/api/collections/public", headers=su, json={"fields": fields}).status_code == 200
    record = app.records("public").create({"tags": ["a", "b"]})
    tab.goto("#/collections/public/edit")
    edit(tab, "tags").get_by_label("Most values").fill("1")
    expect(tab.get_by_role("complementary")).to_contain_text("tags stores a single value")
    save(tab, lose_data=True)
    assert app.records("public").get(record.id).get("tags") == "b"


def test_a_field_that_replaces_a_removed_one_starts_empty(app, targets, tab):
    """The API derives a missing id from the name, which would bring the old values back."""
    tab.goto("#/collections/public/edit")
    edit(tab, "title").get_by_role("button", name="Remove").click()
    tab.get_by_role("button", name="Add field").click()
    tab.locator("tr.editing").get_by_label("Name").fill("title")
    save(tab, lose_data=True)
    assert app.records("public").get(targets["public"].id).get("title") == ""


def test_errors_appear_next_to_their_field(tab):
    tab.goto("#/collections/public/edit")
    editor = edit(tab, "title")
    editor.get_by_label("Pattern", exact=True).fill("(")
    tab.get_by_role("button", name="Close title").click()
    tab.get_by_role("button", name="Add index").click()
    tab.locator("section").last.get_by_label("SQL").fill("CREATE INDEX nonsense")
    tab.get_by_role("button", name="Save collection").click()
    pattern = tab.get_by_label("Pattern", exact=True)  # its field is opened again
    expect(pattern).to_have_attribute("aria-invalid", "true")
    expect(pattern).to_be_focused()
    expect(tab.locator("section").last.locator(".error")).to_have_text("Invalid CREATE INDEX expression.")
    refused(tab)


def test_move_a_field_and_change_and_remove_an_index_with_the_keyboard(app, tab):
    tab.goto("#/collections/public/edit")
    tab.get_by_role("button", name="Edit secret").press("Enter")
    up = tab.get_by_role("button", name="Move up")
    up.press("Enter")
    expect(up).to_be_focused()
    up.press("Enter")  # now it's the first, so the focus goes on
    expect(tab.get_by_role("button", name="Close secret")).to_be_focused()
    tab.get_by_role("button", name="Add index").press("Enter")
    indexes = tab.locator("section").last
    indexes.get_by_label("SQL").fill("CREATE INDEX `by_owner` ON `public` (`owner`)")
    save(tab)
    assert list(fields_of(app, "public"))[:3] == ["secret", "id", "title"]

    tab.get_by_role("button", name="Edit by_owner").press("Enter")
    indexes.get_by_label("SQL").fill("CREATE UNIQUE INDEX `by_owner` ON `public` (`owner`)")
    expect(tab.get_by_role("complementary")).to_contain_text("The index by_owner is changed")
    save(tab)
    assert app.find_collection("public")["indexes"] == ["CREATE UNIQUE INDEX `by_owner` ON `public` (`owner`)"]

    tab.get_by_role("button", name="Remove by_owner").press("Enter")
    save(tab)
    assert app.find_collection("public")["indexes"] == []


def test_a_button_pressed_right_after_typing_a_name_works(app, tab):
    tab.goto("#/collections/public/edit")
    tab.get_by_role("button", name="Add field").click()
    tab.locator("tr.editing").get_by_label("Name").fill("nick")
    tab.get_by_role("button", name="Add index").click()  # leaving the input draws the indexes again
    tab.locator("section").last.get_by_label("Field").select_option("nick")
    save(tab)
    assert app.find_collection("public")["indexes"] == ["CREATE INDEX `idx_public_nick` ON `public` (`nick`)"]


def test_an_index_goes_with_its_field(app, tab):
    tab.goto("#/collections/public/edit")
    tab.get_by_role("button", name="Add index").click()
    tab.locator("section").last.get_by_label("Field").select_option("title")
    save(tab)
    edit(tab, "title").get_by_role("button", name="Remove").click()
    expect(tab.get_by_role("complementary")).to_contain_text("The index idx_public_title is removed")
    save(tab, lose_data=True)
    assert app.find_collection("public")["indexes"] == []


def test_empty_and_delete_need_the_name(app, tab):
    tab.goto("#/collections/public/edit")
    tab.get_by_role("button", name="Empty").click()
    dialog = tab.get_by_role("alertdialog")
    dialog.get_by_label("Type public to confirm").fill("publi")
    dialog.get_by_role("button", name="Delete all records").click()
    expect(dialog).to_be_visible()
    assert len(app.records("public").all()) == 1
    dialog.get_by_label("Type public to confirm").fill("public")
    dialog.get_by_role("button", name="Delete all records").click()
    expect(tab.get_by_role("status")).to_have_text("public is empty now.")
    expect(tab.get_by_role("link", name="0 records")).to_be_visible()
    assert len(app.records("public").all()) == 0

    tab.get_by_role("button", name="Delete", exact=True).click()
    dialog.get_by_label("Type public to confirm").fill("public")
    dialog.get_by_role("button", name="Delete collection").click()
    expect(tab.get_by_role("status")).to_have_text("public is deleted.")
    expect(tab.get_by_role("link", name="public", exact=True)).to_have_count(0)
    with pytest.raises(LookupError):
        app.find_collection("public")

    tab.goto("#/collections/closed/edit")  # `owned` links to it
    tab.get_by_role("button", name="Delete", exact=True).click()
    dialog.get_by_label("Type closed to confirm").fill("closed")
    dialog.get_by_role("button", name="Delete collection").click()
    expect(tab.get_by_role("alert")).to_contain_text("existing reference in owned")
    refused(tab)


def test_system_collections_and_fields_offer_only_what_the_api_allows(app, tab):
    tab.goto("#/system-collections")
    tab.get_by_role("link", name="_superusers").click()
    expect(tab.get_by_role("heading", level=1)).to_have_text("_superusers")
    for name in ("Rename", "Empty", "Delete"):
        expect(tab.get_by_role("button", name=name, exact=True)).to_have_count(0)
    editor = edit(tab, "email")
    for label in ("Name", "Type", "Hidden"):
        expect(editor.get_by_label(label)).to_be_disabled()
    expect(editor.get_by_role("button", name="Remove")).to_have_count(0)
    expect(tab.get_by_role("button", name="Remove idx_email")).to_have_count(0)
    editor.get_by_label("Only these domains").fill("example.com")
    save(tab)
    assert fields_of(app, "_superusers")["email"]["onlyDomains"] == ["example.com"]


def test_changes_survive_another_page_but_never_overwrite_someone_elses(app, client, su, tab):
    tab.goto("#/collections/public/edit")
    edit(tab, "title").get_by_label("Name").fill("headline")
    tab.get_by_role("link", name="owned", exact=True).click()
    expect(tab.get_by_role("heading", level=1)).to_have_text("owned")
    tab.goto("#/collections/public/edit")
    expect(tab.get_by_role("complementary")).to_contain_text("title is renamed to headline")

    fields = [*app.find_collection("public")["fields"], {"name": "new", "type": "text"}]
    time.sleep(0.01)  # another `updated`
    assert client.patch("/api/collections/public", headers=su, json={"fields": fields}).status_code == 200
    tab.get_by_role("button", name="Save collection").click()
    expect(tab.get_by_role("alert")).to_contain_text("Someone else has changed this collection")
    assert "new" in fields_of(app, "public") and "title" in fields_of(app, "public")
    tab.get_by_role("button", name="Discard").click()
    expect(tab.get_by_role("button", name="Edit new", exact=True)).to_be_visible()


def test_text_from_the_server_is_never_html_and_phones_dont_scroll_sideways(app, client, su, tab):
    help = "<img src=x onerror=alert(1)>" + "x" * 80
    fields = [*app.find_collection("public")["fields"], {"name": "n" * 60, "type": "select", "values": [help], "help": help}]
    assert client.patch("/api/collections/public", headers=su, json={"fields": fields}).status_code == 200
    tab.set_viewport_size({"width": 360, "height": 740})
    tab.goto("#/collections/public/edit")
    edit(tab, "n" * 60)
    assert tab.locator("img").count() == 0
    assert tab.evaluate("document.documentElement.scrollWidth") == 360
    expect(tab.get_by_role("button", name="Save collection")).to_be_in_viewport()  # stays at the bottom
