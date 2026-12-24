"""OAuth2 login (``apis/record_auth_with_oauth2*.go``)."""

from __future__ import annotations

import html
import json
import logging
from typing import Any

from starlette.responses import HTMLResponse, RedirectResponse, Response

from pybase.apis.batch import run_record_request
from pybase.apis.errors import ApiError, bad_request, forbidden
from pybase.apis.middlewares import require_superuser
from pybase.apis.record_auth import auth_collection, auth_response
from pybase.apis.record_crud import run_request_hook
from pybase.apis.router import RequestEvent, Router, bind_body, dumps
from pybase.core import records
from pybase.core.events import RecordOAuth2RequestEvent
from pybase.core.fields import _EMAIL, validate_value
from pybase.core.record import Record
from pybase.tools.oauth2 import PROVIDERS, OAuth2Error, User, download_public_file, new_provider
from pybase.tools.security import random_string
from pybase.tools.validation import ValidationError, ValidationErrors, collect, length, required

__all__ = ["bind_record_oauth2_api"]

log = logging.getLogger("pybase.oauth2")

TOPIC = "@oauth2"
_PAGE_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
}
_BAD_DATA = "An error occurred while loading the submitted data."


def _external_auth(app: Any, col: dict[str, Any], provider: str, provider_id: str) -> Record | None:
    sql = "SELECT `id` FROM `_externalAuths` WHERE `collectionRef` = ? AND `provider` = ? AND `providerId` = ?"
    row = app.db.conn().execute(sql, (col["id"], provider, provider_id)).fetchone()
    return records.find_by_id(app, "_externalAuths", row[0]) if row else None


def _username_fits(app: Any, col: dict[str, Any], name: str, value: str) -> bool:
    field = next((f for f in col["fields"] if f["name"] == name), None)
    if field is None or not value:
        return False
    try:
        validate_value(field, value)
    except (ValidationError, ValidationErrors):
        return False
    return records.find_by_unique_field(app, col, name, value) is None


def _sign_up_data(app: Any, col: dict[str, Any], user: User, data: dict[str, Any]) -> dict[str, Any]:
    """What the new record is created with: the client's ``createData``, then the provider's profile."""
    data, mapped = dict(data), col["options"]["oauth2"]["mappedFields"]
    data["email"] = data.get("email") or user.email
    for key, value in (("id", user.id), ("name", user.name)):
        if mapped.get(key):
            data.setdefault(mapped[key], value)
    if mapped.get("username") and _username_fits(app, col, mapped["username"], user.username):
        data.setdefault(mapped["username"], user.username)
    avatar = next((f for f in col["fields"] if f["name"] == mapped.get("avatarURL")), None)
    if avatar is not None and avatar["name"] not in data and user.avatar_url:
        if avatar["type"] != "file":
            data[avatar["name"]] = user.avatar_url
        else:
            try:
                data[avatar["name"]] = download_public_file(user.avatar_url)
            except OAuth2Error:
                log.warning("failed to fetch the avatar of a new user", exc_info=True)
    return data


def _submit(e: RequestEvent, router: Router, ev: RecordOAuth2RequestEvent, linked: Record | None) -> None:
    """Create or update the record and its link to the provider's account, in one transaction."""
    app, col, user = e.app, ev.collection, ev.user
    data = _sign_up_data(app, col, user, ev.create_data) if ev.record is None else {}  # may download, so before the lock
    with app.db.write():
        if ev.record is None:
            if col["name"] == "_superusers":
                raise bad_request("Superusers are not allowed to sign-up with OAuth2.")
            created = run_record_request(e, router, "POST", col["name"], body=data, context="oauth2")
            ev.record = records.find_by_id(app, col, json.loads(created.body)["id"])  # pyright: ignore[reportArgumentType]
            if ev.record.get("email") == user.email and not ev.record.get("verified"):
                ev.record.set("verified", True)
                app.save(ev.record)
        else:
            rec, changed = ev.record, False
            if not rec.get("verified"):
                # an unverified account may have been made by someone else, waiting for the real owner to log in
                own_session = e.auth is not None and (e.auth.id, e.auth.collection["id"]) == (rec.id, col["id"])
                if not own_session:
                    rec.set("password", random_string(50))
                    changed = True
                app.db.conn().execute("DELETE FROM `_externalAuths` WHERE `collectionRef` = ? AND `recordRef` = ?", (col["id"], rec.id))
                linked = None
            if not rec.get("email") and user.email:
                rec.set("email", user.email)
                changed = True
            if not rec.get("verified") and rec.get("email") == user.email:
                rec.set("verified", True)
                changed = True
            if changed:
                app.save(rec)
        if linked is None:
            link = {"collectionRef": col["id"], "recordRef": ev.record.id, "provider": ev.provider_name, "providerId": user.id}
            app.records("_externalAuths").create(link)


def bind_record_oauth2_api(router: Router) -> None:
    @router.get("/api/collections/meta/oauth2-providers")
    def providers(e: RequestEvent) -> Response:
        require_superuser(e)
        return e.json(200, [{"name": k, "displayName": v["displayName"], "logo": ""} for k, v in PROVIDERS.items()])

    @router.post("/api/collections/{collection}/auth-with-oauth2")
    def auth_with_oauth2(e: RequestEvent) -> Response:
        col = auth_collection(e)
        config = col["options"]["oauth2"]
        if not config.get("enabled"):
            raise forbidden("The collection is not configured to allow OAuth2 authentication.")
        body = bind_body(e, _BAD_DATA)
        if not isinstance(body, dict):
            raise bad_request(_BAD_DATA)
        values = [body.get(k) or "" for k in ("provider", "code", "codeVerifier")] + [body.get("redirectURL") or body.get("redirectUrl") or ""]
        create_data = body.get("createData") or {}
        if not all(isinstance(v, str) for v in values) or not isinstance(create_data, dict):
            raise bad_request(_BAD_DATA)
        name, code, verifier, redirect_url = values
        found = next((p for p in config["providers"] if p.get("name") == name), None)

        def check_provider() -> None:
            required(name)
            length(name, 0, 100)
            if found is None or name not in PROVIDERS:
                raise ValidationError("validation_invalid_provider", "Provider with name {{.name}} is missing or is not enabled.", {"name": name})

        errs = collect({"provider": check_provider, "code": lambda: required(code)})
        if errs:
            raise bad_request(_BAD_DATA, errs)
        e.info_context, e.body_data = "oauth2", body
        try:
            provider = new_provider(found or {})
            user = provider.fetch_user(code, verifier, redirect_url)
        except OAuth2Error as err:
            log.warning("OAuth2 login with %s failed: %s", name, err)
            raise bad_request("Failed to fetch OAuth2 user.") from None
        if user.email and not _EMAIL.match(user.email):
            user.email = ""

        linked = _external_auth(e.app, col, name, user.id)
        if linked is not None:
            rec = records.find_by_id(e.app, col, linked.get("recordRef"))
        elif e.auth is not None and e.auth.collection["id"] == col["id"]:
            rec = e.auth  # a logged-in user adds another way to log in
        else:
            rec = records.find_by_unique_field(e.app, col, "email", user.email) if user.email else None
        event = RecordOAuth2RequestEvent(e, col, rec, name, user, create_data)

        def respond(ev: RecordOAuth2RequestEvent) -> None:
            try:
                _submit(e, router, ev, linked)
            except ApiError:
                raise
            except ValidationErrors as err:
                raise bad_request("Failed to authenticate.", err) from None
            except Exception as err:
                raise bad_request("Failed to authenticate.") from err
            meta = ev.user.export() | {"isNew": ev.is_new}
            ev.response = auth_response(e, ev.record, auth_method="oauth2", meta=meta)

        return run_request_hook(e.app.hooks.record_auth_with_oauth2_request, event, respond)

    def finish(e: RequestEvent, client: Any, data: dict[str, str], back: str) -> Response:
        """Send the result to the waiting realtime client, and show the popup where it ended."""
        client.subscriptions.pop(TOPIC, None)  # one answer per login
        client.pending_oauth2 = {}
        client.send(TOPIC, dumps(data).decode())
        ok = bool(data.get("code")) and not data.get("error")
        return RedirectResponse(f"{back}_/#/auth/oauth2-redirect-{'success' if ok else 'failure'}", 303 if e.request.method == "POST" else 307)

    def failure(e: RequestEvent, back: str) -> Response:
        return RedirectResponse(f"{back}_/#/auth/oauth2-redirect-failure", 303 if e.request.method == "POST" else 307)

    def waiting(e: RequestEvent, state: str) -> Any:
        client = e.app.subscriptions.client(state) if state else None
        return client if client is not None and TOPIC in client.subscriptions else None

    def redirect(e: RequestEvent) -> Response:
        """Where the provider sends the popup. The code goes to the realtime client that opened it (``state``)."""
        if e.request.method == "POST":
            body = bind_body(e, "")
            values = body if isinstance(body, dict) else {}
        else:
            values = e.query
        state, code, error = (str(values.get(k) or "") for k in ("state", "code", "error"))
        client = waiting(e, state)
        if client is None:
            return failure(e, "../")  # relative to /api/, so it also works below a path prefix
        data = {"state": state, "code": code} | ({"error": error} if error else {})
        proxy = e.unknown_proxy
        if proxy and e.app.limiter.allow("oauth2 proxy warning", 1, 86400):
            log.warning("OAuth2 logins need a confirmation, because of the header %s from an unknown proxy: set trustedProxy.headers in the settings", proxy)
        if code and not error and (proxy or client.ip and client.ip != e.ip):
            # another address finished the login: a network change, or someone else's browser. The user decides.
            # Behind an unknown proxy, everyone seems to have the same address, so the user is always asked.
            key = random_string(50)
            client.pending_oauth2 = {key: data}
            return HTMLResponse(_confirm_page(state, key, client.ip, e.ip), headers=_PAGE_HEADERS)
        return finish(e, client, data, "../")

    router.get("/api/oauth2-redirect")(redirect)
    router.post("/api/oauth2-redirect")(redirect)

    @router.post("/api/oauth2-redirect/confirm")
    def confirm(e: RequestEvent) -> Response:
        body = bind_body(e, "")
        values = body if isinstance(body, dict) else {}
        state, key = str(values.get("state") or ""), str(values.get("key") or "")  # no key means "cancel"
        client = waiting(e, state)
        if client is None:
            return failure(e, "../../")
        data = {"state": state, "code": ""}
        if not e.app.limiter.allow(("oauth2-confirm", state), 3, 180):
            data["error"] = "Too many attempts, please try again later."
        elif not key:
            data["error"] = "Cancelled authentication."
        else:
            data = client.pending_oauth2.get(key) or data | {"error": "Missing or invalid OAuth2 client data."}
        return finish(e, client, data, "../../")


def _confirm_page(state: str, key: str, started: str, finished: str) -> str:
    q = html.escape
    if started == finished:  # an unknown proxy's address, which says nothing
        reason = """<p>Did you just start this login yourself, on this device?</p>
<p><strong>If you came here through a link that someone sent you, cancel.</strong> Otherwise they could log in as you.</p>"""
    else:
        reason = f"""<p>The login was started from <strong>{q(started)}</strong> and finished from <strong>{q(finished)}</strong>.</p>
<p>This happens when a device changes networks. <strong>If you don't recognize these addresses, cancel.</strong></p>"""
    return f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Confirm authentication</title></head>
<body style="font-family: system-ui, sans-serif; max-width: 32rem; margin: 3rem auto; padding: 0 1rem; text-align: center">
<h1>Confirm authentication</h1>
{reason}
<form action="oauth2-redirect/confirm" method="POST">
<input type="hidden" name="state" value="{q(state)}">
<p><button type="submit" name="key" value="{q(key)}">Confirm authentication</button></p>
<p><button type="submit">Cancel authentication</button></p>
</form>
</body>
</html>
"""
