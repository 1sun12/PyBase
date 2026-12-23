"""Requests to other servers: a time limit for everything together, and a check of the address."""

from __future__ import annotations

import http.client
import ipaddress
import socket
import threading
import time
import urllib.request
from collections.abc import Collection
from typing import Any

__all__ = ["host_key", "is_public", "log_text", "opener"]

TIMEOUT = 15  # for connecting and for each read
_NAT64 = ipaddress.ip_network("64:ff9b::/96")  # an IPv4 address in the last 32 bits


def is_public(ip: str) -> bool:
    """Whether an address is on the public internet, also for an IPv4 address written as IPv6."""
    address = ipaddress.ip_address(ip.partition("%")[0])
    if isinstance(address, ipaddress.IPv6Address):
        inner = address.ipv4_mapped or address.sixtofour or (ipaddress.IPv4Address(int(address) & 0xFFFFFFFF) if address in _NAT64 else None)
        if inner is None and (address.is_reserved or address.is_site_local):
            return False
        address = inner or address
    return address.is_global and not address.is_multicast


def host_key(host: str, port: int) -> str:
    """``host:port``, with an IPv6 address in brackets."""
    return f"[{host}]:{port}".lower() if ":" in host else f"{host}:{port}".lower()


def log_text(text: str) -> str:
    """What another server says, short and on one line for the log."""
    return "".join(c if c.isprintable() else " " for c in text[:300])


def _lookup(address: tuple[str, int], seconds: float) -> list[Any]:
    """``getaddrinfo`` with a time limit. It can't be interrupted, so a thread is left to wait for the system's own limit."""
    result: list[Any] = []

    def run() -> None:
        try:
            result.append(socket.getaddrinfo(*address, type=socket.SOCK_STREAM))
        except Exception as err:  # noqa: BLE001 - raised below
            result.append(err)

    thread = threading.Thread(target=run, name="pybase-lookup", daemon=True)
    thread.start()
    thread.join(seconds)
    if not result:
        raise TimeoutError("the name lookup took too long")
    if isinstance(result[0], Exception):
        raise result[0]
    return result[0]


def opener(seconds: float, *handlers: Any, public: bool = False, hosts: Collection[str] = ()) -> urllib.request.OpenerDirector:
    """Opens web addresses. Everything together may take ``seconds``, from the name lookup to the last byte.

    With ``public``, only addresses on the public internet, and the ``hosts`` (see ``host_key``) wherever they are.
    A time limit per read alone lets a slow server drip forever, so each step gets what's left of the total.
    """
    deadline = time.monotonic() + seconds

    def left() -> float:
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError("the response took too long")
        return min(seconds, TIMEOUT)

    def connect(address: tuple[str, int], timeout: Any, source: Any = None) -> socket.socket:
        """``socket.create_connection`` that checks the address first and connects to the checked one, so DNS tricks don't help."""
        checked = public and host_key(*address) not in hosts
        refused = error = OSError("the address isn't public")
        for *_, found in _lookup(address, left()):
            ip = str(found[0])
            if checked and not is_public(ip):
                continue
            try:
                sock = socket.create_connection((ip, address[1]), left(), source)
            except OSError as err:
                error = err
                continue
            # this machine's own public address; is_public has already refused loopback
            if checked and sock.getsockname()[0] == ip and not ipaddress.ip_address(ip).is_loopback:
                sock.close()
                error = refused
                continue
            sock.settimeout(left())  # for the TLS handshake
            return sock
        raise error

    class Response(http.client.HTTPResponse):
        def __init__(self, sock: socket.socket, *args: Any, **kwargs: Any) -> None:
            super().__init__(sock, *args, **kwargs)
            raw: Any = self.fp.raw  # the status line, headers and body all come through here
            read = raw.readinto

            def readinto(buffer: Any) -> int | None:
                sock.settimeout(left())
                return read(buffer)

            raw.readinto = readinto

    def limited(base: type[http.client.HTTPConnection]) -> type[http.client.HTTPConnection]:
        class Limited(base):  # type: ignore[misc, valid-type]
            response_class = Response

            def connect(self) -> None:
                self._create_connection = connect
                super().connect()

            def send(self, data: Any) -> None:
                if self.sock is None:
                    self.connect()
                self.sock.settimeout(left())  # pyright: ignore[reportOptionalMemberAccess]
                super().send(data)

        return Limited

    class HTTP(urllib.request.HTTPHandler):
        def http_open(self, req: Any) -> Any:
            return self.do_open(limited(http.client.HTTPConnection), req)

    class HTTPS(urllib.request.HTTPSHandler):
        def https_open(self, req: Any) -> Any:
            return self.do_open(limited(http.client.HTTPSConnection), req)

    director = urllib.request.OpenerDirector()  # build_opener would add FTP, which a redirect can lead to
    for handler in (HTTP, HTTPS, urllib.request.UnknownHandler, *handlers):
        director.add_handler(handler())
    return director
