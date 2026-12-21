"""Hooks: prioritized middleware chains driven by ``event.next()``.

A handler receives the event and calls ``e.next()`` to run the rest of the
chain, which ends with whatever one-off functions were passed to ``trigger``
(usually the core action). Code after ``e.next()`` runs as "after" logic.
Returning without calling ``e.next()`` stops the chain. Exceptions propagate
to the caller of ``trigger``, which is how returned errors map
to Python.
"""

from __future__ import annotations

import dataclasses
import inspect
import random
import string
import threading
from collections.abc import Callable, Iterable
from typing import Any, Generic, Protocol, TypeVar

__all__ = ["Event", "Handler", "Hook", "TaggedHook", "Tagger"]

_ID_ALPHABET = string.ascii_letters + string.digits


class Event:
    """Base event. Subclasses add their own fields (record, collection, ...)."""

    _next: Callable[[], Any] | None = None

    @property
    def extra(self) -> dict[str, Any]:
        """Data the handlers of one event can share: an earlier handler puts something here for a later one."""
        return self.__dict__.setdefault("_extra", {})

    def next(self) -> Any:
        """Run the rest of the handler chain. A no-op at the end of the chain."""
        if self._next is not None:
            return self._next()
        return None


class Tagger(Protocol):
    def tags(self) -> list[str]: ...

    def next(self) -> Any: ...


E = TypeVar("E", bound=Event)


@dataclasses.dataclass
class Handler(Generic[E]):
    func: Callable[[E], Any]
    id: str = ""
    priority: int = 0


def _generate_id() -> str:
    return "".join(random.choices(_ID_ALPHABET, k=20))


def _require_sync(func: Callable[..., Any]) -> None:
    # Decision 7 of the v2 plan: hooks run in the DB thread, so they must be plain functions.
    if inspect.iscoroutinefunction(func):
        raise TypeError(
            f"hook handler {getattr(func, '__qualname__', func)!r} is async; "
            "PyBase hooks must be regular 'def' functions"
        )


class Hook(Generic[E]):
    """A list of handlers, kept sorted by ascending priority (stable)."""

    def __init__(self) -> None:
        self._handlers: list[Handler[E]] = []
        self._lock = threading.RLock()

    def bind(self, handler: Handler[E]) -> str:
        """Register a handler and return its id.

        A handler whose id is already bound replaces the existing one in place.
        """
        _require_sync(handler.func)
        with self._lock:
            if not handler.id:
                existing = {h.id for h in self._handlers}
                handler.id = _generate_id()
                while handler.id in existing:
                    handler.id = _generate_id()
                self._handlers.append(handler)
            else:
                for i, h in enumerate(self._handlers):
                    if h.id == handler.id:
                        self._handlers[i] = handler
                        break
                else:
                    self._handlers.append(handler)
            self._handlers.sort(key=lambda h: h.priority)  # list.sort is stable
            return handler.id

    def bind_func(self, func: Callable[[E], Any]) -> str:
        """Register a function with priority 0 and a generated id."""
        return self.bind(Handler(func))

    def unbind(self, *ids: str) -> None:
        with self._lock:
            self._handlers = [h for h in self._handlers if h.id not in ids]

    def unbind_all(self) -> None:
        with self._lock:
            self._handlers = []

    def __len__(self) -> int:
        return len(self._handlers)

    def trigger(self, event: E, *one_off: Callable[[E], Any]) -> Any:
        """Run every handler, then the one-off functions, as one ``next()`` chain."""
        with self._lock:
            funcs = [h.func for h in self._handlers]
        funcs.extend(one_off)

        event._next = None  # reset in case the event is reused
        for func in reversed(funcs):
            event._next = _link(event, func, event._next)
        return event.next()


def _link(event: Event, func: Callable[[Any], Any], following: Callable[[], Any] | None) -> Callable[[], Any]:
    def run() -> Any:
        event._next = following
        return func(event)

    return run


class TaggedHook(Generic[E]):
    """A filtered view of a shared ``Hook``.

    Handlers bound here only run when the event's ``tags()`` share at least one
    tag with this view (no tags on the view matches every event); otherwise the
    chain simply continues. Priority ordering stays global across all views.
    """

    def __init__(self, hook: Hook[E], *tags: str) -> None:
        self._hook = hook
        self.tags = list(tags)

    def can_trigger_on(self, tags: Iterable[str]) -> bool:
        if not self.tags:
            return True
        return any(t in self.tags for t in tags)

    def _wrap(self, func: Callable[[E], Any]) -> Callable[[E], Any]:
        _require_sync(func)

        def filtered(e: E) -> Any:
            if self.can_trigger_on(e.tags()):  # type: ignore[attr-defined]
                return func(e)
            return e.next()

        return filtered

    def bind(self, handler: Handler[E]) -> str:
        return self._hook.bind(dataclasses.replace(handler, func=self._wrap(handler.func)))

    def bind_func(self, func: Callable[[E], Any]) -> str:
        return self._hook.bind(Handler(self._wrap(func)))

    def unbind(self, *ids: str) -> None:
        self._hook.unbind(*ids)

    def unbind_all(self) -> None:
        self._hook.unbind_all()

    def __len__(self) -> int:
        return len(self._hook)

    def trigger(self, event: E, *one_off: Callable[[E], Any]) -> Any:
        return self._hook.trigger(event, *one_off)
