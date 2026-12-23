"""Webhooks: a signed ``POST`` to another server for every record change (https://www.standardwebhooks.com).

The body is made inside the transaction, so it holds the record as this change left it. It is queued once the transaction
commits, and sent by a thread of its webhook, so nothing waits for a receiver.

Every try is noted in ``_webhookDeliveries`` in ``auxiliary.db``. A failed one is stored there with its body, and a scheduled
job queues it again when it's due.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import ipaddress
import json
import logging
import re
import shutil
import sqlite3
import threading
import time
import urllib.request
from collections import deque
from collections.abc import Iterable
from typing import Any
from urllib.parse import SplitResult, urlsplit

from pybase.core import collection as C
from pybase.core import records
from pybase.core.events import RecordEvent
from pybase.core.logs import MIN_FREE
from pybase.core.otps import cutoff
from pybase.core.record import Record
from pybase.tools import web
from pybase.tools.hook import Handler
from pybase.tools.security import random_string
from pybase.tools.types import datetime_now
from pybase.tools.validation import ValidationError, ValidationErrors, collect, length, required

__all__ = ["EVENTS", "WebhookError", "Webhooks", "prepare"]

log = logging.getLogger("pybase.webhooks")

EVENTS = ("create", "update", "delete")
MAX_WEBHOOKS = 20
SECONDS = 10  # total, for one request
CLOSE_SECONDS = 10  # what a stopping server waits for the waiting requests
MAX_WAITING = 1000  # requests of one webhook, and their size together. Further ones are dropped
MAX_WAITING_BYTES = 16 << 20
RETRY_SECONDS = (60, 600, 3600)  # the waits before the further tries of a request that failed
KEEP_SECONDS = 7 * 86400  # how long the history goes back
_VISIBLE = re.compile(r"[!-~]+")


class WebhookError(Exception):
    """The request couldn't be sent, or got no valid answer. Its text never holds what the receiver said."""


# --- settings --------------------------------------------------------------------------------


def _port(url: SplitResult) -> int:
    return url.port or (443 if url.scheme == "https" else 80)


def _check_url(text: str, hosts: Iterable[str]) -> None:
    required(text)
    length(text, 1, 2000)
    invalid = ValidationError("validation_is_url", "must be an http or https address without a user name")
    try:
        url = urlsplit(text)
        host, port = url.hostname or "", _port(url)
    except ValueError:  # e.g. a port that isn't a number
        raise invalid from None
    if not _VISIBLE.fullmatch(text) or url.scheme not in ("http", "https") or not host or "@" in url.netloc:
        raise invalid
    if web.host_key(host, port) in hosts:
        return
    try:
        public = web.is_public(host)
    except ValueError:  # a name; what it leads to is checked for every request
        public = host.rstrip(".") != "localhost" and not host.rstrip(".").endswith(".localhost")
    if not public:
        raise ValidationError("validation_internal_address", "Internal addresses must be allowed with webhook_hosts in the app file.")


def prepare(conn: sqlite3.Connection, new: list[dict[str, Any]], old: list[dict[str, Any]], hosts: Iterable[str]) -> None:
    """Check the webhooks that differ from ``old``, and turn their collection names into ids. Raises for invalid ones."""
    length(new, 0, MAX_WEBHOOKS)

    def check_collections(hook: dict[str, Any]) -> None:
        required(hook["collections"])
        found = [C.find(conn, name) for name in hook["collections"]]
        for name, col in zip(hook["collections"], found, strict=True):
            if col is None or col["type"] == "view":
                raise ValidationError("validation_invalid_collection", "{{.name}} isn't a collection with records of its own", {"name": name})
        hook["collections"] = list(dict.fromkeys(col["id"] for col in found if col))  # an id survives a new name

    def check_events(hook: dict[str, Any]) -> None:
        required(hook["events"])
        if not set(hook["events"]) <= set(EVENTS):
            raise ValidationError("validation_in_invalid", "must be create, update or delete")
        hook["events"] = [e for e in EVENTS if e in hook["events"]]

    errors: dict[str, Any] = {}
    for i, hook in enumerate(new):
        if hook in old:
            continue
        errs = collect({
            "name": lambda hook=hook: (required(hook["name"].strip()), length(hook["name"], 1, 100)),
            "url": lambda hook=hook: _check_url(hook["url"], hosts),
            "collections": lambda hook=hook: check_collections(hook),
            "events": lambda hook=hook: check_events(hook),
        })  # fmt: skip
        if errs:
            errors[str(i)] = errs
    if errors:
        raise ValidationErrors(errors)


def _allowed(hosts: Iterable[str]) -> frozenset[str]:
    """``webhook_hosts`` as ``host:port``. One without a port allows 80 and 443."""
    if isinstance(hosts, str):
        raise TypeError('webhook_hosts must be a list, such as ["tasks.lan:3000"]')
    out = set()
    for item in hosts:
        try:
            if ipaddress.ip_address(item).version == 6:  # without brackets, its last part would look like a port
                item = f"[{item}]"
        except ValueError:
            pass
        url = urlsplit(f"//{item}")
        if not url.hostname or url.netloc != item or "@" in item:
            raise ValueError(f"invalid host {item!r} in webhook_hosts: write it like tasks.lan:3000")
        out |= {web.host_key(url.hostname, port) for port in ([url.port] if url.port else [80, 443])}
    return frozenset(out)


# --- sending ---------------------------------------------------------------------------------


def _public(rec: Record) -> dict[str, Any]:
    """What a guest who may see the record would get, without its password fields."""
    clean = rec.fresh()
    clean.hide(*(f["name"] for f in rec.collection["fields"] if f["type"] == "password"))
    return clean.public_export()


def _body(kind: str, data: dict[str, Any]) -> bytes:
    event = {"type": kind, "timestamp": datetime_now().replace(" ", "T"), "data": data}
    return json.dumps(event, separators=(",", ":"), ensure_ascii=False).encode()


class Webhooks:
    """The webhooks of one app. They are in its settings; ``hosts`` are the internal receivers that the app file allows."""

    def __init__(self, app: Any, hosts: Iterable[str] = ()) -> None:
        self.app, self.hosts = app, _allowed(hosts)
        self._waiting: dict[str, deque[tuple[str, bytes]]] = {}  # by webhook, only while a thread works on it
        self._changed = threading.Condition()
        for event in EVENTS:
            # right around the statement, so an after hook that fails doesn't lose the event
            app.hooks[f"record_{event}_execute"].bind(Handler(self._on_change, id="__pbWebhooks__", priority=98))
        app.cron.add("__pbWebhooks__", "* * * * *", self.retry_due)

    def _on_change(self, e: RecordEvent) -> Any:
        col, event = e.record.collection["id"], e.type
        ids = [w["id"] for w in self.app.settings.get("webhooks", []) if w["enabled"] and col in w["collections"] and event in w["events"]]
        if not ids:
            return e.next()
        body = self._record_body(e) if event == "delete" else None
        result = e.next()
        body = body or self._record_body(e)
        if body:
            self.app.db.after_commit(lambda: [self._add(i, body) for i in ids])
        return result

    def _record_body(self, e: RecordEvent) -> bytes | None:
        try:  # from the database, because e.record can be out of date in the fields that didn't change
            rec = records.find_by_id(self.app, e.record.collection["id"], e.record.last_saved_pk)
        except LookupError:  # a hook has skipped the statement
            return None
        return _body(f"record.{e.type}", {"collection": rec.collection["name"], "record": _public(rec)})

    def _find(self, webhook_id: str) -> dict[str, Any] | None:
        return next((w for w in self.app.settings["webhooks"] if w["id"] == webhook_id), None)

    def _add(self, webhook_id: str, body: bytes) -> None:
        if not self._queue(webhook_id, "msg_" + random_string(24), body) and self.app.limiter.allow(("webhook queue", webhook_id), 1, 60):
            log.warning("the webhook %s is too slow: its queue is full, and further events are dropped", webhook_id)

    def _queue(self, webhook_id: str, message_id: str, body: bytes) -> bool:
        """``False`` if the queue is full."""
        with self._changed:
            waiting = self._waiting.get(webhook_id)
            if waiting is None:
                waiting = self._waiting[webhook_id] = deque([(message_id, body)])
                try:
                    threading.Thread(target=self._work, args=(webhook_id, waiting), name="pybase-webhook", daemon=True).start()
                except RuntimeError:  # the system has no thread left; the record is saved, and the next event may work
                    del self._waiting[webhook_id]
                    log.exception("the webhook %s can't send %s now", webhook_id, message_id)
                return True
            if any(queued == message_id for queued, _ in waiting):
                return True
            if len(waiting) >= MAX_WAITING or (waiting and sum(len(b) for _, b in waiting) + len(body) > MAX_WAITING_BYTES):
                return False
            waiting.append((message_id, body))
            return True

    def _work(self, webhook_id: str, waiting: deque[tuple[str, bytes]]) -> None:
        """Send what is waiting for one webhook, in order. Ends when there is nothing left."""
        while True:
            with self._changed:
                if not waiting:
                    if self._waiting.get(webhook_id) is waiting:
                        del self._waiting[webhook_id]
                    self._changed.notify_all()
                    return
                message_id, body = waiting[0]  # it stays there while it's sent, so that close() waits for it
            webhook = self._find(webhook_id)
            if webhook and webhook["enabled"]:  # it may have been changed since
                try:
                    self._note(webhook_id, message_id, body, *self._try(webhook, message_id, body))
                except Exception:  # noqa: BLE001 - the thread must go on with the next one
                    log.exception("the webhook %r failed", webhook["name"])
            with self._changed:
                if waiting:  # close() may have emptied it
                    waiting.popleft()

    def _try(self, webhook: dict[str, Any], message_id: str, body: bytes) -> tuple[int, str]:
        """Send a request once. Returns the status, or 0 without an answer, and what went wrong."""
        try:
            status = self.send(webhook, body, message_id)
        except WebhookError as err:
            log.warning("the webhook %r failed: %s", webhook["name"], err)
            return 0, str(err)
        if 200 <= status < 300:
            return status, ""
        log.warning("the webhook %r was answered with %d", webhook["name"], status)
        return status, f"answered with {status}"

    # --- history and further tries ------------------------------------------------------------

    def _store(self, tx: sqlite3.Connection, webhook_id: str, message_id: str, body: bytes) -> None:
        """Note a request that is still to be sent, if it isn't there yet. On a nearly full disk, without its body."""
        room = shutil.disk_usage(self.app.data_dir).free >= MIN_FREE
        now = datetime_now()
        tx.execute(
            "INSERT OR IGNORE INTO `_webhookDeliveries` (`id`, `webhook`, `event`, `body`, `created`, `updated`, `nextTry`) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (message_id, webhook_id, json.loads(body)["type"], body if room else None, now, now, now),
        )

    def _note(self, webhook_id: str, message_id: str, body: bytes, status: int, error: str, by_hand: bool = False) -> None:
        """Store how a try went, and when the next one is due. One by hand doesn't change that."""
        if self.app.logs is None or self.app.logs.db is None:  # why it can't be opened was logged when it happened
            return
        with self.app.logs.db.write() as tx:
            self._store(tx, webhook_id, message_id, body)
            row = tx.execute("SELECT `retries`, `body` IS NULL, `nextTry` FROM `_webhookDeliveries` WHERE `id` = ?", (message_id,)).fetchone()
            retries, no_body, next_try = row
            state = "waiting"
            if not error:
                state, next_try = "delivered", ""
            elif not by_hand:
                if no_body or retries >= len(RETRY_SECONDS):
                    state, next_try = "failed", ""
                else:
                    next_try = cutoff(-RETRY_SECONDS[retries])
                    retries += 1
            tx.execute(
                "UPDATE `_webhookDeliveries` SET `state` = ?, `status` = ?, `error` = ?, `tries` = `tries` + 1, `updated` = ?, `nextTry` = ?, "
                "`retries` = ?, `body` = CASE WHEN ? = 'waiting' THEN `body` END WHERE `id` = ? AND `state` = 'waiting'",
                (state, status, error, datetime_now(), next_try, retries, state, message_id),
            )

    def retry_due(self) -> None:
        """The scheduled job: queue what is due, stop what belongs to a webhook that is gone or off, and delete old entries."""
        if self.app.logs is None or self.app.logs.db is None:
            return
        db, active = self.app.logs.db, [w["id"] for w in self.app.settings["webhooks"] if w["enabled"]]
        with db.write() as tx:
            tx.execute("DELETE FROM `_webhookDeliveries` WHERE `created` < ?", (cutoff(KEEP_SECONDS),))
            tx.execute(
                "UPDATE `_webhookDeliveries` SET `state` = CASE WHEN `body` IS NULL THEN 'failed' ELSE 'stopped' END, `body` = NULL, `nextTry` = '' "
                "WHERE `state` = 'waiting' AND (`body` IS NULL OR `webhook` NOT IN (SELECT `value` FROM json_each(?)))",
                (json.dumps(active),),
            )
        for webhook_id in active:
            due = db.reader().execute(
                "SELECT `id`, `body` FROM `_webhookDeliveries` WHERE `state` = 'waiting' AND `nextTry` <= ? AND `webhook` = ? "
                "ORDER BY `nextTry`",
                (datetime_now(), webhook_id),
            )
            for message_id, body in due:  # row by row, because all of them may not fit into the memory
                if not self._queue(webhook_id, message_id, body):
                    break  # the rest stays for the next minute
            due.close()

    def retry(self, message_id: str) -> None:
        """Send a waiting request again now. Raises ``LookupError`` or ``WebhookError`` if that isn't possible, but not if it fails."""
        db = self.app.logs.db if self.app.logs else None
        row = db and db.reader().execute("SELECT `webhook`, `body` FROM `_webhookDeliveries` WHERE `id` = ?", (message_id,)).fetchone()
        if not row:
            raise LookupError("missing delivery")
        webhook = self._find(row["webhook"])
        if webhook is None or not webhook["enabled"]:
            raise WebhookError("the webhook is switched off or deleted")
        if row["body"] is None:
            raise WebhookError("its content is deleted")
        self._note(webhook["id"], message_id, row["body"], *self._try(webhook, message_id, row["body"]), by_hand=True)

    def send(self, webhook: dict[str, Any], body: bytes, message_id: str) -> int:
        """Send one signed request now, and return the status of the answer. Raises ``WebhookError``."""
        now = str(int(time.time()))
        key = base64.b64decode(webhook["secret"].removeprefix("whsec_"))
        signature = base64.b64encode(hmac.digest(key, f"{message_id}.{now}.".encode() + body, hashlib.sha256)).decode()
        headers = {
            "Content-Type": "application/json", "User-Agent": "PyBase",
            "webhook-id": message_id, "webhook-timestamp": now, "webhook-signature": f"v1,{signature}",
        }  # fmt: skip
        try:
            # without handlers for redirects and proxies, which would lead to an address that wasn't checked
            opener = web.opener(SECONDS, public=True, hosts=self.hosts)
            with opener.open(urllib.request.Request(webhook["url"], body, headers, method="POST")) as response:
                return response.status
        except (OSError, ValueError) as err:
            raise WebhookError(web.log_text(str(getattr(err, "reason", None) or err))) from None
        except http.client.HTTPException:  # its text is what the server sent
            raise WebhookError("the receiver didn't send a valid HTTP answer") from None

    def send_test(self, webhook_id: str) -> int:
        """Send a ``webhook.test`` event, also to a webhook that is switched off. Raises ``LookupError`` or ``WebhookError``."""
        webhook = self._find(webhook_id)
        if webhook is None:
            raise LookupError("missing webhook")
        return self.send(webhook, _body("webhook.test", {}), "msg_" + random_string(24))

    def close(self) -> None:
        """Wait a while for the waiting requests. The rest is stored, and sent after the next start."""
        with self._changed:
            self._changed.wait_for(lambda: not self._waiting, CLOSE_SECONDS)
            left = [(webhook_id, *item) for webhook_id, waiting in self._waiting.items() for item in waiting]
            for waiting in self._waiting.values():
                waiting.clear()
            self._waiting = {}
        if left:
            try:
                with self.app.logs.db.write() as tx:
                    for item in left:
                        self._store(tx, *item)
                log.warning("%d webhook requests weren't delivered before the stop, and are sent after the next start", len(left))
            except (AttributeError, sqlite3.Error):  # no log database, or a full disk
                log.exception("%d webhook requests weren't delivered before the stop, and are lost", len(left))
