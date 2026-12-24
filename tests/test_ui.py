"""The dashboard: its files and their headers, and its pages in a real browser."""

import io
import json
import re
import secrets
from pathlib import Path

import pytest
from PIL import Image
from playwright.sync_api import expect

import pybase
from pybase.cli import superuser_otp
from pybase.core import records

FILES = sorted((Path(pybase.__file__).parent / "ui").iterdir())


@pytest.mark.parametrize("file", FILES, ids=lambda f: f.name)
def test_files_are_served_with_a_strict_policy(client, file):
    r = client.get(f"/_/{file.name}")
    assert r.status_code == 200 and r.content == file.read_bytes()
    assert r.headers["content-security-policy"] == (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )


def test_modules_import_files_that_exist_and_never_insert_html():
    names = {f.name for f in FILES}
    for file in FILES:
        text = file.read_text()
        assert set(re.findall(r'from "\./([^"]+)"', text)) <= names
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|setHTMLUnsafe|createContextualFragment|document\.write|\beval\(", text), file.name


# --- in a browser ----------------------------------------------------------------------------


def log_in(page, email, password):
    page.get_by_label("Email").fill(email)
    page.get_by_label("Password").fill(password)
    page.get_by_role("button", name="Log in").click()


def make_account(app, collection):
    email, password = f"{secrets.token_hex(6)}@example.com", secrets.token_hex(8)
    app.records(collection).create({"email": email, "password": password})
    return email, password


def test_login(app, page, console):
    email, password = make_account(app, "_superusers")
    page.goto("/_/")
    log_in(page, email, "wrong-password")
    expect(page.get_by_role("alert")).to_contain_text("Check the email and the password.")
    assert "status of 400" in console.pop()

    log_in(page, email, password)
    expect(page.get_by_role("heading", level=1)).to_have_text("closed")  # the first collection of `targets`
    page.get_by_role("link", name="public").click()
    expect(page.get_by_role("heading", level=1)).to_have_text("public")
    expect(page.get_by_text("1 record", exact=True)).to_be_visible()
    page.reload()
    expect(page.get_by_role("heading", level=1)).to_have_text("public")

    page.get_by_role("button", name="Log out").click()
    expect(page.get_by_role("heading", level=1)).to_have_text("Log in to PyBase")
    page.reload()
    expect(page.get_by_role("heading", level=1)).to_have_text("Log in to PyBase")


def test_two_step_login_with_a_code_from_the_server(app, su, page, console):
    email, password = make_account(app, "_superusers")
    # over the API of the `server`, which has its own process
    change = {"otp": {"enabled": True}, "mfa": {"enabled": True}}
    r = page.request.patch("/api/collections/_superusers", headers=su, data=change)
    assert r.ok, r.text()
    page.goto("/_/")
    log_in(page, email, password)
    expect(page.get_by_role("heading", level=1)).to_have_text("Enter your code")
    assert "status of 401" in console.pop()  # the answer of the first step
    page.get_by_text("No email?").click()
    otp_id, code, _ = superuser_otp(app, email)  # what `pybase superuser otp` does
    page.get_by_label("ID of the code").fill(otp_id)
    page.get_by_label("Code", exact=True).fill(code)
    page.get_by_role("button", name="Log in").click()
    expect(page.locator("nav .account")).to_contain_text(email)


def test_a_login_that_has_ended_leads_back_to_the_login(new_tab):
    tab = new_tab("x.y.z")
    tab.goto("")
    expect(tab.get_by_role("alert")).to_have_text("Your login has ended. Log in again.")
    assert all("status of 401" in e for e in tab.errors)
    tab.errors.clear()


@pytest.fixture
def emailed_link(app, client, server):
    """Asks for an email and returns the link in it, which leads to the `server`."""
    sent = []
    app.on_mailer_send()(lambda e: sent.append(e.message))
    app.save_settings({"meta": {"appURL": f"http://127.0.0.1:{server[1]}"}})

    def ask(action, body, **kw):
        r = client.post(f"/api/collections/users/{action}", json=body, **kw)
        assert r.status_code == 204, r.text
        if app._mail_threads:  # sent in the background
            app._mail_threads.shutdown(wait=True)
            app._mail_threads = None
        return re.search(r'http://[^"]+/_/#/auth/[^"]+', sent.pop().html)[0]

    return ask


def test_verification_link(app, page, emailed_link):
    email, _ = make_account(app, "users")
    page.goto(emailed_link("request-verification", {"email": email}))
    page.get_by_role("button", name="Verify").click()
    expect(page.get_by_text("Your email is verified.")).to_be_visible()
    assert records.find_by_unique_field(app, app.find_collection("users"), "email", email).get("verified") is True
    assert page.url.endswith("/_/")  # the used token is gone from the address


def test_password_reset_link(app, client, page, console, emailed_link):
    email, _ = make_account(app, "users")
    password = secrets.token_hex(8)
    link = emailed_link("request-password-reset", {"email": email})
    page.goto(link)
    page.get_by_label("Password", exact=True).fill(password)
    page.get_by_label("Repeat the password").fill("something else")
    page.get_by_role("button", name="Save the password").click()
    expect(page.get_by_label("Repeat the password")).to_have_attribute("aria-invalid", "true")  # the error is next to its field
    assert "status of 400" in console.pop()

    page.get_by_label("Repeat the password").fill(password)
    page.get_by_role("button", name="Save the password").click()
    expect(page.get_by_text("Your password is changed.")).to_be_visible()
    r = client.post("/api/collections/users/auth-with-password", json={"identity": email, "password": password})
    assert r.status_code == 200, r.text

    page.goto(link)  # a link works once
    page.get_by_label("Password", exact=True).fill(password)
    page.get_by_label("Repeat the password").fill(password)
    page.get_by_role("button", name="Save the password").click()
    expect(page.get_by_role("alert")).to_have_text("This link is not valid, or it has expired.")
    assert "status of 400" in console.pop()


def test_email_change_link(app, client, page, emailed_link):
    email, password = make_account(app, "users")
    login = client.post("/api/collections/users/auth-with-password", json={"identity": email, "password": password}).json()
    new_email = f"{secrets.token_hex(6)}@example.com"
    page.goto(emailed_link("request-email-change", {"newEmail": new_email}, headers={"Authorization": login["token"]}))
    page.get_by_label("Password").fill(password)
    page.get_by_role("button", name="Confirm").click()
    expect(page.get_by_text("Your email is changed.")).to_be_visible()
    assert app.records("users").get(login["record"]["id"]).get("email") == new_email


def test_broken_email_link(page):
    page.goto("/_/#/auth/confirm-verification/broken")
    expect(page.get_by_role("alert")).to_have_text("This link is not valid.")


# What the JS SDK does before it opens the popup. The promise resolves with the client id, and the title of the tab becomes the code that the popup sends.
WAIT_FOR_OAUTH2 = """() => new Promise((resolve) => {
  const events = new EventSource("/api/realtime");
  events.addEventListener("PB_CONNECT", async ({ lastEventId }) => {
    const body = JSON.stringify({ clientId: lastEventId, subscriptions: ["@oauth2"] });
    await fetch("/api/realtime", { method: "POST", headers: { "Content-Type": "application/json" }, body });
    resolve(lastEventId);
  });
  events.addEventListener("@oauth2", ({ data }) => { events.close(); document.title = JSON.parse(data).code; });
})"""


def test_oauth2_result_pages(page):
    page.goto("/_/")
    state = page.evaluate(WAIT_FOR_OAUTH2)
    tab = page.context.new_page()  # not a popup, so it can't close itself
    tab.goto(f"/api/oauth2-redirect?state={state}&code=abc")
    expect(tab.get_by_role("heading")).to_have_text("You are logged in")
    expect(page).to_have_title("abc")

    tab.goto(f"/api/oauth2-redirect?state={state}&code=abc")  # nobody waits for a second answer
    expect(tab.get_by_role("heading")).to_have_text("The login failed")


def test_oauth2_popup_closes_itself(page):
    page.goto("/_/")
    state = page.evaluate(WAIT_FOR_OAUTH2)
    with page.expect_popup() as popup:
        page.evaluate("(url) => { window.open(url); }", f"/api/oauth2-redirect?state={state}&code=abc")
    expect(page).to_have_title("abc")
    for _ in range(100):  # not `wait_for_event("close")`, which misses a popup that closes just before the call
        if popup.value.is_closed():
            break
        page.wait_for_timeout(100)
    assert popup.value.is_closed()


# --- the frame -------------------------------------------------------------------------------


def test_the_menu_marks_the_current_page(tab):
    tab.goto("")
    link = tab.get_by_role("link", name="public", exact=True)
    link.click()
    expect(link).to_have_attribute("aria-current", "page")
    expect(tab).to_have_title(re.compile("^public - "))
    expect(tab.get_by_role("main")).to_be_focused()


def test_the_menu_opens_and_closes_on_a_phone(new_tab, su):
    tab = new_tab(su["Authorization"], viewport={"width": 360, "height": 780})
    tab.goto("#/collections/public")
    menu, nav = tab.get_by_role("button", name="public, change"), tab.locator("nav")
    expect(menu).to_have_attribute("aria-expanded", "false")
    expect(nav).to_be_hidden()
    menu.click()
    expect(menu).to_have_attribute("aria-expanded", "true")
    nav.get_by_role("link", name="owned", exact=True).click()
    expect(tab.get_by_role("heading", level=1)).to_have_text("owned")
    expect(nav).to_be_hidden()


@pytest.mark.parametrize("address", ["#/nope", "#/collections/%E0%A4%A", "#/collections/a/b/c"])
def test_an_unknown_address_says_so(tab, address):
    tab.goto(address)
    expect(tab.get_by_role("heading", level=1)).to_have_text("This page doesn't exist")


def test_a_collection_that_is_gone_can_be_tried_again(tab):
    tab.goto("#/collections/gone")
    expect(tab.get_by_role("alert")).to_be_visible()
    expect(tab.get_by_role("button", name="Try again")).to_be_visible()
    assert all("status of 404" in e for e in tab.errors)
    tab.errors.clear()


def test_the_name_of_the_app_is_only_text(tab, su):
    name = "<img src=x onerror=window.hacked=1>"
    r = tab.request.patch("/api/settings", headers=su, data={"meta": {"appName": name}})
    assert r.ok, r.text()
    tab.goto("")
    expect(tab.locator("nav .app-name")).to_have_text(name)
    assert tab.locator("img").count() == 0 and tab.evaluate("window.hacked") is None


# --- the records of a collection ---------------------------------------------------------------


@pytest.fixture
def dashboard(app, page):
    """Opens a page of the dashboard, logged in as a new superuser: `dashboard("#/collections/posts")`."""
    email, password = make_account(app, "_superusers")
    page.goto("/_/")
    log_in(page, email, password)
    expect(page.get_by_role("navigation")).to_be_visible()
    return lambda address: page.goto(f"/_/{address}")


@pytest.fixture
def make(client, visitors):
    """Creates a collection over the API: `make("posts", {"type": "text", "name": "title"}, viewRule="")`."""

    def create(name, *fields, **options):
        r = client.post("/api/collections", headers=visitors["superuser"], json={"name": name, "fields": list(fields), **options})
        assert r.status_code == 200, r.text
        return r.json()

    return create


def column(page, name):
    """The cells of a column, from top to bottom. Waits until the table is there."""
    page.locator("thead th").filter(has_text=re.compile(f"^{name}$")).wait_for()
    index = page.locator("thead th").all_inner_texts().index(name)
    return page.locator(f"tbody td:nth-child({index + 1})")


def test_collections_can_be_searched(page, dashboard):
    dashboard("#/collections/public")
    links = page.locator("nav a[href*=collection]")
    expect(links).to_have_text(["closed", "owned", "public", "staff", "users", "_authOrigins", "_externalAuths", "_mfas", "_otps", "_superusers", "System collections", "New collection"])
    search = page.get_by_label("Search collections")
    search.fill("USERS")
    expect(links.filter(visible=True)).to_have_text(["users", "_superusers", "System collections", "New collection"])
    search.fill("nothing like this")
    expect(links.filter(visible=True)).to_have_text(["System collections", "New collection"])
    expect(page.get_by_text("No collection has this in its name.")).to_be_visible()
    search.fill("super")
    links.filter(visible=True).first.click()
    expect(page.get_by_role("heading", level=1)).to_have_text("_superusers")


def test_every_field_type_is_readable(app, client, visitors, page, dashboard, make):
    authors = make("authors", {"type": "text", "name": "name", "presentable": True})
    ann, bob = (app.records("authors").create({"name": name}).id for name in ("Ann", "Bob"))
    make(
        "posts",
        {"type": "text", "name": "a_text"}, {"type": "editor", "name": "an_editor"}, {"type": "number", "name": "a_number"},
        {"type": "bool", "name": "a_bool"}, {"type": "email", "name": "an_email"}, {"type": "url", "name": "a_url"},
        {"type": "date", "name": "a_date"}, {"type": "select", "name": "a_select", "values": ["x", "y"], "maxSelect": 2},
        {"type": "json", "name": "a_json"}, {"type": "geoPoint", "name": "a_place"}, {"type": "password", "name": "a_password"},
        {"type": "relation", "name": "a_relation", "collectionId": authors["id"], "maxSelect": 1},
        {"type": "relation", "name": "relations", "collectionId": authors["id"], "maxSelect": 5},
        {"type": "file", "name": "a_file", "maxSelect": 1}, {"type": "file", "name": "protected", "maxSelect": 2, "protected": True},
    )  # fmt: skip
    image = io.BytesIO()
    Image.new("RGB", (120, 120), "red").save(image, "PNG")
    data = {
        "a_text": "<b>not bold</b> " + "long " * 100, "an_editor": "<p>Some <b>bold</b> text</p>", "a_number": "1.5", "a_bool": "true",
        "an_email": "a@example.com", "a_url": "https://example.com/x", "a_date": "2026-07-04 18:30:00.000Z", "a_select": ["x", "y"],
        "a_json": json.dumps({"n": [1]}), "a_place": json.dumps({"lon": 23.5, "lat": 42.25}), "a_password": secrets.token_hex(8),
        "a_relation": ann, "relations": [ann, bob],
    }  # fmt: skip
    files = [("a_file", ("notes.txt", b"hello")), ("protected", ("red.png", image.getvalue()))]
    r = client.post("/api/collections/posts/records", headers=visitors["superuser"], data=data, files=files)
    assert r.status_code == 200, r.text

    page.context.new_cdp_session(page).send("Emulation.setTimezoneOverride", {"timezoneId": "America/Chicago"})
    dashboard("#/collections/posts")
    text = column(page, "a_text").inner_text()
    assert text.startswith("<b>not bold</b> long") and text.endswith("…") and len(text) < 250
    for name, shown in {
        "an_editor": "Some bold text", "a_number": "1.5", "a_bool": "true", "an_email": "a@example.com", "a_url": "https://example.com/x",
        "a_json": '{"n":[1]}', "a_place": "42.25, 23.5", "a_relation": "Ann", "a_file": re.compile(r"^notes_\w+\.txt$"),
    }.items():  # fmt: skip
        expect(column(page, name)).to_have_text(shown)
    expect(column(page, "a_date")).to_contain_text(re.compile("Jul 4, 2026, 1:30"))
    expect(column(page, "a_date").locator("time")).to_have_attribute("title", "2026-07-04 18:30:00 UTC")
    expect(column(page, "a_select").locator(".tag")).to_have_text(["x", "y"])
    expect(column(page, "relations").get_by_role("link")).to_have_text(["Ann", "Bob"])
    assert "a_password" not in page.locator("thead").inner_text()

    protected = column(page, "protected")
    expect(protected.get_by_role("img")).to_have_js_property("naturalWidth", 100)  # the thumbnail was loaded
    with page.expect_popup() as popup:
        protected.get_by_role("link").click()
    popup.value.wait_for_load_state()
    assert "token=" in popup.value.url and popup.value.get_by_role("img").evaluate("(i) => i.naturalWidth") == 120

    column(page, "relations").get_by_role("link", name="Bob").click()
    expect(page.get_by_role("heading", level=1)).to_have_text("authors")
    expect(column(page, "id")).to_have_text([bob])


def test_sorting_paging_and_filter_are_in_the_address(app, page, dashboard, make):
    make("posts", {"type": "text", "name": "title"}, {"type": "number", "name": "views"})
    for i in range(60):
        app.records("posts").create({"title": f"Post {i:02}", "views": -i})
    dashboard("#/collections/posts")
    titles = column(page, "title")
    expect(titles).to_have_count(50)
    expect(titles.first).to_have_text("Post 59")  # the newest first
    expect(page.get_by_text("1–50 of 60 records")).to_be_visible()

    sort = page.get_by_role("columnheader", name="views").get_by_role("button")
    sort.click()
    expect(page.get_by_role("columnheader", name="views")).to_have_attribute("aria-sort", "ascending")
    expect(titles.first).to_have_text("Post 59")
    sort.click()
    expect(titles.first).to_have_text("Post 00")
    expect(sort).to_be_focused()  # so that the keyboard can go on from here
    page.get_by_role("button", name="Next").click()
    expect(page.get_by_text("51–60 of 60 records")).to_be_visible()
    expect(titles.first).to_have_text("Post 50")
    assert page.url.endswith("#/collections/posts?page=2&sort=-views")
    page.reload()
    expect(titles.first).to_have_text("Post 50")

    page.get_by_label("Filter").fill('title ~ "post 1"')
    page.get_by_label("Filter").press("Enter")
    expect(page.get_by_text("10 records", exact=True)).to_be_visible()  # and back on the first page
    expect(titles.first).to_have_text("Post 10")
    page.reload()
    expect(page.get_by_label("Filter")).to_have_value('title ~ "post 1"')
    expect(titles).to_have_count(10)
    page.go_back()
    expect(titles.first).to_have_text("Post 50")
    expect(page.get_by_label("Filter")).to_have_value("")

    dashboard("#/collections/posts?page=99")  # past the end
    expect(page.get_by_text("51–60 of 60 records")).to_be_visible()
    dashboard("#/collections/posts?filter=views%20%3E%205")
    page.get_by_role("button", name="Clear the filter").click()
    expect(titles).to_have_count(50)


@pytest.mark.parametrize(
    "filter, problem",
    [
        ("titel ~ 'x'", 'public has no field "titel". Its fields are id, title, secret, owner, next.'),
        ("title = news", 'public has no field "news".'),
        ("next.titel = 1", 'owned has no field "titel".'),
        ("title = 'x", "A quote is never closed."),
        ("title = ", "The server can't use this filter."),
    ],
)
def test_a_broken_filter_says_what_is_wrong(page, console, dashboard, filter, problem):
    dashboard("#/collections/public")
    page.get_by_label("Filter").fill(filter)
    page.get_by_role("button", name="Filter").click()
    expect(page.get_by_label("Filter")).to_have_attribute("aria-invalid", "true")
    expect(page.locator(".filter .error")).to_contain_text(problem)
    expect(page.get_by_label("Filter")).to_have_value(filter)
    expect(page.get_by_role("table")).to_be_hidden()
    assert "status of 400" in console.pop()

    page.get_by_label("Filter").fill("next.title = 'owned'")
    page.get_by_role("button", name="Filter").click()
    expect(column(page, "title")).to_have_text(["public"])
    expect(page.locator(".filter .error")).to_have_count(0)


def test_delete_with_the_keyboard(app, page, dashboard, make):
    make("posts", {"type": "text", "name": "title"})
    for title in "abc":
        app.records("posts").create({"title": title})
    dashboard("#/collections/posts")
    page.get_by_label("Select all records on this page").press("Space")
    expect(page.get_by_text("3 records selected")).to_be_visible()
    page.locator("tbody input").nth(1).press("Space")  # not "b"
    expect(page.get_by_text("2 records selected")).to_be_visible()

    page.get_by_role("button", name="Delete").press("Enter")
    dialog = page.get_by_role("alertdialog")
    expect(dialog.get_by_role("heading")).to_have_text("Delete 2 records?")
    expect(dialog.get_by_role("button", name="Cancel")).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    assert len(app.records("posts").all()) == 3

    page.get_by_role("button", name="Delete").press("Enter")
    dialog.get_by_role("button", name="Delete 2 records").press("Enter")
    expect(page.get_by_text("Deleted 2 records.")).to_be_visible()
    expect(column(page, "title")).to_have_text(["b"])
    assert [r.get("title") for r in app.records("posts").all()] == ["b"]


def test_a_refused_delete_is_explained(app, page, console, dashboard, make):
    authors = make("authors", {"type": "text", "name": "name"})
    needed, free = (app.records("authors").create({"name": name}).id for name in ("needed", "free"))
    make("posts", {"type": "relation", "name": "author", "collectionId": authors["id"], "maxSelect": 1, "required": True})
    app.records("posts").create({"author": needed})
    dashboard("#/collections/authors")
    page.get_by_label("Select all records on this page").check()
    page.get_by_role("button", name="Delete").click()
    page.get_by_role("button", name="Delete 2 records").click()
    expect(page.get_by_role("alert")).to_contain_text("1 record could not be deleted.")
    expect(page.get_by_role("alert")).to_contain_text(f"{needed}: Failed to delete record.")
    expect(column(page, "id")).to_have_text([needed])
    assert free != needed and "status of 400" in console.pop()


def test_a_view_is_read_only(page, dashboard, make):
    make("titles", type="view", viewQuery="SELECT id, title FROM public")
    dashboard("#/collections/titles")
    expect(column(page, "title")).to_have_text(["public"])
    expect(page.locator("main").get_by_role("checkbox")).to_have_count(0)


def test_a_big_collection_loads_one_page(app, page, dashboard, make):
    make("big", {"type": "text", "name": "title"})
    with app.db.write() as tx:
        tx.executemany("INSERT INTO big (id, title) VALUES (?, ?)", ((f"{i:015}", f"Row {i}") for i in range(100_000)))
    sizes = []
    page.on("response", lambda r: sizes.append(len(r.body())) if "/big/records" in r.url else None)
    dashboard("#/collections/big")
    expect(page.get_by_text("1–50 of 100,000 records")).to_be_visible()
    expect(column(page, "title").first).to_have_text("Row 99999")
    assert len(sizes) == 2 and sum(sizes) < 20_000


def test_records_on_a_phone(page, dashboard):
    page.set_viewport_size({"width": 360, "height": 740})
    dashboard("#/collections/public")
    expect(column(page, "title")).to_have_text(["public"])
    assert page.evaluate("document.documentElement.scrollWidth") == 360  # only the table scrolls sideways
    page.get_by_role("button", name="public, change").click()
    page.get_by_role("navigation").get_by_role("link", name="closed").click()
    expect(page.get_by_role("heading", level=1)).to_have_text("closed")
    expect(page.get_by_role("navigation")).to_be_hidden()
