"""Record auth routes (``apis/record_auth*.go``): password login, token refresh and auth methods."""

from __future__ import annotations

import dataclasses
from typing import Any

import bcrypt
from starlette.responses import Response

from pybase.apis.errors import bad_request, forbidden, not_found
from pybase.apis.middlewares import require_auth, token_from_request
from pybase.apis.record_helpers import auth_export, enrich, request_info
from pybase.apis.router import RequestEvent, Router, parse_json_body
from pybase.core import collection as C
from pybase.core import records
from pybase.core.events import RecordAuthRequestEvent, RecordAuthWithPasswordRequestEvent, RecordRequestEvent
from pybase.core.fields import _EMAIL
from pybase.core.record import Record
from pybase.core.record_field_resolver import can_access_record
from pybase.core.tokens import new_auth_token
from pybase.tools.dbutils import find_single_column_unique_index
from pybase.tools.dbx import Expr
from pybase.tools.security import parse_unverified_jwt
from pybase.tools.validation import ValidationError, collect, length, required

__all__ = ["auth_response", "bind_record_auth_api"]


def _auth_collection(e: RequestEvent) -> dict[str, Any]:
    col = C.find(e.app.db.reader(), e.request.path_params["collection"])
    if col is None or col["type"] != "auth":
        raise not_found("Missing or invalid auth collection context.")
    return col


def _run(hook: Any, event: Any, respond: Any) -> Response:
    event.response = None
    result = hook.trigger(event, respond)
    return event.response or result or Response(status_code=204)


def auth_response(e: RequestEvent, rec: Record, token: str | None = None, auth_method: str = "") -> Response:
    """``RecordAuthResponse``: check the auth rule, fire ``record_auth_request``, return ``{token, record}``.

    shortcut: no MFA, auth alerts, superuser IP list or ``meta``; add them with OTP/MFA/OAuth2.
    """
    col = rec.collection
    info = request_info(e)
    if not can_access_record(e.app.db.conn(), col, rec.id, info, col["options"].get("authRule")):
        raise forbidden("The request doesn't satisfy the collection requirements to authenticate.")
    event = RecordAuthRequestEvent(e, col, rec, token or new_auth_token(rec), auth_method)

    def respond(ev: RecordAuthRequestEvent) -> None:
        own = dataclasses.replace(info, auth=auth_export(ev.record))  # enrich as the record itself
        enrich(e, [ev.record], own)
        ev.record.ignore_email_visibility = True
        ev.response = e.json(200, {"record": ev.record.public_export(), "token": ev.token})

    return _run(e.app.hooks.record_auth_request, event, respond)


def _find_by_identity(app: Any, col: dict[str, Any], field: str, value: str) -> Record | None:
    if field not in col["options"]["passwordAuth"].get("identityFields", []):
        return None
    index = find_single_column_unique_index(col["indexes"], field)
    if index is None:
        return None
    nocase = index.columns[0].collate.lower() == "nocase"
    q = records.record_query(col)
    q.and_where(Expr(f"[[{field}]] = {{:identity}}" + (" COLLATE NOCASE" if nocase else ""), {"identity": value}))
    q.limit = 1
    found = records.find_many(app, col, q)
    return found[0] if found else None


def _dummy_password_check(app: Any, col: dict[str, Any]) -> None:
    """Spend a bcrypt check when no record matched, so timing doesn't reveal which identities exist."""
    row = app.db.conn().execute(f"SELECT `password` FROM `{col['name']}` LIMIT 1").fetchone()
    if row and row[0]:
        try:
            bcrypt.checkpw(b"", row[0].encode())
        except ValueError:
            pass


def bind_record_auth_api(router: Router) -> None:
    base = "/api/collections/{collection}"

    @router.get(base + "/auth-methods")
    def auth_methods(e: RequestEvent) -> Response:
        col = _auth_collection(e)
        opts = col["options"]
        pw = opts.get("passwordAuth") or {}
        fields = list(pw.get("identityFields") or []) if pw.get("enabled") else []
        mfa, otp = opts.get("mfa") or {}, opts.get("otp") or {}
        # shortcut: OAuth2 is always reported disabled; providers arrive with OAuth2 support
        return e.json(200, {
            "password": {"enabled": bool(pw.get("enabled")), "identityFields": fields},
            "oauth2": {"enabled": False, "providers": []},
            "mfa": {"enabled": bool(mfa.get("enabled")), "duration": mfa.get("duration", 0) if mfa.get("enabled") else 0},
            "otp": {"enabled": bool(otp.get("enabled")), "duration": otp.get("duration", 0) if otp.get("enabled") else 0},
            "authProviders": [],
            "usernamePassword": bool(pw.get("enabled")) and "username" in fields,
            "emailPassword": bool(pw.get("enabled")) and "email" in fields,
        })  # fmt: skip

    @router.post(base + "/auth-with-password")
    def auth_with_password(e: RequestEvent) -> Response:
        col = _auth_collection(e)
        pw = col["options"].get("passwordAuth") or {}
        if not pw.get("enabled"):
            raise forbidden("The collection is not configured to allow password authentication.")
        body = parse_json_body(e, "An error occurred while loading the submitted data.")
        if not isinstance(body, dict):
            raise bad_request("An error occurred while loading the submitted data.")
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
            if ev.record is None or not ev.record.validate_password(ev.password):
                if ev.record is None:
                    _dummy_password_check(e.app, col)
                raise bad_request("Failed to authenticate.")
            ev.response = auth_response(e, ev.record, auth_method="password")
            return ev.response

        return _run(e.app.hooks.record_auth_with_password_request, event, respond)

    @router.post(base + "/auth-refresh")
    def auth_refresh(e: RequestEvent) -> Response:
        require_auth(e)  # RequireSameCollectionContextAuth
        col = C.find(e.app.db.reader(), e.request.path_params["collection"])
        if col is None or col["id"] != e.auth.collection["id"]:
            raise forbidden(f"The request requires auth record from {e.auth.collection['name']} collection.")

        def respond(ev: RecordRequestEvent) -> Response:
            token = token_from_request(e)
            if parse_unverified_jwt(token).get("refreshable") is True:
                token = new_auth_token(ev.record)
            ev.response = auth_response(e, ev.record, token)
            return ev.response

        return _run(e.app.hooks.record_auth_refresh_request, RecordRequestEvent(e, col, e.auth), respond)
