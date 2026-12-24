"""Attack suite: what the login routes tell a stranger, and whether the second step can be skipped."""

# ruff: noqa: F811 - the fixtures are imported from test_login

import secrets

import bcrypt
import pytest

from pybase.core.tokens import new_token

from test_login import URL, ask_code, post, setup, sign_in
from test_login import account, mfa, outbox, provider  # noqa: F401 - fixtures


def email():
    return f"{secrets.token_hex(6)}@example.com"


def seen(r):
    """What a stranger can compare. The code's id is random, so only its length counts."""
    body = r.json() if r.content else None
    if body and "otpId" in body:
        body["otpId"] = len(body["otpId"])
    return r.status_code, body, sorted((k, v) for k, v in r.headers.items() if k != "content-length")


def wrong_password(address):
    return "auth-with-password", {"identity": address, "password": "wrong-" + secrets.token_hex(8)}


ASK = {
    "password": wrong_password,
    "otp": lambda a: ("request-otp", {"email": a}),
    "reset": lambda a: ("request-password-reset", {"email": a}),
    "verification": lambda a: ("request-verification", {"email": a}),
}


@pytest.mark.parametrize("state", ["unverified", "verified", "off"])
@pytest.mark.parametrize("route", ASK)
def test_known_and_unknown_accounts_get_the_same_answers(client, app, su, outbox, account, route, state):
    setup(client, su, otp={"enabled": True}, passwordAuth={"enabled": state != "off"})
    rec = account[0]
    if state == "verified":
        rec.set("verified", True)
        app.save(rec)
    known, unknown = rec.get("email"), email()
    for _ in range(3):  # also after a mail was just sent
        assert seen(post(client, *ASK[route](known))) == seen(post(client, *ASK[route](unknown)))


def test_the_limit_on_failed_logins_looks_the_same(client, account):
    answers = [[seen(post(client, *wrong_password(a))) for _ in range(22)] for a in (account[0].get("email"), email())]
    assert answers[0] == answers[1] and answers[0][-1][0] == 429


def test_the_limit_on_code_mails_looks_the_same(client, su, outbox, account):
    setup(client, su, otp={"enabled": True})
    for address in (account[0].get("email"), email()):
        ids = [post(client, "request-otp", {"email": address}).json()["otpId"] for _ in range(8)]
        assert len(set(ids)) == 8, address


@pytest.mark.parametrize("route", ["password", "otp"])
def test_both_cost_the_same_number_of_password_hashes(client, su, outbox, account, monkeypatch, route):
    setup(client, su, otp={"enabled": True})
    calls = []
    for name in ("checkpw", "hashpw"):
        real = getattr(bcrypt, name)
        monkeypatch.setattr(bcrypt, name, lambda *a, _real=real: calls.append(1) or _real(*a))
    counts = []
    for address in (account[0].get("email"), email()):
        calls.clear()
        post(client, *ASK[route](address))
        counts.append(len(calls))
    assert counts[0] == counts[1] > 0


def test_both_cost_the_same_past_the_mail_limit(client, su, outbox, account, monkeypatch):
    setup(client, su, otp={"enabled": True})
    calls = []
    real = bcrypt.hashpw
    monkeypatch.setattr(bcrypt, "hashpw", lambda *a: calls.append(1) or real(*a))
    counts = []
    for address in (account[0].get("email"), email()):
        counts.append([])
        for _ in range(8):
            calls.clear()
            post(client, "request-otp", {"email": address})
            counts[-1].append(len(calls))
    assert counts[0] == counts[1]


def test_the_password_alone_never_gives_a_token(client, mfa, account):
    rec, password = account
    by_password = {"identity": rec.get("email"), "password": password}
    for _ in range(2):
        first = post(client, "auth-with-password", by_password)
        assert first.status_code == 401 and "token" not in first.json()
        again = post(client, "auth-with-password", by_password | {"mfaId": first.json()["mfaId"]})
        assert again.status_code == 400 and "token" not in again.json()
    assert post(client, "auth-refresh", {}, headers={"Authorization": first.json()["mfaId"]}).status_code == 401


def test_oauth2_is_only_the_first_step(client, su, provider):
    setup(client, su, mfa={"enabled": True})
    r = sign_in(client)
    assert r.status_code == 401 and "token" not in r.json()


def test_a_session_of_another_collection_is_refused(client, app, su, mfa, outbox, account):
    r = client.post("/api/collections", headers=su, json={"name": "staff", "type": "auth", "otp": {"enabled": True}, "mfa": {"enabled": True}})
    assert r.status_code == 200, r.text
    password = secrets.token_hex(8)
    other = app.records("staff").create({"email": account[0].get("email"), "password": password})
    theirs = client.post("/api/collections/staff/auth-with-password", json={"identity": other.get("email"), "password": password}).json()["mfaId"]
    r = post(client, "auth-with-otp", ask_code(client, outbox, account[0].get("email")) | {"mfaId": theirs})
    assert r.status_code == 400 and "token" not in r.json()


def test_a_code_is_for_one_account_and_one_use(client, app, su, outbox, account):
    setup(client, su, otp={"enabled": True})
    account[0].set("verified", True)  # else the first login changes the password, which cancels the code anyway
    app.save(account[0])
    mine = ask_code(client, outbox, account[0].get("email"))
    victim = app.records("users").create({"email": email(), "password": secrets.token_hex(8)})
    theirs = ask_code(client, outbox, victim.get("email"))
    assert post(client, "auth-with-otp", mine | {"otpId": theirs["otpId"]}).status_code == 400
    assert post(client, "auth-with-otp", mine).status_code == 200
    assert post(client, "auth-with-otp", mine).status_code == 400


def test_guesses_do_not_show_whether_a_code_was_sent(client, su, outbox, account, monkeypatch):
    setup(client, su, otp={"enabled": True})
    checks = []
    for name in ("checkpw", "hashpw"):
        real = getattr(bcrypt, name)
        monkeypatch.setattr(bcrypt, name, lambda *args, real=real: (checks.append(1), real(*args))[1])

    def guess(otp_id):
        checks.clear()
        return *seen(post(client, "auth-with-otp", {"otpId": otp_id, "password": "x"})), len(checks)  # the checks take most of the time

    known, unknown = (post(client, "request-otp", {"email": a}).json()["otpId"] for a in (account[0].get("email"), email()))
    assert len(outbox()) == 1
    answers = [guess(known) for _ in range(8)]
    assert answers == [guess(unknown) for _ in range(8)]
    assert answers[0][0] == 400 and answers[0][-1] == 1


def test_guesses_from_many_addresses_share_one_count(client, app, su, outbox, account):
    setup(client, su, otp={"enabled": True})
    app.save_settings({"trustedProxy": {"headers": ["X-Forwarded-For"]}})
    login = ask_code(client, outbox, account[0].get("email"))
    wrong = login | {"password": "0" * len(login["password"])}
    codes = [post(client, "auth-with-otp", wrong, headers={"X-Forwarded-For": f"198.51.100.{i}"}).status_code for i in range(6)]
    assert codes == [400] * 6
    assert post(client, "auth-with-otp", login).status_code == 400  # the right code is dead too


@pytest.mark.parametrize(
    "disguise",
    [lambda c: f" {c}", lambda c: f"{c} ", lambda c: c.translate(str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")), lambda c: int(c), lambda c: [c], lambda c: {"$ne": c}],
    ids=["space-before", "space-after", "arabic-digits", "number", "list", "object"],
)
def test_a_disguised_code_does_not_work(client, su, outbox, account, disguise):
    setup(client, su, otp={"enabled": True})
    login = ask_code(client, outbox, account[0].get("email"))
    if login["password"].startswith("0") and isinstance(disguise("1"), int):
        pytest.skip("a number drops the leading zero")
    r = post(client, "auth-with-otp", login | {"password": disguise(login["password"])})
    # a number that prints as the code is the code
    assert (r.status_code == 200) == isinstance(disguise("1"), int), r.text


def test_the_auth_rule_applies_to_every_way_in(client, su, outbox, account, provider):
    rec, password = account
    setup(client, su, otp={"enabled": True})
    token = post(client, "auth-with-password", {"identity": rec.get("email"), "password": password}).json()["token"]
    setup(client, su, authRule="verified = true && email = ''")
    assert post(client, "auth-with-password", {"identity": rec.get("email"), "password": password}).status_code == 403
    assert post(client, "auth-with-otp", ask_code(client, outbox, rec.get("email"))).status_code == 403
    assert sign_in(client).status_code == 403
    theirs = post(client, f"impersonate/{rec.id}", {}, headers=su)
    assert theirs.status_code == 200  # on purpose: superusers pass every rule
    assert post(client, "auth-refresh", {}, headers={"Authorization": token}).status_code != 200  # the rule changes the token secret
    # a token that is valid under the new rule
    assert post(client, "auth-refresh", {}, headers={"Authorization": theirs.json()["token"]}).status_code == 403


@pytest.mark.parametrize("spelling", ["upper", "identity-field", "collection-id", "collection-case"])
def test_another_spelling_does_not_reset_the_failed_login_limit(client, app, account, spelling):
    rec = account[0]
    for _ in range(20):
        post(client, *wrong_password(rec.get("email")))
    action, body = wrong_password(rec.get("email").upper() if spelling == "upper" else rec.get("email"))
    if spelling == "identity-field":
        body["identityField"] = "email"
    name = {"collection-id": app.find_collection("users")["id"], "collection-case": "USERS"}.get(spelling, "users")
    r = client.post(f"/api/collections/{name}/{action}", json=body)
    assert r.status_code in (404, 429), r.text


def test_logins_are_not_part_of_a_batch(client, app, account):
    app.save_settings({"batch": {"enabled": True, "maxRequests": 10}})
    rec, password = account
    body = {"identity": rec.get("email"), "password": password}
    r = client.post("/api/batch", json={"requests": [{"method": "POST", "url": f"{URL}/auth-with-password", "body": body}]})
    assert r.status_code == 400 and "token" not in r.text


def test_renaming_the_collection_does_not_reset_the_failed_login_limit(client, su, account):
    address = account[0].get("email")
    for _ in range(20):
        post(client, *wrong_password(address))
    r = client.patch("/api/collections/users", headers=su, json={"name": "members"})
    assert r.status_code == 200, r.text
    action, body = wrong_password(address)
    assert client.post(f"/api/collections/members/{action}", json=body).status_code == 429


def test_another_spelling_does_not_get_more_code_mails(client, su, outbox, account):
    setup(client, su, otp={"enabled": True})
    address = account[0].get("email")
    for i in range(12):
        post(client, "request-otp", {"email": address.upper() if i % 2 else address})
    assert len(outbox()) == 5


def test_one_ipv6_connection_gets_no_more_codes_than_one_address(client, app, su, outbox, account):
    setup(client, su, otp={"enabled": True})
    app.save_settings({"trustedProxy": {"headers": ["X-Real-IP"]}})
    address = account[0].get("email")
    for i in range(1, 9):  # all in one /64 network, which a single customer gets
        post(client, "request-otp", {"email": address}, headers={"X-Real-IP": f"2001:db8::{i}"})
    assert app.db.reader().execute("SELECT count(*) FROM `_otps`").fetchone()[0] == 5


def test_a_known_device_has_a_limit_too(client, account):
    rec, password = account
    right = "auth-with-password", {"identity": rec.get("email"), "password": password}
    assert post(client, *right).status_code == 200  # now the device is known
    codes = [post(client, *wrong_password(rec.get("email"))).status_code for _ in range(60)]
    assert codes == [400] * 50 + [429] * 10
    assert post(client, *right).status_code == 429


def guess_with_old_password(client, rec, headers, password):
    body = {"password": "new-password-1", "passwordConfirm": "new-password-1", "oldPassword": password}
    return client.patch(f"{URL}/records/{rec.id}", json=body, headers=headers)


def guess_with_email_change(client, rec, headers, password):
    token = new_token(rec, "emailChange", email=rec.get("email"), newEmail=email())
    return post(client, "confirm-email-change", {"token": token, "password": password})


@pytest.mark.parametrize("guess", [guess_with_old_password, guess_with_email_change])
def test_a_stolen_login_does_not_help_to_find_the_password(client, account, guess):
    rec, password = account
    headers = {"Authorization": new_token(rec, "auth")}
    codes = [guess(client, rec, headers, secrets.token_hex(8)).status_code for _ in range(25)]
    assert codes == [400] * 20 + [429] * 5
    assert guess(client, rec, headers, password).status_code == 429
    assert post(client, *wrong_password(rec.get("email"))).status_code == 429  # one count for all of them
