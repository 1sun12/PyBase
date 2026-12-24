"""Record auth routes (``apis/record_auth*.go``): password login, token refresh and auth methods."""

from __future__ import annotations

import dataclasses
import hashlib
import logging
from typing import Any

import bcrypt
from starlette.responses import Response

from pybase.apis.errors import ApiError, bad_request, forbidden, not_found
from pybase.apis.middlewares import check_superuser_ip, require_auth, token_from_request
from pybase.apis.rate_limit import _client_key, may_mail
from pybase.apis.record_crud import run_request_hook
from pybase.apis.record_helpers import auth_export, enrich, request_info
from pybase.apis.router import RequestEvent, Router, bind_body, json_response, log_account
from pybase.core import collection as C
from pybase.core import mails, records
from pybase.core.events import RecordAuthRequestEvent, RecordAuthWithPasswordRequestEvent, RecordRequestEvent
from pybase.core.fields import _EMAIL
from pybase.core.otps import create_mfa, cutoff
from pybase.core.record import Record
from pybase.core.record_field_resolver import RequestInfo, can_access_record
from pybase.core.tokens import new_auth_token
from pybase.tools.oauth2 import PROVIDERS, new_provider, s256
from pybase.tools.security import parse_unverified_jwt, random_string
from pybase.tools.types import datetime_now
from pybase.tools.validation import ValidationError, collect, length, required

__all__ = ["auth_collection", "auth_response", "bind_record_auth_api", "check_own_password", "known_device", "require_same_collection"]

log = logging.getLogger("pybase.auth")

MAX_AUTH_ORIGINS = 5
FAILED_LOGINS = 100  # per identity an hour, from all addresses; a device the owner used before isn't blocked
FAILED_LOGINS_PER_ADDRESS = 20  # per identity and client IP an hour, so one stranger can't block the owner's new devices
FAILED_LOGINS_PER_DEVICE = 50  # per account an hour from a device that the owner used before


def auth_collection(e: RequestEvent) -> dict[str, Any]:
    col = C.find(e.app.db.reader(), e.request.path_params["collection"])
    if col is None:
        raise not_found("Missing or invalid collection context.")  # the rate limit middleware's lookup
    if col["type"] != "auth":
        raise not_found("Missing or invalid auth collection context.")
    check_superuser_ip(e, col)  # before the password is checked, so the answer doesn't show whether it's right
    return col


def require_same_collection(e: RequestEvent, col: dict[str, Any]) -> None:
    """``RequireSameCollectionContextAuth``: a login from this very collection."""
    require_auth(e)
    if col["id"] != e.auth.collection["id"]:
        raise forbidden(f"The request requires auth record from {e.auth.collection['name']} collection.")


def _device(e: RequestEvent) -> tuple[str, str]:
    """The user agent and the fingerprint of the device that sent this request."""
    agent = e.request.headers.get("user-agent", "")
    agent = agent if len(agent) <= 200 else agent[:200] + "..."
    return agent, hashlib.md5((e.ip + agent).encode(), usedforsecurity=False).hexdigest()


def _known_devices(app: Any, rec: Record) -> list[Any]:
    return app.db.conn().execute(
        "SELECT `id`, `fingerprint` FROM `_authOrigins` WHERE `collectionRef` = ? AND `recordRef` = ? ORDER BY `created` DESC",
        (rec.collection["id"], rec.id),
    ).fetchall()  # fmt: skip


def known_device(e: RequestEvent, rec: Record) -> bool:
    """Whether the record has logged in from the device of this request before."""
    return any(row["fingerprint"] == _device(e)[1] for row in _known_devices(e.app, rec))


def _remember_device(e: RequestEvent, rec: Record) -> None:
    """Remember the device of this login, and email the owner when it's a new one (``authAlert``)."""
    app = e.app
    agent, fingerprint = _device(e)
    known = _known_devices(app, rec)
    if any(row["fingerprint"] == fingerprint for row in known):
        return
    origins = app.find_collection("_authOrigins")
    origin = Record(origins)
    origin.load({"collectionRef": rec.collection["id"], "recordRef": rec.id, "fingerprint": fingerprint})
    app.save(origin)
    for row in known[MAX_AUTH_ORIGINS - 1 :]:
        app.delete(records.find_by_id(app, origins, row["id"]))
    alert = (rec.collection["options"].get("authAlert") or {}).get("enabled")
    if alert and known and rec.get("email") and app.settings["smtp"]["enabled"] and may_mail(e, rec, "alert"):  # not for the first login
        info = f"{datetime_now()} - {e.ip} {agent}"
        app.send_in_background("auth alert", rec, lambda a, r: mails.send_auth_alert(a, r, info))


def _check_mfa(e: RequestEvent, rec: Record, info: RequestInfo, method: str) -> str:
    """With MFA on, a first login returns the id of a session, and a second one with another method completes it."""
    col, config = rec.collection, rec.collection["options"].get("mfa") or {}
    if not config.get("enabled") or not method:
        return ""
    try:
        if config.get("rule") and not can_access_record(e.app.db.conn(), col, rec.id, info, config["rule"]):
            return ""  # this record doesn't need it
    except Exception as err:
        raise bad_request("Failed to authenticate.") from err  # a broken rule must not switch MFA off
    mfa_id = e.query.get("mfaId") or (e.body_data or {}).get("mfaId") or ""
    if not mfa_id:
        return create_mfa(e.app, rec, method).id
    if not isinstance(mfa_id, str):
        raise bad_request("Failed to read MFA Id.")
    with e.app.db.write() as tx:
        row = tx.execute("SELECT * FROM `_mfas` WHERE `id` = ? AND `created` > ?", (mfa_id, cutoff(config["duration"]))).fetchone()
        if row is None:
            raise bad_request("Invalid or expired MFA session.")
        if (row["collectionRef"], row["recordRef"]) != (col["id"], rec.id):
            raise bad_request("Invalid MFA session.")
        if row["method"] == method:
            raise bad_request("A different authentication method is required.")
        tx.execute("DELETE FROM `_mfas` WHERE `id` = ?", (mfa_id,))
    return ""


def auth_response(e: RequestEvent, rec: Record, token: str | None = None, auth_method: str = "", meta: Any = None) -> Response:
    """``RecordAuthResponse``: check the auth rule, fire ``record_auth_request``, return ``{token, record}``.

    ``auth_method`` names how the user logged in. Leave it empty to skip MFA and login alerts.
    """
    col = rec.collection
    log_account(e, rec)
    check_superuser_ip(e, col)  # again, for an app's own login routes
    info = request_info(e)
    if not can_access_record(e.app.db.conn(), col, rec.id, info, col["options"].get("authRule")):
        raise forbidden("The request doesn't satisfy the collection requirements to authenticate.")
    event = RecordAuthRequestEvent(e, col, rec, token or new_auth_token(rec), auth_method)

    def respond(ev: RecordAuthRequestEvent) -> None:
        mfa_id = _check_mfa(e, ev.record, info, ev.auth_method)
        if mfa_id:
            ev.response = json_response(401, {"mfaId": mfa_id})
            return
        own = dataclasses.replace(info, auth=auth_export(ev.record))  # enrich as the record itself
        enrich(e.app, [ev.record], own)
        ev.record.ignore_email_visibility = True
        if ev.auth_method:
            try:
                _remember_device(e, ev.record)
            except Exception:  # noqa: BLE001 - a login never fails because of its alert
                log.warning("failed to record or alert about a login", exc_info=True)
        ev.response = e.json(200, {"record": ev.record.public_export(), "token": ev.token} | ({"meta": meta} if meta is not None else {}))

    return run_request_hook(e.app.hooks.record_auth_request, event, respond)


def _provider_info(config: dict[str, Any]) -> dict[str, Any]:
    """What a client needs to send the user to the provider. The state and PKCE values are new each time."""
    provider = new_provider(config)
    verifier = random_string(43) if provider.pkce else ""
    state, challenge = random_string(30), s256(verifier) if verifier else ""
    url = provider.build_auth_url(state, challenge)
    return {
        "name": provider.name, "displayName": provider.display_name, "logo": "", "state": state, "authURL": url, "authUrl": url,
        "codeVerifier": verifier, "codeChallenge": challenge, "codeChallengeMethod": "S256" if verifier else "",
    }  # fmt: skip


def _find_by_identity(app: Any, col: dict[str, Any], field: str, value: str) -> Record | None:
    if field not in col["options"]["passwordAuth"].get("identityFields", []):
        return None
    return records.find_by_unique_field(app, col, field, value)


def _dummy_password_check(app: Any, col: dict[str, Any]) -> None:
    """Spend a bcrypt check when no record matched, so timing doesn't reveal which identities exist."""
    row = app.db.conn().execute(f"SELECT `password` FROM `{col['name']}` LIMIT 1").fetchone()
    if row and row[0]:
        try:
            bcrypt.checkpw(b"", row[0].encode())
        except ValueError:
            pass


def check_password(e: RequestEvent, col: dict[str, Any], rec: Record | None, identity: str, password: str) -> bool:
    """Whether ``password`` is right. Raises 429 after too many wrong ones, also for the right one.

    They are counted by the identity as sent and not by record, so the answer doesn't show which accounts exist.
    """
    log_account(e, rec)
    limiter, key, device = e.app.limiter, (col["id"], identity.lower()), _device(e)[1]
    counts = [(("failed-login-ip", _client_key(e.ip), *key), FAILED_LOGINS_PER_ADDRESS, 3600), (("failed-login", *key), FAILED_LOGINS, 3600)]
    if rec is not None and known_device(e, rec):  # strangers can't use up its limit, unless they share the address
        own = (("failed-login-device", device, col["id"], rec.id), FAILED_LOGINS_PER_DEVICE, 3600)
        blocked = limiter.spent(*own)
        counts.append(own)
    else:
        blocked = any(limiter.spent(*c) for c in counts)
    if blocked:
        raise ApiError(429)
    if rec is not None and rec.validate_password(password):
        return True
    for count in counts:
        limiter.allow(*count)
    if rec is None:
        _dummy_password_check(e.app, col)
    return False


def check_own_password(e: RequestEvent, rec: Record, password: str) -> bool:
    """``check_password`` for the current password that a change of the account asks for. A stolen login must not find it out."""
    return check_password(e, rec.collection, rec, rec.get("email") or rec.id, password)


def bind_record_auth_api(router: Router) -> None:
    base = "/api/collections/{collection}"

    @router.get(base + "/auth-methods")
    def auth_methods(e: RequestEvent) -> Response:
        col = auth_collection(e)
        opts = col["options"]
        pw = opts.get("passwordAuth") or {}
        fields = list(pw.get("identityFields") or []) if pw.get("enabled") else []
        mfa, otp = opts.get("mfa") or {}, opts.get("otp") or {}
        oauth2 = opts.get("oauth2") or {}
        providers = [_provider_info(p) for p in oauth2.get("providers") or [] if p.get("name") in PROVIDERS] if oauth2.get("enabled") else []
        return e.json(200, {
            "password": {"enabled": bool(pw.get("enabled")), "identityFields": fields},
            "oauth2": {"enabled": bool(oauth2.get("enabled")), "providers": providers},
            "mfa": {"enabled": bool(mfa.get("enabled")), "duration": mfa.get("duration", 0) if mfa.get("enabled") else 0},
            "otp": {"enabled": bool(otp.get("enabled")), "duration": otp.get("duration", 0) if otp.get("enabled") else 0},
            "authProviders": providers,
            "usernamePassword": bool(pw.get("enabled")) and "username" in fields,
            "emailPassword": bool(pw.get("enabled")) and "email" in fields,
        })  # fmt: skip

    @router.post(base + "/auth-with-password")
    def auth_with_password(e: RequestEvent) -> Response:
        col = auth_collection(e)
        pw = col["options"].get("passwordAuth") or {}
        if not pw.get("enabled"):
            raise forbidden("The collection is not configured to allow password authentication.")
        body = bind_body(e, "An error occurred while loading the submitted data.")
        if not isinstance(body, dict):
            raise bad_request("An error occurred while loading the submitted data.")
        e.info_context, e.body_data = "password", body  # what the auth rule sees
        identity, password, identity_field = (str(body.get(k) or "") for k in ("identity", "password", "identityField"))
        allowed = pw.get("identityFields") or []

        def check_field() -> None:
            length(identity_field, 1, 255)
            if identity_field and identity_field not in allowed:
                raise ValidationError("validation_in_invalid", "must be a valid value")

        errs = collect({
            "identity": lambda: (required(identity), length(identity, 1, 255)),
            "password": lambda: (required(password), length(password, 1, 255)),
            "identityField": check_field,
        })  # fmt: skip
        if errs:
            raise bad_request("An error occurred while validating the submitted data.", errs)

        found = None
        if identity_field:
            found = _find_by_identity(e.app, col, identity_field, identity)
        else:
            for name in sorted(allowed, key=lambda n: n != "email"):  # email first
                if name == "email" and not _EMAIL.match(identity):
                    continue
                found = _find_by_identity(e.app, col, name, identity)
                if found is not None:
                    break

        event = RecordAuthWithPasswordRequestEvent(e, col, found, identity, identity_field, password)

        def respond(ev: RecordAuthWithPasswordRequestEvent) -> Response:
            if not check_password(e, col, ev.record, identity, ev.password):
                raise bad_request("Failed to authenticate.")
            ev.response = auth_response(e, ev.record, auth_method="password")
            return ev.response

        return run_request_hook(e.app.hooks.record_auth_with_password_request, event, respond)

    @router.post(base + "/logout-everywhere")
    def logout_everywhere(e: RequestEvent) -> Response:
        require_same_collection(e, auth_collection(e))
        rec = records.find_by_id(e.app, e.auth.collection, e.auth.id)
        rec.refresh_token_key()
        records.save(e.app, rec, validate_fields=False)  # nothing else changes, and a value that is no longer allowed must not stop it
        return e.no_content()

    @router.post(base + "/auth-refresh")
    def auth_refresh(e: RequestEvent) -> Response:
        col = C.find(e.app.db.reader(), e.request.path_params["collection"])
        if col is None:
            raise not_found("Missing or invalid collection context.")
        require_same_collection(e, col)

        def respond(ev: RecordRequestEvent) -> Response:
            token = token_from_request(e)
            if parse_unverified_jwt(token).get("refreshable") is True:
                token = new_auth_token(ev.record)
            ev.response = auth_response(e, ev.record, token)
            return ev.response

        return run_request_hook(e.app.hooks.record_auth_refresh_request, RecordRequestEvent(e, col, e.auth), respond)
