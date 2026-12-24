"""One-time codes by email, and impersonation (``apis/record_auth_{otp_request,with_otp,impersonate}.go``)."""

from __future__ import annotations

from typing import Any

import bcrypt
from starlette.responses import Response

from pybase.apis.errors import ApiError, bad_request, forbidden, not_found
from pybase.apis.middlewares import require_superuser
from pybase.apis.rate_limit import _client_key, client_may_mail, mail_owner
from pybase.apis.record_auth import auth_collection, auth_response, known_device
from pybase.apis.record_crud import run_request_hook
from pybase.apis.record_email import check, check_email, form
from pybase.apis.router import RequestEvent, Router, bind_body, log_account
from pybase.core import mails, records
from pybase.core.events import RecordOTPRequestEvent
from pybase.core.otps import create_otp, new_code, recent_otps
from pybase.core.record import random_from_pattern
from pybase.core.tokens import new_auth_token
from pybase.tools.security import random_string
from pybase.tools.validation import length, required

__all__ = ["bind_record_otp_api"]

ATTEMPTS = 5  # wrong guesses per code; the code is worthless after that
MAX_ACTIVE = 10
MAILS_PER_HOUR = 20  # per account from unknown devices, so issuing fresh codes can't flood someone's inbox
MAILS_PER_ADDRESS = 5  # per account and client IP an hour, so one stranger can't use up the owner's codes
_INVALID = "Invalid or expired OTP"


def _fake_id(app: Any) -> str:
    """An id made like a real code's, so the answer doesn't show whether the account exists or got a mail."""
    id_field = next(f for f in app.find_collection("_otps")["fields"] if f["name"] == "id")
    return random_from_pattern(id_field["autogeneratePattern"])


def _spend_time() -> None:
    """Take as long as hashing or checking a code."""
    bcrypt.hashpw(b"x", bcrypt.gensalt(8))


def _refused() -> ApiError:
    """The answer for a code that isn't checked at all."""
    _spend_time()
    return bad_request(_INVALID)


def bind_record_otp_api(router: Router) -> None:
    base = "/api/collections/{collection}"

    @router.post(base + "/request-otp")
    def request_otp(e: RequestEvent) -> Response:
        col = auth_collection(e)
        if not col["options"]["otp"].get("enabled"):
            raise forbidden("The collection is not configured to allow OTP authentication.")
        (email,) = form(e, "email")
        check({"email": lambda: check_email(email)})
        rec = records.find_by_unique_field(e.app, col, "email", email)
        event = RecordOTPRequestEvent(e, col, rec, password=new_code(col))

        def respond(ev: RecordOTPRequestEvent) -> None:
            if ev.record is None or not may_send(ev.record):
                # an unknown email and a real one past a limit answer alike, and take as long as storing a code
                _spend_time()
                ev.response = e.json(200, {"otpId": _fake_id(e.app)})
                return
            otp, code = create_otp(e.app, ev.record, ev.password), ev.password
            e.app.send_in_background("OTP", ev.record, lambda app, r: mails.send_otp(app, r, otp.id, code))
            ev.response = e.json(200, {"otpId": otp.id})

        def may_send(rec: Any) -> bool:
            active = recent_otps(e.app, rec)
            # a code whose guesses are used up no longer counts: anyone can burn one with wrong guesses
            newest_works = bool(active) and not e.app.limiter.spent(("otp", active[0]), ATTEMPTS, 86400)
            return not (
                (len(active) >= MAX_ACTIVE and newest_works)
                or not e.app.limiter.allow(("otp-mail-ip", _client_key(e.ip), mail_owner(rec)), MAILS_PER_ADDRESS, 3600)
                or not (known_device(e, rec) or e.app.limiter.allow(("otp-mail", mail_owner(rec)), MAILS_PER_HOUR, 3600))
                or not client_may_mail(e, rec, "otp")
            )

        return run_request_hook(e.app.hooks.record_request_otp_request, event, respond)

    @router.post(base + "/auth-with-otp")
    def auth_with_otp(e: RequestEvent) -> Response:
        col = auth_collection(e)
        if not col["options"]["otp"].get("enabled"):
            raise forbidden("The collection is not configured to allow OTP authentication.")
        otp_id, password = form(e, "otpId", "password")
        check({
            "otpId": lambda: (required(otp_id), length(otp_id, 1, 255)),
            "password": lambda: (required(password), length(password, 1, 71)),
        })  # fmt: skip
        e.info_context, e.body_data = "otp", bind_body(e, "")
        # every failure has the same answer and takes as long as checking a code: request-otp makes up an id
        # for an unknown email, and nobody may find out here that no code belongs to it
        try:
            otp = records.find_by_id(e.app, "_otps", otp_id)
            rec = records.find_by_id(e.app, col, otp.get("recordRef"))
        except LookupError:
            raise _refused() from None
        log_account(e, rec)
        if otp.get("collectionRef") != col["id"] or otp.id not in recent_otps(e.app, rec):
            raise _refused()
        # counted per code and not per address, so guessing from many places doesn't help
        if not e.app.limiter.allow(("otp", otp.id), ATTEMPTS, 86400):
            raise _refused()
        if not otp.validate_password(password):
            raise bad_request(_INVALID)

        def respond(ev: RecordOTPRequestEvent) -> None:
            with e.app.db.write() as tx:
                if tx.execute("DELETE FROM `_otps` WHERE `id` = ?", (otp.id,)).rowcount != 1:
                    raise bad_request(_INVALID)  # used by another request at the same moment
                if not ev.record.get("verified") and otp.get("sentTo") and otp.get("sentTo") == ev.record.get("email"):
                    ev.record.set("verified", True)  # the code proves who owns the address
                    if not col["options"]["mfa"].get("enabled"):
                        # whoever signed up first may not be the owner, so their password must not survive
                        ev.record.set("password", random_string(50))
                    e.app.save(ev.record)
            ev.response = auth_response(e, ev.record, auth_method="otp")

        return run_request_hook(e.app.hooks.record_auth_with_otp_request, RecordOTPRequestEvent(e, col, rec, otp=otp), respond)

    @router.post(base + "/impersonate/{id}")
    def impersonate(e: RequestEvent) -> Response:
        require_superuser(e)
        col = auth_collection(e)
        try:
            rec = records.find_by_id(e.app, col, e.request.path_params["id"])
        except LookupError:
            raise not_found() from None
        body: Any = bind_body(e, "An error occurred while loading the submitted data.")
        seconds = body.get("duration") or 0 if isinstance(body, dict) else None
        if not isinstance(seconds, int) or isinstance(seconds, bool):
            raise bad_request("An error occurred while loading the submitted data.")
        if not 0 <= seconds <= 94670856:  # about 3 years, like the collection's own tokens
            raise bad_request("An error occurred while validating the submitted data.")
        return auth_response(e, rec, new_auth_token(rec, refreshable=False, seconds=seconds))
