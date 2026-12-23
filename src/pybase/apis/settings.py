"""``/api/settings``, superusers only (``apis/settings.go``)."""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlsplit

from starlette.responses import Response

from pybase.apis.errors import bad_request
from pybase.apis.middlewares import require_superuser
from pybase.apis.rate_limit import ip_in_list
from pybase.apis.record_email import check_email, form
from pybase.apis.router import RequestEvent, Router, bind_body
from pybase.core import settings as S
from pybase.core import collection as C
from pybase.core import mails
from pybase.core.collection import BindError
from pybase.core.record import Record
from pybase.core.webhooks import WebhookError
from pybase.tools.mailer import MailError
from pybase.tools.types import datetime_now
from pybase.tools.validation import ValidationError, ValidationErrors, collect, length, required

__all__ = ["bind_settings_api"]

log = logging.getLogger("pybase.settings")

_TEST_EMAILS = {
    "verification": mails.send_verification,
    "password-reset": mails.send_password_reset,
    "email-change": lambda app, rec: mails.send_email_change(app, rec, rec.get("email")),
    "otp": lambda app, rec: mails.send_otp(app, rec, "_PB_TEST_OTP_ID_", "123456"),
    "login-alert": lambda app, rec: mails.send_auth_alert(app, rec, f"{datetime_now()} - TEST_IP TEST_USER_AGENT"),
}


def _log_webhooks(e: RequestEvent, old: list[dict[str, Any]], new: list[dict[str, Any]]) -> None:
    """Say who changed where the data goes. Only the host is logged, because a path can hold a password of the receiver."""
    before, after = {w["id"]: w for w in old}, {w["id"]: w for w in new}
    for webhook_id, webhook in (before | after).items():
        if before.get(webhook_id) != after.get(webhook_id):
            action = "added" if webhook_id not in before else "changed" if webhook_id in after else "deleted"
            host = urlsplit(webhook["url"]).netloc
            log.info("superuser %s %s the webhook %s (%r) to %s", e.auth.id, action, webhook_id, webhook["name"], host)


def _check_own_ip(e: RequestEvent, new: dict[str, Any]) -> None:
    """Refuse settings that would lock out whoever sends them. A changed ``trustedProxy`` can do that too."""
    ip = e.ip_with(new["trustedProxy"])
    if new["superuserIPs"] and not ip_in_list(ip, new["superuserIPs"]):
        message = "You would lock yourself out, because your own address {{.ip}} isn't in the list."
        raise ValidationErrors({"superuserIPs": ValidationError("validation_own_ip_missing", message, {"ip": ip})})


def bind_settings_api(router: Router) -> None:
    @router.get("/api/settings")
    def view(e: RequestEvent) -> Response:
        require_superuser(e)
        return e.json(200, S.to_json(e.app.settings))

    @router.patch("/api/settings")
    def update(e: RequestEvent) -> Response:
        require_superuser(e)
        message = "An error occurred while loading the submitted data."
        body = bind_body(e, message)
        if not isinstance(body, dict):
            raise bad_request(message)
        try:
            with e.app.db.write():  # so that a refusal undoes the change
                old, new = e.app.save_settings(body)
                _check_own_ip(e, new)
        except BindError:
            raise bad_request(message) from None
        except ValidationErrors as err:
            raise bad_request("An error occurred while saving the new settings.", err) from None
        _log_webhooks(e, old["webhooks"], new["webhooks"])
        return e.json(200, S.to_json(new, old))

    @router.post("/api/settings/test/webhook")
    def test_webhook(e: RequestEvent) -> Response:
        require_superuser(e)
        (webhook_id,) = form(e, "id")
        try:
            return e.json(200, {"status": e.app.webhooks.send_test(webhook_id)})
        except LookupError:
            error = ValidationError("validation_invalid_webhook", "There is no webhook with this id.")
            raise bad_request("Failed to send the test webhook.", ValidationErrors({"id": error})) from None
        except WebhookError as err:
            raise bad_request(f"Failed to send the test webhook: {err}") from None

    @router.post("/api/settings/test/email")
    def test_email(e: RequestEvent) -> Response:
        require_superuser(e)
        email, template, name = form(e, "email", "template", "collection")
        col = C.find(e.app.db.reader(), name or "_superusers")

        def check_template() -> None:
            required(template)
            if template not in _TEST_EMAILS:
                raise ValidationError("validation_in_invalid", "must be a valid value")

        def check_collection() -> None:
            length(name, 1, 255)
            if col is None or col["type"] != "auth":
                raise ValidationError("validation_invalid_auth_collection", "Must be a valid auth collection id or name.")

        errs = collect({"email": lambda: check_email(email), "template": check_template, "collection": check_collection})
        if errs:
            raise bad_request("Failed to send the test email.", errs)
        rec = Record(col)  # pyright: ignore[reportArgumentType]
        for f in col["fields"]:  # pyright: ignore[reportOptionalSubscript]
            if not f.get("hidden"):
                rec.set(f["name"], f"__pb_test_{f['name']}__")
        rec.refresh_token_key()
        rec.set("email", email)
        try:
            _TEST_EMAILS[template](e.app, rec)
        except MailError as err:
            raise bad_request(f"Failed to send the test email. Raw error: \n{err}") from None
        return e.no_content()
