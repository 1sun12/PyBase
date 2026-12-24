"""Email verification, password reset and email change (``apis/record_auth_{verification,password_reset,email_change}_*.go``).

The ``request-*`` routes answer 204 whether or not the account exists, and the email is sent in the background.
"""

from __future__ import annotations

from typing import Any

from starlette.responses import Response

from pybase.apis.errors import ApiError, bad_request
from pybase.apis.rate_limit import _client_key
from pybase.apis.record_auth import auth_collection, require_same_collection
from pybase.apis.record_crud import run_request_hook
from pybase.apis.router import RequestEvent, Router, bind_body
from pybase.core import mails, records
from pybase.core.events import RecordEmailChangeRequestEvent, RecordRequestEvent
from pybase.core.fields import _EMAIL
from pybase.core.record import Record
from pybase.core.tokens import find_auth_record_by_token
from pybase.tools.mailer import MailError
from pybase.tools.security import parse_unverified_jwt, random_string
from pybase.tools.validation import ValidationError, ValidationErrors, collect, length, required

__all__ = ["bind_record_email_api"]

RESEND_SECONDS = 120
EMAIL_CHANGES_PER_HOUR = 5  # for one account, and for one new address
EMAIL_CHANGES_PER_CLIENT = 20  # an hour, for one IP address
_SUPERUSERS = "_superusers"


def form(e: RequestEvent, *names: str) -> list[str]:
    """The named string values of the body."""
    message = "An error occurred while loading the submitted data."
    body = bind_body(e, message)
    if not isinstance(body, dict) or not all(isinstance(body.get(n, ""), (str, int, float, type(None))) for n in names):
        raise bad_request(message)
    return ["" if body.get(n) is None else str(body.get(n, "")) for n in names]


def check(rules: dict[str, Any]) -> None:
    errs = collect(rules)
    if errs:
        raise bad_request("An error occurred while validating the submitted data.", errs)


def check_email(value: str) -> None:
    required(value)
    length(value, 1, 255)
    if not _EMAIL.match(value):
        raise ValidationError("validation_is_email", "must be a valid email address")


def _mailbox(email: str) -> str:
    """Who gets the mail for ``email``. Many services ignore the case, what follows a "+", and dots."""
    name, _, domain = email.lower().rpartition("@")
    return f"{name.partition('+')[0].replace('.', '')}@{domain}"


def _claim(token: str, name: str) -> str:
    """A string claim of a token that isn't verified yet."""
    try:
        value = parse_unverified_jwt(token).get(name)
    except Exception:  # noqa: BLE001 - not a token at all
        return ""
    return value if isinstance(value, str) else ""


def _owner(app: Any, col: dict[str, Any], token: str, kind: str) -> Record:
    """The record a valid ``kind`` token of this collection belongs to."""
    rec = find_auth_record_by_token(app, token, kind)
    if rec is None:
        raise ValidationError("validation_invalid_token", "Invalid or expired token.")
    if rec.collection["id"] != col["id"]:
        raise ValidationError("validation_token_collection_mismatch", "The provided token is for different auth collection.")
    return rec


def _save(app: Any, rec: Record, message: str) -> None:
    try:
        app.save(rec)
    except ApiError:
        raise
    except ValidationErrors as err:
        raise bad_request(message, err) from None
    except Exception as err:
        raise bad_request(message) from err


def bind_record_email_api(router: Router) -> None:
    base = "/api/collections/{collection}"

    @router.post(base + "/request-password-reset")
    def request_password_reset(e: RequestEvent) -> Response:
        col = auth_collection(e)
        if not col["options"]["passwordAuth"].get("enabled"):
            raise bad_request("The collection is not configured to allow password authentication.")
        (email,) = form(e, "email")
        check({"email": lambda: check_email(email)})
        rec = records.find_by_unique_field(e.app, col, "email", email)
        if rec is None or e.app.recently_sent("passwordReset", rec):
            return e.no_content()

        def respond(ev: RecordRequestEvent) -> None:
            e.app.send_in_background("passwordReset", ev.record, mails.send_password_reset, RESEND_SECONDS)
            ev.response = e.no_content()

        return run_request_hook(e.app.hooks.record_request_password_reset_request, RecordRequestEvent(e, col, rec), respond)

    @router.post(base + "/confirm-password-reset")
    def confirm_password_reset(e: RequestEvent) -> Response:
        col = auth_collection(e)
        token, password, confirm = form(e, "token", "password", "passwordConfirm")
        shortest = next((f.get("min") for f in col["fields"] if f["name"] == "password"), 0) or 1
        found: list[Record] = []

        def check_confirm() -> None:
            required(confirm)
            if confirm != password:
                raise ValidationError("validation_values_mismatch", "Values don't match.")

        check({
            "token": lambda: (required(token), found.append(_owner(e.app, col, token, "passwordReset"))),
            "password": lambda: (required(password), length(password, shortest, 255)),
            "passwordConfirm": check_confirm,
        })  # fmt: skip

        def respond(ev: RecordRequestEvent) -> None:
            ev.record.set("password", password)
            if ev.record.get("email") == _claim(token, "email"):
                ev.record.set("verified", True)  # opening the link proves who owns the address
            _save(e.app, ev.record, "Failed to set new password.")
            e.app.forget_sent("passwordReset", ev.record)
            ev.response = e.no_content()

        return run_request_hook(e.app.hooks.record_confirm_password_reset_request, RecordRequestEvent(e, col, found[0]), respond)

    @router.post(base + "/request-verification")
    def request_verification(e: RequestEvent) -> Response:
        col = auth_collection(e)
        if col["name"] == _SUPERUSERS:
            raise bad_request("All superusers are verified by default.")
        (email,) = form(e, "email")
        check({"email": lambda: check_email(email)})
        rec = records.find_by_unique_field(e.app, col, "email", email)
        if rec is None or rec.get("verified") or e.app.recently_sent("verification", rec):
            return e.no_content()

        def respond(ev: RecordRequestEvent) -> None:
            e.app.send_in_background("verification", ev.record, mails.send_verification, RESEND_SECONDS)
            ev.response = e.no_content()

        return run_request_hook(e.app.hooks.record_request_verification_request, RecordRequestEvent(e, col, rec), respond)

    @router.post(base + "/confirm-verification")
    def confirm_verification(e: RequestEvent) -> Response:
        col = auth_collection(e)
        if col["name"] == _SUPERUSERS:
            raise bad_request("All superusers are verified by default.")
        (token,) = form(e, "token")
        found: list[Record] = []

        def check_token() -> None:
            required(token)
            email = _claim(token, "email")
            if not email:
                raise ValidationError("validation_invalid_token_claims", "Missing email token claim.")
            rec = _owner(e.app, col, token, "verification")
            if rec.get("email") != email:
                raise ValidationError("validation_token_email_mismatch", "The record email doesn't match with the requested token claims.")
            found.append(rec)

        check({"token": check_token})

        def respond(ev: RecordRequestEvent) -> None:
            if not ev.record.get("verified"):
                ev.record.set("verified", True)
                if not col["options"]["passwordAuth"].get("enabled"):
                    # whoever signed up first may not be the owner, so their password must not survive
                    ev.record.set("password", random_string(50))
                _save(e.app, ev.record, "An error occurred while saving the verified state.")
            e.app.forget_sent("verification", ev.record)
            ev.response = e.no_content()

        return run_request_hook(e.app.hooks.record_confirm_verification_request, RecordRequestEvent(e, col, found[0]), respond)

    @router.post(base + "/request-email-change")
    def request_email_change(e: RequestEvent) -> Response:
        col = auth_collection(e)
        require_same_collection(e, col)
        if col["name"] == _SUPERUSERS:
            raise bad_request("All superusers can change their emails directly.")
        (new_email,) = form(e, "newEmail")

        def check_new() -> None:
            check_email(new_email)
            if new_email == e.auth.get("email"):
                raise ValidationError("validation_not_in_invalid", "must not be in list")
            other = records.find_by_unique_field(e.app, col, "email", new_email)
            if other is not None and other.id != e.auth.id:
                raise ValidationError("validation_invalid_new_email", "Invalid new email address.")

        check({"newEmail": check_new})
        # always on: this sends mail to an address the caller picks, so it must not be usable for spam
        limits = [
            (("emailChange", col["id"], e.auth.id), EMAIL_CHANGES_PER_HOUR),
            (("emailChange-ip", _client_key(e.ip)), EMAIL_CHANGES_PER_CLIENT),
            (("emailChange-to", _mailbox(new_email)), EMAIL_CHANGES_PER_HOUR),  # last: a refused request doesn't count for the address
        ]
        if not all(e.app.limiter.allow(key, limit, 3600) for key, limit in limits):
            raise ApiError(429)

        def respond(ev: RecordEmailChangeRequestEvent) -> None:
            try:
                mails.send_email_change(e.app, ev.record, ev.new_email)
            except MailError as err:
                raise bad_request("Failed to request email change.") from err
            ev.response = e.no_content()

        event = RecordEmailChangeRequestEvent(e, col, e.auth, new_email)
        return run_request_hook(e.app.hooks.record_request_email_change_request, event, respond)

    @router.post(base + "/confirm-email-change")
    def confirm_email_change(e: RequestEvent) -> Response:
        col = auth_collection(e)
        if col["name"] == _SUPERUSERS:
            raise bad_request("All superusers can change their emails directly.")
        token, password = form(e, "token", "password")
        new_email = _claim(token, "newEmail")
        found: list[Record] = []

        def check_token() -> None:
            required(token)
            if not new_email:
                raise ValidationError("validation_invalid_token_payload", "Invalid token payload - newEmail must be set.")
            rec = _owner(e.app, col, token, "emailChange")
            if records.find_by_unique_field(e.app, col, "email", new_email) is not None:
                raise ValidationError("validation_invalid_token_email", "The new email address is invalid.")
            found.append(rec)

        def check_password() -> None:
            required(password)
            length(password, 1, 100)
            if not found or not found[0].validate_password(password):
                raise ValidationError("validation_invalid_password", "Missing or invalid auth record password.")

        check({"token": check_token, "password": check_password})

        def respond(ev: RecordEmailChangeRequestEvent) -> None:
            ev.record.set("email", ev.new_email)
            ev.record.set("verified", True)
            _save(e.app, ev.record, "Failed to confirm email change.")
            ev.response = e.no_content()

        event = RecordEmailChangeRequestEvent(e, col, found[0], new_email)
        return run_request_hook(e.app.hooks.record_confirm_email_change_request, event, respond)
