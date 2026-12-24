"""Shared fixtures. Accounts are made per test with random emails and passwords: the repo holds no credentials."""

import ipaddress
import json
import os
import secrets
import socket
import subprocess
import sys
import time

import bcrypt
import pytest
from playwright.sync_api import Error as BrowserError
from playwright.sync_api import sync_playwright
from starlette.testclient import TestClient

from pybase.apis import new_asgi
from pybase.core.app import App
from pybase.core.tokens import new_auth_token

BLOCKED = []  # what the running test tried to reach
BLOCKED_EXIT = 97  # how a `server` process ends when it tries the same
LOOKUPS = {"socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"}
CONNECTS = {"socket.connect", "socket.sendto", "socket.sendmsg"}
os.environ["no_proxy"] = "*"  # a proxy on this machine would lead out of it


def stay_on_this_machine(event, args):
    """An audit hook: Python calls it before every connection and name lookup, in all threads."""
    if event in LOOKUPS:
        host = args[0]
    elif event in CONNECTS and isinstance(args[1], tuple):  # a unix socket has a path instead
        host = args[1][0]
    else:
        return
    host = host.decode(errors="replace") if isinstance(host, (bytes, bytearray)) else host
    if host in (None, "", "localhost"):
        return
    try:
        if ipaddress.ip_address(host).is_loopback or event in LOOKUPS:  # parsing an IP address sends nothing
            return
    except ValueError:
        pass
    BLOCKED.append(f"{event} {host}")
    if __name__ == "__main__":
        print(f"blocked: {BLOCKED[-1]}", file=sys.stderr, flush=True)
        os._exit(BLOCKED_EXIT)
    raise PermissionError(f"tests may only reach this machine, not {host}")


sys.addaudithook(stay_on_this_machine)

real_gensalt = bcrypt.gensalt
if __name__ != "__main__":  # the least work bcrypt allows, because most tests log in. A `server` process keeps the real cost
    bcrypt.gensalt = lambda rounds=12, prefix=b"2b": real_gensalt(4, prefix)


@pytest.fixture(autouse=True)
def only_this_machine():
    """Fails the test at its end too, because the code under test may have caught the error."""
    BLOCKED.clear()
    yield
    assert not BLOCKED, "the test tried to reach another host"


@pytest.fixture
def app(tmp_path):
    a = App(tmp_path / "pb_data")
    a.bootstrap()
    a.save_settings({"rateLimits": {"enabled": False}})  # tests send many requests from one address
    yield a
    a.close()


@pytest.fixture
def client(app):
    with TestClient(new_asgi(app)) as c:
        yield c


def make_auth(app, collection, **data):
    """A fresh auth record with a random email and password, and its Authorization header."""
    rec = app.records(collection).create({"email": f"{secrets.token_hex(6)}@example.com", "password": secrets.token_hex(8), **data})
    return {"Authorization": new_auth_token(rec)}


@pytest.fixture
def su(app):
    return make_auth(app, "_superusers")


@pytest.fixture
def user_auth(app):
    return make_auth(app, "users", id="user00000000001")


@pytest.fixture
def visitors(app, client, su, user_auth):
    """The headers of every kind of visitor. `staff` is a second auth collection that everyone can read."""
    r = client.post("/api/collections", headers=su, json={"name": "staff", "type": "auth", "listRule": "", "viewRule": ""})
    assert r.status_code == 200, r.text
    return {
        "guest": {},
        "owner": user_auth,
        "other": make_auth(app, "users", id="user00000000002"),
        "staff": make_auth(app, "staff", id="staff0000000001"),
        "superuser": su,
    }


@pytest.fixture
def targets(app, client, visitors):
    """One record in each of three collections, by name. All rules of a collection are the same:

    - `closed`: null, only superusers
    - `owned`: a filter, only the owner. Its `next` is the record in `closed`
    - `public`: empty, everyone. Its `next` is the record in `owned`

    `secret` is a hidden field with a random value, so finding it in an answer is always a leak.
    """
    records = {}
    previous = None
    for name, rule in {"closed": None, "owned": "owner = @request.auth.id", "public": ""}.items():
        fields = [
            {"type": "text", "name": "title"},
            {"type": "text", "name": "secret", "hidden": True},
            {"type": "relation", "name": "owner", "collectionId": app.find_collection("users")["id"]},
        ]
        if previous:
            fields.append({"type": "relation", "name": "next", "collectionId": previous.collection["id"]})
        rules = dict.fromkeys(["listRule", "viewRule", "createRule", "updateRule", "deleteRule"], rule)
        r = client.post("/api/collections", headers=visitors["superuser"], json={"name": name, "fields": fields, **rules})
        assert r.status_code == 200, r.text
        data = {"title": name, "secret": secrets.token_hex(8), "owner": "user00000000001"}
        previous = records[name] = app.records(name).create(data | ({"next": previous.id} if previous else {}))
    return records


@pytest.fixture
def server(app, targets, tmp_path):
    """`pybase serve` as its own process, with the data of `app`: (process, port). For raw connections, else use `client`."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    # this file instead of `-m pybase.cli`, so that the process can't reach other hosts either
    args = [sys.executable, __file__, "serve", "--dir", str(app.data_dir), "--http", f"127.0.0.1:{port}"]
    process = subprocess.Popen(args, cwd=tmp_path)
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), 1).close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            pytest.fail("the server didn't start")
        yield process, port
    finally:
        process.kill()
        process.wait()
    assert process.returncode != BLOCKED_EXIT, "the server tried to reach another host"


@pytest.fixture(scope="module")  # not "session": Playwright keeps an event loop in this thread, which would break later tests
def browser():
    """Chromium. Skipped locally if it isn't installed. CI sets PYBASE_REQUIRE_BROWSER=1 so that a broken setup fails loudly."""
    with sync_playwright() as p:
        try:
            # no name leads out of this machine: the audit hook above can't see what the browser does
            chromium = p.chromium.launch(args=["--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"])
        except BrowserError as error:
            if os.environ.get("PYBASE_REQUIRE_BROWSER") or "Executable doesn't exist" not in error.message:
                raise
            pytest.skip("needs a browser: `uv run --frozen playwright install --only-shell chromium`")
        yield chromium
        chromium.close()


@pytest.fixture
def console():
    """The errors in the browser's console. The test fails if any are left at its end, so `pop()` the ones it causes on purpose."""
    errors = []
    yield errors
    assert not errors, "errors in the browser's console"


@pytest.fixture
def page(browser, server, console):
    """An empty tab for the `server`. Open an address of it with `page.goto("/_/")`."""
    context = browser.new_context(base_url=f"http://127.0.0.1:{server[1]}")
    context.set_default_timeout(10_000)
    context.on("console", lambda m: console.append(m.text) if m.type == "error" else None)
    context.on("weberror", lambda e: console.append(str(e.error)))  # exceptions that no code caught
    yield context.new_page()
    context.close()


@pytest.fixture
def new_tab(server, browser):
    """`new_tab(token)` opens a tab of the dashboard that is logged in. `tab.errors` are the errors in its console, which fail the test at its end."""
    contexts = []

    def open_tab(token, **options):
        context = browser.new_context(base_url=f"http://127.0.0.1:{server[1]}/_/", **{"viewport": {"width": 1360, "height": 1000}} | options)
        context.set_default_timeout(10_000)
        errors = []
        context.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        context.on("weberror", lambda e: errors.append(str(e.error)))
        login = {"token": token, "email": "admin@example.com", "time": time.time() * 1000}
        context.add_init_script(f"if (location.hostname) sessionStorage.setItem('pybase-login', {json.dumps(json.dumps(login))})")
        tab = context.new_page()
        tab.errors = errors
        contexts.append((context, errors))
        return tab

    yield open_tab
    for context, _ in contexts:
        context.close()
    assert [e for _, errors in contexts for e in errors] == [], "errors in the browser's console"


@pytest.fixture
def tab(app, new_tab):
    """A tab that is logged in as a superuser."""
    return new_tab(make_auth(app, "_superusers")["Authorization"])


def refused(tab):
    """The browser logs every answer with status 400. Call this after one that the test has caused on purpose."""
    assert tab.errors and all("status of 400" in e for e in tab.errors), tab.errors
    tab.errors.clear()


if __name__ == "__main__":
    from pybase.cli import main

    sys.exit(main())
