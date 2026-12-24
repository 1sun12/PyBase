"""The emails sent to auth records (``mails/record.go``)."""

from __future__ import annotations

import html
import logging
import re
from typing import Any

from pybase.core.events import MailerRecordEvent
from pybase.core.fields import to_string
from pybase.core.record import Record
from pybase.core.tokens import new_token
from pybase.tools.mailer import Message

__all__ = ["send_auth_alert", "send_backup_failed", "send_email_change", "send_otp", "send_password_reset", "send_verification"]

log = logging.getLogger("pybase.mails")

_PLACEHOLDER = re.compile(r"\{[A-Z_]+(?::\w+)?\}")
_LAYOUT = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body { margin: 0; padding: 20px 30px; color: #16161a; background: #fff; font: 14px/20px sans-serif; }
p { margin: 10px 0; }
a { color: inherit; }
.btn { display: inline-block; min-width: 150px; padding: 0 20px; margin: 5px 0; border-radius: 6px; line-height: 40px;
  text-align: center; text-decoration: none !important; font-weight: bold; color: #fff !important; background: #16161a !important; }
</style>
</head>
<body>
%s
</body>
</html>
"""


def _resolve(app: Any, rec: Record, template: dict[str, str], values: dict[str, str]) -> tuple[str, str]:
    """The subject and HTML body. Record values are escaped in the HTML, and never expanded a second time."""
    meta = app.settings["meta"]
    values = {"APP_NAME": meta["appName"], "APP_URL": meta["appURL"], **values}
    visible = {f["name"] for f in rec.collection["fields"] if not f.get("hidden")}

    def fill(text: str, escape: Any) -> str:
        def one(m: re.Match[str]) -> str:
            key = m[0][1:-1]
            if key in values:
                return values[key]
            kind, _, name = key.partition(":")
            return escape(to_string(rec.get(name))) if kind == "RECORD" and name in visible else m[0]

        return _PLACEHOLDER.sub(one, text)

    return fill(template["subject"], str), _LAYOUT % fill(template["body"], html.escape)


def _send(app: Any, hook: str, rec: Record, to: str, template: dict[str, str], values: dict[str, str], meta: dict[str, Any]) -> str:
    """Returns the address it was sent to, which a hook may have changed."""
    subject, body = _resolve(app, rec, template, values)
    event = MailerRecordEvent(app, rec, Message(to=[to], subject=subject, html=body), meta)
    app.hooks[hook].trigger(event, lambda e: app.send_mail(e.message))
    return event.message.to[0] if event.message.to else ""


def send_verification(app: Any, rec: Record) -> None:
    token = new_token(rec, "verification", email=rec.get("email"))
    options = rec.collection["options"]
    _send(app, "mailer_record_verification_send", rec, rec.get("email"), options["verificationTemplate"], {"TOKEN": token}, {"token": token})


def send_password_reset(app: Any, rec: Record) -> None:
    token = new_token(rec, "passwordReset", email=rec.get("email"))
    options = rec.collection["options"]
    _send(app, "mailer_record_password_reset_send", rec, rec.get("email"), options["resetPasswordTemplate"], {"TOKEN": token}, {"token": token})


def send_email_change(app: Any, rec: Record, new_email: str) -> None:
    """Sent to the new address, to prove that its owner asked for it."""
    token = new_token(rec, "emailChange", email=rec.get("email"), newEmail=new_email)
    meta = {"token": token, "newEmail": new_email}
    _send(app, "mailer_record_email_change_send", rec, new_email, rec.collection["options"]["confirmEmailChangeTemplate"], {"TOKEN": token}, meta)


def send_auth_alert(app: Any, rec: Record, info: str) -> None:
    template = rec.collection["options"]["authAlert"]["emailTemplate"]
    _send(app, "mailer_record_auth_alert_send", rec, rec.get("email"), template, {"ALERT_INFO": html.escape(info)}, {"info": info})


def send_otp(app: Any, rec: Record, otp_id: str, code: str) -> None:
    """Send a one-time code, and note where it went. A code that can't be sent is deleted."""
    template = rec.collection["options"]["otp"]["emailTemplate"]
    try:
        to = _send(app, "mailer_record_otp_send", rec, rec.get("email"), template, {"OTP": code, "OTP_ID": otp_id}, {"otpId": otp_id, "password": code})
    except Exception:
        with app.db.write() as tx:
            tx.execute("DELETE FROM `_otps` WHERE `id` = ?", (otp_id,))
        raise
    if to:
        with app.db.write() as tx:
            tx.execute("UPDATE `_otps` SET `sentTo` = ? WHERE `id` = ? AND `sentTo` = ''", (to, otp_id))


def send_backup_failed(app: Any, reason: str) -> None:
    """Tell every superuser that a scheduled backup failed. One that can't be reached doesn't stop the others."""
    name = app.settings["meta"]["appName"]
    body = f"<p>Hello,</p><p>The scheduled backup of {html.escape(name)} failed:</p><p>{html.escape(reason)}</p><p>No old backup was deleted.</p>"
    for superuser in app.records("_superusers").all():
        try:
            app.send_mail(Message(to=[superuser.get("email")], subject=f"{name}: the scheduled backup failed", html=_LAYOUT % body))
        except Exception:  # noqa: BLE001 - also what a mailer hook raises
            log.warning("failed to send the email about the scheduled backup", exc_info=True)
