"""The dashboard: its files and their headers, and its pages in a real browser."""

import re
import secrets
from pathlib import Path

import pytest
from playwright.sync_api import expect

import pybase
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
    expect(page.get_by_text("1 record.")).to_be_visible()
    page.reload()
    expect(page.get_by_role("heading", level=1)).to_have_text("public")

    page.get_by_role("button", name="Log out").click()
    expect(page.get_by_role("heading", level=1)).to_have_text("Log in to PyBase")
    page.reload()
    expect(page.get_by_role("heading", level=1)).to_have_text("Log in to PyBase")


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
