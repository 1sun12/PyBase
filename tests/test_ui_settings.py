"""The dashboard's settings, in a real browser. Skipped without Playwright and its Chromium."""

import json

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
expect = sync_api.expect


def token(tab):
    return tab.evaluate("JSON.parse(sessionStorage.getItem('pybase-login')).token")


def settings(tab):
    return tab.request.get("../api/settings", headers={"Authorization": token(tab)}).json()


def part(tab, name):
    return tab.get_by_role("region", name=name, exact=True)


def save(tab):
    with tab.expect_response(lambda r: r.request.method == "PATCH") as answer:
        tab.get_by_role("button", name="Save settings").click()
    assert answer.value.status == 200, answer.value.text()
    sent = json.loads(answer.value.request.post_data)
    expect(tab.locator("#message")).to_have_text("Saved.")
    return sent


def opened(tab):
    tab.goto("#/settings")
    expect(tab.get_by_role("heading", level=1)).to_have_text("Settings")
    expect(part(tab, "Application").get_by_label("Name", exact=True)).to_be_visible()


def test_the_menu_leads_to_the_page(tab):
    tab.goto("")
    tab.get_by_role("link", name="Settings").click()
    expect(tab.get_by_role("heading", level=1)).to_have_text("Settings")
    expect(tab.get_by_role("link", name="Settings")).to_have_attribute("aria-current", "page")


def test_only_what_changed_is_sent_and_the_frame_follows(tab):
    opened(tab)
    part(tab, "Application").get_by_label("Name", exact=True).fill("My shop")
    assert save(tab) == {"meta": {"appName": "My shop"}}
    expect(tab.locator("nav .app-name")).to_have_text("My shop")
    assert settings(tab)["meta"]["appName"] == "My shop"


def test_nothing_changed_sends_nothing(tab):
    opened(tab)
    tab.get_by_role("button", name="Save settings").click()
    expect(tab.locator("#message")).to_have_text("There is nothing to save.")


def test_a_bad_value_is_shown_next_to_its_input(tab):
    opened(tab)
    address = part(tab, "Application").get_by_label("Address of the sender")
    address.evaluate("node => { node.type = 'text'; }")  # past the browser's own check
    address.fill("not an address")
    tab.get_by_role("button", name="Save settings").click()
    expect(address).to_have_attribute("aria-invalid", "true")
    assert settings(tab)["meta"]["senderAddress"] != "not an address"
    assert all("status of 400" in e for e in tab.errors)
    tab.errors.clear()


def test_the_password_of_the_mail_server_is_never_shown(tab):
    opened(tab)
    email = part(tab, "Email")
    email.get_by_label("Send emails").check()
    email.get_by_label("Server", exact=True).fill("smtp.example.org")
    email.get_by_label("Password").fill("the-mail-password")
    sent = save(tab)
    assert sent["smtp"]["password"] == "the-mail-password" and sent["smtp"]["host"] == "smtp.example.org"
    expect(email.get_by_label("Password")).to_have_value("")
    assert "the-mail-password" not in json.dumps(settings(tab))
    part(tab, "Application").get_by_label("Name", exact=True).fill("Other")
    assert save(tab) == {"meta": {"appName": "Other"}}  # it stays


def test_rate_limit_rules(tab):
    opened(tab)
    limits = part(tab, "Rate limits")
    limits.get_by_label("Limit requests").check()
    limits.get_by_role("button", name="Add rule").click()
    new = limits.locator("fieldset").last
    expect(new.get_by_label("What it covers")).to_be_focused()
    new.get_by_label("What it covers").fill("posts:create")
    new.get_by_label("For").select_option("@guest")
    new.get_by_label("Requests").fill("5")
    new.get_by_label("In seconds").fill("60")
    limits.get_by_role("button", name="Remove rule 1", exact=True).click()
    limits.get_by_label("Addresses that aren't limited").fill("10.0.0.0/8\n\n 192.0.2.1 ")
    sent = save(tab)
    assert sent["rateLimits"]["rules"][-1] == {"label": "posts:create", "audience": "@guest", "duration": 60, "maxRequests": 5}
    stored = settings(tab)["rateLimits"]
    assert stored["excludedIPs"] == ["10.0.0.0/8", "192.0.2.1"] and stored["rules"][-1]["label"] == "posts:create"


def test_a_bad_rule_is_shown_at_that_rule(tab):
    opened(tab)
    limits = part(tab, "Rate limits")
    limits.get_by_label("What it covers").first.fill("no spaces allowed here")
    tab.get_by_role("button", name="Save settings").click()
    expect(limits.get_by_label("What it covers").first).to_have_attribute("aria-invalid", "true")
    tab.errors.clear()


def test_logs_and_batch(tab):
    opened(tab)
    logs = part(tab, "Logs")
    logs.get_by_label("Days to keep").fill("30")
    logs.get_by_label("What to store").select_option("4")
    part(tab, "Batch requests").get_by_label("Allow batch requests").check()
    assert save(tab) == {"logs": {"maxDays": 30, "minLevel": 4}, "batch": {"enabled": True}}


def test_a_proxy_header_is_pointed_out_until_it_is_named(new_tab, app):
    from conftest import make_auth

    tab = new_tab(make_auth(app, "_superusers")["Authorization"], extra_http_headers={"X-Forwarded-For": "203.0.113.9"})
    opened(tab)
    proxy = part(tab, "Behind a proxy")
    expect(proxy.get_by_role("status")).to_contain_text("This request came with a X-Forwarded-For header")
    proxy.get_by_label("Headers with the visitor's address").fill("X-Forwarded-For")
    save(tab)
    tab.reload()
    expect(part(tab, "Behind a proxy").get_by_label("Headers with the visitor's address")).to_have_value("X-Forwarded-For")
    expect(part(tab, "Behind a proxy").get_by_role("status")).to_have_count(0)


def test_a_test_email_says_how_it_went(tab):
    opened(tab)
    email = part(tab, "Email")
    email.get_by_label("Send to").fill("ann@example.com")
    email.get_by_role("button", name="Send a test email").click()
    expect(email.locator(".test [role=status]")).not_to_have_text("Sending...")
    expect(email.get_by_role("button", name="Send a test email")).to_be_enabled()
    assert email.locator(".test [role=status]").inner_text()
    tab.errors.clear()  # without a mail server the request is refused


def test_superuser_ips_are_not_offered_yet(tab):
    opened(tab)
    expect(tab.get_by_text("Superuser", exact=False).filter(has_text="IP")).to_have_count(0)
