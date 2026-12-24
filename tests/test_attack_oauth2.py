"""Attacks on the OAuth2 login by a provider that lies, or by someone who sits between it and PyBase."""

import base64
import gzip
import http.server
import io
import json
import re
import secrets
import socket
import threading
import time
from urllib.parse import parse_qs, quote, quote_plus

import jwt
import pytest
from PIL import Image

from pybase.core.tokens import find_auth_record_by_token
from pybase.tools import oauth2, web
from pybase.tools.subscriptions import Client

URL = "/api/collections/users"
VICTIM = "victim@example.com"


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
        self.server.requests.append((self.path, body))
        answer = self.server.answers[self.path]
        if callable(answer):
            try:
                return answer(self)
            except OSError:  # PyBase hung up
                return None
        raw = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = answer


@pytest.fixture
def provider(client, su):
    """Each path answers with ``answers[path]``: JSON, bytes, or a function that gets the handler."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    server.requests = []
    server.answers = {"/token": {"access_token": "at"}, "/user": profile()}
    server.config = {"name": "oidc", "clientId": "cid", "clientSecret": secrets.token_hex(16), "authURL": f"{base}/auth", "tokenURL": f"{base}/token", "userInfoURL": f"{base}/user"}
    enable(client, su, server.config)
    yield server
    server.shutdown()
    server.server_close()


def enable(client, su, config, collection="users"):
    r = client.patch(f"/api/collections/{collection}", headers=su, json={"oauth2": {"enabled": True, "providers": [config]}})
    assert r.status_code == 200, r.text


def profile(**claims):
    return {"sub": secrets.token_hex(4), "email": f"{secrets.token_hex(6)}@example.com", "email_verified": True} | claims


def sign_in(client, collection="users", headers=None, **body):
    body = {"provider": "oidc", "code": "good", "redirectURL": "http://app/cb"} | body
    return client.post(f"/api/collections/{collection}/auth-with-oauth2", json=body, headers=headers)


@pytest.fixture
def victim(app):
    return app.records("users").create({"email": VICTIM, "password": secrets.token_hex(8), "verified": True})


# --- taking over an account --------------------------------------------------------------------


@pytest.mark.parametrize("flag", ["yes", "TRUE", " true", "", "0", 2, -1, [], [True], {"value": True}, "null"], ids=repr)
def test_an_odd_email_verified_does_not_count_as_verified(client, provider, victim, flag):
    provider.answers["/user"] = profile(email=VICTIM, email_verified=flag)
    r = sign_in(client, createData={"email": f"{secrets.token_hex(6)}@example.com"})
    assert r.status_code == 200, r.text
    assert r.json()["record"]["id"] != victim.id and r.json()["record"]["verified"] is False


def test_an_unverified_email_cannot_come_in_through_create_data(client, app, provider, victim):
    provider.answers["/user"] = profile(email=VICTIM, email_verified=False)
    assert sign_in(client, createData={"email": VICTIM}).status_code == 400  # taken
    r = sign_in(client, createData={"email": "nobody@example.com"})
    assert r.json()["record"]["verified"] is False
    assert len(app.records("users").all()) == 2


def test_an_account_without_an_email_cannot_claim_one(client, app, su, provider, victim):
    """Without any email it counts as verified, like in the reference server. That must not carry over to an address."""
    fields = client.get(URL, headers=su).json()["fields"]
    fields = [f | {"required": False} if f["name"] == "email" else f for f in fields]
    assert client.patch(URL, headers=su, json={"fields": fields}).status_code == 200
    provider.answers["/user"] = profile(email=VICTIM, email_verified=False)
    r = sign_in(client).json()
    assert r["record"]["email"] == "" and r["record"]["id"] != victim.id
    for email in (VICTIM, "nobody@example.com"):
        own = client.patch(f"{URL}/records/{r['record']['id']}", headers={"Authorization": r["token"]}, json={"email": email})
        assert own.status_code == 400
    assert app.records("users").get(r["record"]["id"]).get("email") == ""


def test_a_changed_email_does_not_move_a_login_to_another_account(client, app, provider, victim):
    provider.answers["/user"] = profile(sub="mallory")
    mallory = sign_in(client).json()["record"]
    provider.answers["/user"] = profile(sub="mallory", email=VICTIM)
    again = sign_in(client).json()["record"]
    assert (again["id"], again["email"]) == (mallory["id"], mallory["email"])
    assert app.records("users").get(victim.id).get("email") == VICTIM


def test_a_superusers_email_gives_no_superuser(client, app, su, provider):
    boss = find_auth_record_by_token(app, su["Authorization"])
    provider.answers["/user"] = profile(email=boss.get("email"))
    r = sign_in(client).json()
    assert r["record"]["collectionName"] == "users"
    assert client.get("/api/settings", headers={"Authorization": r["token"]}).status_code == 403
    enable(client, su, provider.config, "_superusers")
    assert sign_in(client, "_superusers").status_code == 403  # it stays off for them, whatever the settings say
    assert len(app.records("_superusers").all()) == 1


def test_every_provider_id_is_its_own_account(client, app, provider):
    long = "9" * 4000
    ids = ["7", "07", "7 ", " 7", "7\0", "7\n", "a", "A", "é", "é", "%", "_", "' OR 1=1 --", long, long + "1", "x" * 100_000]
    for sub in ids:
        provider.answers["/user"] = profile(sub=sub)
        r = sign_in(client)
        assert r.status_code in (200, 400), r.text
        if r.status_code == 200:
            assert r.json()["meta"]["isNew"] is True, sub[:20]
    provider.answers["/user"] = profile(sub=7)
    assert sign_in(client).json()["meta"]["isNew"] is False  # GitHub sends numbers
    count = len(app.records("users").all())
    for sub in ("", None, True, False, 7.0, [], ["7"], {"id": "7"}):  # an id that isn't one would be shared by everybody
        provider.answers["/user"] = profile(sub=sub)
        assert sign_in(client).status_code == 400, sub
    assert len(app.records("users").all()) == count


# --- ID tokens ---------------------------------------------------------------------------------


def test_the_client_cannot_pass_in_a_token_of_its_own(client, app, provider, victim):
    claims = {"sub": "x", "aud": "cid", "exp": int(time.time()) + 60, "email": VICTIM, "email_verified": True}
    forged = jwt.encode(claims, "k" * 32)
    extra = {k: forged for k in ("id_token", "idToken", "access_token", "accessToken", "token")} | {"rawUser": claims, "user": claims}
    assert sign_in(client, code="", **extra).status_code == 400
    assert provider.requests == []
    assert sign_in(client, headers={"Authorization": forged}).status_code == 401
    r = sign_in(client, **extra)
    assert r.json()["record"]["id"] != victim.id and r.json()["meta"]["accessToken"] == "at"


def test_a_bad_id_token_is_refused(client, app, su, provider):
    enable(client, su, provider.config | {"userInfoURL": "", "extra": {"issuers": ["https://me"]}})
    now = int(time.time())
    good = {"sub": "x", "aud": "cid", "iss": "https://me", "iat": now, "exp": now + 60, "email": VICTIM, "email_verified": True}

    def encode(claims):  # jwt.encode refuses some of the bad ones itself
        return jwt.api_jws.encode(json.dumps(claims).encode(), "k" * 32)

    def use(token):
        provider.answers["/token"] = {"access_token": "at", "id_token": token}
        return sign_in(client).status_code

    changes = [
        {"aud": "other"}, {"aud": ["other"]}, {"aud": ""}, {"aud": None}, {"aud": "cid2"}, {"aud": "CID"}, {"aud": {"cid": 1}},
        {"iss": "https://me/"}, {"iss": ["https://me"]}, {"iss": None}, {"iss": ""},
        {"exp": now - 3600}, {"exp": "soon"}, {"exp": None}, {"iat": now + 3600},
    ]  # fmt: skip
    for change in changes:
        assert use(encode(good | change)) == 400, change
    for name in ("aud", "exp", "iss", "sub"):
        assert use(encode({k: v for k, v in good.items() if k != name})) == 400, name
    for token in ("", "a.b.c", "...", None, 7, [], good, "x" * 100_000):
        assert use(token) == 400, str(token)[:20]
    assert app.records("users").all() == []
    assert use(encode(good)) == 200


def test_an_id_token_that_is_not_valid_yet_is_refused(client, su, provider):
    enable(client, su, provider.config | {"userInfoURL": ""})
    now = int(time.time())
    token = jwt.encode(profile(aud="cid", exp=now + 7200, nbf=now + 3600), "k" * 32)
    provider.answers["/token"] = {"access_token": "at", "id_token": token}
    assert sign_in(client).status_code == 400


# --- the login itself --------------------------------------------------------------------------


def test_the_provider_gets_to_check_every_part_of_the_login(client, app, provider):
    """The code, the verifier and the redirect address reach it unchanged, each time, so that it can refuse them."""
    (info,) = client.get(f"{URL}/auth-methods").json()["oauth2"]["providers"]
    used = set()

    def exchange(handler):
        form = parse_qs(provider.requests[-1][1])
        ok = form.get("redirect_uri") == ["http://app/cb"] and form.get("code") == ["good"] and "good" not in used
        ok = ok and oauth2.s256(form.get("code_verifier", [""])[0]) == info["codeChallenge"]
        used.update(["good"] if ok else [])
        raw = json.dumps({"access_token": "at"} if ok else {"error": "invalid_grant"}).encode()
        handler.send_response(200 if ok else 400)
        handler.send_header("Content-Length", str(len(raw)))
        handler.end_headers()
        handler.wfile.write(raw)

    provider.answers["/token"] = exchange
    verifier = {"codeVerifier": info["codeVerifier"]}
    assert sign_in(client).status_code == 400
    assert sign_in(client, codeVerifier="wrong").status_code == 400
    for url in ("http://evil/cb", "http://app/cb/", "http://app/cb&code_verifier=x", "", None):
        assert sign_in(client, redirectURL=url, **verifier).status_code == 400, url
    assert sign_in(client, code="good&redirect_uri=x", **verifier).status_code == 400
    assert app.records("users").all() == []
    assert sign_in(client, **verifier).status_code == 200
    assert sign_in(client, **verifier).status_code == 400  # a code works once


def listen(app, ip):
    """A realtime client at ``ip`` that waits for the end of a login, and what it's sent."""
    c = Client(ip)
    c.sent = []
    c.send = lambda name, data: c.sent.append(json.loads(data))
    c.subscribe("@oauth2")
    app.subscriptions.register(c)
    return c


def test_a_code_never_reaches_someone_who_sent_the_login_link(client, app):
    """The attacker starts a login, and the victim finishes it from another address."""
    attacker = listen(app, "10.0.0.9")
    spoofed = {"X-Forwarded-For": "10.0.0.9", "X-Real-IP": "10.0.0.9", "Forwarded": "for=10.0.0.9"}  # no trustedProxy is set
    page = client.get("/api/oauth2-redirect", params={"state": attacker.id, "code": "c"}, headers=spoofed, follow_redirects=False)
    key = re.search(r'name="key" value="([^"]+)"', page.text)[1]
    assert page.status_code == 200 and attacker.sent == []
    assert "default-src 'none'" in page.headers["content-security-policy"] and page.headers["referrer-policy"] == "no-referrer"
    other = listen(app, "10.0.0.9")  # the key of one login doesn't confirm another
    client.post("/api/oauth2-redirect/confirm", data={"state": other.id, "key": key}, follow_redirects=False)
    client.post("/api/oauth2-redirect/confirm", data={"state": attacker.id, "key": ""}, follow_redirects=False)
    assert [m["code"] for m in attacker.sent + other.sent] == ["", ""]


PROXY = {"X-Forwarded-For": "10.0.0.7"}


@pytest.mark.parametrize("trusted, headers, asks", [
    ([], PROXY, True),
    ([], {"X-Forwarded-Proto": "https"}, True),
    (["X-Real-IP"], PROXY, True),  # the settings name another header than the proxy sends
    (["X-Real-IP"], PROXY | {"X-Real-IP": "unknown"}, True),
    (["X-Forwarded-For"], PROXY, False),
    ([], {}, False),
], ids=["not-set-up", "no-address", "wrong-header", "no-valid-address", "set-up", "no-proxy"])  # fmt: skip
def test_behind_an_unknown_proxy_equal_addresses_prove_nothing(client, app, caplog, trusted, headers, asks):
    """Whoever sent the login link seems to have the victim's address, because both have the proxy's."""
    app.save_settings({"trustedProxy": {"headers": trusted}})
    waiting = listen(app, "10.0.0.7" if trusted == ["X-Forwarded-For"] else "testclient")
    page = client.get("/api/oauth2-redirect", params={"state": waiting.id, "code": "c"}, headers=headers, follow_redirects=False)
    assert ("set trustedProxy.headers" in caplog.text) is asks
    if not asks:
        assert page.status_code == 307 and [m["code"] for m in waiting.sent] == ["c"]
        return
    assert page.status_code == 200 and waiting.sent == []
    assert "If you came here through a link" in page.text and "testclient" not in page.text
    key = re.search(r'name="key" value="([^"]+)"', page.text)[1]
    client.post("/api/oauth2-redirect/confirm", data={"state": waiting.id, "key": key}, headers=headers, follow_redirects=False)
    assert [m["code"] for m in waiting.sent] == ["c"]


def test_a_missing_or_wrong_state_gives_the_code_to_nobody(client, app):
    waiting = listen(app, "testclient")
    done = listen(app, "testclient")
    done.unsubscribe()
    for state in ("", "x", waiting.id[:-1], waiting.id + " ", waiting.id.swapcase(), "%", done.id, None):
        params = {"code": "c"} | ({"state": state} if state is not None else {})
        for send in (lambda p: client.get("/api/oauth2-redirect", params=p, follow_redirects=False),
                     lambda p: client.post("/api/oauth2-redirect", data=p, follow_redirects=False)):  # fmt: skip
            assert send(params).headers["location"].endswith("failure"), state
    assert waiting.sent == done.sent == []


# --- reaching the inside -----------------------------------------------------------------------


@pytest.fixture
def inside(monkeypatch):
    """A server that nobody outside may reach, as ``(port, connections, requests)``. Every host name leads to it."""
    srv = socket.create_server(("127.0.0.1", 0))
    connections, requests = [], []

    def accept():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            connections.append(1)
            conn.settimeout(2)
            try:
                conn.sendall(b"220 ftp\r\n")  # an FTP client waits for this before it says something
                if data := conn.recv(1000):
                    requests.append(data)
            except OSError:
                pass
            conn.close()

    threading.Thread(target=accept, daemon=True).start()
    real = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *args, **kw: real("127.0.0.1", *args, **kw))
    yield srv.getsockname()[1], connections, requests
    srv.close()


INSIDE = ["127.0.0.1", "localhost", "[::ffff:127.0.0.1]", "2130706433", "0x7f000001", "0177.0.0.1", "127.1", "user:pass@127.0.0.1", "innocent.example.com"]


def pictures(port):
    return [f"{scheme}://{host}:{port}/a.png" for scheme in ("http", "https", "ftp") for host in INSIDE]


def test_an_avatar_address_sends_no_request_to_the_inside(client, provider, inside):
    port, _, requests = inside
    for url in pictures(port):
        provider.answers["/user"] = profile(picture=url)
        r = sign_in(client)
        assert (r.status_code, r.json()["record"]["avatar"]) == (200, "")
    assert requests == []


def test_an_avatar_address_opens_no_connection_to_the_inside(client, provider, inside):
    port, connections, _ = inside
    for url in pictures(port)[::4]:
        provider.answers["/user"] = profile(picture=url)
        assert sign_in(client).status_code == 200
    assert connections == []


def test_a_public_avatar_is_downloaded_from_the_address_that_was_checked(client, provider, monkeypatch):
    """A second lookup could give another address than the one that was checked."""
    real, lookups, checked = socket.getaddrinfo, [], []
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *args, **kw: lookups.append(host) or real("127.0.0.1", *args, **kw))
    monkeypatch.setattr(web, "is_public", lambda ip: checked.append(ip) or True)
    image = io.BytesIO()
    Image.new("RGB", (2, 2)).save(image, "PNG")
    provider.answers["/me.png"] = image.getvalue()
    provider.answers["/user"] = profile(picture=f"http://innocent.example.com:{provider.server_port}/me.png")
    record = sign_in(client).json()["record"]
    assert client.get(f"/api/files/users/{record['id']}/{record['avatar']}").content == image.getvalue()
    assert lookups.count("innocent.example.com") == 1 and checked == ["127.0.0.1"]


@pytest.mark.parametrize("scheme", ["http", "https", "file", "ftp"])
def test_a_redirected_avatar_sends_no_request_to_the_inside(client, provider, inside, monkeypatch, scheme):
    port, _, requests = inside
    # the first server counts as public, so only the redirect leads inside
    first = iter([True])
    monkeypatch.setattr(web, "is_public", lambda ip: next(first, False))

    def redirect(handler):
        handler.send_response(302)
        handler.send_header("Location", f"{scheme}://127.0.0.1:{port}/a.png")
        handler.end_headers()

    provider.answers["/me.png"] = redirect
    provider.answers["/user"] = profile(picture=provider.config["userInfoURL"].replace("/user", "/me.png"))
    r = sign_in(client)
    assert (r.status_code, r.json()["record"]["avatar"]) == (200, "")
    assert provider.requests[-1][0] == "/me.png"
    assert requests == []


def test_the_body_of_an_avatar_redirect_is_not_read(client, provider, monkeypatch):
    monkeypatch.setattr(oauth2, "RESPONSE_SECONDS", 2)
    monkeypatch.setattr(web, "is_public", lambda ip: True)
    image = io.BytesIO()
    Image.new("RGB", (2, 2)).save(image, "PNG")

    def redirect(handler):
        handler.send_response(302)
        handler.send_header("Location", "/new.png")
        handler.end_headers()
        while True:
            handler.wfile.write(b"a" * 65536)
            time.sleep(0.01)  # endless, but without filling the memory if the test fails

    provider.answers |= {"/me.png": redirect, "/new.png": image.getvalue()}
    provider.answers["/user"] = profile(picture=provider.config["userInfoURL"].replace("/user", "/me.png"))
    assert sign_in(client).json()["record"]["avatar"] != ""


@pytest.mark.parametrize("path", ["/token", "/user"])
def test_the_provider_cannot_redirect_pybase(client, provider, inside, path):
    port, connections, _ = inside

    def redirect(handler):
        handler.send_response(307 if path == "/token" else 302)
        handler.send_header("Location", f"http://127.0.0.1:{port}/")
        handler.end_headers()

    provider.answers[path] = redirect
    assert sign_in(client).status_code == 400
    assert connections == []


# --- bad answers -------------------------------------------------------------------------------


def endless(handler):
    handler.send_response(200)
    handler.end_headers()
    while True:
        handler.wfile.write(b" " * 65536)


def bomb(handler):
    raw = gzip.compress(b'{"access_token": "' + b"a" * (50 << 20) + b'"}')
    handler.send_response(200)
    handler.send_header("Content-Encoding", "gzip")
    handler.send_header("Content-Length", str(len(raw)))
    handler.end_headers()
    handler.wfile.write(raw)


def many_headers(handler):
    handler.wfile.write(b"HTTP/1.1 200 OK\r\n")
    while True:
        handler.wfile.write(b"X-A: b\r\n" * 1000)


def long_header(handler):
    handler.wfile.write(b"HTTP/1.1 200 OK\r\nX-A: ")
    while True:
        handler.wfile.write(b"a" * 65536)


BAD = {
    "endless": endless,
    "compressed": bomb,
    "many headers": many_headers,
    "a long header": long_header,
    "no HTTP": lambda h: h.wfile.write(b"\0" * 1000),
    "nothing": lambda h: None,
    "HTML": b"<html>",
    "empty": b"",
    "not UTF-8": b'{"a": "\xff"}',
    "nested lists": b"[" * 500_000,
    "nested objects": b'{"sub":' * 100_000,
    "a long number": b'{"sub": ' + b"9" * 900_000 + b"}",
    "a list": [],
    "text": "at",
    "null": None,
    "NaN": b"NaN",
}


@pytest.mark.parametrize("path", ["/token", "/user"])
@pytest.mark.parametrize("answer", BAD.values(), ids=BAD)
def test_a_bad_answer_is_refused_quickly(client, app, provider, path, answer):
    provider.answers[path] = answer
    start = time.monotonic()
    assert sign_in(client).status_code == 400
    assert time.monotonic() - start < 10
    assert app.records("users").all() == []


def drip(before, stop):
    """Sends ``before``, then one byte at a time, which never trips a time limit per read."""

    def answer(handler):
        handler.wfile.write(before)
        while not stop.wait(0.05):
            handler.wfile.write(b"a")

    return answer


SLOW = {"body": b"HTTP/1.1 200 OK\r\n\r\n", "headers": b"HTTP/1.1 200 OK\r\nX-A: "}


@pytest.mark.parametrize("part", ["body", "headers"])
@pytest.mark.parametrize("path", ["/token", "/me.png"])
def test_a_slow_answer_ends_in_time_and_holds_up_nobody(client, app, su, provider, monkeypatch, path, part):
    stop, result = threading.Event(), []
    monkeypatch.setattr(oauth2, "RESPONSE_SECONDS", 1)
    monkeypatch.setattr(web, "is_public", lambda ip: True)
    provider.answers[path] = drip(SLOW[part], stop)
    provider.answers["/user"] = profile(picture=provider.config["userInfoURL"].replace("/user", "/me.png"))
    login = threading.Thread(target=lambda: result.append(sign_in(client).status_code))
    login.start()
    try:
        while not provider.requests or provider.requests[-1][0] != path:
            time.sleep(0.01)
        start = time.monotonic()
        app.records("users").create({"email": VICTIM, "password": secrets.token_hex(8)})  # the write lock is free
        assert client.get("/api/health").status_code == 200
        assert time.monotonic() - start < 1
        login.join(4)
        assert not login.is_alive()
    finally:
        stop.set()
        login.join(10)
    assert result == [200 if path == "/me.png" else 400]


# --- leaks -------------------------------------------------------------------------------------


def test_the_client_secret_is_in_no_answer(client, app, su, user_auth, provider, caplog):
    caplog.set_level("DEBUG")
    secret = provider.config["clientSecret"]
    answers = [client.get(URL, headers=su), client.get("/api/collections", headers=su), client.get(f"{URL}/auth-methods"), sign_in(client)]
    answers += [sign_in(client, provider="google"), sign_in(client, code=""), sign_in(client, createData={"email": "nope"})]
    for answer in ({"error": "invalid_client"}, b"no", endless):
        provider.answers["/token"] = answer
        answers.append(sign_in(client))
    provider.server_close()
    provider.shutdown()
    answers.append(sign_in(client))
    encoded = base64.b64encode(f"cid:{secret}".encode()).decode()
    for text in [r.text + str(r.headers) for r in answers] + [caplog.text]:
        assert secret not in text and encoded not in text


def test_what_a_provider_says_cannot_rewrite_the_log(client, provider, caplog):
    secret = provider.config["clientSecret"]
    provider.answers["/token"] = {"error": f"wrong secret {secret}\n2026-01-01 ERROR forged line" + "a" * 500_000}
    assert sign_in(client).status_code == 400
    assert secret not in caplog.text
    assert "\n2026-01-01" not in caplog.text
    assert len(caplog.text) < 10_000


def test_a_request_repeated_by_the_provider_keeps_the_secret_out_of_the_log(client, su, provider, caplog):
    secret = provider.config["clientSecret"] + "/+ ü"
    enable(client, su, provider.config | {"clientSecret": secret})
    basic = base64.b64encode(f"cid:{quote(secret, '')}".encode()).decode()
    provider.answers["/token"] = lambda h: h.wfile.write(provider.requests[-1][1].encode() + b"\r\n\r\n")  # not HTTP
    assert sign_in(client).status_code == 400
    for text in (secret, quote(secret, ""), quote_plus(secret), f"Basic {basic}"):
        provider.answers["/token"] = {"error_description": "x" * 290 + text}  # cutting it first would leave a part of it
        assert sign_in(client).status_code == 400
        assert basic[:20] not in caplog.text
    assert provider.config["clientSecret"][:8] not in caplog.text


def test_what_an_avatar_server_says_cannot_rewrite_the_log(client, provider, monkeypatch, caplog):
    monkeypatch.setattr(web, "is_public", lambda ip: True)
    provider.answers["/me.png"] = lambda h: h.wfile.write(b"HTTP/1.1 500 a\r\x1b[2Jforged" + b"a" * 50_000 + b"\r\n\r\n")
    provider.answers["/user"] = profile(picture=provider.config["userInfoURL"].replace("/user", "/me.png"))
    assert sign_in(client).status_code == 200
    assert "failed to fetch the avatar" in caplog.text
    assert "\r" not in caplog.text and "\x1b" not in caplog.text and len(caplog.text) < 10_000
