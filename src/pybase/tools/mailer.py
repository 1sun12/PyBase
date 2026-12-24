"""Sending email over SMTP (``tools/mailer``)."""

from __future__ import annotations

import io
import re
import smtplib
import ssl
from dataclasses import dataclass, field
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate
from html.parser import HTMLParser
from typing import Any

from pybase.tools.filesystem import detect_type
from pybase.tools.security import random_string

__all__ = ["MailError", "Message", "html_to_text", "send_smtp"]

TIMEOUT = 20  # seconds, for each step of the SMTP conversation


class MailError(Exception):
    """The email couldn't be sent."""


@dataclass
class Message:
    """One email. ``text`` is made from ``html`` when it's empty."""

    to: list[str]
    subject: str
    html: str
    text: str = ""
    sender: str = ""
    sender_name: str = ""
    cc: list[str] = field(default_factory=list)
    bcc: list[str] = field(default_factory=list)
    headers: dict[str, str] = field(default_factory=dict)
    attachments: dict[str, bytes] = field(default_factory=dict)

    def build(self) -> EmailMessage:
        msg = EmailMessage()
        # one line only: record values may end up in these, and a line break would start a new header
        msg["Subject"] = " ".join(self.subject.split())
        msg["From"] = Address(" ".join(self.sender_name.split()), addr_spec=self.sender)
        msg["To"] = [Address(addr_spec=a) for a in self.to]
        if self.cc:
            msg["Cc"] = [Address(addr_spec=a) for a in self.cc]
        msg["Date"] = formatdate()
        for k, v in self.headers.items():
            msg[k] = v
        if "Message-ID" not in msg:
            msg["Message-ID"] = f"<{random_string(20)}@{self.sender.rpartition('@')[2]}>"
        msg.set_content(self.text or html_to_text(self.html))
        if self.html:  # no empty HTML part for text-only mail
            msg.add_alternative(self.html, subtype="html")
        for name, content in self.attachments.items():
            main, _, sub = detect_type(io.BytesIO(content), name).partition("/")
            msg.add_attachment(content, maintype=main, subtype=sub, filename=name)
        return msg


def send_smtp(config: dict[str, Any], message: Message) -> None:
    """Send through the ``smtp`` settings. Raises ``MailError``."""
    try:
        msg = message.build()
        host, port, local = config["host"], config["port"], config["localName"] or "localhost"
        context = ssl.create_default_context()
        if config["tls"]:
            client: smtplib.SMTP = smtplib.SMTP_SSL(host, port, local, timeout=TIMEOUT, context=context)
        else:
            client = smtplib.SMTP(host, port, local, timeout=TIMEOUT)
        with client:
            client.ehlo()
            secure = config["tls"]
            if not secure and client.has_extn("starttls"):
                client.starttls(context=context)
                client.ehlo()
                secure = True
            if not secure and config.get("requireTLS"):
                raise MailError("the mail server offers no encryption, and smtp.requireTLS doesn't allow to send without it")
            if config["username"] or config["password"]:
                if not secure and host not in ("localhost", "127.0.0.1", "::1"):
                    raise MailError("refusing to send the SMTP password over an unencrypted connection")
                client.user, client.password = config["username"], config["password"]
                login = config["authMethod"] == "LOGIN"
                client.auth("LOGIN" if login else "PLAIN", client.auth_login if login else client.auth_plain)
            client.send_message(msg, message.sender, [*message.to, *message.cc, *message.bcc])
    except MailError:
        raise
    except Exception as err:  # noqa: BLE001 - bad addresses, network and server errors alike
        raise MailError(f"failed to send the email: {err}") from err


_SKIP = {"style", "script", "iframe", "applet", "object", "svg", "button", "form", "textarea", "select", "option", "template", "title"}
_INLINE = {"a", "span", "small", "strike", "strong", "sub", "sup", "em", "b", "u", "i", "img", "input"}


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.out: list[str] = []
        self.skip = 0
        self.href: str | None = None

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in _SKIP:
            self.skip += 1
        elif tag == "a":
            self.href = dict(attrs).get("href") or ""
            self.out.append("[")
        elif tag not in _INLINE:
            self.out.append("\n- " if tag == "li" else "\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag == "a" and self.href is not None:
            self.out.append(f"]({self.href})" if self.href else "]")
            self.href = None
        elif tag not in _INLINE:
            self.out.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.out.append(re.sub(r"\s+", " ", data))


def html_to_text(html: str) -> str:
    """A readable plain text version. Links become ``[label](url)``."""
    parser = _Text()
    parser.feed(html)
    parser.close()
    return re.sub(r" *\n\s*", "\n", "".join(parser.out)).strip()
