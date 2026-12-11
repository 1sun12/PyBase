"""Hook events and the app's hook registry (``core/events.go``, ``core/app.go``).

Record hooks are tagged with the collection name and id, so a handler bound with
``app.on_record_create("posts")`` only runs for that collection.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pybase.tools.hook import Event, Handler, Hook, TaggedHook

__all__ = [
    "HookBinder",
    "Hooks",
    "RecordEnrichEvent",
    "RecordErrorEvent",
    "RecordEvent",
    "RecordRequestEvent",
    "RecordsListRequestEvent",
]


class RecordEvent(Event):
    def __init__(self, app: Any, record: Any, type: str) -> None:
        self.app, self.record, self.type = app, record, type

    def tags(self) -> list[str]:
        return self.record.hook_tags()


class RecordErrorEvent(RecordEvent):
    def __init__(self, app: Any, record: Any, type: str, error: BaseException) -> None:
        super().__init__(app, record, type)
        self.error = error


class RecordEnrichEvent(Event):
    def __init__(self, app: Any, record: Any, request_info: Any) -> None:
        self.app, self.record, self.request_info = app, record, request_info

    def tags(self) -> list[str]:
        return self.record.hook_tags()


class _CollectionEvent(Event):
    collection: dict[str, Any]

    def tags(self) -> list[str]:
        return [t for t in (self.collection["id"], self.collection["name"]) if t]


class RecordRequestEvent(_CollectionEvent):
    """A record API request. ``e.request``/``e.auth`` come from the HTTP request event."""

    def __init__(self, request_event: Any, collection: dict[str, Any], record: Any) -> None:
        self.request_event, self.collection, self.record = request_event, collection, record
        self.app = request_event.app

    def __getattr__(self, name: str) -> Any:
        return getattr(self.request_event, name)


class RecordsListRequestEvent(_CollectionEvent):
    def __init__(self, request_event: Any, collection: dict[str, Any], records: list[Any], result: dict[str, Any]) -> None:
        self.request_event, self.collection, self.records, self.result = request_event, collection, records, result
        self.app = request_event.app

    def __getattr__(self, name: str) -> Any:
        return getattr(self.request_event, name)


RECORD_HOOKS = (
    "record_validate",
    "record_create",
    "record_create_execute",
    "record_after_create_success",
    "record_after_create_error",
    "record_update",
    "record_update_execute",
    "record_after_update_success",
    "record_after_update_error",
    "record_delete",
    "record_delete_execute",
    "record_after_delete_success",
    "record_after_delete_error",
    "record_enrich",
    "records_list_request",
    "record_view_request",
    "record_create_request",
    "record_update_request",
    "record_delete_request",
)


class Hooks:
    """One ``Hook`` per event name, e.g. ``hooks.record_create``."""

    def __init__(self) -> None:
        for name in (*RECORD_HOOKS, "bootstrap", "serve"):
            setattr(self, name, Hook())

    def __getitem__(self, name: str) -> Hook[Any]:
        return getattr(self, name)


class HookBinder:
    """What ``app.on_record_create("posts")`` returns: a decorator that is also a ``TaggedHook``."""

    def __init__(self, hook: Hook[Any], tags: tuple[str, ...], priority: int = 0) -> None:
        self.tagged = TaggedHook(hook, *tags)
        self.priority = priority

    def __call__(self, func: Callable[[Any], Any]) -> Callable[[Any], Any]:
        self.tagged.bind(Handler(func, priority=self.priority))
        return func

    def bind(self, handler: Handler[Any]) -> str:
        return self.tagged.bind(handler)

    def bind_func(self, func: Callable[[Any], Any]) -> str:
        return self.tagged.bind(Handler(func, priority=self.priority))

    def unbind(self, *ids: str) -> None:
        self.tagged.unbind(*ids)
