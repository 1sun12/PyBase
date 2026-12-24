"""Realtime clients and their subscriptions (``tools/subscriptions``).

A client lives in the event loop that streams its SSE response; ``send`` may be
called from any thread (broadcasts run in the thread that made the change, once the write lock is released).
"""

from __future__ import annotations

import asyncio
import json
import threading
from functools import cached_property
from typing import Any
from urllib.parse import parse_qs, urlsplit

from pybase.core.record_field_resolver import snakecase
from pybase.tools.limiter import Budget, Shares
from pybase.tools.security import random_string

__all__ = ["Broker", "Client", "frame"]


MAX_STREAMS = 10_000  # open at once
MAX_STREAMS_PER_ADDRESS = 1000  # an office shares one address, and so does everyone behind a proxy that `trustedProxy` doesn't name
MAX_WAITING = 4_000_000  # characters of events a client may leave unread before its stream ends


def open_files() -> int:
    """How many files and connections this process may have open."""
    try:
        import resource
    except ImportError:  # Windows
        return 8192
    soft = resource.getrlimit(resource.RLIMIT_NOFILE)[0]
    return 1 << 20 if soft == resource.RLIM_INFINITY else soft


def frame(client_id: str, name: str, data: str) -> str:
    """One SSE message. The ``id`` line always carries the client id (the SDK reads it as lastEventId)."""
    return f"id:{client_id}\nevent:{name}\ndata:{data}\n\n"


def _options(sub: str) -> dict[str, dict[str, str]]:
    """``?options={"query":{...},"headers":{...}}`` on a subscription; bad JSON is ignored."""
    raw = (parse_qs(urlsplit(sub).query).get("options") or [""])[0]
    try:
        opts = json.loads(raw) if raw else {}
    except ValueError:
        opts = {}
    opts = opts if isinstance(opts, dict) else {}

    def strings(value: Any, key: Any = str) -> dict[str, str]:
        if not isinstance(value, dict):
            return {}
        return {key(k): v if isinstance(v, str) else json.dumps(v) if v is not None else "" for k, v in value.items()}

    return {"query": strings(opts.get("query")), "headers": strings(opts.get("headers"), snakecase)}


class Client:
    def __init__(self, ip: str = "") -> None:
        self.id = random_string(40)
        self.ip = ip
        self.auth: Any = None  # the Record bound by the last subscription request
        self.subscriptions: dict[str, dict[str, dict[str, str]]] = {}
        self.headers: dict[str, str] = {}  # of the last subscription request, for API rules
        self.queue: asyncio.Queue[tuple[str, str] | None] = asyncio.Queue()  # None ends the stream
        self.waiting = 0  # the size of what is in the queue
        self.broker: Broker | None = None  # while it's registered
        self.loop: asyncio.AbstractEventLoop | None = None
        self.pending_oauth2: dict[str, dict[str, str]] = {}  # a login finished from another address, until confirmed

    def subscribe(self, *subs: str) -> None:
        self.subscriptions.update({s: _options(s) for s in subs if s})

    def unsubscribe(self) -> None:
        self.subscriptions = {}

    def subscriptions_with_prefix(self, prefix: str) -> dict[str, dict[str, dict[str, str]]]:
        # the "?" makes the options separator double as the end of the bare topic
        return {s: o for s, o in list(self.subscriptions.items()) if (s + "?").startswith(prefix)}

    def send(self, name: str, data: str) -> None:
        if self.loop is not None and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self._put, name, data)

    def _put(self, name: str, data: str) -> None:
        """Runs in the event loop, like everything that uses the queue."""
        if self.broker is None:
            return
        size = len(name) + len(data)
        if self.waiting and self.waiting + size > MAX_WAITING:  # one large event alone is fine
            # end the stream instead of leaving out events: the client reconnects and knows that it missed some
            self.broker.unregister(self.id)
            self.queue = asyncio.Queue()
            self.queue.put_nowait(None)
            return
        self.waiting += size
        self.queue.put_nowait((name, data))

    async def next(self) -> tuple[str, str] | None:
        """The next event, or None when the stream should end."""
        message = await self.queue.get()
        if message is not None:
            self.waiting -= len(message[0]) + len(message[1])
        return message

    def close(self) -> None:
        if self.loop is not None and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self.queue.put_nowait, None)


class Broker:
    def __init__(self) -> None:
        self._clients: dict[str, Client] = {}
        self._lock = threading.Lock()
        self._closed = False
        self.budget = Budget(burst=1, rate=0.25)  # processor time for the subscriptions of one address
        self.auth_lock = threading.Lock()  # held while a client's ``auth`` is checked and set, or dropped

    @cached_property
    def places(self) -> Shares:
        """Each open stream holds one. Half of the connections stay free for other requests. Only for the event loop."""
        return Shares(min(MAX_STREAMS, open_files() // 2), MAX_STREAMS_PER_ADDRESS)

    def register(self, client: Client) -> None:
        with self._lock:
            self._clients[client.id] = client
            client.broker = self
            closed = self._closed
        if closed:  # it connected while the server was stopping
            client.close()

    def close(self) -> None:
        """End every stream, also those that are still connecting."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
        for client in self.clients():
            client.close()

    def unregister(self, client_id: str) -> None:
        with self._lock:
            client = self._clients.pop(client_id, None)
        if client is not None:
            client.broker = None

    def client(self, client_id: str) -> Client | None:
        return self._clients.get(client_id)

    def clients(self) -> list[Client]:
        with self._lock:
            return list(self._clients.values())

    def unset_auth(self, collection_id: str, record_id: str | None = None) -> None:
        """Drop the auth of clients bound to a deleted or rotated auth record (or a whole collection)."""
        with self.auth_lock:
            for client in self.clients():
                auth = client.auth
                if auth is not None and auth.collection["id"] == collection_id and record_id in (None, auth.id):
                    client.auth = None
