"""Email: SMTP sending, verification, password reset, email change and login alerts. Nothing leaves this machine."""

import email
import email.policy
import re
import secrets
import socketserver
import threading

import pytest

from pybase.core.tokens import find_auth_record_by_token, new_auth_token, new_token
from pybase.tools.mailer import MailError, Message, html_to_text, send_smtp

URL = "/api/collections/users"
SMTP = {"enabled": True, "host": "127.0.0.1", "port": 0, "username": "", "password": "", "authMethod": "", "tls": False, "localName": ""}


class _Smtp(socketserver.StreamRequestHandler):
    """Just enough SMTP to receive one message."""

    def handle(self):
        say = lambda s: self.wfile.write(s.encode() + b"\r\n")  # noqa: E731
        say("220 test")
        while line := self.rfile.readline().decode().strip():
            self.server.lines.append(line)
            verb = line.split()[0].upper()
            if verb == "EHLO":
                say("250-test\r\n250 AUTH PLAIN LOGIN")
            elif verb == "AUTH":
                say("235 ok")
            elif verb == "DATA":
                say("354 go")
                data = []
                while (row := self.rfile.readline()) != b".\r\n":
                    data.append(row)
                self.server.messages.append(b"".join(data))
                say("250 ok")
            elif verb == "QUIT":
                say("221 bye")
                return
            else:
                say("250 ok")


@pytest.fixture
def smtp():
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Smtp) as server:
        server.lines, server.messages = [], []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        server.config = SMTP | {"port": server.server_address[1]}
        yield server
        server.shutdown()


@pytest.fixture
def outbox(app):
    """Messages that would have been sent. ``wait()`` finishes the background ones first."""
    sent = []

    @app.on_mailer_send()
    def capture(e):
        sent.append(e.message)

    class Outbox(list):
        def wait(self):
            if app._mail_threads:
                app._mail_threads.shutdown(wait=True)
                app._mail_threads = None
            out, sent[:] = list(sent), []
            return out

    return Outbox()


@pytest.fixture
def account(app):
    password = secrets.token_hex(8)
    return app.records("users").create({"email": f"{secrets.token_hex(6)}@example.com", "password": password}), password


def token_in(message):
    return re.search(r"/_/#/auth/[a-z-]+/([\w.-]+)", message.html)[1]


def post(client, action, body, status=204, **kw):
    r = client.post(f"{URL}/{action}", json=body, **kw)
    assert r.status_code == status, r.text
    return r.json() if status != 204 else None


def login(client, identity, password, agent="one"):
    return client.post(f"{URL}/auth-with-password", json={"identity": identity, "password": password}, headers={"User-Agent": agent})


# --- sending ---------------------------------------------------------------------------------


def test_no_email_without_encryption_if_it_is_required(smtp):
    message = Message(to=["to@example.com"], subject="a", html="b", sender="from@example.com")
    with pytest.raises(MailError, match="requireTLS"):
        send_smtp(smtp.config | {"requireTLS": True}, message)
    assert smtp.messages == []


def test_smtp(smtp):
    message = Message(
        to=["to@example.com"], bcc=["hidden@example.com"], subject="Héllo\r\nBcc: evil@example.com", html="<p>Hi <a href='http://x.co'>there</a></p>",
        sender="from@example.com", sender_name="Süpport", attachments={"a.txt": b"data"},
    )  # fmt: skip
    send_smtp(smtp.config | {"username": "u", "password": "p"}, message)
    assert [x[8:] for x in smtp.lines if x.upper().startswith("RCPT")] == ["<to@example.com>", "<hidden@example.com>"]
    assert any(x.startswith("AUTH PLAIN") for x in smtp.lines)
    got = email.message_from_bytes(smtp.messages[0], policy=email.policy.default)
    assert (got["Subject"], got["From"], got["To"], got["Bcc"]) == ("Héllo Bcc: evil@example.com", "Süpport <from@example.com>", "to@example.com", None)
    assert got.get_body(("plain",)).get_content().strip() == "Hi [there](http://x.co)"
    assert "<p>Hi" in got.get_body(("html",)).get_content()
    assert [a.get_filename() for a in got.iter_attachments()] == ["a.txt"]


def test_smtp_errors(smtp, monkeypatch):
    message = Message(to=["to@example.com"], subject="s", html="h", sender="from@example.com")
    with pytest.raises(MailError):
        send_smtp(SMTP | {"port": 1}, message)
    with pytest.raises(MailError):
        send_smtp(smtp.config, Message(to=["a@x.co\nRCPT TO:<b@x.co>"], subject="s", html="h", sender="from@example.com"))
    # the password never travels unencrypted to another machine
    import smtplib

    real = smtplib.SMTP
    monkeypatch.setattr(smtplib, "SMTP", lambda host, *a, **k: real("127.0.0.1", *a, **k))
    with pytest.raises(MailError, match="unencrypted"):
        send_smtp(smtp.config | {"host": "mail.example.com", "username": "u", "password": "p"}, message)
    assert smtp.messages == []


def test_html_to_text():
    html = "<html><head><title>T</title><style>p{}</style></head><body><p>A&amp;B</p>\n<ul><li>x</li><li>y</li></ul><img src=a>end<br>z</body></html>"
    assert html_to_text(html) == "A&B\n- x\n- y\nend\nz"


def test_settings_and_test_email(client, su, smtp, app):
    r = client.post("/api/settings/test/email", headers=su, json={"email": "me@example.com", "template": "verification"})
    assert (r.status_code, "enable smtp" in r.json()["message"]) == (400, True)
    assert client.patch("/api/settings", headers=su, json={"smtp": {"enabled": True, "host": ""}}).status_code == 400
    assert client.patch("/api/settings", headers=su, json={"smtp": smtp.config}).status_code == 200
    for template in ("verification", "password-reset", "email-change", "login-alert"):
        r = client.post("/api/settings/test/email", headers=su, json={"email": "me@example.com", "template": template, "collection": "users"})
        assert r.status_code == 204, r.text
    assert len(smtp.messages) == 4 and b"Acme" in smtp.messages[0]
    r = client.post("/api/settings/test/email", headers=su, json={"email": "x", "template": "x", "collection": "nope"})
    assert set(r.json()["data"]) == {"email", "template", "collection"}
    assert client.post("/api/settings/test/email", json={}).status_code == 401


# --- flows -----------------------------------------------------------------------------------


def test_verification(client, app, outbox, account):
    rec, password = account
    post(client, "request-verification", {"email": rec.get("email")})
    post(client, "request-verification", {"email": rec.get("email")})  # too soon: not sent twice
    (message,) = outbox.wait()
    assert message.to == [rec.get("email")] and message.subject == "Verify your Acme email"
    token = token_in(message)
    assert client.get("/api/collections/users/records", headers={"Authorization": token}).status_code == 401  # it can't log in
    post(client, "confirm-verification", {"token": token})
    assert app.records("users").get(rec.id).get("verified") is True
    post(client, "confirm-verification", {"token": token})  # opening the link twice is fine
    post(client, "request-verification", {"email": rec.get("email")})
    assert outbox.wait() == []  # already verified
    assert login(client, rec.get("email"), password).status_code == 200


def test_verification_token_belongs_to_one_address(client, app, outbox, account):
    rec = account[0]
    token = new_token(rec, "verification", email="other@example.com")
    data = post(client, "confirm-verification", {"token": token}, 400)["data"]
    assert data["token"]["code"] == "validation_token_email_mismatch"


def test_password_reset(client, app, outbox, account):
    rec, old = account
    session = new_auth_token(rec)
    post(client, "request-password-reset", {"email": rec.get("email")})
    (message,) = outbox.wait()
    token, new = token_in(message), secrets.token_hex(8)
    data = post(client, "confirm-password-reset", {"token": token, "password": new, "passwordConfirm": "x"}, 400)["data"]
    assert data["passwordConfirm"]["code"] == "validation_values_mismatch"
    assert set(post(client, "confirm-password-reset", {"token": token, "password": "short", "passwordConfirm": "short"}, 400)["data"]) == {"password"}
    post(client, "confirm-password-reset", {"token": token, "password": new, "passwordConfirm": new})
    assert login(client, rec.get("email"), old).status_code == 400
    assert login(client, rec.get("email"), new).json()["record"]["verified"] is True
    assert find_auth_record_by_token(app, session) is None  # earlier logins end
    data = post(client, "confirm-password-reset", {"token": token, "password": old, "passwordConfirm": old}, 400)["data"]
    assert data["token"]["code"] == "validation_invalid_token"  # the link works once


def test_email_change(client, app, outbox, account):
    rec, password = account
    auth = {"Authorization": new_auth_token(rec)}
    new = f"{secrets.token_hex(6)}@example.com"
    assert post(client, "request-email-change", {"newEmail": new}, 401)
    taken = app.records("users").create({"email": f"{secrets.token_hex(6)}@example.com", "password": password}).get("email")
    for address, code in ((taken, "validation_invalid_new_email"), (rec.get("email"), "validation_not_in_invalid"), ("nope", "validation_is_email")):
        assert post(client, "request-email-change", {"newEmail": address}, 400, headers=auth)["data"]["newEmail"]["code"] == code
    post(client, "request-email-change", {"newEmail": new}, headers=auth)
    (message,) = outbox.wait()
    assert message.to == [new]
    body = {"token": token_in(message), "password": "wrong"}
    assert post(client, "confirm-email-change", body, 400)["data"]["password"]["code"] == "validation_invalid_password"
    post(client, "confirm-email-change", body | {"password": password})
    saved = app.records("users").get(rec.id)
    assert (saved.get("email"), saved.get("verified")) == (new, True)
    assert post(client, "confirm-email-change", body | {"password": password}, 400)["data"]["token"]["code"].startswith("validation_")


def test_email_changes_cannot_flood_an_address(client, app, outbox):
    """With many accounts, from many places, and with other spellings of the same address."""
    app.save_settings({"trustedProxy": {"headers": ["X-Real-IP"]}})

    def ask(ip, address):
        rec = app.records("users").create({"email": f"{secrets.token_hex(6)}@example.com", "password": secrets.token_hex(8)})
        headers = {"Authorization": new_auth_token(rec), "X-Real-IP": ip}
        return client.post(f"{URL}/request-email-change", json={"newEmail": address}, headers=headers).status_code

    spellings = ["ann.lee@example.com", "Ann.Lee@Example.com", "annlee+1@example.com", "a.n.n.l.e.e+2@example.com", "annlee@example.com"]
    assert [ask(f"10.0.0.{i}", address) for i, address in enumerate(spellings * 2)] == [204] * 5 + [429] * 5
    assert ask("10.0.0.9", "ann@example.com") == 204
    # one IPv6 connection has a whole /64 network
    assert [ask(f"2001:db8::{i:x}", f"someone{i}@example.com") for i in range(22)] == [204] * 20 + [429] * 2
    assert ask("2001:db8:0:1::1", "someone21@example.com") == 204
    assert len(outbox.wait()) == 5 + 1 + 20 + 1


KINDS = ["verification", "password-reset", "otp", "alert"]


@pytest.fixture
def ask(client, app, su, outbox):
    """`ask(kind, email, ip)` makes PyBase send that email to a new account with this address, and deletes the account again."""
    app.save_settings({"trustedProxy": {"headers": ["X-Real-IP"]}, "smtp": {"enabled": True, "host": "127.0.0.1"}})
    assert client.patch(URL, headers=su, json={"otp": {"enabled": True}, "authAlert": {"enabled": True}}).status_code == 200

    def run(kind, address, ip="10.0.0.1", **data):
        password = secrets.token_hex(8)
        rec = app.records("users").create({"email": address, "password": password, **data})
        headers = {"X-Real-IP": ip}
        if kind == "alert":
            for agent in ("one", "two"):  # the first login gives no alert
                r = client.post(f"{URL}/auth-with-password", json={"identity": address, "password": password}, headers=headers | {"User-Agent": agent})
                assert r.status_code == 200
        else:
            assert client.post(f"{URL}/request-{kind}", json={"email": address}, headers=headers).status_code < 300
        sent = len(outbox.wait())
        app.delete(rec)
        return sent

    return run


@pytest.mark.parametrize("kind", KINDS)
def test_new_accounts_cannot_flood_an_address(ask, kind):
    spellings = ["ann.lee@example.com", "annlee+1@example.com", "Ann.Lee@example.com", "annlee@example.com"]
    limit = 20 if kind == "otp" else 5
    assert [ask(kind, address, f"10.0.0.{i}") for i, address in enumerate(spellings * 6)] == [1] * limit + [0] * (24 - limit)
    assert [ask(k, "ann.lee@example.com") for k in KINDS if k != kind] == [1] * 3  # each kind has its own limit
    if kind != "verification":  # an account whose owner has proved the address still gets its emails
        assert ask(kind, "ann.lee@example.com", verified=True) == 1


@pytest.mark.parametrize("kind", KINDS)
def test_one_client_cannot_email_any_number_of_strangers(ask, monkeypatch, caplog, kind):
    monkeypatch.setattr("pybase.apis.rate_limit.MAILS_PER_CLIENT", 3)
    assert [ask(kind, f"someone{i}@example.com") for i in range(5)] == [1] * 3 + [0] * 2
    assert len([r for r in caplog.records if "too many emails" in r.message]) == 1
    assert ask(kind, "someone4@example.com", "10.0.0.2") == 1


def test_one_client_cannot_flood_an_address_with_codes(ask):
    assert [ask("otp", f"ann+{i}@example.com") for i in range(7)] == [1] * 5 + [0] * 2


def test_a_browsers_name_cannot_flood_an_address_with_alerts(client, app, ask, outbox):
    """One account is enough for this: each new user agent counts as a new device."""
    password = secrets.token_hex(8)
    app.records("users").create({"email": "ann@example.com", "password": password})
    assert all(login(client, "ann@example.com", password, f"agent {i}").status_code == 200 for i in range(10))
    assert len(outbox.wait()) == 5


def test_unknown_accounts_look_the_same(client, outbox):
    for action in ("request-verification", "request-password-reset"):
        post(client, action, {"email": "nobody@example.com"})
        assert post(client, action, {"email": "nope"}, 400)["data"]["email"]["code"] == "validation_is_email"
    assert outbox.wait() == []


@pytest.mark.parametrize("kind", ["auth", "file", "verification", "passwordReset", "emailChange"])
def test_each_token_only_does_its_own_job(client, app, su, account, kind):
    rec, password = account
    token = new_token(rec, kind, email=rec.get("email"), newEmail="new@example.com")
    new = secrets.token_hex(8)
    results = {
        "auth": client.get("/api/collections/users/records", headers={"Authorization": token}).status_code == 200,
        "emailChange": client.post(f"{URL}/confirm-email-change", json={"token": token, "password": password}).status_code == 204,
        "verification": client.post(f"{URL}/confirm-verification", json={"token": token}).status_code == 204,
        "passwordReset": client.post(f"{URL}/confirm-password-reset", json={"token": token, "password": new, "passwordConfirm": new}).status_code == 204,
    }
    assert [k for k, worked in results.items() if worked] == ([kind] if kind != "file" else [])


def test_tokens_of_another_collection_are_refused(client, app, su, account):
    client.post("/api/collections", headers=su, json={"name": "members", "type": "auth"})
    other = app.records("members").create({"email": account[0].get("email"), "password": secrets.token_hex(8)})
    token = new_token(other, "verification", email=other.get("email"))
    assert post(client, "confirm-verification", {"token": token}, 400)["data"]["token"]["code"] == "validation_token_collection_mismatch"
    for bad in ("", "x", "a.b.c"):
        assert "token" in post(client, "confirm-verification", {"token": bad}, 400)["data"]


def test_superusers(client, su, outbox, app):
    base = "/api/collections/_superusers"
    for action in ("request-verification", "confirm-verification", "confirm-email-change"):
        assert client.post(f"{base}/{action}", json={}).status_code == 400
    address = app.records("_superusers").all()[0].get("email")
    assert client.post(f"{base}/request-password-reset", json={"email": address}).status_code == 204
    assert outbox.wait()[0].to == [address]


# --- templates and alerts --------------------------------------------------------------------


def test_templates_escape_record_values(client, app, su, outbox, account):
    rec = account[0]
    app.records("users").update(rec.id, {"name": "<img src=x>{TOKEN}{APP_NAME}\r\nBcc: evil@example.com"})
    template = {"subject": "Hi {RECORD:name}", "body": "{RECORD:name} {RECORD:tokenKey} {NOPE} {TOKEN}"}
    assert client.patch(URL, headers=su, json={"verificationTemplate": template}).status_code == 200
    post(client, "request-verification", {"email": rec.get("email")})
    (message,) = outbox.wait()
    assert "&lt;img src=x&gt;{TOKEN}{APP_NAME}" in message.html  # escaped, and not expanded again
    assert "{RECORD:tokenKey} {NOPE}" in message.html and rec.get("tokenKey") not in message.html
    message.sender = "from@example.com"
    assert message.build()["Subject"] == "Hi <img src=x>{TOKEN}{APP_NAME} Bcc: evil@example.com"


def test_login_alerts(client, app, su, outbox, account, smtp):
    rec, password = account
    client.patch("/api/settings", headers=su, json={"smtp": smtp.config})
    address = rec.get("email")
    for agent in ("one", "one"):
        assert login(client, address, password, agent).status_code == 200
    assert outbox.wait() == []  # the first device is not news
    login(client, address, password, "<b>two</b>")
    (message,) = outbox.wait()
    assert message.to == [address] and "&lt;b&gt;two&lt;/b&gt;" in message.html
    login(client, address, password, "<b>two</b>")
    login(client, address, "wrong", "three")
    assert outbox.wait() == []
    for i in range(8):
        login(client, address, password, f"agent {i}")
    assert len(app.records("_authOrigins").all()) == 5
    app.records("users").update(rec.id, {"password": secrets.token_hex(8)})
    assert app.records("_authOrigins").all() == []


def test_login_works_without_email_set_up(client, app, account, outbox):
    for agent in ("one", "two"):
        assert login(client, account[0].get("email"), account[1], agent).status_code == 200
    assert outbox.wait() == []


def test_auth_rule_sees_the_login_request(client, su, account):
    rec, password = account
    for rule, status in (('@request.context = "password"', 200), ('@request.context != "password"', 403), ('@request.body.identity = "x"', 403)):
        client.patch(URL, headers=su, json={"authRule": rule})
        assert login(client, rec.get("email"), password).status_code == status


def test_trailing_line_breaks_are_refused(client, su, account):
    password = secrets.token_hex(8)
    body = {"email": account[0].get("email") + "\n", "password": password, "passwordConfirm": password}
    assert client.post(f"{URL}/records", json=body).json()["data"]["email"]["code"] == "validation_is_email"
    assert client.post("/api/collections", headers=su, json={"name": "x\n"}).status_code == 400
    client.post("/api/collections", headers=su, json={"name": "p", "createRule": "", "fields": [{"type": "text", "name": "t", "pattern": "^[a-z]+$"}]})
    records = "/api/collections/p/records"
    assert client.post(records, json={"t": "abc\n"}).status_code == 400
    assert client.post(records, json={"id": "abcdefghijklmn\n"}).status_code == 400
    assert client.post(records, json={"t": "abc"}).status_code == 200


def test_confirmation_page(client):
    r = client.get("/_/")
    assert r.status_code == 200 and "script-src 'self'" in r.headers["content-security-policy"]
    assert client.get("/_/app.js").headers["content-type"].startswith("text/javascript")
    for path in ("nope", "../__init__.py", "%2e%2e/__init__.py", "..%2f__init__.py"):
        assert client.get(f"/_/{path}").status_code == 404


def test_a_text_only_message_has_no_empty_html_part():
    msg = Message(to=["to@example.com"], subject="s", html="", text="plain only", sender="from@example.com").build()
    assert (msg.get_content_type(), msg.get_content().strip()) == ("text/plain", "plain only")
