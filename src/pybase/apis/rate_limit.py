"""Rate limits from the ``rateLimits`` settings (``apis/middlewares_rate_limit.go``).

Counters are in memory, per client IP and rule, in fixed windows. Superusers and excluded IPs aren't limited.
"""

from __future__ import annotations

import ipaddress
import logging
from typing import Any

from pybase.apis.errors import ApiError
from pybase.apis.record_helpers import is_superuser
from pybase.apis.router import RequestEvent
from pybase.core import collection as C

__all__ = ["check_rate_limit", "client_may_mail", "find_rule", "ip_in_list", "mail_owner", "mailbox", "may_mail"]

log = logging.getLogger("pybase.ratelimit")

MAILS_TO_UNVERIFIED = 5  # of each kind an hour, to one address that nobody has proved to own
MAILS_PER_CLIENT = 100  # of each kind an hour, to such addresses, for one IP address
_COLLECTION = "/api/collections/{collection}"
# the action names a rule can use, as "posts:create" or "*:create"
_TAGS = {
    ("GET", f"{_COLLECTION}/records"): ["list"],
    ("GET", f"{_COLLECTION}/records/{{id}}"): ["view"],
    ("POST", f"{_COLLECTION}/records"): ["create"],
    ("PATCH", f"{_COLLECTION}/records/{{id}}"): ["update"],
    ("DELETE", f"{_COLLECTION}/records/{{id}}"): ["delete"],
    ("GET", f"{_COLLECTION}/auth-methods"): ["listAuthMethods"],
    ("POST", f"{_COLLECTION}/auth-refresh"): ["authRefresh"],
    ("POST", f"{_COLLECTION}/auth-with-password"): ["authWithPassword", "auth"],
    ("POST", f"{_COLLECTION}/auth-with-oauth2"): ["authWithOAuth2", "auth"],
    ("POST", f"{_COLLECTION}/request-otp"): ["requestOTP"],
    ("POST", f"{_COLLECTION}/auth-with-otp"): ["authWithOTP", "auth"],
    ("POST", f"{_COLLECTION}/request-password-reset"): ["requestPasswordReset"],
    ("POST", f"{_COLLECTION}/confirm-password-reset"): ["confirmPasswordReset"],
    ("POST", f"{_COLLECTION}/request-verification"): ["requestVerification"],
    ("POST", f"{_COLLECTION}/confirm-verification"): ["confirmVerification"],
    ("POST", f"{_COLLECTION}/request-email-change"): ["requestEmailChange"],
    ("POST", f"{_COLLECTION}/confirm-email-change"): ["confirmEmailChange"],
    ("GET", "/api/files/{collection}/{record}/{filename}"): ["file"],
}


def ip_in_list(ip: str, items: list[str]) -> bool:
    """Whether ``ip`` is one of the addresses or inside one of the subnets."""
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(address in ipaddress.ip_network(item, strict=False) for item in items)


def _client_key(ip: str) -> str:
    """An IPv6 customer gets a whole /64, so all of it counts as one client."""
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    return str(ipaddress.ip_network((address, 64), strict=False)) if address.version == 6 else ip


def _visitor(ip: str) -> tuple[str, str]:
    """Who ``ip`` counts as in ``Shares``. One IPv6 connection often has many /64 networks, but seldom more than a /48."""
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return ip, f"site {ip}"
    return _client_key(ip), f"site {ipaddress.ip_network((address, 48), strict=False) if address.version == 6 else ip}"


def mailbox(email: str) -> str:
    """Who gets the mail for ``email``. Many services ignore the case, what follows a "+", and dots."""
    name, _, domain = email.lower().rpartition("@")
    return f"{name.partition('+')[0].replace('.', '')}@{domain}"


def mail_owner(rec: Any) -> str:
    """What to count emails to ``rec`` by. Anyone can sign up with a stranger's address, again and again, so it's the
    address until its owner has verified it. After that it's the account: strangers can't make one, or use up its emails."""
    return rec.id if rec.get("verified") else mailbox(rec.get("email"))


def client_may_mail(e: RequestEvent, rec: Any, kind: str) -> bool:
    """Count an email that this client causes, if it goes to an unverified address, and say whether it may be sent."""
    client, allow = _client_key(e.ip), e.app.limiter.allow
    if rec.get("verified") or allow((f"{kind}-mail-client", client), MAILS_PER_CLIENT, 3600):
        return True
    if allow(("mail warning", client), 1, 3600):
        log.warning("%s asked for too many emails to unverified accounts. If it's a proxy, set trustedProxy.headers in the settings", e.ip)
    return False


def may_mail(e: RequestEvent, rec: Any, kind: str) -> bool:
    """Count an email to ``rec``, and say whether it may be sent. Only unverified addresses are limited here."""
    if rec.get("verified"):
        return True
    return client_may_mail(e, rec, kind) and e.app.limiter.allow((f"{kind}-mail-to", mail_owner(rec)), MAILS_TO_UNVERIFIED, 3600)


def find_rule(rules: list[dict[str, Any]], labels: list[str], audiences: tuple[str, str]) -> dict[str, Any] | None:
    """The rule for the most specific label: an exact match, else a rule ending in ``/`` that is a prefix."""
    rules = [r for r in rules if r["audience"] in audiences]
    prefixes = [r for r in rules if r["label"].endswith("/")]
    for label in labels:
        for rule in rules:
            if rule["label"] == label:
                return rule
        for rule in prefixes:
            if (label + "/").startswith(rule["label"]):
                return rule
    return None


def check_rate_limit(e: RequestEvent, route: str) -> None:
    """Count this request against the matching rule. Raises 429 when it's over the limit."""
    config = e.app.settings["rateLimits"]
    if not config["enabled"] or not e.ip or is_superuser(e) or ip_in_list(e.ip, config["excludedIPs"]):
        return
    method, path = e.request.method, e.request.url.path
    method = "GET" if method == "HEAD" else method  # every GET route answers HEAD too
    labels, scope = [f"{method} {path}", path], ""
    tags = _TAGS.get((method, route))
    col = C.find(e.app.db.conn(), e.request.path_params["collection"]) if tags else None
    if tags and col:
        labels = [f"{col['name']}:{t}" for t in tags] + [f"*:{t}" for t in tags] + labels
        scope = f"{col['id']} {method} {route}"
    rule = find_rule(config["rules"], labels, ("", "@auth" if e.auth is not None else "@guest"))
    if rule is None:
        return
    key = (scope or rule["label"], rule["audience"], _client_key(e.ip))
    if not e.app.limiter.allow(key, rule["maxRequests"], rule["duration"]):
        if "x-forwarded-for" in e.request.headers and not e.app.settings["trustedProxy"]["headers"] and e.app.limiter.allow("proxy warning", 1, 86400):
            log.warning("rate limited %s, which looks like a proxy: set trustedProxy.headers in the settings, or all its visitors share one limit", e.ip)
        raise ApiError(429)
