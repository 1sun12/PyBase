"""Attacks that try to keep PyBase from answering others."""

# ruff: noqa: F811 - a fixture is imported from test_files

import http.client
import json
import os
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from pybase.apis import serve
from pybase.tools.limiter import Shares
from pybase.tools.subscriptions import Broker

from test_files import docs  # noqa: F401 - fixture

RECORDS = "/api/collections/public/records"
OWNED = "/api/collections/owned/records"


def visit(port, path="/api/health"):
    """How long another visitor waits for an answer of the `server` process."""
    start = time.monotonic()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    conn.request("GET", path)
    assert conn.getresponse().status == 200
    conn.close()
    return time.monotonic() - start


@pytest.fixture
def ask(client, app, su):
    """``ask(ip, method, path, **options)``: a request from that address, as ``(status, seconds)``."""
    app.save_settings({"trustedProxy": {"headers": ["X-Real-IP"]}})

    def send(ip, method, path, **options):
        start = time.monotonic()
        r = client.request(method, path, headers={"X-Real-IP": ip}, **options)
        return r.status_code, time.monotonic() - start

    return send


@pytest.fixture
def endless(client, su):
    """A view whose rows never end, for queries that take forever on any machine. `slow` has a create rule that reads all of it."""
    query = "with recursive t(id) as (select 1 union all select id + 1 from t) select id from t"
    r = client.post("/api/collections", headers=su, json={"name": "endless", "type": "view", "viewQuery": query, "listRule": ""})
    assert r.status_code == 200, r.text
    r = client.post("/api/collections", headers=su, json={
        "name": "slow", "createRule": "@collection.endless.id ?= @request.body.title", "fields": [{"type": "text", "name": "title"}]})  # fmt: skip
    assert r.status_code == 200, r.text


def ends_within(app, seconds, call):
    """Whether ``call`` ends in time. If not, its queries are interrupted, so that the test ends."""
    thread = threading.Thread(target=call)
    thread.start()
    thread.join(seconds)
    late = thread.is_alive()
    while thread.is_alive():
        for _, conn in list(app.db._readers):
            conn.interrupt()
        thread.join(0.002)
    return not late


# --- slow connections --------------------------------------------------------------------------


HEAD = b"POST /api/collections/public/records HTTP/1.1\r\nHost: x\r\n"
UNFINISHED = {
    "nothing": b"",
    "headers": b"GET /api/health HTTP/1.1\r\nHost: x\r\nX-A: ",
    "a json body": HEAD + b"Content-Type: application/json\r\nContent-Length: 1000\r\n\r\n{",
    "a form": HEAD + b"Content-Type: multipart/form-data; boundary=b\r\nContent-Length: 1000\r\n\r\n--b\r\n",
    "chunks": HEAD + b"Content-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n5\r\n{",
}


def test_requests_that_never_finish_hold_no_worker(server):
    port = server[1]
    connections = []
    try:
        for i in range(150):  # there are 40 workers
            connections.append(socket.create_connection(("127.0.0.1", port), 10))
            connections[-1].sendall(list(UNFINISHED.values())[i % len(UNFINISHED)])
        for _ in range(3):  # and some send a byte now and then
            for c in connections:
                c.sendall(b"a")
            assert visit(port) < 2
        assert visit(port, RECORDS) < 2
    finally:
        for c in connections:
            c.close()


def test_the_server_recovers_when_its_connections_ran_out(server):
    resource = pytest.importorskip("resource")
    if not hasattr(resource, "prlimit"):
        pytest.skip("needs Linux")
    process, port = server
    visit(port)
    limit = len(os.listdir(f"/proc/{process.pid}/fd")) + 20
    resource.prlimit(process.pid, resource.RLIMIT_NOFILE, (limit, resource.prlimit(process.pid, resource.RLIMIT_NOFILE)[1]))
    connections = [socket.create_connection(("127.0.0.1", port), 10) for _ in range(60)]
    time.sleep(0.5)
    for c in connections:
        c.close()
    assert visit(port) < 10
    assert process.poll() is None


# --- slow queries ------------------------------------------------------------------------------


def test_a_slow_list_ends(app, ask, endless, monkeypatch):
    monkeypatch.setattr("pybase.tools.dbx.QUERY_SECONDS", 0.5)
    for path in ("/api/collections/endless/records", "/api/collections/endless/records?filter=id=0", "/api/collections/endless/records?sort=-id"):
        assert ends_within(app, 5, lambda path=path: ask("10.0.0.1", "GET", path)), path


def test_a_slow_create_rule_ends(app, ask, endless, monkeypatch):
    monkeypatch.setattr("pybase.tools.dbx.QUERY_SECONDS", 0.5)
    assert ends_within(app, 5, lambda: ask("10.0.0.1", "POST", "/api/collections/slow/records", json={"title": "no"}))


def test_back_relations_in_expand_end(app, client, su, ask, targets, monkeypatch):
    """Each of 500 records looks through 20,000 others, again for each path."""
    monkeypatch.setattr("pybase.tools.dbx.QUERY_SECONDS", 0.5)
    assert client.patch("/api/collections/owned", headers=su, json={"listRule": "", "viewRule": ""}).status_code == 200
    with app.db.write() as tx:
        tx.executemany("INSERT INTO `public` (`id`, `title`) VALUES (?, '')", [(f"p{i:014}",) for i in range(20_000)])
        tx.executemany("INSERT INTO `owned` (`id`, `title`) VALUES (?, '')", [(f"o{i:014}",) for i in range(500)])
    paths = ",".join(f"public_via_next.x{i}" for i in range(80))
    assert ends_within(app, 5, lambda: ask("10.0.0.1", "GET", f"{OWNED}?perPage=500&expand={paths}"))


def test_all_lookups_of_expand_share_one_time_limit(app, client, su, ask, targets, monkeypatch):
    """Each lookup is short, and slow Python (here a hook) counts too."""
    monkeypatch.setattr("pybase.tools.dbx.QUERY_SECONDS", 0.5)
    for name in ("owned", "public"):
        assert client.patch(f"/api/collections/{name}", headers=su, json={"listRule": "", "viewRule": ""}).status_code == 200

    @app.on_record_enrich("owned", "public")
    def slow(e):
        time.sleep(0.03)
        e.next()

    with app.db.write() as tx:
        tx.executemany("INSERT INTO `owned` (`id`, `title`) VALUES (?, '')", [(f"o{i:014}",) for i in range(20)])
        tx.executemany("INSERT INTO `public` (`id`, `title`, `next`) VALUES (?, '', ?)", [(f"p{i:014}", f"o{i:014}") for i in range(20)])
    status, seconds = ask("10.0.0.1", "GET", f"{OWNED}?expand={'public_via_next.next.' * 3}")
    assert status == 200 and seconds < 3  # 0.6 for each of the 6 steps and for the page


def test_many_ids_are_looked_up_quickly(app, client, su, ask, targets):
    """SQLite takes quadratic time for many named parameters, and no time limit ends that."""
    for name in ("owned", "public"):
        assert client.patch(f"/api/collections/{name}", headers=su, json={"listRule": "", "viewRule": ""}).status_code == 200
    r = client.post("/api/collections", headers=su, json={"name": "tagged", "createRule": "@request.body.many.title != 'x'", "fields": [
        {"type": "relation", "name": "many", "maxSelect": 100_000, "collectionId": app.find_collection("public")["id"]}]})  # fmt: skip
    assert r.status_code == 200, r.text
    with app.db.write() as tx:
        tx.executemany("INSERT INTO `owned` (`id`, `title`) VALUES (?, '')", [(f"o{i:014}",) for i in range(100)])
        tx.executemany("INSERT INTO `public` (`id`, `title`, `next`) VALUES (?, '', ?)", [(f"p{i:014}", f"o{i % 100:014}") for i in range(40_000)])
    status, seconds = ask("10.0.0.1", "GET", f"{OWNED}?perPage=200&expand=public_via_next")
    assert status == 200 and seconds < 5
    r = client.get(f"{OWNED}/o{0:014}?expand=public_via_next").json()
    assert len(r["expand"]["public_via_next"]) == 400
    status, seconds = ask("10.0.0.1", "POST", "/api/collections/tagged/records", json={"many": [f"p{i:014}" for i in range(20_000)]})
    assert status == 200 and seconds < 5


def test_slow_requests_from_a_few_addresses_leave_room_for_others(ask, endless, monkeypatch):
    monkeypatch.setattr("pybase.tools.dbx.QUERY_SECONDS", 3)
    with ThreadPoolExecutor(40) as pool:
        for i in range(40):
            pool.submit(ask, f"10.0.0.{i % 4}", "GET", "/api/collections/endless/records")
        time.sleep(0.5)
        status, seconds = ask("10.0.1.1", "GET", "/api/health")
    assert status == 200 and seconds < 1


def test_one_ipv6_connection_cannot_take_all_workers(ask, endless, monkeypatch):
    monkeypatch.setattr("pybase.tools.dbx.QUERY_SECONDS", 3)
    with ThreadPoolExecutor(45) as pool:
        for i in range(45):  # each from another /64 of the same /48
            pool.submit(ask, f"2001:db8:1:{i}::1", "GET", "/api/collections/endless/records")
        time.sleep(0.5)
        status, seconds = ask("2001:db8:2::1", "GET", "/api/health")
    assert status == 200 and seconds < 1


# --- expensive work ----------------------------------------------------------------------------


def test_many_logins_at_once_leave_room_for_others(ask):
    login = {"identity": "nobody@example.com", "password": "x" * 20}
    with ThreadPoolExecutor(60) as pool:
        logins = [pool.submit(ask, f"10.0.0.{i}", "POST", "/api/collections/users/auth-with-password", json=login) for i in range(60)]
        time.sleep(0.05)
        status, seconds = ask("10.0.1.1", "GET", "/api/health")
        assert {f.result()[0] for f in logins} == {400}
    assert status == 200 and seconds < 5


def test_long_values_are_checked_quickly(client, su, ask):
    r = client.post("/api/collections", headers=su, json={
        "name": "checked", "createRule": "@request.body.tags:each != 'admin' && @request.body.tags:length > 0", "listRule": "", "fields": [
            {"type": "select", "name": "tags", "maxSelect": 2, "values": ["a", "admin"]},
            {"type": "text", "name": "code", "pattern": "^(a|b|ab)*c$"},
        ]})  # fmt: skip
    assert r.status_code == 200, r.text
    url = "/api/collections/checked/records"
    for body in ({"tags": ["a"] * 50_000 + ["admin"]}, {"tags": ["a"] * 50_000}, {"tags": ["a"], "code": "ab" * 2500}):
        status, seconds = ask("10.0.0.1", "POST", url, json=body)
        assert status in (200, 400) and seconds < 3, str(body)[:40]
    pattern = "%a" * 5000 + "%b"
    for flt in (f"tags ~ '{pattern}'", " || ".join(["tags:each = 'a'"] * 200), "(" * 5000 + "tags = 'a'" + ")" * 5000):
        status, seconds = ask("10.0.0.1", "GET", url, params={"filter": flt})
        assert status in (200, 400) and seconds < 3, flt[:20]


# --- writes ------------------------------------------------------------------------------------


def test_batches_of_strangers_do_not_block_other_writes(app, ask, targets, endless):
    app.save_settings({"batch": {"enabled": True, "timeout": 1}})
    body = {"requests": [{"method": "POST", "url": "/api/collections/slow/records", "body": {"title": "no"}}]}
    with ThreadPoolExecutor(20) as pool:
        batches = [pool.submit(ask, f"10.0.0.{i}", "POST", "/api/batch", json=body) for i in range(8)]
        time.sleep(0.3)
        writes = [pool.submit(ask, "10.0.1.1", "POST", RECORDS, json={"title": "a"}) for _ in range(5)]
        assert {f.result()[0] for f in writes} == {200}
        assert {f.result()[0] for f in batches} == {400}
    assert max(f.result()[1] for f in writes) < 4


def test_a_large_cascade_does_not_block_readers(app, client, su, ask, targets):
    fields = client.get("/api/collections/public", headers=su).json()["fields"]
    fields = [f | {"cascadeDelete": True} if f["name"] == "next" else f for f in fields]
    assert client.patch("/api/collections/public", headers=su, json={"fields": fields}).status_code == 200
    top = targets["owned"].id
    with app.db.write() as tx:
        tx.executemany("INSERT INTO `public` (`id`, `title`, `next`) VALUES (?, '', ?)", [(f"p{i:014}", top) for i in range(3000)])
    delete = threading.Thread(target=client.delete, args=(f"{OWNED}/{top}",), kwargs={"headers": su})
    delete.start()
    time.sleep(0.1)
    for path in ("/api/health", RECORDS):
        status, seconds = ask("10.0.0.1", "GET", path)
        assert status == 200 and seconds < 2, path
    delete.join()
    assert app.records("public").all() == []


# --- memory ------------------------------------------------------------------------------------


FORM = HEAD + b"Content-Type: multipart/form-data; boundary=b\r\nContent-Length: 20000200\r\n\r\n--b\r\nContent-Disposition: form-data; name=\"title\""
LARGE = {
    "json": HEAD + b"Content-Type: application/json\r\nContent-Length: 20000001\r\n\r\n",
    "chunks": HEAD + b"Content-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n%x\r\n" % 20_000_001,
    "a form field": FORM + b"\r\n\r\n",
    "a file": FORM + b"; filename=\"a\"\r\n\r\n",
}


@pytest.mark.skipif(not Path("/proc/self/statm").exists(), reason="reads the memory use from /proc")
@pytest.mark.parametrize("kind", LARGE)
def test_large_bodies_at_the_same_time_take_little_memory(server, kind):
    process, port = server
    used = lambda: int(Path(f"/proc/{process.pid}/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")  # noqa: E731
    visit(port)
    before, connections = used(), []
    try:
        for _ in range(6):  # their end is missing, so that they all wait
            c = socket.create_connection(("127.0.0.1", port), 1)
            connections.append(c)
            try:
                c.sendall(LARGE[kind] + b"a" * 20_000_000)
            except TimeoutError:  # the server doesn't read more than it has room for
                assert kind != "a file"
        time.sleep(0.5)
        assert visit(port) < 2
        assert used() - before < 60_000_000
        small = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        small.request("POST", RECORDS, json.dumps({"title": "a"}), {"Content-Type": "application/json"})
        assert small.getresponse().status == 200
        small.close()
    finally:
        for c in connections:
            c.close()


def test_many_uploads_at_once_do_not_wait_for_each_other(server):
    """Together they're larger than the memory for one address, and each file is small enough to stay in memory."""
    part = b'--b\r\nContent-Disposition: form-data; name="f"; filename="a"\r\n\r\n' + b"x" * 900_000 + b"\r\n"

    def upload(_):
        conn = http.client.HTTPConnection("127.0.0.1", server[1], timeout=20)
        conn.request("POST", RECORDS, part * 3 + b"--b--\r\n", {"Content-Type": "multipart/form-data; boundary=b"})
        return conn.getresponse().status

    with ThreadPoolExecutor(40) as pool:
        assert set(pool.map(upload, range(40))) == {200}


def test_one_large_form_does_not_wait_for_itself(server, client, su):
    """It takes more than the memory for one address, and its files are too small to go to the disk."""
    fields = [{"type": "file", "name": "f", "maxSelect": 999, "maxSize": 1_000_000}]
    r = client.post("/api/collections", headers=su, json={"name": "albums", "createRule": "", "fields": fields})
    assert r.status_code == 200, r.text
    part = b'--b\r\nContent-Disposition: form-data; name="f"; filename="a"\r\n\r\n' + b"x" * 60_000 + b"\r\n"
    conn = http.client.HTTPConnection("127.0.0.1", server[1], timeout=20)
    conn.request("POST", "/api/collections/albums/records", part * 600 + b"--b--\r\n", {"Content-Type": "multipart/form-data; boundary=b"})
    assert conn.getresponse().status == 200


def test_large_bodies_wait_for_each_other(ask, targets, monkeypatch):
    large = {"title": "a", "more": "x" * 20_000_000}
    with ThreadPoolExecutor(4) as pool:
        assert {f.result()[0] for f in [pool.submit(ask, "10.0.0.1", "POST", RECORDS, json=large) for _ in range(4)]} == {200}
    monkeypatch.setattr("pybase.apis.router.BODY_WAIT", 0.1)
    for _ in range(3):  # what a request took is free again after it, also when it failed
        assert ask("10.0.0.1", "POST", RECORDS, content=b"{" * 20_000_000)[0] == 400
        assert ask("10.0.0.1", "POST", RECORDS, json=large)[0] == 200


def test_the_limits_forget_old_visitors(app, ask, monkeypatch):
    now = [time.monotonic()]
    monkeypatch.setattr("pybase.tools.limiter.time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr("pybase.core.record.bcrypt.checkpw", lambda *_: False)
    app.save_settings({"rateLimits": {"enabled": True, "rules": [{"label": "/api/", "duration": 10, "maxRequests": 300}]}})
    for i in range(200):
        login = {"identity": f"nobody{i}@example.com", "password": "x"}
        assert ask(f"10.0.0.{i}", "POST", "/api/collections/users/auth-with-password", json=login)[0] == 400
        assert ask(f"10.0.0.{i}", "POST", "/api/collections/users/request-otp", json={"email": login["identity"]})[0] in (200, 403)
    size = lambda: len(json.dumps([str(k) for k in app.limiter._windows]))  # noqa: E731
    assert size() > 10_000
    now[0] += 3700
    ask("10.0.1.1", "GET", "/api/health")
    assert size() < 1000


def test_one_address_cannot_take_all_realtime_connections(client, app):
    app.save_settings({"trustedProxy": {"headers": ["X-Real-IP"]}})
    places = app.subscriptions.places = Shares(10, 3)
    for _ in range(3):
        assert places.try_take(("10.0.0.1", "site 10.0.0.1"))
    r = client.get("/api/realtime", headers={"X-Real-IP": "10.0.0.1"})
    assert (r.status_code, r.json()["message"]) == (429, "Too many open realtime connections.")
    for _ in range(12):  # a closed one gives its place back
        with client.stream("GET", "/api/realtime", headers={"X-Real-IP": "10.0.0.2"}) as r:
            assert r.status_code == 200
    assert places._used == 3 and not app.subscriptions.clients()


def test_the_server_raises_its_limit_of_open_files(app, tmp_path, monkeypatch):
    resource = pytest.importorskip("resource")
    hard = resource.getrlimit(resource.RLIMIT_NOFILE)[1]
    limits = {"now": (1024, hard)}
    monkeypatch.setattr(resource, "getrlimit", lambda _: limits["now"])
    monkeypatch.setattr(resource, "setrlimit", lambda _, new: limits.update(now=new))
    assert Broker().places.total == 512
    serve._allow_more_files()
    assert limits["now"] == (serve.MAX_FILES if hard == resource.RLIM_INFINITY else min(hard, serve.MAX_FILES), hard)


def test_uploads_stop_before_the_disk_is_full(client, app, docs, monkeypatch):
    free = {"free": (200 << 20) + 100}
    monkeypatch.setattr("shutil.disk_usage", lambda path: SimpleNamespace(**free))
    url = "/api/collections/docs/records"
    assert client.post(url, files={"one": ("a.txt", b"x" * 50)}).status_code == 200
    before = sorted(app.storage.root.rglob("*"))
    r = client.post(url, files={"one": ("a.txt", b"x" * 200)})
    assert (r.status_code, r.json()["message"]) == (507, "The server has no room left for files.")
    assert sorted(app.storage.root.rglob("*")) == before
    free["free"] = 1000
    assert client.post(url, json={}).status_code == 200  # everything else still works
