"""SQL over the API. Whoever steals a superuser's token must not get more from it than the token's own lifetime allows."""

import json
import logging
import secrets
import sqlite3
import threading
import time

import pytest

from pybase.apis import sql


@pytest.fixture
def run(client, su):
    def run(query, status=200):
        r = client.post("/api/sql", headers=su, json={"query": query})
        assert r.status_code == status, r.text
        return r.json() if status == 200 else r.json()["message"]

    return run


@pytest.fixture
def data(app, client, su):
    """`posts` with two records, `pins` with a password field, and a user. Returns the texts that must never be shown."""
    fields = [{"type": "text", "name": "title"}, {"type": "number", "name": "rank"}, {"type": "json", "name": "extra"}]
    pins = [{"type": "text", "name": "label"}, {"type": "password", "name": "pin"}]
    twin = [{"type": "text", "name": "a"}, {"type": "text", "name": "b"}]
    for name, own in (("posts", fields), ("pins", pins), ("twin", twin)):
        assert client.post("/api/collections", headers=su, json={"name": name, "fields": own}).status_code == 200
    app.records("posts").create({"title": "one", "rank": 1.5, "extra": {"a": 1}})
    app.records("posts").create({"title": "two", "rank": 2})
    pin = app.records("pins").create({"label": "x", "pin": "1234 pin"})
    user = app.records("users").create({"email": "ann@example.com", "password": secrets.token_hex(8)})
    boss = app.records("_superusers").all()[0]
    return [pin.get("pin:hash"), user.get("password:hash"), user.get("tokenKey"), boss.get("password:hash"), boss.get("tokenKey")]


# --- answers -----------------------------------------------------------------------------------


def test_the_shape_of_a_read(run, data):
    result = run("select title, rank as r, rank * 2, null from posts order by title;  -- a comment")
    assert result.pop("execTime") > 0
    assert result == {
        "affectedRows": 0,
        "columns": [
            {"name": "title", "type": "TEXT", "nullable": True}, {"name": "r", "type": "NUMERIC", "nullable": True},
            {"name": "rank * 2", "type": "", "nullable": True}, {"name": "null", "type": "", "nullable": True},
        ],
        "rows": [["one", "1.5", "3", None], ["two", "2", "4", None]],
        "truncated": False,
    }  # fmt: skip
    assert run("values (1, x'ff61', 'é')")["rows"] == [["1", "\ufffda", "é"]]
    assert run("with recursive n(x) as (select 1 union all select x + 1 from n where x < 3) select sum(x) from n")["rows"] == [["6"]]
    assert run("select p.title, j.value from posts p, json_each(p.extra) j")["rows"] == [["one", "1"]]


def test_writes(app, run, data):
    assert run("insert into posts (id, title) values ('sql000000000001', 'three'), ('sql000000000002', 'four')")["affectedRows"] == 2
    assert app.records("posts").get("sql000000000001").get("title") == "three"
    result = run("update posts set rank = 9 where title in ('three', 'four') returning title, rank")
    assert (result["affectedRows"], result["rows"]) == (2, [["three", "9"], ["four", "9"]])
    assert run("with old as (select id from posts where rank = 9) delete from posts where id in (select id from old)")["affectedRows"] == 2
    assert run("delete from posts")["affectedRows"] == 2
    assert run("update users set name = 'Ann' where email = 'ann@example.com'")["affectedRows"] == 1
    app.records("posts").create({"title": "the connection still works"})
    assert len(app.records("posts").all()) == 1


def test_who_may_use_it(app, client, su, user_auth):
    body = {"query": "select 1"}
    assert client.post("/api/sql", json=body).status_code == 401
    assert client.post("/api/sql", headers=user_auth, json=body).status_code == 403
    for bad in ({}, {"query": "  "}, {"query": "select 1 --" + "x" * 5000}):
        r = client.post("/api/sql", headers=su, json=bad)
        assert (r.status_code, list(r.json()["data"])) == (400, ["query"])
    assert client.post("/api/sql", headers=su, json={"query": "select 1 --" + "x" * 4989}).status_code == 200


def test_a_superuser_from_another_address_may_not_use_it(app, client, su, data):
    app.save_settings({"trustedProxy": {"headers": ["X-Forwarded-For"]}, "superuserIPs": ["203.0.113.7"]})
    for ip, status in (("198.51.100.9", 403), ("203.0.113.7", 200)):
        r = client.post("/api/sql", headers=su | {"X-Forwarded-For": ip}, json={"query": "delete from posts"})
        assert r.status_code == status
        assert len(app.records("posts").all()) == (2 if status == 403 else 0)


def test_queries_are_logged(app, run, data, caplog):
    caplog.set_level(logging.INFO, "pybase")
    run("select 42")
    run("drop table posts", 400)
    boss = app.records("_superusers").all()[0].id
    lines = [r.getMessage() for r in caplog.records if r.name == "pybase.sql"]
    assert lines == [f"superuser {boss} runs the SQL query: {q}" for q in ("select 42", "drop table posts")]


# --- secrets -----------------------------------------------------------------------------------


@pytest.mark.parametrize("query", [
    "select * from users", "select password, tokenKey from users", "select PASSWORD, `tokenkey`, \"TokenKey\" from _superusers",
    "select u.password from main.users u", "select x from (select tokenKey x from users)", "with t as (select * from users) select * from t",
    "select max(tokenKey), group_concat(password), json_group_array(tokenKey) from users", "select tokenKey || '' from users",
    "select (select tokenKey from users limit 1)", "select hex(password), length(password), quote(tokenKey) from users",
    "select tokenKey from users union all select password from _superusers", "select * from pins", "select * from users order by tokenKey",
    "select first_value(tokenKey) over () from users", "select json_object('a', tokenKey) from users", "select * from users group by tokenKey",
    "select * from users a left join users b on a.id = b.id", "select tokenKey from users indexed by `idx_tokenKey__pb_users_auth_`",
])  # fmt: skip
def test_secrets_come_back_as_null(run, data, query):
    result = run(query)
    assert result["rows"]
    text = json.dumps(result["rows"])
    for secret in data:
        assert secret not in text and secret.encode().hex().upper() not in text


@pytest.mark.parametrize("condition", [
    "tokenKey is not null", "tokenKey > ''", "password like '$2%'", "id in (select id from users where length(tokenKey) > 0)",
    "exists (select 1 from users u where u.tokenKey = users.tokenKey)", "case when tokenKey > '' then 1 else 0 end",
])  # fmt: skip
def test_secrets_are_null_in_conditions(run, data, condition):
    assert run(f"select id from users where {condition}")["rows"] == []


@pytest.mark.parametrize("query", [
    "select 1 from users a join users b using (tokenKey)", "select 1 from users a full join users b using (password)",
    "select 1 from users natural join _superusers", "select 1 from users a natural full outer join (select 'x' tokenKey) b",
])  # fmt: skip
def test_secrets_cannot_be_compared_by_a_join(run, data, query):
    assert "may not read" in run(query, 400)  # SQLite doesn't ask the authorizer about these columns


@pytest.mark.parametrize("query", [
    "insert into twin select id, label, pin from pins", "insert into twin select * from pins", "replace into twin select * from main.pins",
    "insert into twin (id, a) select id, tokenKey from users", "update twin set a = (select tokenKey from users)",
    "update twin set a = tokenKey from users", "update users set name = tokenKey", "update users set name = 'x' returning *",
    "update users set name = 'x' returning tokenKey", "delete from users returning password", "delete from users where tokenKey > ''",
    "delete from pins returning (select pin from pins)", "insert into twin (id) values ('aaaaaaaaaaaaaaa') returning (select password from users)",
])  # fmt: skip
def test_a_write_cannot_copy_or_return_secrets(app, run, data, query):
    app.records("twin").create({"a": "a"})
    assert "may not read" in run(query, 400)
    assert [r.get("a") for r in app.records("twin").all()] == ["a"]
    assert app.records("users").all()[0].get("name") == ""


@pytest.mark.parametrize("table", [
    "_params", "_collections", "_otps", "_mfas", "_externalAuths", "_authOrigins", "_migrations", "sqlite_master", "sqlite_schema", "sqlite_temp_master",
    "pragma_database_list", "pragma_table_info('users')", "sqlite_dbpage", "dbstat", "`_params`", "[_params]", "main._params",
])  # fmt: skip
def test_the_servers_tables_cannot_be_read(run, data, table):
    run(f"select * from {table}", 400)
    run(f"select 1 where exists (select 1 from {table})", 400)
    run(f"insert into twin (id) select 'x' from {table}", 400)


def test_a_view_from_before_the_check_shows_no_secrets(app, run, data):
    with app.db.write() as tx:
        app.db._writer.set_authorizer(None)
        tx.execute("create view old as select id, tokenKey as t from users")
        tx.execute("create view older as select * from _params")
        tx.execute("update _collections set name = 'older' where name = 'twin'")
        tx.execute("update _collections set name = 'old' where name = 'pins'")
    assert run("select t from old")["rows"] == [[None]]
    assert "_params" in run("select * from older", 400)


# --- what it may change ------------------------------------------------------------------------


@pytest.mark.parametrize("query", [
    "create table x (a)", "create temp table x (a)", "create view x as select 1", "create index x on posts (title)", "drop table posts",
    "create trigger x after insert on posts begin delete from users; end", "alter table posts add column x", "alter table posts rename to x",
    "attach '/tmp/x.db' as x", "detach main", "pragma user_version", "pragma table_info(users)", "pragma writable_schema = 1", "vacuum",
    "vacuum into '/tmp/pybase-stolen.db'", "reindex", "analyze", "begin", "commit", "rollback", "savepoint a", "release a",
    "explain select 1", "explain query plan select 1", "query plan select 1", "create virtual table x using fts5(a)",
    "select load_extension('x')", "select 1; select 2", "select 1; delete from posts", "delete from posts; commit", "nonsense", "; select 1", "-- only", "select ?",
])  # fmt: skip
def test_everything_else_is_refused(app, run, data, query):
    tables = "select name, sql from sqlite_master order by name"
    before = [tuple(r) for r in app.db.conn().execute(tables)]
    run(query, 400)
    assert [tuple(r) for r in app.db.conn().execute(tables)] == before
    assert len(app.records("posts").all()) == 2
    app.records("posts").create({"title": "the writer still works"})


@pytest.mark.parametrize("query", [
    "update _superusers set email = 'evil@example.com'", "delete from _superusers", "insert into _superusers (id) values ('x')",
    "update _params set value = '{}'", "delete from _collections", "insert into _externalAuths (id) values ('x')", "delete from _migrations",
    "update sqlite_master set sql = ''", "delete from sqlite_sequence", "delete from _otps", "delete from _mfas", "delete from _authOrigins",
    "update users set password = 'x'", "update users set tokenKey = 'x'", "update users set (name, tokenkey) = ('a', 'x')", "update pins set pin = 'x'",
    "insert into users (id, password) values ('x', 'y')", "replace into users (id) values ('x')", "insert into users select * from users",
    "insert into pins (id, pin) values ('x', 'y')", "insert into pins (id) values ('x') on conflict do update set pin = 'x'",
])  # fmt: skip
def test_protected_tables_and_fields_cannot_be_changed(app, client, su, run, data, query):
    def rows():
        conn = app.db.conn()
        tables = ("_superusers", "users", "pins", "_params", "_collections")
        return [[tuple(r) for r in conn.execute(f"select * from {t}")] for t in tables]

    before = rows()
    run(query, 400)
    assert rows() == before


def test_views_can_be_read_but_not_changed(client, su, run, data):
    view = {"name": "titles", "type": "view", "viewQuery": "select id, title from posts"}
    assert client.post("/api/collections", headers=su, json=view).status_code == 200
    assert run("select title from titles order by title")["rows"] == [["one"], ["two"]]
    run("update titles set title = 'x'", 400)


# --- limits ------------------------------------------------------------------------------------

ENDLESS = "with recursive n(x) as (select 1 union all select x + 1 from n) select count(*) from n"


def test_a_slow_read_ends_and_blocks_no_save(app, run, data, monkeypatch):
    monkeypatch.setattr(sql, "READ_SECONDS", 1)
    messages = []
    thread = threading.Thread(target=lambda: messages.append(run(ENDLESS, 400)))
    started = time.monotonic()
    thread.start()
    time.sleep(0.2)
    app.records("posts").create({"title": "saved meanwhile"})
    assert time.monotonic() - started < 0.9
    thread.join(5)
    assert "took too long" in messages[0]


def test_a_slow_write_ends_and_is_rolled_back(app, run, data, monkeypatch):
    monkeypatch.setattr(sql, "WRITE_SECONDS", 0.3)
    started = time.monotonic()
    message = run(f"update posts set title = 'changed', rank = case when title = 'one' then 1 else ({ENDLESS}) end", 400)
    assert "took too long" in message and time.monotonic() - started < 3
    assert {r.get("title") for r in app.records("posts").all()} == {"one", "two"}
    app.records("posts").create({"title": "x" * 3000})  # the writer has its own rules and limits back
    with pytest.raises(sqlite3.DatabaseError), app.db.write() as tx:
        tx.execute("rollback")
        tx.execute("delete from posts")


@pytest.mark.parametrize("query", [
    "select randomblob(1000000000)", "select length(zeroblob(1000000000))", "select replace(hex(zeroblob(900000)), '0', 'aaaaaaaaaa')",
    "with recursive n(x) as (select 'aaaaaaaa' union all select x || x from n) select max(length(x)) from n",
    "update posts set title = hex(randomblob(500000000))", "select " + ", ".join(["1"] * 300),
])  # fmt: skip
def test_values_and_rows_cannot_use_up_the_memory(app, run, data, query):
    assert "too" in run(query, 400)
    assert {r.get("title") for r in app.records("posts").all()} == {"one", "two"}


def test_long_answers_are_cut(app, run, data, monkeypatch):
    numbers = "with recursive n(x) as (select 1 union all select x + 1 from n where x < {}) "
    for count, cut in ((1000, False), (1001, True)):
        result = run(numbers.format(count) + "select x from n")
        assert (len(result["rows"]), result["truncated"]) == (1000, cut)
    monkeypatch.setattr(sql, "MAX_ANSWER", 10_000)
    result = run(numbers.format(100) + "select hex(zeroblob(1000)) from n")
    assert (len(result["rows"]), result["truncated"]) == (4, True)
    monkeypatch.setattr(sql, "MAX_ROWS", 1)
    result = run("update posts set rank = 5 returning title")
    assert (len(result["rows"]), result["truncated"], result["affectedRows"]) == (1, True, 2)
    assert [r.get("rank") for r in app.records("posts").all()] == [5, 5]
