"""The application core: data directory, database, hooks and bootstrap (``core/base.go``)."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from pybase.core import cleanup
from pybase.core import collection as C
from pybase.core import records
from pybase.core import settings as S
from pybase.core import view
from pybase.core.backups import Backups
from pybase.core.db import DB
from pybase.core.events import APP_HOOKS, AppEvent, HookBinder, Hooks, MailerEvent
from pybase.core.logs import Logs
from pybase.core.record import Record
from pybase.core.webhooks import Webhooks, prepare
from pybase.migrations import run_system
from pybase.tools.cron import Cron
from pybase.tools.filesystem import LocalStorage, close_to_others
from pybase.tools.limiter import RateLimiter
from pybase.tools.mailer import MailError, Message, send_smtp
from pybase.tools.subscriptions import Broker
from pybase.tools.validation import ValidationError, ValidationErrors

__all__ = ["App", "RecordService"]

log = logging.getLogger("pybase")


class App:
    """Owns ``pb_data/``, ``data.db``, ``auxiliary.db`` and the hooks. ``bootstrap()`` must run before use.

    Every record hook has a decorator method named after it, e.g.::

        @app.on_record_create("posts")
        def slugify(e):
            e.record.set("slug", e.record.get("title").lower())
            e.next()
    """

    def __init__(self, data_dir: str | Path = "pb_data", migrations_dir: str | Path = "migrations", *, webhook_hosts: Iterable[str] = ()) -> None:
        self.data_dir = Path(data_dir)
        self.migrations_dir = Path(migrations_dir)  # serve() and `pybase migrate` run the files in it
        self.db: DB | None = None  # type: ignore[assignment]
        self.logs: Logs | None = None  # auxiliary.db
        self.settings: dict[str, Any] = {}  # loaded by bootstrap; change it with save_settings
        self._settings_lock = threading.Lock()
        self.hooks = Hooks()
        self.subscriptions = Broker()  # realtime clients, in memory (one process only)
        self.limiter = RateLimiter()  # in memory (one process only)
        self.backups = Backups(self)
        self.cron = Cron()  # scheduled jobs; they run while the server runs
        cleanup.register(self)
        self._sent: dict[tuple[str, str, str], float] = {}  # (kind, collection, record) -> when it may be sent again
        self._sent_lock = threading.Lock()
        self._mail_threads: ThreadPoolExecutor | None = None
        records.register_system_hooks(self)
        self.webhooks = Webhooks(self, webhook_hosts)  # hosts on the own network, as "name:port", that webhooks may reach

    def bootstrap(self) -> None:
        """Create the data dir, open ``data.db`` and run the system migrations (``BaseApp.Bootstrap``).

        The work is the final handler of the ``bootstrap`` hook, so ``@app.on_bootstrap()``
        handlers can run code before or after it (around ``e.next()``).
        """

        def run(e: AppEvent) -> None:
            self.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            # a folder that was there before may be shared, so only what is PyBase's own is closed
            close_to_others(self.storage.root)
            close_to_others(self.backups.folder)
            if self.db is not None:
                self.db.close()
            if self.logs is not None:
                self.logs.close()
                self.logs = None
            self.db = DB(self.data_dir / "data.db")
            created = run_system(self.db)
            with self.db.write() as tx:
                self.settings = S.load(tx, new_install=bool(created))
                view.close_unsafe(tx)
            logs = Logs(self.data_dir / "auxiliary.db", lambda: self.settings["logs"])
            logs.open()
            self.logs = logs
            C.report_broken_rules(self.db.reader())
            cleanup.load_backup_job(self)

        self.hooks.bootstrap.trigger(AppEvent(self), run)

    def close(self) -> None:
        if self._mail_threads is not None:
            self._mail_threads.shutdown(wait=True)  # finish what was already accepted
            self._mail_threads = None
        self.webhooks.close()
        if self.db is not None:
            self.db.close()
            self.db = None
        if self.logs is not None:  # last, so that it gets the messages of the steps above
            self.logs.close()
            self.logs = None
        self.subscriptions = Broker()  # serve() closed the old one

    def __getattr__(self, name: str) -> Callable[..., HookBinder]:
        # on_record_create(*tags, priority=0) and friends, one per record hook
        if name.startswith("on_") and name[3:] in APP_HOOKS:
            hook = self.hooks[name[3:]]
            return lambda *tags, priority=0: HookBinder(hook, tags, priority)
        raise AttributeError(name)

    @property
    def storage(self) -> LocalStorage:
        """The uploaded files, under ``pb_data/storage``."""
        return LocalStorage(self.data_dir / "storage", self.backups)

    def save_settings(self, patch: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        """Merge ``patch`` into the settings and store them. Returns the ones before and after. Raises ``ValidationErrors``."""
        with self.db.write() as tx:  # pyright: ignore[reportOptionalMemberAccess]
            old = S.load(tx)  # self.settings is behind if this transaction has already saved some
            new = S.updated(old, patch)
            errors = S.validate(new, old)
            try:
                prepare(tx, new["webhooks"], old["webhooks"], self.webhooks.hosts)
            except (ValidationError, ValidationErrors) as err:
                errors.errors["webhooks"] = err
            if errors:
                raise errors
            S.save(tx, new)
            self.db.after_commit(self._use_settings)  # pyright: ignore[reportOptionalMemberAccess]
        return old, new

    def _use_settings(self) -> None:
        with self._settings_lock:  # loaded again: this runs after the commit, when another thread may have saved newer ones
            old, self.settings = self.settings, S.load(self.db.reader())  # pyright: ignore[reportOptionalMemberAccess]
            new = self.settings
            cleanup.load_backup_job(self)
        if self.logs is None:
            return
        self.logs.refresh()
        if old.get("logs", {}).get("maxDays") != new["logs"]["maxDays"] or old.get("logs", {}).get("minLevel") != new["logs"]["minLevel"]:
            # what the new settings wouldn't store goes at once, also what is still waiting to be written
            self.logs.flush()
            cleanup.delete_old_logs(self)
            self.logs.delete_below(new["logs"]["minLevel"])
            if new["logs"]["maxDays"] == 0:
                self.logs.vacuum()

    # --- email ----------------------------------------------------------------------------

    def send_mail(self, message: Message) -> None:
        """Send an email through the ``smtp`` settings. Raises ``MailError``."""
        meta = self.settings["meta"]
        message.sender = message.sender or meta["senderAddress"]
        message.sender_name = message.sender_name or meta["senderName"]

        def send(e: MailerEvent) -> None:
            if not self.settings["smtp"]["enabled"]:
                raise MailError("email isn't set up: enable smtp in the settings")
            send_smtp(self.settings["smtp"], e.message)

        self.hooks.mailer_send.trigger(MailerEvent(self, message), send)

    def recently_sent(self, kind: str, record: Record) -> bool:
        return self._sent.get((kind, record.collection["id"], record.id), 0) > time.monotonic()

    def forget_sent(self, kind: str, record: Record) -> None:
        with self._sent_lock:
            self._sent.pop((kind, record.collection["id"], record.id), None)

    def send_in_background(self, kind: str, record: Record, send: Callable[..., None], wait: float = 0) -> None:
        """Run ``send(app, record)`` on a mail thread. With ``wait``, the same email isn't sent again for that many seconds."""
        key, now = (kind, record.collection["id"], record.id), time.monotonic()
        with self._sent_lock:
            if wait:
                if self._sent.get(key, 0) > now:
                    return
                self._sent = {k: until for k, until in self._sent.items() if until > now} | {key: now + wait}
            if self._mail_threads is None:
                self._mail_threads = ThreadPoolExecutor(4, "pybase-mail")
            threads = self._mail_threads

        def run() -> None:
            try:
                send(self, record)
            except Exception:  # noqa: BLE001 - nobody is waiting for the result
                log.warning("failed to send the %s email", kind, exc_info=True)
                self.forget_sent(kind, record)

        threads.submit(run)

    # --- records --------------------------------------------------------------------------

    def find_collection(self, name_or_id: str) -> dict[str, Any]:
        col = C.find(self.db.conn(), name_or_id)  # pyright: ignore[reportOptionalMemberAccess]
        if col is None:
            raise LookupError(f"collection {name_or_id!r} not found")
        return col

    def save(self, record: Record) -> None:
        records.save(self, record)

    def delete(self, record: Record) -> None:
        records.delete(self, record)

    def import_collections(self, collections: list[dict[str, Any]], delete_missing: bool = False) -> None:
        """Create and update many collections in one step, as ``PUT /api/collections/import`` does. Raises an error if it can't.

        With ``delete_missing``, other collections and their records are deleted, and so are the fields that aren't listed.
        """
        db: DB = self.db  # pyright: ignore[reportAssignmentType]
        tried = {c["options"].get("viewQuery") for c in C.find_all(db.conn())}  # those are saved already
        for query in (c.get("viewQuery") for c in collections):
            if isinstance(query, str) and query not in tried:
                try:  # before taking the write lock, so a slow query doesn't hold up other saves
                    view.dry_run(db.reader(), query)
                    tried.add(query)
                except view.ViewError:
                    pass  # it may use a collection of this import, so the import tries it again

        def secret(col: dict[str, Any]) -> str | None:
            return col["options"].get("authToken", {}).get("secret")

        with db.write() as tx:
            before = C.find_all(tx)
            for col in C.import_all(tx, collections, delete_missing, tried):
                db.after_commit(lambda col=col: self.storage.delete_dir(col["id"]))
            after = {c["id"]: c for c in C.find_all(tx)}
            self.rename_in_rate_limits({old["name"]: after[old["id"]]["name"] for old in before if old["id"] in after})
            for old in before:
                new = after.get(old["id"])
                if old["type"] == "auth" and (new is None or secret(new) != secret(old)):
                    db.after_commit(lambda old=old: self.subscriptions.unset_auth(old["id"]))

    def rename_in_rate_limits(self, names: dict[str, str]) -> None:
        """Rate limit rules for a collection keep working when it's renamed. ``names`` maps the old names to the new ones.

        All at once: one after the other, a name that is free again would take the rules of the collection that had it before.
        """
        if all(old == new for old, new in names.items()):
            return
        with self.db.write() as tx:  # pyright: ignore[reportOptionalMemberAccess]
            rules = S.load(tx)["rateLimits"]["rules"]  # self.settings is behind if this transaction has already saved some
            moved = []
            for rule in rules:
                name, colon, action = rule["label"].partition(":")
                moved.append(rule | {"label": names.get(name, name) + colon + action} if colon else rule)
            if moved != rules:
                self.save_settings({"rateLimits": {"rules": moved}})

    def records(self, collection: str) -> RecordService:
        return RecordService(self, self.find_collection(collection))


class RecordService:
    """``app.records("posts")``: the same save and delete pipeline the HTTP API uses."""

    def __init__(self, app: App, collection: dict[str, Any]) -> None:
        self.app, self.collection = app, collection

    def new(self, data: dict[str, Any] | None = None) -> Record:
        rec = Record(self.collection)
        rec.load(data or {})
        return rec

    def create(self, data: dict[str, Any]) -> Record:
        rec = self.new(data)
        self.app.save(rec)
        return rec

    def get(self, record_id: str) -> Record:
        return records.find_by_id(self.app, self.collection, record_id)

    def update(self, record_id: str, data: dict[str, Any]) -> Record:
        # load under the write lock, so modifiers such as "n+" see the latest value
        with self.app.db.write():  # pyright: ignore[reportOptionalMemberAccess]
            rec = self.get(record_id)
            rec.load(data)
            self.app.save(rec)
        return rec

    def delete(self, record_id: str) -> None:
        self.app.delete(self.get(record_id))

    def all(self, filter: str = "", sort: str = "") -> list[Record]:
        """Records matching a filter, with hidden fields allowed (a trusted, server-side query)."""
        from pybase.core.record_field_resolver import RecordFieldResolver
        from pybase.tools.search.filter import build_filter
        from pybase.tools.search.provider import parse_sort

        conn = self.app.db.conn()  # pyright: ignore[reportOptionalMemberAccess]
        q = records.record_query(self.collection)
        resolver = RecordFieldResolver(conn, self.collection, None, True)
        if filter:
            q.and_where(build_filter(filter, resolver))
        for s in parse_sort(sort) if sort else []:
            q.order_by.append(s.build(resolver))
        resolver.update_query(q)
        return records.find_many(self.app, self.collection, q, conn)
