"""Rate limits: rules, audiences, client IPs, and the ways around them that must not work."""

import asyncio
import secrets

import pytest
from starlette.testclient import TestClient

from pybase.apis import new_asgi
from pybase.apis.rate_limit import find_rule
from pybase.core.app import App
from pybase.core.tokens import new_auth_token
from pybase.tools import limiter as limiter_module
from pybase.tools.limiter import Budget, RateLimiter, Shares

POSTS = "/api/collections/posts/records"


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = 1000.0

        def monotonic(self):
            return self.now

    c = Clock()
    monkeypatch.setattr(limiter_module, "time", c)
    return c


@pytest.fixture
def posts(client, su):
    client.post("/api/collections", headers=su, json={"name": "posts", "listRule": "", "createRule": "", "fields": [{"type": "text", "name": "t"}]})


def limit(client, su, *rules, **extra):
    rules = [{"audience": "", "duration": 10, "maxRequests": 2, **r} for r in rules]
    r = client.patch("/api/settings", headers=su, json={"rateLimits": {"enabled": True, "rules": rules, **extra}})
    assert r.status_code == 200, r.text


def codes(call, n):
    return [call().status_code for _ in range(n)]


def at(app, ip):
    return TestClient(new_asgi(app), client=(ip, 1))


def test_limiter_windows(clock):
    r = RateLimiter()
    assert [r.allow("a", 2, 10) for _ in range(3)] == [True, True, False]
    assert r.allow("b", 2, 10)
    clock.now += 10
    assert r.allow("a", 2, 10)
    clock.now += 100
    r.allow("c", 1, 1)
    assert len(r._windows) == 1  # finished windows are dropped, so memory doesn't grow


def test_budget(clock):
    b = Budget(burst=2, rate=0.5)
    b.spend("a", 3)
    assert not b.left("a") and b.left("b")
    clock.now += 2
    assert not b.left("a")
    clock.now += 1
    assert b.left("a")
    for i in range(1500):
        b.spend(i, 0.1)
        clock.now += 1
    assert len(b._debts) <= 1001  # what has been paid back is forgotten


def test_shares_leave_room_for_the_next_visitor():
    async def run():
        shares, inside, done = Shares(40, 10), [], asyncio.Event()

        async def visit(address, site=None):
            async with shares.place((address, site or f"site {address}")):
                inside.append(address)
                await done.wait()

        async def arrive(count, *who):
            tasks = [asyncio.create_task(visit(*who)) for _ in range(count)]
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            return tasks

        tasks = await arrive(20, "a")
        assert inside.count("a") == 10
        for name in "bcd":
            tasks += await arrive(20, name)
        assert len(inside) < 40
        tasks += await arrive(1, "e")
        assert inside.count("e") == 1
        cancelled = await arrive(1, "a")
        cancelled[0].cancel()
        done.set()
        await asyncio.gather(*tasks)
        assert [inside.count(n) for n in "abcde"] == [20, 20, 20, 20, 1]  # nobody is forgotten

        inside.clear()
        done.clear()
        tasks = []
        for i in range(40):  # many addresses of one site
            tasks += await arrive(1, f"s{i}", "site")
        assert len(inside) == 20
        done.set()
        await asyncio.gather(*tasks)
        assert (shares._used, shares._held, shares._waiting) == (0, {}, {})

    asyncio.run(run())


def test_shares_of_different_sizes():
    async def run():
        shares = Shares(100, 20)
        a, b = ("a", "site a"), ("b", "site b")
        await shares.take(a, 90)  # any amount, when nobody else is there
        with pytest.raises(TimeoutError):
            await shares.take(b, 6, seconds=0.01)
        shares.give_back(a, 90)
        await shares.take(a, 30)  # more than `each`, but its only one
        with pytest.raises(TimeoutError):
            await shares.take(a, 1, seconds=0.01)
        await shares.take(a, 5, held=30)  # the same one grows
        shares.give_back(a, 5)
        await shares.take(b, 15)
        await shares.take(b, 5)
        with pytest.raises(TimeoutError):
            await shares.take(b, 1, seconds=0.01)
        later = asyncio.create_task(shares.take(b, 10))
        await asyncio.sleep(0)
        shares.give_back(b, 15)
        await later
        shares.give_back(a, 30)
        shares.give_back(b, 15)
        assert (shares._used, shares._held, shares._waiting) == (0, {}, {})

    asyncio.run(run())


def test_shares_take_turns():
    async def run():
        shares, order = Shares(2, 1), []

        async def visit(address):
            async with shares.place((address, f"site {address}")):
                order.append(address)
                await asyncio.sleep(0)

        await asyncio.gather(*(visit(a) for a in "aaaabb"))
        assert order == list("aababa") or order == list("ababaa")

    asyncio.run(run())


def test_a_place_given_to_a_cancelled_request_is_free_again():
    async def run():
        shares = Shares(2, 1)
        first = shares.place(("a", "site a"))
        await first.__aenter__()
        waiting = asyncio.create_task(shares.place(("a", "site a")).__aenter__())
        await asyncio.sleep(0)
        await first.__aexit__(None, None, None)  # hands the place over
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
        assert (shares._used, shares._waiting) == (0, {})

    asyncio.run(run())




def test_find_rule_prefers_the_most_specific():
    rules = [{"label": x, "audience": a} for x, a in (("/api/", ""), ("*:create", ""), ("posts:create", "@guest"), ("POST /api/x", ""))]
    labels = ["posts:create", "*:create", "POST /api/collections/posts/records", "/api/collections/posts/records"]
    assert find_rule(rules, labels, ("", "@guest"))["label"] == "posts:create"
    assert find_rule(rules, labels, ("", "@auth"))["label"] == "*:create"
    assert find_rule(rules, ["GET /api/y", "/api/y"], ("", "@auth"))["label"] == "/api/"
    assert find_rule(rules[1:], ["GET /other", "/other"], ("", "@auth")) is None


def test_on_for_new_installs_only(tmp_path):
    app = App(tmp_path / "new")
    app.bootstrap()
    body = {"identity": "a@example.com", "password": "x"}
    login = lambda: TestClient(new_asgi(app)).post("/api/collections/users/auth-with-password", json=body)  # noqa: E731
    assert codes(login, 3) == [400, 400, 429]
    with app.db.write() as tx:
        tx.execute("DELETE FROM `_params`")  # a database from before settings were stored
    app.bootstrap()
    assert app.settings["rateLimits"]["enabled"] is False
    app.close()


def test_proxy_warning_is_logged_once(client, su, posts, caplog):
    limit(client, su, {"label": "*:create", "maxRequests": 1})
    for _ in range(4):
        client.post(POSTS, json={}, headers={"X-Forwarded-For": "1.1.1.1"})
    assert len([r for r in caplog.records if "trustedProxy" in r.message]) == 1


def test_limits_and_reset(client, app, su, posts, clock):
    limit(client, su, {"label": "*:create"})
    assert codes(lambda: client.post(POSTS, json={}), 3) == [200, 200, 429]
    assert client.post(POSTS, json={}).json() == {"data": {}, "message": "Too Many Requests.", "status": 429}
    assert client.get(POSTS).status_code == 200  # other actions aren't affected
    assert codes(lambda: client.post(POSTS, json={}, headers=su), 5) == [200] * 5  # superusers aren't limited
    assert at(app, "10.0.0.9").post(POSTS, json={}).status_code == 200  # each client has its own count
    clock.now += 10
    assert client.post(POSTS, json={}).status_code == 200


def test_login_guesses_are_limited(client, app, su):
    limit(client, su, {"label": "*:auth"})
    url, body = "/api/collections/{}/auth-with-password", {"identity": "a@example.com", "password": "wrong"}
    assert codes(lambda: client.post(url.format("users"), json=body), 2) == [400, 400]
    # not by the collection's id or another spelling, and not with a made up token or proxy header
    for name in ("users", "_pb_users_auth_", "USERS"):
        for headers in ({}, {"Authorization": "x.y.z"}, {"X-Forwarded-For": "1.2.3.4"}):
            assert client.post(url.format(name), json=body, headers=headers).status_code == 429


def test_login_guesses_from_many_addresses_are_limited(client, app, su, monkeypatch):
    client.patch("/api/settings", headers=su, json={"trustedProxy": {"headers": ["X-Real-IP"]}})
    email, password = f"{secrets.token_hex(6)}@example.com", secrets.token_hex(8)
    app.records("users").create({"email": email, "password": password})
    monkeypatch.setattr("pybase.core.record.bcrypt.checkpw", lambda given, _: given == password.encode())  # 300 real checks are slow

    def login(ip, guess, identity=email):
        body = {"identity": identity, "password": guess}
        return client.post("/api/collections/users/auth-with-password", json=body, headers={"X-Real-IP": ip}).status_code

    assert login("10.0.0.1", password) == 200  # the owner's own device
    assert [login(f"10.1.{i // 250}.{i % 250}", "wrong-guess") for i in range(300)][-1] == 429
    assert login("10.0.0.1", password) == 200  # a stranger can't lock the owner out
    unknown = "nobody@example.com"  # the answer doesn't show which accounts exist
    assert [login(f"10.2.{i // 250}.{i % 250}", "wrong-guess", unknown) for i in range(300)][-1] == 429


def test_login_guesses_from_one_address_do_not_block_other_devices(client, app, su, monkeypatch):
    limit(client, su, {"label": "*:auth", "maxRequests": 1000})
    email, password = f"{secrets.token_hex(6)}@example.com", secrets.token_hex(8)
    app.records("users").create({"email": email, "password": password})
    client.patch("/api/collections/users", headers=su, json={"authAlert": {"enabled": False}})  # devices are remembered anyway
    monkeypatch.setattr("pybase.core.record.bcrypt.checkpw", lambda given, _: given == password.encode())
    login = lambda ip, guess, identity=email: at(app, ip).post(  # noqa: E731
        "/api/collections/users/auth-with-password", json={"identity": identity, "password": guess}
    ).status_code
    assert login("10.0.0.1", password) == 200
    for ip in ("10.0.0.1", "10.0.0.2"):
        assert [login(ip, "wrong-guess") for _ in range(20)] == [400] * 20
    assert [login("10.0.0.2", password), login("10.0.0.2", password, email.upper())] == [429, 429]  # not even the right one
    assert [login("10.0.0.1", password), login("10.0.0.3", password)] == [200, 200]  # a known device, and a new one


def test_audience(client, app, su, posts, user_auth):
    limit(client, su, {"label": "posts:create", "audience": "@guest", "maxRequests": 1}, {"label": "/api/", "maxRequests": 50})
    assert codes(lambda: client.post(POSTS, json={}), 2) == [200, 429]
    assert codes(lambda: client.post(POSTS, json={}, headers=user_auth), 3) == [200] * 3


def test_a_batch_is_not_a_way_around(client, su, posts):
    client.patch("/api/settings", headers=su, json={"batch": {"enabled": True}})
    limit(client, su, {"label": "*:create"})
    item = {"method": "POST", "url": POSTS, "body": {}}
    r = client.post("/api/batch", json={"requests": [item] * 3})
    assert r.json()["data"]["requests"]["2"]["response"]["status"] == 429
    assert client.get(POSTS).json()["totalItems"] == 0


def test_slow_queries_of_one_client_do_not_block_others(client, su, monkeypatch):
    import time
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setattr("pybase.tools.dbx.QUERY_SECONDS", 3)
    client.patch("/api/settings", headers=su, json={"trustedProxy": {"headers": ["X-Real-IP"]}})
    # its first rows are quick, but counting all of them never ends
    query = "with recursive t(id) as (select 1 union all select id + 1 from t) select id from t"
    r = client.post("/api/collections", headers=su, json={"name": "slow", "type": "view", "viewQuery": query, "listRule": ""})
    assert r.status_code == 200, r.text
    with ThreadPoolExecutor(45) as pool:
        for _ in range(45):
            pool.submit(client.get, "/api/collections/slow/records", headers={"X-Real-IP": "10.0.0.1"})
        time.sleep(0.5)
        start = time.monotonic()
        assert client.get("/api/health", headers={"X-Real-IP": "10.0.0.2"}).status_code == 200
        waited = time.monotonic() - start
    assert waited < 1


def test_many_parallel_requests_of_one_client_all_work(client, posts):
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(60) as pool:
        assert set(pool.map(lambda _: client.get(POSTS).status_code, range(120))) == {200}


def test_client_ips(client, app, su, posts):
    limit(client, su, {"label": "*:create"}, excludedIPs=["10.1.0.0/16", "10.2.0.1"])
    assert codes(lambda: at(app, "10.1.2.3").post(POSTS, json={}), 4) == [200] * 4
    assert codes(lambda: at(app, "10.2.0.1").post(POSTS, json={}), 4) == [200] * 4
    # one IPv6 customer has a whole /64, and ::ffff:1.2.3.4 is 1.2.3.4
    assert [at(app, f"2001:db8::{i}").post(POSTS, json={}).status_code for i in range(1, 4)] == [200, 200, 429]
    assert at(app, "2001:db8:0:1::1").post(POSTS, json={}).status_code == 200
    assert [at(app, ip).post(POSTS, json={}).status_code for ip in ("9.9.9.9", "::ffff:9.9.9.9", "9.9.9.9")] == [200, 200, 429]


def test_trusted_proxy(client, app, su, posts):
    limit(client, su, {"label": "*:create", "maxRequests": 1})
    send = lambda value: client.post(POSTS, json={}, headers={"X-Forwarded-For": value}).status_code  # noqa: E731
    assert [send("1.1.1.1"), send("2.2.2.2")] == [200, 429]  # ignored until it's trusted
    client.patch("/api/settings", headers=su, json={"trustedProxy": {"headers": ["X-Forwarded-For"]}})
    # the proxy appends the real address, so what the client wrote in front doesn't count
    assert [send("3.3.3.3"), send("9.9.9.9, 3.3.3.3"), send("4.4.4.4"), send("junk, 4.4.4.4")] == [200, 429, 200, 429]


def test_limits_follow_a_renamed_collection(client, app, su, posts):
    limit(client, su, {"label": "posts:create"}, {"label": "/api/", "maxRequests": 99})
    assert client.patch("/api/collections/posts", headers=su, json={"name": "articles"}).status_code == 200
    assert codes(lambda: client.post("/api/collections/articles/records", json={}), 3) == [200, 200, 429]


def test_custom_routes_are_limited(app, su):
    from pybase.apis import new_router

    router = new_router()
    router.get("/hello")(lambda e: e.json(200, {}))
    with TestClient(new_asgi(app, router)) as client:
        limit(client, su, {"label": "GET /hello"})
        assert codes(lambda: client.get("/hello"), 3) == [200, 200, 429]


def test_email_changes_are_always_limited(client, app):
    """Even with rate limits off: the caller picks who gets the mail."""
    sent = []
    app.on_mailer_send()(lambda e: sent.append(e.message.to))
    rec = app.records("users").create({"email": "a@example.com", "password": secrets.token_hex(8)})
    auth = {"Authorization": new_auth_token(rec)}
    new = iter(f"victim{i}@example.com" for i in range(99))
    assert codes(lambda: client.post("/api/collections/users/request-email-change", json={"newEmail": next(new)}, headers=auth), 7) == [204] * 5 + [429] * 2
    assert len(sent) == 5


@pytest.mark.parametrize("config, path", [
    ({"enabled": True, "rules": []}, ("rules",)), ({"rules": [{"label": "/api/", "maxRequests": 0, "duration": 1}]}, ("rules", "0", "maxRequests")),
    ({"rules": [{"label": "a", "maxRequests": 1, "duration": 1, "audience": "x"}]}, ("rules", "0", "audience")),
    ({"rules": [{"label": "a", "maxRequests": 1, "duration": 1}] * 2}, ("rules", "1", "label")), ({"excludedIPs": ["1.2.3"]}, ("excludedIPs", "0")),
])  # fmt: skip
def test_settings(client, su, config, path):
    r = client.patch("/api/settings", headers=su, json={"rateLimits": config})
    data = r.json()["data"]["rateLimits"]
    for key in path:
        data = data[key]
    assert (r.status_code, data["code"][:11]) == (400, "validation_")


def test_rules_are_type_checked(client, su):
    for rule in ({"label": 1}, {"label": "a", "maxRequests": "2"}, {"label": "a", "duration": True}):
        assert client.patch("/api/settings", headers=su, json={"rateLimits": {"rules": [rule]}}).status_code == 400


def test_head_counts_as_get(client, su, posts):
    # every GET route also answers HEAD: it must not be a way around the per-action limits
    limit(client, su, {"label": "*:list"})
    assert codes(lambda: client.head(POSTS), 3) == [200, 200, 429]
    assert client.get(POSTS).status_code == 429  # one count for both
