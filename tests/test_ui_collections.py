"""The dashboard's pages for collections and their login options, in a real browser."""

import time

import pytest
from conftest import refused
from playwright.sync_api import expect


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
    expect(tab.locator("#message")).to_have_text("Saved.")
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
    expect(tab.locator("#message")).to_have_text("Saved.")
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


def test_the_menus_of_a_new_index_survive_a_rename(app, tab):
    tab.goto("#/collections/public/edit")
    tab.get_by_role("button", name="Add field").click()
    tab.locator("tr.editing").get_by_label("Name").fill("nick")
    tab.get_by_role("button", name="Add index").click()
    indexes = tab.locator("section").last
    indexes.get_by_label("Field").select_option("nick")
    tab.locator("tr.editing").get_by_label("Name").fill("handle")
    tab.keyboard.press("Tab")
    expect(indexes.get_by_label("Field")).to_have_value("handle")
    indexes.get_by_label("Unique").check()
    expect(indexes.get_by_label("SQL")).to_have_value("CREATE UNIQUE INDEX `idx_public_handle` ON `public` (`handle`)")
    tab.get_by_role("button", name="Add field").click()
    tab.locator("tr.editing").last.get_by_label("Name").fill("other")
    tab.keyboard.press("Tab")
    expect(indexes.get_by_label("Unique")).to_be_checked()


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
    expect(tab.locator("#message")).to_have_text("public is empty now.")
    expect(tab.get_by_role("link", name="0 records")).to_be_visible()
    assert len(app.records("public").all()) == 0

    tab.get_by_role("button", name="Delete", exact=True).click()
    dialog.get_by_label("Type public to confirm").fill("public")
    dialog.get_by_role("button", name="Delete collection").click()
    expect(tab.locator("#message")).to_have_text("public is deleted.")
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
    tab.get_by_role("main").get_by_role("link", name="_superusers").click()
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
    tab.get_by_role("link", name="owned", exact=True).click()
    expect(tab.get_by_role("heading", level=1)).to_have_text("owned")
    tab.goto("#/collections/public/edit")
    expect(tab.get_by_role("complementary")).to_contain_text("title is renamed to headline")  # still there, to be noted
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


def part(tab, name):
    return tab.get_by_role("region", name=name, exact=True)


def switch(tab, name):
    return tab.get_by_role("checkbox", name=f"{name}: On")


def options(app, name="users"):
    return app.find_collection(name)["options"]


def test_change_the_ways_to_log_in(app, tab):
    app.records("users").delete("user00000000002")  # two accounts without a nick would break its unique index
    tab.goto("#/collections/users/edit")
    tab.get_by_role("button", name="Add field").click()
    tab.locator("tr.editing").get_by_label("Name").fill("nick")
    tab.get_by_role("button", name="Add index").click()
    indexes = tab.locator("section", has=tab.get_by_role("heading", name="Indexes"))
    indexes.get_by_label("Field").select_option("nick")
    indexes.get_by_label("Unique").check()
    part(tab, "Password login").get_by_label("nick").check()
    codes = part(tab, "One-time codes")
    switch(tab, "One-time codes").check()
    expect(switch(tab, "One-time codes")).to_be_focused()
    codes.get_by_label("Valid for").fill("300")
    expect(codes).to_contain_text("5 minutes")
    codes.get_by_label("Digits").fill("6")
    switch(tab, "Two-step login").check()
    part(tab, "Two-step login").get_by_label("Only for accounts").fill("nick = 'boss'")
    switch(tab, "Login alerts").uncheck()
    rules = part(tab, "Who can log in")
    rules.get_by_label("Who can log in").select_option("filter")
    rules.get_by_label("Filter").fill("verified = true")
    rules.get_by_label("Who can manage the accounts").select_option("filter")
    rules.get_by_label("Filter").last.fill("@request.auth.nick = 'boss'")
    part(tab, "How long logins and links last").get_by_label("Logins, in seconds").fill("86400")
    expect(tab.get_by_role("complementary")).to_contain_text("Everyone in users will be logged out.")
    save(tab)
    opts = options(app)
    assert opts["passwordAuth"] == {"enabled": True, "identityFields": ["email", "nick"]}
    assert (opts["otp"]["enabled"], opts["otp"]["duration"], opts["otp"]["length"]) == (True, 300, 6)
    assert opts["mfa"]["enabled"] and opts["mfa"]["rule"] == "nick = 'boss'"
    assert not opts["authAlert"]["enabled"] and opts["authAlert"]["emailTemplate"]["body"]
    assert opts["authRule"] == "verified = true" and opts["manageRule"] == "@request.auth.nick = 'boss'"
    assert opts["authToken"]["duration"] == 86400

    # a new name of the field is used in all these places
    edit(tab, "nick").get_by_label("Name").fill("handle")
    expect(part(tab, "Password login").get_by_label("nick")).to_be_visible()  # until the name is complete
    tab.keyboard.press("Tab")
    expect(part(tab, "Password login").get_by_label("handle")).to_be_checked()


def test_errors_of_the_login_options_appear_next_to_them(app, tab):
    before = options(app)
    tab.goto("#/collections/users/edit")
    switch(tab, "Password login").uncheck()
    expect(tab.get_by_role("complementary")).to_contain_text("Nobody can log in")
    switch(tab, "Two-step login").check()
    logins = part(tab, "How long logins and links last").get_by_label("Logins, in seconds")
    logins.fill("5")
    tab.get_by_role("button", name="Save collection").click()
    expect(part(tab, "Two-step login").locator(".error")).to_contain_text("at least 2 auth methods")
    expect(logins).to_have_attribute("aria-invalid", "true")
    refused(tab)
    assert options(app) == before


def test_an_empty_filter_is_never_saved_as_everyone(app, tab):
    tab.goto("#/collections/users/edit")
    rules = part(tab, "Who can log in")
    rules.get_by_label("Who can log in").select_option("null")
    save(tab)
    rules.get_by_label("Who can log in").select_option("filter")
    rules.get_by_label("Filter").fill("verified = true")
    rules.get_by_label("Filter").fill("")
    tab.get_by_role("button", name="Save collection").click()
    expect(rules.get_by_label("Filter")).to_be_focused()
    assert options(app)["authRule"] is None


def test_oauth2_providers_and_their_secrets(app, tab):
    tab.goto("#/collections/users/edit")
    oauth2 = part(tab, "OAuth2 login")
    oauth2.get_by_label("On", exact=False).check()
    expect(oauth2.locator("code").first).to_have_text(tab.url.split("/_/")[0] + "/api/oauth2-redirect")
    oauth2.get_by_label("Add a provider").select_option("google")
    google = oauth2.get_by_role("group", name="Google (google)")
    expect(google.get_by_label("Client ID")).to_be_focused()
    google.get_by_label("Client ID").fill("my-id")
    google.get_by_label("Client secret").fill("my-secret")
    expect(tab.get_by_role("complementary")).not_to_contain_text("my-secret")
    oauth2.get_by_label("Add a provider").select_option("oidc2")
    oidc = oauth2.get_by_role("group", name="OIDC (oidc2)")
    oidc.get_by_label("Client ID").fill("other-id")
    oidc.get_by_label("Client secret").fill("other-secret")
    oidc.get_by_label("Login address").fill("https://login.example.com/auth")
    oidc.get_by_text("Addresses and more").click()  # closed again, but the token address is missing
    tab.get_by_role("button", name="Save collection").click()
    expect(oidc.get_by_label("Token address")).to_be_focused()
    oidc.get_by_label("Token address").fill("https://login.example.com/token")
    oidc.get_by_label("Accepted issuers").fill("https://login.example.com")
    oidc.get_by_label("Use PKCE").uncheck()
    save(tab)
    first, second = options(app)["oauth2"]["providers"]
    assert (first["name"], first["clientId"], first["clientSecret"], first["pkce"]) == ("google", "my-id", "my-secret", None)
    assert second["tokenURL"] == "https://login.example.com/token" and second["pkce"] is False
    assert second["extra"] == {"issuers": ["https://login.example.com"]}

    secret = google.get_by_label("Client secret")
    expect(secret).to_have_value("")
    expect(secret).to_have_attribute("placeholder", "Set. Type to replace it")
    google.get_by_label("Client ID").fill("new-id")
    secret.fill("typed by mistake")
    secret.fill("")
    oauth2.get_by_role("button", name="Remove OIDC (oidc2)").click()
    expect(tab.get_by_role("complementary")).to_contain_text("oidc2 is removed")
    save(tab)
    [provider] = options(app)["oauth2"]["providers"]
    assert (provider["clientId"], provider["clientSecret"]) == ("new-id", "my-secret")


def test_edit_and_test_an_email(app, tab):
    tab.goto("#/collections/users/edit")
    emails = part(tab, "Emails")
    emails.get_by_text("Email to reset a password").click()
    emails.get_by_label("Subject").and_(tab.locator(":visible")).fill("Forgot it?")
    save(tab)
    assert options(app)["resetPasswordTemplate"]["subject"] == "Forgot it?" and "{TOKEN}" in options(app)["resetPasswordTemplate"]["body"]

    emails.get_by_text("Email to reset a password").click()
    to = emails.get_by_label("Send a test to").and_(tab.locator(":visible"))
    to.fill("me@example.com")
    with tab.expect_request("**/api/settings/test/email") as sent:
        to.press("Enter")  # sends the test, not the form
    assert sent.value.post_data_json == {"email": "me@example.com", "template": "password-reset", "collection": "users"}
    expect(emails.get_by_role("status").and_(tab.locator(":visible"))).to_contain_text("Failed to send the test email")  # there is no mail server
    refused(tab)
    edit(tab, "name").get_by_label("Name").fill("full_name")  # draws the login options again
    tab.keyboard.press("Tab")
    expect(to).to_have_value("me@example.com")
    expect(emails.get_by_role("status").and_(tab.locator(":visible"))).to_contain_text("Failed to send the test email")


def test_a_new_secret_logs_everyone_out_after_a_warning(app, client, visitors, tab):
    def answer():
        return client.post("/api/collections/users/auth-refresh", headers=visitors["owner"]).status_code

    tab.goto("#/collections/users/edit")
    button = tab.get_by_role("button", name="New secret: Logins")
    button.click()
    dialog = tab.get_by_role("alertdialog")
    expect(dialog).to_contain_text("Everyone in the collection will be logged out")
    dialog.get_by_role("button", name="Cancel").click()
    expect(tab.get_by_text("Nothing yet.")).to_be_visible()
    button.click()
    dialog.get_by_role("button", name="New secret").click()
    expect(tab.get_by_role("complementary")).to_contain_text("Logins get a new secret")
    expect(tab.get_by_role("complementary")).to_contain_text('"secret": "(hidden)"')
    assert answer() == 200
    save(tab)
    assert answer() == 401


def test_the_login_options_of_superusers(app, tab):
    tab.goto("#/collections/_superusers/edit")
    expect(switch(tab, "Password login")).to_be_disabled()
    expect(part(tab, "OAuth2 login")).to_have_count(0)
    expect(part(tab, "Emails").locator("summary")).to_have_text(["Email to reset a password"])
    for label in ("Who can log in", "Who can manage the accounts"):
        expect(part(tab, "Who can log in").get_by_label(label)).to_be_disabled()
    codes, two_step = part(tab, "One-time codes"), switch(tab, "Two-step login")
    expect(codes).to_contain_text("This also turns on two-step login")
    switch(tab, "One-time codes").check()
    expect(two_step).to_be_checked()
    expect(two_step).to_be_disabled()
    save(tab)
    assert options(app, "_superusers")["otp"]["enabled"] and options(app, "_superusers")["mfa"]["enabled"]
    switch(tab, "One-time codes").uncheck()
    save(tab)
    assert not options(app, "_superusers")["otp"]["enabled"] and not options(app, "_superusers")["mfa"]["enabled"]


def test_nothing_can_be_typed_while_a_save_runs(app, tab):
    tab.goto("#/collections/public/edit")
    waiting = []
    tab.route("**/api/collections/public", lambda route: waiting.append(route) if route.request.method == "PATCH" else route.fallback())
    name = edit(tab, "title").get_by_label("Name")
    name.fill("headline")
    with tab.expect_request(lambda r: r.method == "PATCH"):
        tab.keyboard.press("Enter")
    tab.keyboard.type("lost")
    expect(name).to_have_value("headline")
    waiting.pop().fulfill(status=400, json={"message": "Not now.", "data": {}})
    expect(tab.get_by_role("alert")).to_contain_text("Not now.")
    expect(name).to_be_focused()  # to go on
    tab.keyboard.press("End")
    tab.keyboard.type("2")
    expect(name).to_have_value("headline2")
    refused(tab)


def test_a_new_collection_keeps_its_fields_while_its_type_changes(tab):
    tab.goto("#/new-collection")
    tab.get_by_role("button", name="Add field").click()
    tab.locator("tr.editing").get_by_label("Name").fill("state")
    tab.get_by_role("button", name="Add index").click()
    tab.locator("section").last.get_by_label("Field").select_option("state")
    kind = tab.get_by_label("What it holds")
    kind.select_option("view")
    expect(tab.get_by_role("button", name="Edit state", exact=True)).to_have_count(0)
    tab.get_by_label("Name", exact=True).fill("loans")
    for value in ("auth", "view", "base"):
        kind.select_option(value)
    expect(tab.locator("input[name=name]")).to_have_value("loans")
    expect(tab.locator("tr").filter(has_text="state")).to_have_count(1)
    expect(tab.locator("section code").filter(has_text="(`state`)")).to_have_count(1)


def test_any_name_can_be_shown_in_the_summary(tab):
    tab.goto("#/new-collection")
    tab.get_by_label("What it holds").select_option("view")
    tab.get_by_label("Name", exact=True).fill("FIELDS")
    expect(tab.get_by_role("complementary")).to_contain_text('"name": "FIELDS"')
    tab.get_by_label("What it holds").select_option("base")
    expect(tab.get_by_role("complementary")).to_contain_text('"name": "FIELDS"')
    expect(tab.get_by_role("complementary")).to_contain_text('"fields": [ 3 fields ]')


def test_an_index_never_moves_to_another_field(app, client, su, tab):
    index = "CREATE INDEX `idx_title` ON `public` (`title`)"
    fields = [*app.find_collection("public")["fields"], {"name": "body", "type": "text"}]
    assert client.patch("/api/collections/public", headers=su, json={"fields": fields, "indexes": [index]}).status_code == 200
    tab.goto("#/collections/public/edit")
    for old, new in (("title", "old"), ("body", "title")):
        edit(tab, old).get_by_label("Name").fill(new)
        tab.keyboard.press("Tab")
        tab.get_by_role("button", name=f"Close {new}", exact=True).click()
    edit(tab, "old").get_by_role("button", name="Remove").click()
    expect(tab.get_by_role("complementary")).to_contain_text("The index idx_title is removed")
    tab.get_by_role("button", name="Put back old").click()
    expect(tab.get_by_role("complementary")).to_contain_text("title is renamed to old")
    edit(tab, "old").get_by_role("button", name="Remove").click()
    save(tab, lose_data=True)
    assert app.find_collection("public")["indexes"] == [] and "body" not in fields_of(app, "public")


def test_hints_are_read_out_with_their_input(tab):
    tab.goto("#/collections/public/edit")
    editor = edit(tab, "title")
    pattern = editor.get_by_label("Help text")
    expect(pattern).to_have_accessible_description("For the people who fill it in")
    name = editor.get_by_label("Pattern")
    hint = name.evaluate("(i) => document.getElementById(i.getAttribute('aria-describedby')).textContent")
    name.fill("(")
    tab.get_by_role("button", name="Save collection").click()
    editor = tab.locator("tr.editing").last
    expect(editor.get_by_label("Pattern")).to_have_attribute("aria-invalid", "true")
    description = editor.locator(".error").inner_text()
    expect(editor.get_by_label("Pattern")).to_have_accessible_description(f"{hint} {description}")
    refused(tab)


def test_the_browser_warns_before_changes_are_lost(tab):
    asked = []
    tab.on("dialog", lambda dialog: (asked.append(dialog.type), dialog.accept()))
    tab.goto("#/new-collection")
    expect(tab.get_by_role("heading", level=1)).to_have_text("New collection")
    tab.get_by_role("heading", level=1).click()  # browsers never ask on a page that nobody has touched
    tab.reload()
    assert asked == []
    tab.get_by_label("Name", exact=True).fill("loans")
    tab.reload()
    assert asked == ["beforeunload"]
    tab.goto("#/collections/public/edit")
    edit(tab, "title").get_by_label("Name").fill("headline")
    tab.reload()
    assert asked == ["beforeunload"] * 2
