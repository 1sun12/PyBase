"""The application core: data directory, database, hooks and bootstrap (``core/base.go``)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from pybase.core import collection as C
from pybase.core import records
from pybase.core import settings as S
from pybase.core.db import DB
from pybase.core.events import APP_HOOKS, AppEvent, HookBinder, Hooks
from pybase.core.record import Record
from pybase.migrations import run_system
from pybase.tools.filesystem import LocalStorage
from pybase.tools.subscriptions import Broker

__all__ = ["App", "RecordService"]


class App:
    """Owns ``pb_data/``, ``data.db`` and the hooks. ``bootstrap()`` must run before use.

    Every record hook has a decorator method named after it, e.g.::

        @app.on_record_create("posts")
        def slugify(e):
            e.record.set("slug", e.record.get("title").lower())
            e.next()
    """

    def __init__(self, data_dir: str | Path = "pb_data") -> None:
        self.data_dir = Path(data_dir)
        self.db: DB | None = None  # type: ignore[assignment]
        self.settings: dict[str, Any] = {}  # loaded by bootstrap; change it with save_settings
        self.hooks = Hooks()
        self.subscriptions = Broker()  # realtime clients, in memory (one process only)
        records.register_system_hooks(self)

    def bootstrap(self) -> None:
        """Create the data dir, open ``data.db`` and run the system migrations (``BaseApp.Bootstrap``).

        The work is the final handler of the ``bootstrap`` hook, so ``@app.on_bootstrap()``
        handlers can run code before or after it (around ``e.next()``).
        """

        def run(e: AppEvent) -> None:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            if self.db is not None:
                self.db.close()
            self.db = DB(self.data_dir / "data.db")
            run_system(self.db)
            with self.db.write() as tx:
                self.settings = S.load(tx)

        self.hooks.bootstrap.trigger(AppEvent(self), run)

    def close(self) -> None:
        if self.db is not None:
            self.db.close()
            self.db = None

    def __getattr__(self, name: str) -> Callable[..., HookBinder]:
        # on_record_create(*tags, priority=0) and friends, one per record hook
        if name.startswith("on_") and name[3:] in APP_HOOKS:
            hook = self.hooks[name[3:]]
            return lambda *tags, priority=0: HookBinder(hook, tags, priority)
        raise AttributeError(name)

    @property
    def storage(self) -> LocalStorage:
        """The uploaded files, under ``pb_data/storage``."""
        return LocalStorage(self.data_dir / "storage")

    def save_settings(self, patch: dict[str, Any]) -> None:
        """Merge ``patch`` into the settings and store them. Raises ``ValidationErrors``."""
        with self.db.write() as tx:
            new = S.updated(self.settings, patch)
            errors = S.validate(new, self.settings)
            if errors:
                raise errors
            S.save(tx, new)
            self.db.after_commit(lambda: setattr(self, "settings", new))

    # --- records --------------------------------------------------------------------------

    def find_collection(self, name_or_id: str) -> dict[str, Any]:
        col = C.find(self.db.conn(), name_or_id)
        if col is None:
            raise LookupError(f"collection {name_or_id!r} not found")
        return col

    def save(self, record: Record) -> None:
        records.save(self, record)

    def delete(self, record: Record) -> None:
        records.delete(self, record)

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

        conn = self.app.db.conn()
        q = records.record_query(self.collection)
        resolver = RecordFieldResolver(conn, self.collection, None, True)
        if filter:
            q.and_where(build_filter(filter, resolver))
        for s in parse_sort(sort) if sort else []:
            q.order_by.append(s.build(resolver))
        resolver.update_query(q)
        return records.find_many(self.app, self.collection, q, conn)
