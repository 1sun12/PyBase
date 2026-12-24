"""Attacks with tokens: changed ones, ones of another kind, and ones that should have stopped working."""

import base64
import hmac
import json
import logging
import secrets
import time

import pytest

from pybase.apis import new_router
from pybase.core.tokens import _OPTIONS, _key, new_auth_token, new_token

URL = "/api/collections/users"
EMAIL_KINDS = ("verification", "passwordReset", "emailChange")


@pytest.fixture
def account(app, client, su):
    """A user with a protected file that only they can read, and their password."""
    fields = [*app.find_collection("users")["fields"], {"type": "file", "name": "doc", "protected": True}]
    assert client.patch(URL, headers=su, json={"fields": fields}).status_code == 200
    return new_account(app, client, su)


def new_account(app, client, su, **data):
    password = secrets.token_hex(8)
    rec = app.records("users").create({"email": f"{secrets.token_hex(6)}@example.com", "password": password, **data})
    r = client.patch(f"{URL}/records/{rec.id}", headers=su, files={"doc": ("a.txt", "x")})
    assert r.status_code == 200, r.text
    return app.records("users").get(rec.id), password


def make(rec, kind):
    """A real token, with the claims that its email would have."""
    return new_token(rec, kind, email=rec.get("email"), newEmail=f"{secrets.token_hex(6)}@example.com")


def works(client, account, use, token):
    """Whether a token is accepted where tokens of the kind `use` belong."""
    rec, password = account
    if use == "auth":
        return client.post(f"{URL}/auth-refresh", headers={"Authorization": token}).status_code == 200
    if use == "file":
        return client.get(f"/api/files/users/{rec.id}/{rec.get('doc')}", params={"token": token}).status_code == 200
    action = {"verification": "confirm-verification", "passwordReset": "confirm-password-reset", "emailChange": "confirm-email-change"}[use]
    new = {} if use == "emailChange" else {"passwordConfirm": password}
    return client.post(f"{URL}/{action}", json={"token": token, "password": password, **new}).status_code == 204


def sign(claims, key, digest="sha256", **header):
    """A token built by hand, because a library refuses to make most of the bad ones."""
    part = lambda data: base64.urlsafe_b64encode(data).rstrip(b"=")  # noqa: E731
    body = part(json.dumps({"alg": "HS256", "typ": "JWT"} | header).encode()) + b"." + part(json.dumps(claims).encode())
    return (body + b"." + (part(hmac.new(key.encode(), body, digest).digest()) if key is not None else b"")).decode()


def forgeries(app, rec, kind, others):
    """Changed copies of a real token, by what was changed."""
    now, key, secret = int(time.time()), _key(rec, kind), rec.collection["options"][_OPTIONS[kind]]["secret"]
    claims = {"id": rec.id, "type": kind, "collectionId": rec.collection["id"], "refreshable": True, "exp": now + 100}
    claims |= {"email": rec.get("email"), "newEmail": "new@example.com"}
    real, unsigned = sign(claims, key), sign(claims, None)
    head, body, signature = real.split(".")
    foreign = sign(claims | {"id": others["user"].id}, _key(others["user"], kind))
    out = {
        "no signature": unsigned,
        "no last part": f"{head}.{body}",
        "cut signature": real[:-4],
        "signature of another token": f"{unsigned}{foreign.split('.')[2]}",
        "changed claims, old signature": f"{head}.{sign(claims | {'exp': now + 9999}, key).split('.')[1]}.{signature}",
        "another user's key": sign(claims, _key(others["user"], kind)),
        "another user's token key": sign(claims, others["user"].get("tokenKey") + secret),
        "the secret of another collection": sign(claims, rec.get("tokenKey") + others["staff"].collection["options"][_OPTIONS[kind]]["secret"]),
        "only the secret": sign(claims, secret),
        "only the token key": sign(claims, rec.get("tokenKey")),
        "an empty key": sign(claims, ""),
        "HS384": sign(claims, key, "sha384", alg="HS384"),
        "HS512": sign(claims, key, "sha512", alg="HS512"),
        "a key in the header": sign(claims, "k" * 32, jwk={"kty": "oct", "k": base64.urlsafe_b64encode(b"k" * 32).decode()}, kid="../../dev/null"),
        "a key from another host": sign(claims, "k" * 32, jku="http://192.0.2.1/keys", x5u="http://192.0.2.1/cert"),
        "expired": sign(claims | {"exp": now - 1}, key),
        "not valid yet": sign(claims | {"nbf": now + 50}, key),
    }  # fmt: skip
    for alg in ("none", "None", "NONE", "", None, "RS256", "hs256", ["HS256"]):
        out[f"alg {alg!r}"] = sign(claims, None, alg=alg)
        if alg != "none":
            out[f"alg {alg!r}, signed"] = sign(claims, key, alg=alg)
    # signed with the right key, so that only the check of each claim can refuse them
    for name in ("id", "type", "collectionId"):
        out[f"no {name}"] = sign({k: v for k, v in claims.items() if k != name}, key)
        for value in ("", None, 1, True, [], [claims[name]], {}, {"id": claims[name]}, "x" * 40_000, claims[name] + "\0", claims[name].upper() + "'--", "%"):
            out[f"{name} {str(value)[:30]!r}"] = sign(claims | {name: value}, key)
    out |= {f"exp {exp!r}": sign(claims | {"exp": exp}, key) for exp in (0, -1, -(10**30), "", "soon", None, [], {}, True, float("inf"), float("nan"))}
    for name, other in others.items():
        out[f"the id of {name}"] = sign(claims | {"id": other.id}, key)
        out[f"the id and collection of {name}"] = sign(claims | {"id": other.id, "collectionId": other.collection["id"]}, key)
    return out


@pytest.fixture
def others(app, visitors):
    return {
        "user": app.records("users").get("user00000000002"),
        "staff": app.records("staff").get("staff0000000001"),
        "superuser": app.records("_superusers").all()[0],
    }


@pytest.mark.parametrize("kind", _OPTIONS)
def test_changed_tokens_are_refused_where_they_belong(client, app, account, others, kind):
    accepted = [name for name, token in forgeries(app, account[0], kind, others).items() if works(client, account, kind, token)]
    assert accepted == []
    assert works(client, account, kind, make(account[0], kind))  # the real one, last because it may use itself up


def test_every_route_refuses_changed_login_tokens(client, app, account, others, targets):
    tokens = forgeries(app, others["superuser"], "auth", others | {"superuser": account[0]})
    tokens |= {f"a {kind} token": make(others["superuser"], kind) for kind in _OPTIONS if kind != "auth"}
    values = {"collection": "public", "id": targets["public"].id, "record": targets["public"].id, "filename": "x.txt", "key": "x.zip"}
    routes = [(method, path.format(**values)) for method, path, _ in new_router().routes if path.startswith("/api/")]
    assert ("POST", "/api/realtime") in routes and len(routes) > 30
    few = ["no signature", "alg 'none'", "another user's key", "expired", "a file token"]  # for the other routes, the check is the same code
    for method, path in routes:
        for name in tokens if path == "/api/collections" else few:
            for header in (tokens[name], f"Bearer {tokens[name]}"):
                r = client.request(method, path, headers={"Authorization": header})
                assert r.status_code == 401, (method, path, name)
    assert client.get("/api/collections", headers={"Authorization": make(others["superuser"], "auth")}).status_code == 200


@pytest.mark.parametrize("use", ["auth", "file"])
def test_tokens_of_another_kind(client, account, use):
    assert [kind for kind in _OPTIONS if works(client, account, use, make(account[0], kind))] == [use]


def test_a_login_in_the_wrong_place_is_no_login(client, account):
    rec, _ = account
    token, path = make(rec, "auth"), f"/api/files/users/{rec.id}/{rec.get('doc')}"
    assert client.get(path, headers={"Authorization": token}).status_code == 404  # protected files take only file tokens
    for name in ("token", "Authorization", "access_token"):
        assert client.get(f"{URL}/records/{rec.id}", params={name: token}).status_code == 404
        assert client.post(f"{URL}/auth-refresh", params={name: token}, json={name: token}).status_code == 401
        assert client.post(f"{URL}/auth-refresh", headers={"Cookie": f"{name}={token}"}).status_code == 401


@pytest.mark.parametrize("change", [{}, {"exp": None}, {"exp": "9999999999"}])
def test_tokens_need_an_expiry_time(client, account, change):
    rec = account[0]
    token = sign({"id": rec.id, "type": "auth", "collectionId": rec.collection["id"], **change}, _key(rec, "auth"))
    assert not works(client, account, "auth", token)


# --- tokens that should have stopped working -------------------------------------------------


def _change_secrets(app, client, su, rec):
    r = client.patch(URL, headers=su, json={option: {"secret": secrets.token_hex(20)} for option in _OPTIONS.values()})
    assert r.status_code == 200, r.text


ENDINGS = {
    "password change": lambda app, client, su, rec: app.records("users").update(rec.id, {"password": secrets.token_hex(8)}),
    "email change": lambda app, client, su, rec: app.records("users").update(rec.id, {"email": "changed@example.com"}),
    "deleted": lambda app, client, su, rec: app.delete(rec),
    "deleted and made again": lambda app, client, su, rec: (app.delete(rec), new_account(app, client, su, id=rec.id, email=rec.get("email"))),
    "new collection secrets": _change_secrets,
}


@pytest.mark.parametrize("ending", ENDINGS)
def test_tokens_stop_working(client, app, su, account, ending):
    rec, password = account
    tokens = {kind: make(rec, kind) for kind in _OPTIONS} | {"impersonation": new_auth_token(rec, refreshable=False)}
    assert works(client, account, "auth", tokens["auth"]) and works(client, account, "file", tokens["file"])
    ENDINGS[ending](app, client, su, rec)
    if ending == "deleted":
        now = account
    else:
        now = (app.records("users").get(rec.id), password)  # a new file and email, but the same id
        assert works(client, now, "auth", make(now[0], "auth")) and works(client, now, "file", make(now[0], "file"))
    assert [kind for kind, token in tokens.items() if works(client, now, "auth" if kind == "impersonation" else kind, token)] == []


@pytest.mark.parametrize("kind", ["passwordReset", "emailChange"])
def test_a_link_works_once_and_ends_the_other_links(client, account, kind):
    first, second = make(account[0], kind), make(account[0], kind)
    others = {k: make(account[0], k) for k in _OPTIONS if k != kind}
    assert works(client, account, kind, first)
    assert not works(client, account, kind, first) and not works(client, account, kind, second)
    assert [k for k, token in others.items() if works(client, account, k, token)] == []


# --- impersonation ---------------------------------------------------------------------------


def test_only_superusers_can_impersonate(client, app, su, visitors, account):
    rec = account[0]
    everyone = visitors | {"impersonated": {"Authorization": client.post(f"{URL}/impersonate/{rec.id}", headers=su).json()["token"]}}
    superuser = app.records("_superusers").all()[0].id
    for path in (f"{URL}/impersonate/{rec.id}", f"/api/collections/_superusers/impersonate/{superuser}"):
        codes = {who: client.post(path, headers=headers).status_code for who, headers in everyone.items()}
        assert codes == {"guest": 401, "owner": 403, "other": 403, "staff": 403, "superuser": 200, "impersonated": 403}


def test_an_impersonation_ends_on_time(client, su, account):
    rec = account[0]
    token = client.post(f"{URL}/impersonate/{rec.id}", headers=su, json={"duration": 2}).json()["token"]
    refreshed = client.post(f"{URL}/auth-refresh", headers={"Authorization": token}, json={"refreshable": True, "duration": 9999})
    assert refreshed.json()["token"] == token
    time.sleep(2.1)
    assert not works(client, account, "auth", token)


# --- leaks -----------------------------------------------------------------------------------


def test_no_answer_or_log_shows_a_secret(client, app, su, visitors, account, others, targets, caplog):
    caplog.set_level(logging.DEBUG)
    rec, password = account
    mail_password = secrets.token_hex(8)
    app.save_settings({"smtp": {"password": mail_password}, "batch": {"enabled": True}})
    hidden = {"the mail password": mail_password, "the user's password": password}
    for name, r in others.items() | {("account", rec)}:
        hidden |= {f"the token key of {name}": r.get("tokenKey"), f"the password hash of {name}": r.get("password:hash")}
        hidden |= {f"the {option} secret of {name}": r.collection["options"][option]["secret"] for option in _OPTIONS.values()}
    hidden |= {f"a {kind} token": make(rec, kind) for kind in EMAIL_KINDS}
    assert all(len(value) >= 16 for value in hidden.values())

    sent = {"identity": rec.get("email"), "email": rec.get("email"), "password": password + "x", "passwordConfirm": password, "oldPassword": password}
    seen = []
    for method, path, _ in new_router().routes:
        if not path.startswith("/api/") or method == "DELETE" or (method, path) == ("GET", "/api/realtime"):
            continue  # an open stream would never end
        for collection, id in (("users", rec.id), ("_superusers", others["superuser"].id), ("closed", targets["closed"].id)):
            url = path.format(collection=collection, id=id, record=id, filename="x.txt", key="x.zip")
            for headers in visitors.values():
                for kind in EMAIL_KINDS if "confirm" in path else [""]:
                    body = sent | ({"token": hidden[f"a {kind} token"] + "x"} if kind else {})
                    r = client.request(method, url, headers=headers, params={"expand": "x", "filter": "'"} if method == "GET" else {}, json=body)
                    seen.append((f"{method} {url}", r.text))
    client.get(f"{URL}/records", headers=su, params={"fields": "*,password,tokenKey"})
    seen += [("the log", f"{r.getMessage()} {logging.Formatter().formatException(r.exc_info) if r.exc_info else ''}")
             for r in caplog.records if r.name.startswith("pybase")]  # fmt: skip
    assert [(where, name) for where, text in seen for name, value in hidden.items() if value in text] == []
    assert len(seen) > 300


@pytest.mark.parametrize("name", ["users", "_superusers"])
def test_logging_out_everywhere_ends_all_tokens_of_one_account(app, client, name):
    new = lambda: app.records(name).create({"email": f"{secrets.token_hex(6)}@example.com", "password": secrets.token_hex(8)})  # noqa: E731
    rec, other = new(), new()
    tokens = [new_auth_token(rec), new_auth_token(rec, refreshable=False), new_auth_token(other)]
    status = lambda: [client.post(f"/api/collections/{name}/auth-refresh", headers={"Authorization": t}).status_code for t in tokens]  # noqa: E731
    out = f"/api/collections/{name}/logout-everywhere"
    assert client.post(out).status_code == 401
    assert status() == [200, 200, 200]
    assert client.post(out, headers={"Authorization": tokens[0]}).status_code == 204
    assert status() == [401, 401, 200]


def test_a_token_of_another_collection_logs_nobody_out(client, su):
    assert client.post(f"{URL}/logout-everywhere", headers=su).status_code == 403


def test_a_superuser_can_end_the_logins_of_an_account(client, su, account):
    rec, _ = account
    token = {"Authorization": new_auth_token(rec)}
    assert client.patch(f"{URL}/records/{rec.id}", headers=su, json={"tokenKey:autogenerate": ""}).status_code == 200
    assert client.post(f"{URL}/auth-refresh", headers=token).status_code == 401
