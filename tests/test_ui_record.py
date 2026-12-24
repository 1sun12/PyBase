"""The dashboard's form of a record, in a real browser. Skipped without Playwright's Chromium."""

import json
import re
import secrets
from datetime import UTC, datetime

import pytest
from conftest import refused
from playwright.sync_api import expect


@pytest.fixture
def make(client, visitors):
    """Creates a collection over the API: `make("posts", {"type": "text", "name": "title"}, type="auth")`."""

    def create(name, *fields, **options):
        r = client.post("/api/collections", headers=visitors["superuser"], json={"name": name, "fields": list(fields), **options})
        assert r.status_code == 200, r.text
        return r.json()

    return create


@pytest.fixture
def saved(client, visitors):
    """A record as the API returns it: `saved("posts", id)`."""

    def get(collection, id):
        r = client.get(f"/api/collections/{collection}/records/{id}", headers=visitors["superuser"])
        assert r.status_code == 200, r.text
        return r.json()

    return get


def row(tab, name):
    return tab.locator(".row").filter(has=tab.locator(".name > :first-child").get_by_text(name, exact=True))


def save(tab, name=re.compile("^Save")):
    """Save, and return what was sent."""
    with tab.expect_response(lambda r: r.request.method in ("POST", "PATCH") and "/records" in r.url) as answer:
        tab.get_by_role("button", name=name).click()
    assert answer.value.status == 200, answer.value.text()
    expect(tab.get_by_role("heading", level=1)).to_have_text("Edit record")
    expect(tab.get_by_text("Nothing yet.")).to_be_visible()  # the page is loaded again
    return answer.value


def test_create_and_edit_every_field_type(app, tab, make, saved):
    authors = make("authors", {"type": "text", "name": "name", "presentable": True})
    ann, bob, eve = (app.records("authors").create({"name": name}).id for name in ("Ann", 'Bob "\\', "Eve"))
    make(
        "posts",
        {"type": "text", "name": "a_text", "help": "One or more lines"}, {"type": "editor", "name": "an_editor"}, {"type": "number", "name": "a_number"},
        {"type": "bool", "name": "a_bool"}, {"type": "email", "name": "an_email"}, {"type": "url", "name": "a_url"},
        {"type": "date", "name": "a_date"}, {"type": "autodate", "name": "an_autodate", "onCreate": True},
        {"type": "select", "name": "a_select", "values": ["x", "y"], "maxSelect": 1}, {"type": "select", "name": "selects", "values": ["x", "y", "z"], "maxSelect": 2},
        {"type": "json", "name": "a_json"}, {"type": "geoPoint", "name": "a_place"}, {"type": "password", "name": "a_password"},
        {"type": "relation", "name": "a_relation", "collectionId": authors["id"], "maxSelect": 1},
        {"type": "relation", "name": "relations", "collectionId": authors["id"], "maxSelect": 5},
        {"type": "file", "name": "a_file", "maxSelect": 1}, {"type": "file", "name": "files", "maxSelect": 3, "protected": True},
    )  # fmt: skip
    tab.context.new_cdp_session(tab).send("Emulation.setTimezoneOverride", {"timezoneId": "America/Chicago"})
    tab.goto("#/collections/posts")
    tab.get_by_role("link", name="New record").first.click()
    expect(row(tab, "an_autodate")).to_have_count(0)
    expect(row(tab, "a_text")).to_contain_text("One or more lines")
    expect(tab.get_by_label("a_json", exact=True)).to_have_value("")
    tab.get_by_label("a_text", exact=True).fill("two\nlines")
    tab.get_by_label("an_editor", exact=True).fill("<p>Some <b>bold</b> text</p>")
    tab.get_by_label("a_number", exact=True).fill("-1.5")
    tab.get_by_label("a_bool", exact=True).check()
    tab.get_by_label("an_email", exact=True).fill("a@example.com")
    tab.get_by_label("a_url", exact=True).fill("https://example.com/x")
    tab.get_by_label("a_date", exact=True).fill("2026-07-04T13:30")
    tab.get_by_label("a_select", exact=True).select_option("y")
    row(tab, "selects").get_by_label("z", exact=True).check()
    row(tab, "selects").get_by_label("x", exact=True).check()
    tab.get_by_label("a_json", exact=True).fill('{"n": [1]}')
    tab.get_by_label("Latitude", exact=True).fill("42.25")
    tab.get_by_label("Longitude", exact=True).fill("23.5")
    password = secrets.token_hex(8)
    tab.get_by_label("a_password", exact=True).fill(password)

    single = row(tab, "a_relation")
    single.get_by_role("button", name="Choose").click()
    expect(single.locator(".found button")).to_have_count(3)
    single.get_by_label("Search authors", exact=True).fill('b "\\')
    expect(single.locator(".found button")).to_have_text([f'Bob "\\{bob}'])
    single.locator(".found button").click()
    expect(single.get_by_role("link")).to_have_text(['Bob "\\'])
    several = row(tab, "relations")
    several.get_by_role("button", name="Add").click()
    several.get_by_role("button", name=f"Eve {eve}").click()
    several.get_by_role("button", name=f"Ann {ann}").click()
    expect(several.locator("[aria-pressed=true]")).to_have_count(2)

    row(tab, "a_file").locator("input").set_input_files({"name": "notes.txt", "mimeType": "text/plain", "buffer": b"hello"})
    row(tab, "files").locator("input").set_input_files([{"name": f"{n}.txt", "mimeType": "text/plain", "buffer": n.encode()} for n in ("one", "two")])
    preview = tab.get_by_label("What will be sent", exact=True).locator("pre")
    expect(preview).to_contain_text('"a_password": "(hidden)"')
    expect(preview).to_contain_text('"notes.txt, 1 KB"')
    save(tab, "Create record")

    id = tab.url.rsplit("/", 1)[1]
    record = saved("posts", id)
    expected = {
        "a_text": "two\nlines", "an_editor": "<p>Some <b>bold</b> text</p>", "a_number": -1.5, "a_bool": True, "an_email": "a@example.com",
        "a_url": "https://example.com/x", "a_date": "2026-07-04 18:30:00.000Z", "a_select": "y", "selects": ["z", "x"], "a_json": {"n": [1]},
        "a_place": {"lon": 23.5, "lat": 42.25}, "a_relation": bob, "relations": [eve, ann],
    }  # fmt: skip
    assert {name: record[name] for name in expected} == expected
    assert app.records("posts").get(id).get("a_password:hash").startswith("$2")
    assert record["a_file"].startswith("notes_") and len(record["files"]) == 2

    # the form shows what was saved
    expect(tab.get_by_label("a_text", exact=True)).to_have_value("two\nlines")
    expect(tab.get_by_label("a_date", exact=True)).to_have_value(re.compile("^2026-07-04T13:30"))
    expect(tab.get_by_label("a_json", exact=True)).to_have_value(json.dumps({"n": [1]}, indent=2))
    expect(tab.get_by_label("a_password", exact=True)).to_have_value("")
    expect(row(tab, "relations").locator("li a")).to_have_text(["Eve", "Ann"])
    expect(row(tab, "an_autodate").locator("time")).to_be_visible()

    # emptying each field again
    for name in ("a_text", "an_editor", "a_number", "an_email", "a_url", "a_date", "a_json", "Latitude", "Longitude"):
        tab.get_by_label(name, exact=True).fill("")
    tab.get_by_label("a_bool", exact=True).uncheck()
    tab.get_by_label("a_select", exact=True).select_option("None")
    for name in ("z", "x"):
        row(tab, "selects").get_by_label(name, exact=True).uncheck()
    for name in ("a_relation", "relations", "a_file", "files"):
        for _ in range(row(tab, name).get_by_role("button", name="Remove").count()):
            row(tab, name).get_by_role("button", name="Remove").first.click()
    save(tab)
    record = saved("posts", id)
    empty = dict.fromkeys(["a_text", "an_editor", "an_email", "a_url", "a_date", "a_select", "a_relation", "a_file"], "")
    empty |= {"a_number": 0, "a_bool": False, "selects": [], "a_json": None, "a_place": {"lon": 0, "lat": 0}, "relations": [], "files": []}
    assert {name: record[name] for name in empty} == empty


def test_only_changes_are_sent(app, tab, make, saved):
    make("posts", {"type": "text", "name": "title"}, {"type": "text", "name": "note"}, {"type": "number", "name": "views"}, {"type": "json", "name": "data"})
    id = app.records("posts").create({"title": "old", "note": "old", "views": 1, "data": {"b": 1, "a": 2}}).id
    tab.goto(f"#/collections/posts/records/{id}")
    tab.get_by_label("title", exact=True).fill("new")
    expect(row(tab, "title")).to_contain_text("was old")
    tab.get_by_label("views", exact=True).fill("2")
    expect(tab.get_by_role("button", name="Save 2 changes")).to_be_visible()
    tab.get_by_role("button", name="Undo the change of views").click()
    expect(tab.get_by_label("views", exact=True)).to_have_value("1")
    expect(tab.get_by_label("views", exact=True)).to_be_focused()
    tab.get_by_label("data", exact=True).fill('{"a": 2,  "b": 1}')  # the same, written differently
    tab.get_by_label("note", exact=True).fill("other")
    tab.get_by_label("note", exact=True).fill("old")
    app.records("posts").update(id, {"note": "someone else's"})
    assert save(tab).request.post_data_json == {"title": "new"}
    assert (saved("posts", id)["title"], saved("posts", id)["note"]) == ("new", "someone else's")


def test_json_texts_stay_texts_and_broken_json_is_not_sent(app, tab, make, saved):
    make("posts", {"type": "json", "name": "data"})
    id = app.records("posts").create({}).id
    tab.goto(f"#/collections/posts/records/{id}")
    tab.get_by_label("data", exact=True).fill('{"a": 1')
    tab.get_by_role("button", name="Save 1 change").click()
    expect(tab.get_by_label("data", exact=True)).to_have_attribute("aria-invalid", "true")
    expect(row(tab, "data").locator(".error")).to_contain_text("This is not valid JSON.")
    for text, value in {'"1"': "1", '"true"': "true", '"a \\"b\\""': 'a "b"', "[null]": [None], "false": False, '""': ""}.items():
        tab.get_by_label("data", exact=True).fill(text)
        save(tab)
        assert saved("posts", id)["data"] == value
        expect(tab.get_by_label("data", exact=True)).to_have_value(json.dumps(value, indent=2))


def test_a_date_keeps_its_milliseconds_until_it_is_changed(app, tab, make, saved):
    make("posts", {"type": "text", "name": "title"}, {"type": "date", "name": "day"})
    id = app.records("posts").create({"day": datetime(2026, 1, 2, 3, 4, 5, 678000, UTC)}).id
    tab.goto(f"#/collections/posts/records/{id}")
    tab.get_by_label("title", exact=True).fill("x")
    save(tab)
    assert saved("posts", id)["day"] == "2026-01-02 03:04:05.678Z"


def test_files_of_others_stay(app, client, visitors, tab, make, saved):
    make("posts", {"type": "file", "name": "files", "maxSelect": 5, "protected": True})
    url, su = "/api/collections/posts/records", visitors["superuser"]
    r = client.post(url, headers=su, files=[("files", (f"{n}.txt", n.encode())) for n in ("one", "two")])
    id, (one, two) = r.json()["id"], r.json()["files"]
    tab.goto(f"#/collections/posts/records/{id}")
    with tab.context.expect_event("response", lambda r: "download=1" in r.url) as download:
        row(tab, "files").get_by_role("link", name="Download").first.click()
    assert download.value.status == 200 and "token=" in download.value.url
    assert download.value.header_value("content-disposition").startswith("attachment")
    row(tab, "files").get_by_role("button", name=f"Remove {one}").click()
    row(tab, "files").locator("input").set_input_files({"name": "three.txt", "mimeType": "text/plain", "buffer": b"three"})
    expect(row(tab, "files").locator("li")).to_have_count(2)
    r = client.patch(f"{url}/{id}", headers=su, files=[("files+", ("four.txt", b"four"))])
    assert r.status_code == 200, r.text
    save(tab)
    names = saved("posts", id)["files"]
    assert two in names and one not in names and [n.split("_")[0] for n in names] == ["two", "four", "three"]


def test_accounts(app, client, tab, saved):
    tab.goto("#/collections/users/new-record")
    email, password = f"{secrets.token_hex(6)}@example.com", secrets.token_hex(8)
    tab.get_by_label("email", exact=True).fill(email)
    tab.get_by_label("password", exact=True).fill(password)
    tab.get_by_role("button", name="Create record").click()
    expect(tab.get_by_label("Repeat the password", exact=True)).to_have_attribute("aria-invalid", "true")  # the error is next to its field
    refused(tab)
    tab.get_by_label("Repeat the password", exact=True).fill(password)
    save(tab, "Create record")
    id = tab.url.rsplit("/", 1)[1]

    def log_in(password):
        return client.post("/api/collections/users/auth-with-password", json={"identity": email, "password": password}).status_code

    assert log_in(password) == 200
    expect(row(tab, "tokenKey")).to_have_count(0)
    tab.get_by_label("verified", exact=True).check()
    assert save(tab).request.post_data_json == {"verified": True}
    assert saved("users", id)["verified"] is True and log_in(password) == 200

    new = secrets.token_hex(8)
    tab.get_by_label("password", exact=True).fill(new)
    tab.get_by_label("Repeat the password", exact=True).fill(new)
    expect(tab.get_by_role("button", name="Save 1 change")).to_be_visible()
    save(tab)
    assert (log_in(password), log_in(new)) == (400, 200)


def test_errors_are_next_to_their_fields(app, tab, make):
    authors = make("authors", {"type": "text", "name": "name"})
    make("posts", {"type": "text", "name": "title", "min": 3}, {"type": "relation", "name": "author", "collectionId": authors["id"], "maxSelect": 1, "required": True})
    tab.goto("#/collections/posts/new-record")
    expect(tab.get_by_text("Nothing yet.")).to_be_visible()
    tab.get_by_label("title", exact=True).fill("ab")
    tab.get_by_role("button", name="Create record").click()
    expect(row(tab, "title").locator(".error")).to_have_text("Must be at least 3 character(s).")
    expect(row(tab, "author").locator(".error")).to_have_count(1)
    expect(tab.get_by_label("title", exact=True)).to_be_focused()
    expect(tab.get_by_label("title", exact=True)).to_have_value("ab")
    refused(tab)


def test_leaving_with_unsaved_changes_asks(app, tab, make):
    make("posts", {"type": "text", "name": "title"})
    id = app.records("posts").create({"title": "old"}).id
    tab.goto("#/collections/posts")
    tab.get_by_role("link", name=id).click()
    address = tab.url
    dialog = tab.get_by_role("alertdialog")

    leave = {
        "link": lambda: tab.get_by_role("navigation").get_by_role("link", name="public").click(),
        "back": lambda: tab.evaluate("history.back()"),
        "logout": lambda: tab.get_by_role("button", name="Log out").click(),
    }
    tab.get_by_label("title", exact=True).fill("new")
    for go in leave.values():
        go()
        expect(dialog).to_contain_text("Your changes will be lost: title.")
        dialog.get_by_role("button", name="Keep editing").click()
        expect(dialog).to_have_count(0)
        expect(tab.get_by_label("title", exact=True)).to_have_value("new")
        expect(tab).to_have_url(address)

    warnings = []
    tab.once("dialog", lambda d: (warnings.append(d.type), d.accept()))
    tab.reload()
    assert warnings == ["beforeunload"]
    expect(tab.get_by_label("title", exact=True)).to_have_value("old")

    leave["link"]()  # nothing to lose
    expect(tab.get_by_role("heading", level=1)).to_have_text("public")
    tab.go_back()
    tab.get_by_label("title", exact=True).fill("new")
    leave["link"]()
    dialog.get_by_role("button", name="Discard changes").click()
    expect(tab.get_by_role("heading", level=1)).to_have_text("public")
    tab.go_back()
    expect(tab.get_by_label("title", exact=True)).to_have_value("old")


def test_nothing_can_be_typed_while_it_saves(app, tab, make):
    make("posts", {"type": "text", "name": "title"})
    id = app.records("posts").create({"title": "old"}).id
    tab.goto(f"#/collections/posts/records/{id}")
    title = tab.get_by_label("title", exact=True)
    waiting = []
    tab.route(f"**/api/collections/posts/records/{id}", lambda route: waiting.append(route) if route.request.method == "PATCH" else route.fallback())
    title.fill("new")
    title.focus()
    with tab.expect_request(lambda r: r.method == "PATCH"):
        tab.locator("form").evaluate("form => form.requestSubmit()")
    tab.keyboard.type(" and more")
    expect(title).to_have_value("new")
    waiting.pop().fulfill(status=400, json={"status": 400, "message": "No.", "data": {}})
    expect(tab.get_by_text("No.", exact=True)).to_be_visible()
    expect(title).to_be_focused()  # it can go on where it was
    refused(tab)


def test_changes_outlive_a_login_that_has_ended(app, tab, make):
    make("posts", {"type": "text", "name": "title"})
    id = app.records("posts").create({"title": "old"}).id
    tab.goto(f"#/collections/posts/records/{id}")
    tab.get_by_label("title", exact=True).fill("new")
    email, password = f"{secrets.token_hex(6)}@example.com", secrets.token_hex(8)
    app.records("_superusers").create({"email": email, "password": password})
    for admin in app.records("_superusers").all():
        if admin.get("email") != email:
            app.records("_superusers").update(admin.id, {"password": secrets.token_hex(8)})  # ends the login
    tab.get_by_role("button", name="Save 1 change").click()
    expect(tab.get_by_text("Your login has ended. Log in again.")).to_be_visible()
    assert "status of 401" in tab.errors.pop()
    tab.get_by_label("Email", exact=True).fill(email)
    tab.get_by_label("Password", exact=True).fill(password)
    tab.get_by_role("button", name="Log in").click()
    expect(tab.get_by_label("title", exact=True)).to_have_value("new")
    save(tab)
    assert app.records("posts").get(id).get("title") == "new"


def test_delete(app, tab, make):
    authors = make("authors", {"type": "text", "name": "name"})
    needed, free = (app.records("authors").create({"name": name}).id for name in ("needed", "free"))
    make("posts", {"type": "relation", "name": "author", "collectionId": authors["id"], "maxSelect": 1, "required": True})
    app.records("posts").create({"author": needed})
    dialog = tab.get_by_role("alertdialog")

    tab.goto(f"#/collections/authors/records/{needed}")
    tab.get_by_role("button", name="Delete").click()
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_have_count(0)
    tab.get_by_role("button", name="Delete").click()
    dialog.get_by_role("button", name="Delete record").click()
    expect(tab.get_by_role("alert")).to_contain_text("Make sure that the record is not part of a required relation reference.")
    refused(tab)

    tab.goto(f"#/collections/authors/records/{free}")
    tab.get_by_label("name", exact=True).fill("changed")  # nobody asks about changes to a deleted record
    tab.get_by_role("button", name="Delete").click()
    dialog.get_by_role("button", name="Delete record").click()
    expect(tab.get_by_role("heading", level=1)).to_have_text("authors")
    assert [r.id for r in app.records("authors").all()] == [needed]


def test_a_view_is_read_only(app, tab, make, targets):
    make("titles", type="view", viewQuery="SELECT id, title FROM public")
    tab.goto("#/collections/titles")
    expect(tab.get_by_role("link", name="New record")).to_have_count(0)
    tab.get_by_role("link", name=targets["public"].id).click()
    expect(tab.get_by_role("heading", level=1)).to_have_text("Record")
    expect(row(tab, "title")).to_contain_text("public")
    expect(tab.locator("main").locator("input, textarea, select, button")).to_have_count(0)


def test_markup_is_shown_as_text(app, tab, make):
    markup = "<img src=x onerror=alert(1)>"
    authors = make("authors", {"type": "text", "name": "name"})
    ann = app.records("authors").create({"name": markup}).id
    make("posts", {"type": "text", "name": "title", "help": markup}, {"type": "relation", "name": "author", "collectionId": authors["id"], "maxSelect": 1})
    id = app.records("posts").create({"title": markup, "author": ann}).id
    tab.goto(f"#/collections/posts/records/{id}")
    tab.get_by_label("title", exact=True).fill("new")
    expect(row(tab, "title")).to_contain_text(f"was {markup}")
    expect(row(tab, "author").get_by_role("link")).to_have_text(markup)
    row(tab, "author").get_by_role("button", name="Change", exact=True).click()
    expect(row(tab, "author").locator(".found button")).to_have_text([f"{markup}{ann}"])
    expect(tab.locator("main img")).to_have_count(0)


def test_with_the_keyboard_on_a_phone(app, new_tab, visitors, make):
    authors = make("authors", {"type": "text", "name": "name"})
    ann = app.records("authors").create({"name": "Ann"}).id
    make("posts", {"type": "text", "name": "title"}, {"type": "relation", "name": "author", "collectionId": authors["id"], "maxSelect": 1})
    id = app.records("posts").create({"title": "long" * 100}).id
    tab = new_tab(visitors["superuser"]["Authorization"], viewport={"width": 360, "height": 740})
    tab.goto(f"#/collections/posts/records/{id}")
    tab.get_by_label("title", exact=True).focus()
    tab.keyboard.press("Tab")
    author = row(tab, "author")
    expect(author.get_by_role("button", name="Choose")).to_be_focused()
    tab.keyboard.press("Enter")
    expect(author.get_by_label("Search authors", exact=True)).to_be_focused()
    tab.keyboard.type("an")
    tab.keyboard.press("Enter")  # doesn't save
    expect(author.locator(".found button")).to_have_count(1)
    assert tab.evaluate("document.documentElement.scrollWidth") == 360
    tab.keyboard.press("Tab")
    tab.keyboard.press("Enter")
    expect(author.get_by_role("link")).to_have_text("Ann")
    expect(author.get_by_role("button", name="Change", exact=True)).to_be_focused()
    save(tab)
    assert app.records("posts").get(id).get("author") == ann


@pytest.mark.parametrize("address", ["public/records/..", "public/records/.", "public/records/%2E%2E", "public/records/..%2F", "..%2F", "../new-record", "..", "../edit"])
def test_dots_in_a_link_never_reach_the_api(app, tab, address):
    """A browser shortens them: `DELETE .../records/..` would delete the whole collection."""
    tab.goto("#/collections/owned")
    expect(tab.get_by_role("heading", level=1)).to_have_text("owned")
    sent = []
    tab.on("request", lambda r: sent.append(r.url))
    tab.goto(f"#/collections/{address}")
    expect(tab.get_by_role("alert")).to_have_text("The requested resource wasn't found.")
    expect(tab.get_by_role("button", name="Delete")).to_have_count(0)
    assert not [url for url in sent if url.endswith(("/collections/", "/records/", "/collections/public/", "/api/"))]


def test_large_numbers_in_json_are_not_rounded(app, tab, make, saved):
    make("posts", {"type": "json", "name": "data"}, {"type": "number", "name": "views"})
    data = {"id": 9007199254740993, "ids": [-12345678901234567890], "part": 0.5, "text": "9007199254740993"}
    id = app.records("posts").create({"data": data, "views": 1e20}).id
    tab.goto(f"#/collections/posts/records/{id}")
    box = tab.get_by_label("data", exact=True)
    expect(box).to_have_value(json.dumps(data, indent=2))
    expect(tab.get_by_label("views", exact=True)).to_have_value("100000000000000000000")
    box.fill(json.dumps(data | {"new": 9007199254740995}))
    expect(tab.get_by_role("complementary")).to_contain_text("9007199254740995")
    save(tab)
    assert saved("posts", id)["data"] == data | {"new": 9007199254740995}
