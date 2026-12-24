"""One-time codes, MFA, impersonation and OAuth2, against a fake provider on this machine."""

import base64
import hashlib
import http.server
import io
import json
import re
import secrets
import threading
import time
from urllib.parse import parse_qs, parse_qsl, urlsplit

import jwt
import pytest
from PIL import Image
from starlette.testclient import TestClient

from pybase.apis import new_asgi
from pybase.cli import main
from pybase.core.tokens import find_auth_record_by_token
from pybase.tools import oauth2, web
from pybase.tools.oauth2 import OAuth2Error, download_public_file
from pybase.tools.subscriptions import Client

URL = "/api/collections/users"


@pytest.fixture
def outbox(app):
    sent = []
    app.on_mailer_send()(lambda e: sent.append(e.message))

    def wait():
        if app._mail_threads:
            app._mail_threads.shutdown(wait=True)
            app._mail_threads = None
        out, sent[:] = list(sent), []
        return out

    return wait


@pytest.fixture
def account(app):
    password = secrets.token_hex(8)
    return app.records("users").create({"email": f"{secrets.token_hex(6)}@example.com", "password": password}), password


def setup(client, su, **options):
    r = client.patch(URL, headers=su, json=options)
    assert r.status_code == 200, r.text


def post(client, action, body, **kw):
    return client.post(f"{URL}/{action}", json=body, **kw)


def ask_code(client, outbox, email):
    otp_id = post(client, "request-otp", {"email": email}).json()["otpId"]
    (message,) = outbox()
    return {"otpId": otp_id, "password": re.search(r"<strong>(\d+)</strong>", message.html)[1]}


# --- one-time codes --------------------------------------------------------------------------


def test_otp(client, app, su, outbox, account):
    rec, password = account
    assert post(client, "request-otp", {"email": rec.get("email")}).status_code == 403  # off by default
    setup(client, su, otp={"enabled": True})
    login = ask_code(client, outbox, rec.get("email"))
    assert len(login["password"]) == 8
    r = post(client, "auth-with-otp", login)
    assert (r.status_code, r.json()["record"]["verified"]) == (200, True)
    assert find_auth_record_by_token(app, r.json()["token"]).id == rec.id
    assert post(client, "auth-with-otp", login).json()["message"] == "Invalid or expired OTP."  # once only
    # the account was unverified, so a password set by whoever made it stops working
    assert post(client, "auth-with-password", {"identity": rec.get("email"), "password": password}).status_code == 400


def test_otp_guesses_are_limited_per_code(client, app, su, outbox, account):
    setup(client, su, otp={"enabled": True})
    login = ask_code(client, outbox, account[0].get("email"))
    wrong = login | {"password": "00000000" if login["password"] != "00000000" else "11111111"}
    clients = [TestClient(new_asgi(app), client=(f"10.0.0.{i}", 1)) for i in range(5)]  # from five addresses
    assert [post(c, "auth-with-otp", wrong).status_code for c in clients] == [400] * 5
    assert post(client, "auth-with-otp", login).status_code == 429  # even the right code is dead now


def test_a_stranger_cannot_block_someones_codes(client, app, su, outbox, account, monkeypatch):
    # anyone who knows the address can fill the active codes and burn the newest one with wrong guesses
    monkeypatch.setattr("pybase.apis.record_otp.MAILS_PER_ADDRESS", 1000)  # the worst case: many addresses
    setup(client, su, otp={"enabled": True})
    email = account[0].get("email")
    for _ in range(10):
        newest = post(client, "request-otp", {"email": email}).json()["otpId"]
    outbox()
    stranger = TestClient(new_asgi(app), client=("10.0.0.9", 1))
    for _ in range(5):
        post(stranger, "auth-with-otp", {"otpId": newest, "password": "00000000"})
    login = ask_code(client, outbox, email)  # the owner still gets a working code
    assert login["otpId"] != newest
    assert post(client, "auth-with-otp", login).status_code == 200


def test_otp_mail_is_capped_per_account_and_per_address(client, app, su, outbox, account, monkeypatch):
    setup(client, su, otp={"enabled": True})
    monkeypatch.setattr("pybase.apis.record_otp.MAX_ACTIVE", 1000)
    client.patch("/api/settings", headers=su, json={"trustedProxy": {"headers": ["X-Real-IP"]}})
    email = account[0].get("email")
    for _ in range(10):  # a stranger can't use up the owner's codes from one address
        post(client, "request-otp", {"email": email}, headers={"X-Real-IP": "10.0.0.1"})
    assert len(outbox()) == 5
    post(client, "request-otp", {"email": email}, headers={"X-Real-IP": "10.0.0.2"})
    assert len(outbox()) == 1
    for i in range(30):
        post(client, "request-otp", {"email": email}, headers={"X-Real-IP": f"10.0.1.{i}"})
    assert len(outbox()) == 14  # 20 an hour per account


def test_strangers_cannot_use_up_the_owners_codes(client, app, su, outbox, account, monkeypatch):
    setup(client, su, otp={"enabled": True})
    monkeypatch.setattr("pybase.apis.record_otp.MAX_ACTIVE", 1000)
    client.patch("/api/settings", headers=su, json={"trustedProxy": {"headers": ["X-Real-IP"]}})
    email, home = account[0].get("email"), {"X-Real-IP": "10.0.0.1"}
    assert post(client, "auth-with-password", {"identity": email, "password": account[1]}, headers=home).status_code == 200
    for i in range(30):
        post(client, "request-otp", {"email": email}, headers={"X-Real-IP": f"10.0.1.{i}"})
    assert len(outbox()) == 20
    post(client, "request-otp", {"email": email}, headers=home)  # a device the owner has used before
    assert len(outbox()) == 1


def test_otp_expiry_and_owner(client, app, su, outbox, account):
    setup(client, su, otp={"enabled": True, "duration": 10})
    login = ask_code(client, outbox, account[0].get("email"))
    client.post("/api/collections", headers=su, json={"name": "members", "type": "auth", "otp": {"enabled": True}})
    assert client.post("/api/collections/members/auth-with-otp", json=login).status_code == 400  # another collection's code
    with app.db.write() as tx:
        tx.execute("UPDATE `_otps` SET `created` = '2020-01-01 00:00:00.000Z'")
    assert post(client, "auth-with-otp", login).status_code == 400
    login = ask_code(client, outbox, account[0].get("email"))
    app.records("users").update(account[0].id, {"password": secrets.token_hex(8)})
    assert post(client, "auth-with-otp", login).status_code == 400  # a new password cancels codes


def test_otp_requests(client, app, su, outbox, account, monkeypatch):
    monkeypatch.setattr("pybase.apis.record_otp.MAILS_PER_ADDRESS", 1000)
    setup(client, su, otp={"enabled": True})
    unknown = post(client, "request-otp", {"email": "nobody@example.com"})
    assert unknown.status_code == 200 and re.fullmatch("[a-z0-9]{15}", unknown.json()["otpId"]) and outbox() == []  # like a real id
    ids = [post(client, "request-otp", {"email": account[0].get("email")}).json()["otpId"] for _ in range(14)]
    assert len(outbox()) == 10 and len(set(ids)) == 14  # then no more mail, and every answer still has its own id
    app.hooks.mailer_send.unbind_all()  # smtp is off, so sending fails
    with app.db.write() as tx:
        tx.execute("DELETE FROM `_otps`")
    post(client, "request-otp", {"email": account[0].get("email")})
    outbox()
    assert app.records("_otps").all() == []


# --- MFA -------------------------------------------------------------------------------------


@pytest.fixture
def mfa(client, su):
    setup(client, su, otp={"enabled": True}, mfa={"enabled": True})


def test_mfa(client, app, su, mfa, outbox, account):
    rec, password = account
    by_password = {"identity": rec.get("email"), "password": password}
    r = post(client, "auth-with-password", by_password)
    assert (r.status_code, list(r.json())) == (401, ["mfaId"])
    mfa_id = r.json()["mfaId"]
    r = post(client, "auth-with-password", by_password | {"mfaId": mfa_id})
    assert (r.status_code, r.json()["message"]) == (400, "A different authentication method is required.")
    r = post(client, "auth-with-otp", ask_code(client, outbox, rec.get("email")) | {"mfaId": mfa_id})
    assert r.status_code == 200 and r.json()["record"]["id"] == rec.id
    assert post(client, "auth-with-password", by_password).status_code == 401  # the password survives, and a session works once
    r = post(client, "auth-with-otp", ask_code(client, outbox, rec.get("email")) | {"mfaId": mfa_id})
    assert (r.status_code, r.json()["message"]) == (400, "Invalid or expired MFA session.")


def test_mfa_session_belongs_to_one_record(client, app, mfa, outbox, account):
    rec, password = account
    mine = post(client, "auth-with-password", {"identity": rec.get("email"), "password": password}).json()["mfaId"]
    victim = app.records("users").create({"email": "victim@example.com", "password": secrets.token_hex(8)})
    login = ask_code(client, outbox, victim.get("email"))
    assert post(client, "auth-with-otp", login | {"mfaId": mine}).json()["message"] == "Invalid MFA session."
    with app.db.write() as tx:
        tx.execute("UPDATE `_mfas` SET `created` = '2020-01-01 00:00:00.000Z'")
    login = ask_code(client, outbox, rec.get("email"))
    assert post(client, f"auth-with-otp?mfaId={mine}", login).json()["message"] == "Invalid or expired MFA session."


def test_mfa_rule(client, su, mfa, account, app):
    rec, password = account
    body = {"identity": rec.get("email"), "password": password}
    setup(client, su, mfa={"rule": "name = 'admin'"})
    assert post(client, "auth-with-password", body).status_code == 200
    app.records("users").update(rec.id, {"name": "admin"})
    assert post(client, "auth-with-password", body).status_code == 401


def test_short_codes_from_before_do_not_stop_other_changes(client, app, su):
    setup(client, su, otp={"enabled": True})
    with app.db.write() as tx:
        tx.execute("UPDATE `_collections` SET `options` = json_set(`options`, '$.otp.length', 4) WHERE `name` = 'users'")
    setup(client, su, authRule="verified = true")
    assert client.patch(URL, headers=su, json={"otp": {"length": 5}}).status_code == 400


def test_options_are_validated(client, su):
    def code(options, *path):
        r = client.patch(URL, headers=su, json=options)
        data = r.json()["data"]
        for key in path:
            data = data[key]
        assert r.status_code == 400
        return data["code"]

    assert code({"mfa": {"enabled": True}}, "mfa", "enabled") == "validation_mfa_not_enough_auths"
    assert code({"otp": {"enabled": True, "length": 3}}, "otp", "length").startswith("validation_min")
    assert code({"otp": {"enabled": True, "length": 5}}, "otp", "length").startswith("validation_min")
    assert code({"otp": {"enabled": True, "duration": 5}}, "otp", "duration").startswith("validation_min")
    provider = {"name": "google", "clientId": "a", "clientSecret": "b"}
    on = lambda *p: {"oauth2": {"enabled": True, "providers": list(p)}}  # noqa: E731
    at = ("oauth2", "providers")
    assert code(on({"name": "google"}), *at, "0", "clientId") == "validation_required"
    assert code(on(provider | {"name": "nope"}), *at, "0", "name") == "validation_missing_provider"
    assert code(on(provider, provider), *at, "1", "name") == "validation_duplicated_provider"
    assert code(on(provider | {"name": "oidc"}), *at, "0", "authURL") == "validation_required"
    assert code(on(provider | {"tokenURL": "file:///etc/passwd"}), *at, "0", "tokenURL") == "validation_is_url"


def test_superusers_need_two_steps_with_codes(client, app, su, outbox, capsys):
    base = "/api/collections/_superusers"
    r = client.patch(base, headers=su, json={"otp": {"enabled": True}})
    assert (r.status_code, r.json()["mfa"]["enabled"]) == (200, True)
    email, password = "root@example.com", secrets.token_hex(8)
    app.records("_superusers").create({"email": email, "password": password})
    mfa_id = client.post(f"{base}/auth-with-password", json={"identity": email, "password": password}).json()["mfaId"]
    assert main(["superuser", "otp", email, "--dir", str(app.data_dir)]) == 0  # works without a mail server
    otp_id, code = re.search(r"Id:\s+(\w+)\n.*Pass:\s+(\d+)", capsys.readouterr().out).groups()
    r = client.post(f"{base}/auth-with-otp", json={"otpId": otp_id, "password": code, "mfaId": mfa_id})
    assert r.status_code == 200 and client.get("/api/settings", headers={"Authorization": r.json()["token"]}).status_code == 200
    assert main(["superuser", "otp", "nobody@example.com", "--dir", str(app.data_dir)]) == 1


def test_impersonate(client, app, su, user_auth, account):
    rec = account[0]
    assert client.post(f"{URL}/impersonate/{rec.id}").status_code == 401
    assert client.post(f"{URL}/impersonate/{rec.id}", headers=user_auth).status_code == 403
    r = client.post(f"{URL}/impersonate/{rec.id}", headers=su, json={"duration": 60})
    claims = jwt.decode(r.json()["token"], options={"verify_signature": False})
    assert (claims["id"], claims["refreshable"]) == (rec.id, False) and claims["exp"] - time.time() == pytest.approx(60, abs=5)
    assert post(client, "auth-refresh", {}, headers={"Authorization": r.json()["token"]}).json()["token"] == r.json()["token"]
    assert client.post(f"{URL}/impersonate/missing", headers=su).status_code == 404
    for bad in (-1, 10**12, "60", True):
        assert client.post(f"{URL}/impersonate/{rec.id}", headers=su, json={"duration": bad}).status_code == 400


# --- OAuth2 ----------------------------------------------------------------------------------


class _FakeProvider(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body, **headers):
        raw = json.dumps(body).encode()
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        s, form = self.server.state, dict(parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode()))
        s["exchange"] = form
        if s.get("redirect"):
            return self.reply(307, {}, Location="http://127.0.0.1:1/steal")
        if s.get("basic") and "Authorization" not in self.headers:
            return self.reply(401, {"error": "invalid_client"})
        if form.get("code") != "good" or (s.get("challenge") and oauth2.s256(form.get("code_verifier", "")) != s["challenge"]):
            return self.reply(400, {"error": "invalid_grant"})
        self.reply(200, {"access_token": "at", "refresh_token": "rt", "expires_in": 3600, "id_token": s.get("id_token", "")})

    def do_GET(self):
        s = self.server.state
        assert self.headers["Authorization"] == "Bearer at"
        self.reply(200, s["emails"] if self.path.endswith("/emails") else s["user"])


@pytest.fixture
def provider(client, su):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeProvider)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    server.state = {"user": {"sub": "p1", "name": "Ann", "preferred_username": "ann", "email": "ann@example.com", "email_verified": True}}
    server.config = {"name": "oidc", "clientId": "cid", "clientSecret": "shh", "authURL": f"{base}/auth?x=1", "tokenURL": f"{base}/token", "userInfoURL": f"{base}/user"}
    setup(client, su, oauth2={"enabled": True, "providers": [server.config]})
    yield server
    server.shutdown()
    server.server_close()


def sign_in(client, code="good", provider="oidc", headers=None, **extra):
    return post(client, "auth-with-oauth2", {"provider": provider, "code": code, "redirectURL": "http://app/cb", **extra}, headers=headers)


def links(app):
    return [(r.get("recordRef"), r.get("provider"), r.get("providerId")) for r in app.records("_externalAuths").all()]


def test_oauth2_sign_up_and_login(client, app, provider):
    (info,) = client.get(f"{URL}/auth-methods").json()["oauth2"]["providers"]
    url = info["authURL"]
    query = parse_qs(urlsplit(url).query)
    assert url.endswith("&redirect_uri=") and (query["client_id"], query["state"], query["x"]) == (["cid"], [info["state"]], ["1"])
    challenge = base64.urlsafe_b64encode(hashlib.sha256(info["codeVerifier"].encode()).digest()).rstrip(b"=").decode()
    assert query["code_challenge"] == [challenge] == [info["codeChallenge"]]
    provider.state["challenge"] = challenge
    assert sign_in(client, codeVerifier="wrong").status_code == 400
    r = sign_in(client, codeVerifier=info["codeVerifier"])
    assert r.status_code == 200, r.text
    rec, meta = r.json()["record"], r.json()["meta"]
    assert (rec["email"], rec["name"], rec["verified"]) == ("ann@example.com", "Ann", True)
    assert (meta["isNew"], meta["id"], meta["accessToken"], meta["rawUser"]["sub"]) == (True, "p1", "at", "p1")
    assert provider.state["exchange"]["redirect_uri"] == "http://app/cb"
    again = sign_in(client, codeVerifier=info["codeVerifier"]).json()
    assert (again["record"]["id"], again["meta"]["isNew"]) == (rec["id"], False)
    assert links(app) == [(rec["id"], "oidc", "p1")]


def test_oauth2_refusals(client, app, su, provider):
    assert sign_in(client, code="bad").json()["message"] == "Failed to fetch OAuth2 user."
    assert sign_in(client, provider="google").json()["data"]["provider"]["code"] == "validation_invalid_provider"
    assert sign_in(client, code="").json()["data"]["code"]["code"] == "validation_required"
    for user in ({"name": "no id"}, {"sub": ""}, {"sub": None}, {"sub": True}, {"sub": {"a": 1}}, []):
        provider.state["user"] = user  # without an id, everyone would share one account
        assert sign_in(client).status_code == 400
    provider.state["redirect"] = True
    assert sign_in(client).status_code == 400  # the secret doesn't follow a redirect
    assert links(app) == [] and app.records("users").all() == []
    setup(client, su, oauth2={"enabled": False})
    assert sign_in(client).status_code == 403
    assert client.get(f"{URL}/auth-methods").json()["oauth2"] == {"enabled": False, "providers": []}


def test_unverified_provider_emails_are_ignored(client, app, provider, account):
    """Anyone can type someone else's address into a careless provider."""
    for flag in (False, None, "false", 0):
        provider.state["user"] = {"sub": f"evil{flag}", "email": account[0].get("email"), "email_verified": flag}
        r = sign_in(client, createData={"email": f"{secrets.token_hex(4)}@example.com"})
        assert r.status_code == 200 and r.json()["record"]["id"] != account[0].id
        assert r.json()["record"]["verified"] is False


def test_taking_over_an_account_prepared_by_someone_else(client, app, provider):
    """The attacker signs up with the victim's address first, then waits for the victim's first OAuth2 login."""
    password = secrets.token_hex(8)
    rec = app.records("users").create({"email": "ann@example.com", "password": password})
    app.records("_externalAuths").create({"collectionRef": rec.collection["id"], "recordRef": rec.id, "provider": "oidc", "providerId": "attacker"})
    session = post(client, "auth-with-password", {"identity": "ann@example.com", "password": password}).json()["token"]
    r = sign_in(client)
    assert (r.json()["record"]["id"], r.json()["record"]["verified"]) == (rec.id, True)
    assert find_auth_record_by_token(app, r.json()["token"]) is not None
    assert post(client, "auth-with-password", {"identity": "ann@example.com", "password": password}).status_code == 400
    assert find_auth_record_by_token(app, session) is None
    assert links(app) == [(rec.id, "oidc", "p1")]


def test_verifying_drops_earlier_links(app, account):
    rec = account[0]
    app.records("_externalAuths").create({"collectionRef": rec.collection["id"], "recordRef": rec.id, "provider": "oidc", "providerId": "x"})
    key = app.records("users").get(rec.id).get("tokenKey")
    saved = app.records("users").update(rec.id, {"verified": True})
    assert links(app) == [] and saved.get("tokenKey") != key


def test_linking_while_logged_in(client, app, provider, user_auth):
    app.records("users").update("user00000000001", {"verified": True})
    provider.state["user"]["email"] = "different@example.com"
    r = sign_in(client, headers=user_auth)
    assert r.json()["record"]["id"] == "user00000000001" and r.json()["record"]["email"] != "different@example.com"
    assert sign_in(client).json()["record"]["id"] == "user00000000001"


def test_sign_up_follows_the_create_rule(client, app, su, provider):
    setup(client, su, createRule=None)
    assert sign_in(client).status_code == 403
    setup(client, su, createRule="@request.context = 'oauth2' && @request.body.name = 'Ann'")
    assert sign_in(client, createData={"name": "Eve"}).status_code == 400
    assert sign_in(client, createData={"verified": True}).status_code == 400  # can't verify itself through createData
    assert links(app) == [] and app.records("users").all() == []
    assert sign_in(client).status_code == 200


def test_oauth2_and_mfa(client, su, provider):
    setup(client, su, mfa={"enabled": True})
    assert sign_in(client).status_code == 401


def test_id_token_without_a_profile_url(client, app, su, provider):
    def use(**claims):
        provider.state["id_token"] = jwt.encode({"sub": "t1", "aud": "cid", "iss": "me", "exp": int(time.time()) + 60, **claims}, "k" * 32)
        return sign_in(client).status_code

    config = provider.config | {"userInfoURL": "", "extra": {"issuers": ["me"]}}
    setup(client, su, oauth2={"providers": [config]})
    assert client.get(URL, headers=su).json()["oauth2"]["providers"][0]["userInfoURL"] == ""
    assert [use(aud="other"), use(iss="other"), use(exp=1), use(sub="")] == [400] * 4
    assert use(email="t@example.com", email_verified=True) == 200
    r = client.patch(URL, headers=su, json={"oauth2": {"providers": [config | {"extra": {"jwksURL": "http://x"}}]}})
    assert r.json()["data"]["oauth2"]["providers"]["0"]["extra"]["code"] == "validation_not_supported"


def test_github_and_basic_credentials(client, su, provider):
    github = provider.config | {"name": "github"}
    setup(client, su, oauth2={"providers": [github]})
    provider.state |= {"basic": True, "user": {"id": 42, "login": "ann", "name": None, "email": "public@example.com"}}
    provider.state["emails"] = [{"email": "no@example.com", "primary": True, "verified": False}, {"email": "ok@example.com", "primary": True, "verified": True}]
    r = sign_in(client, provider="github").json()
    assert (r["meta"]["id"], r["meta"]["username"], r["record"]["email"]) == ("42", "ann", "ok@example.com")
    assert "client_secret" not in provider.state["exchange"]


def test_secrets_survive_a_round_trip(client, app, su, provider):
    shown = client.get(URL, headers=su).json()
    assert "shh" not in json.dumps(shown)
    setup(client, su, oauth2=shown["oauth2"])
    assert app.find_collection("users")["options"]["oauth2"]["providers"][0]["clientSecret"] == "shh"
    assert sign_in(client).status_code == 200


def test_avatars_never_come_from_the_inside(client, app, provider, monkeypatch):
    base = provider.config["userInfoURL"]
    for url in (base, "file:///etc/passwd", "http://localhost:1/", "http://[::1]:1/", "ftp://x/y", "nope"):
        with pytest.raises(OAuth2Error):
            download_public_file(url)
    for ip in ("127.0.0.1", "10.0.0.1", "192.168.1.1", "172.16.0.1", "169.254.169.254", "0.0.0.0", "::1", "::ffff:127.0.0.1", "fe80::1%eth0", "fd00::1", "224.0.0.1"):
        assert not web.is_public(ip)
    assert web.is_public("1.1.1.1") and web.is_public("2606:4700::1111")
    provider.state["user"]["picture"] = base
    assert sign_in(client).json()["record"]["avatar"] == ""  # no avatar, but the login works
    image = io.BytesIO()
    Image.new("RGB", (2, 2)).save(image, "PNG")
    monkeypatch.setattr("pybase.apis.record_oauth2.download_public_file", lambda url: oauth2.File.from_bytes(image.getvalue(), "me.png"))
    provider.state["user"] |= {"sub": "p2", "email": "b@example.com"}
    rec = sign_in(client).json()["record"]
    assert client.get(f"/api/files/users/{rec['id']}/{rec['avatar']}").content == image.getvalue()


def test_redirect_goes_to_the_waiting_client(client, app):
    class Recorder(Client):
        def __init__(self, ip=""):
            super().__init__(ip)
            self.sent = []

        def send(self, name, data):
            self.sent.append((name, json.loads(data)))

    def go(**params):
        return client.get("/api/oauth2-redirect", params=params, follow_redirects=False).headers["location"].rsplit("-", 1)[1]

    c, other = Recorder("testclient"), Recorder("10.0.0.9")
    for x in (c, other):
        x.subscribe("@oauth2")
        app.subscriptions.register(x)
    page = client.get("/api/oauth2-redirect", params={"state": other.id, "code": "c1"}, follow_redirects=False)
    assert (page.status_code, other.sent) == (200, [])  # opened from another address: asks first (see below)
    assert go(state="unknown", code="x") == "failure" and go(code="x") == "failure"
    assert go(state=c.id, code="abc") == "success"
    assert c.sent == [("@oauth2", {"state": c.id, "code": "abc"})]
    assert go(state=c.id, code="again") == "failure"  # one answer per login
    c.subscribe("@oauth2")
    r = client.post("/api/oauth2-redirect", data={"state": c.id, "error": "access_denied"}, follow_redirects=False)
    assert r.status_code == 303 and c.sent[-1][1]["error"] == "access_denied"


def test_provider_list(client, su):
    assert client.get("/api/collections/meta/oauth2-providers").status_code == 401
    assert {p["name"] for p in client.get("/api/collections/meta/oauth2-providers", headers=su).json()} == {"google", "github", "oidc", "oidc2", "oidc3"}


def test_a_slow_provider_cannot_hold_a_request(monkeypatch):
    # a server that sends one byte at a time never trips the per-read timeout
    import socket
    import threading

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen()
    stop = threading.Event()

    def drip():
        conn, _ = srv.accept()
        conn.recv(65536)
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n")
        while not stop.wait(0.2):
            try:
                conn.sendall(b"x")
            except OSError:
                break
        conn.close()

    threading.Thread(target=drip, daemon=True).start()
    monkeypatch.setattr(oauth2, "RESPONSE_SECONDS", 1, raising=False)  # a one second budget
    result = []
    t = threading.Thread(target=lambda: result.append(pytest.raises(OAuth2Error, oauth2._request, f"http://127.0.0.1:{srv.getsockname()[1]}/token")))
    t.start()
    t.join(5)
    stop.set()
    srv.close()
    assert not t.is_alive() and result


def test_a_login_finished_from_another_address_asks_first(client, app):
    # e.g. a phone that moves from wifi to mobile data during the provider's login
    class Recorder(Client):
        sent: list

        def send(self, name, data):
            self.sent.append(json.loads(data))

    def opened():
        c = Recorder("10.0.0.9")
        c.sent = []
        c.subscribe("@oauth2")
        app.subscriptions.register(c)
        page = client.get("/api/oauth2-redirect", params={"state": c.id, "code": "abc"}, follow_redirects=False)
        assert page.status_code == 200 and c.sent == []
        assert "10.0.0.9" in page.text and "testclient" in page.text and 'action="oauth2-redirect/confirm"' in page.text
        return c, re.search(r'name="key" value="([^"]+)"', page.text)[1]

    def confirm(c, key=None):
        r = client.post("/api/oauth2-redirect/confirm", data={"state": c.id, **({"key": key} if key else {})}, follow_redirects=False)
        return r.headers["location"].rsplit("-", 1)[1]

    c, key = opened()
    assert confirm(c, key) == "success" and c.sent == [{"state": c.id, "code": "abc"}]
    assert confirm(c, key) == "failure"  # one answer per login
    c, key = opened()
    assert confirm(c) == "failure" and c.sent == [{"state": c.id, "code": "", "error": "Cancelled authentication."}]
    c, key = opened()
    assert confirm(c, "guess") == "failure" and c.sent[0]["error"] == "Missing or invalid OAuth2 client data."
    c, key = opened()
    for _ in range(3):
        c.subscribe("@oauth2")
        confirm(c, "guess")
    c.subscribe("@oauth2")
    assert confirm(c, key) == "failure" and c.sent[-1]["error"] == "Too many attempts, please try again later."


def test_a_provider_error_body_is_read(monkeypatch):
    import http.server
    import threading

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error": "invalid_grant"}')

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.handle_request, daemon=True).start()
    assert oauth2._request(f"http://127.0.0.1:{srv.server_port}/token", {"a": "b"}) == (400, {"error": "invalid_grant"})
    srv.server_close()
