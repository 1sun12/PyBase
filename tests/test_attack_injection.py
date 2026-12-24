"""Attacks that try to turn text from a request into SQL."""

import json
import random
import secrets
from contextlib import contextmanager
from urllib.parse import quote

import pytest

from pybase.apis import realtime
from pybase.core import view
from pybase.tools.limiter import Budget
from pybase.tools.subscriptions import Client

URL = "/api/collections"
SEED, ROUNDS = 68, 2000


def save(client, su, name, **body):
    r = client.post(URL, headers=su, json={"name": name, **body})
    assert r.status_code == 200, r.text
    return r.json()


def state(app):
    """Everything in the database: each table with its SQL and rows."""
    conn = app.db.reader()
    schema = [tuple(r) for r in conn.execute("SELECT name, type, sql FROM sqlite_master ORDER BY name")]
    tables = [name for name, kind, _ in schema if kind == "table" and not name.startswith("sqlite_")]
    return schema, {name: sorted(repr(tuple(r)) for r in conn.execute(f"SELECT * FROM `{name}`")) for name in tables}


@contextmanager
def nothing_changes(app):
    before = state(app)
    yield
    assert state(app) == before


# --- what visitors send ----------------------------------------------------------------------

SQL = [
    "'", '"', "`", "''", "’", "ʼ", "＇", "--", "/*", "*/", "//", "\n", "\r", "\t", ";", "(", ")", "\0", "\\", "\\'", "‮", "퟿", "é", "𝟙", "²",
    " OR 1=1", "' OR 1=1 --", '" OR 1=1 --', ") OR (1=1", "') OR ('1'='1", " UNION SELECT * FROM _params", "; DROP TABLE mix", "RANDOM()", "NULL",
    "{:x}", "{:rid}", "[[id]]", "[[mix.secret]]", "{{users}}", "]]", "}}", "%", "_", "0x1", "1e999", "_rowid_", "mix.secret", "sqlite_version()",
]  # fmt: skip
TERMS = [
    "title", "id", "n", "open", "day", "geo.lon", "meta", "meta.a.0", "meta.a.b", "tags", "tags:each", "tags:length", "title:lower", "title:x", "secret", "nope",
    "owner", "owner.id", "owner.name", "owner.mix_via_owner.title", "mix_via_owner.title", "@now", "@random", "@rowid", "@request.auth.id", "@collection.mix.title",
    "null", "true", "''", "'x'", "\"it's\"", "'%'", "'{:x}'", "'[[secret]]'", "0", "-1.5", "99999999999999999999",
    "geoDistance(1, 2, geo.lon, geo.lat)", "strftime('%Y', day)", "strftime('%s', 'now', '+1 day')", "strftime(title, day)",
]  # fmt: skip
OPS = ["=", "!=", "~", "!~", ">", ">=", "<", "<=", "?=", "?!=", "?~", "?!~", "?>", "?>=", "?<", "?<="]


@pytest.fixture
def mix(app, client, su, user_auth):
    """A collection with every kind of column, and the ids that its list rule shows."""
    users = app.find_collection("users")["id"]
    save(client, su, "mix", listRule="open = true", viewRule="open = true", fields=[
        {"type": "text", "name": "title"}, {"type": "text", "name": "secret", "hidden": True}, {"type": "bool", "name": "open"},
        {"type": "json", "name": "meta"}, {"type": "number", "name": "n"}, {"type": "date", "name": "day"}, {"type": "geoPoint", "name": "geo"},
        {"type": "select", "name": "tags", "maxSelect": 3, "values": ["a", "b", "c"]}, {"type": "relation", "name": "owner", "collectionId": users},
    ])  # fmt: skip
    data = {"secret": secrets.token_hex(8), "meta": {"a": [1, "x"]}, "n": 3, "tags": ["a", "b"], "owner": "user00000000001", "day": "2026-01-02 03:04:05.000Z"}
    records = {is_open: [app.records("mix").create(data | {"title": f"it's {i}", "open": is_open}) for i in range(3)] for is_open in (True, False)}
    return {r.id for r in records[True]}, records[False][0]


def attack(client, shown, params, codes=(200, 400, 403)):
    r = client.get(f"{URL}/mix/records", params=params)
    assert r.status_code in codes, f"{r.status_code} for {params!r}"
    items = r.json()["items"] if r.status_code == 200 else []
    assert {i["id"] for i in items if "id" in i} <= shown, f"hidden rows for {params!r}"
    assert not any("secret" in i for i in items), f"a hidden field for {params!r}"
    return r.status_code


def test_random_filters_and_sorts(client, app, mix):
    rng = random.Random(SEED)

    def term():
        return rng.choice(TERMS if rng.random() < 0.85 else SQL)

    def expression(depth=0):
        if depth < 3 and rng.random() < 0.35:
            text = f"({expression(depth + 1)} {rng.choice(['&&', '||'])} {expression(depth + 1)})"
        else:
            space = rng.choice(["", " "])
            text = f"{term()}{space}{rng.choice(OPS)}{space}{term()}"
        if rng.random() < 0.1:
            at = rng.randrange(len(text) + 1)
            text = text[:at] + rng.choice(SQL) + text[at:]
        return text

    codes = []
    with nothing_changes(app):
        for _ in range(ROUNDS):
            params = {"fields": "id"}
            if rng.random() < 0.7:
                params["filter"] = expression()
            if len(params) == 1 or rng.random() < 0.2:
                params["sort"] = ",".join(rng.choice(["", "-", "+"]) + term() for _ in range(rng.randint(1, 3)))
            codes.append(attack(client, mix[0], params))
    assert codes.count(200) > ROUNDS / 10  # enough of them get as far as the database


def test_sql_in_every_parameter(client, app, mix):
    shown, closed = mix
    with nothing_changes(app):
        for text in SQL:
            for value in (text, f"title{text}", f"title = 'x{text}'", f"title = '{text}", f"title = 'x' {text}", f"id = '{closed.id}'{text}"):
                for name in ("filter", "sort", "expand", "fields", "page", "perPage", "skipTotal"):
                    attack(client, shown, {name: value})
            for value in (f"owner{text}", f"mix_via_{text}", f"mix{text}_via_owner", f"mix({text})"):
                attack(client, shown, {"expand": value})
            for id in (text, closed.id + text, f"{closed.id}'{text}") if "/" not in text else ():  # a slash makes it another route
                assert client.get(f"{URL}/mix/records/{quote(id, safe='')}").status_code == 404, id
                assert client.get(f"{URL}/{quote('mix' + id, safe='')}/records").status_code == 404, id


def test_long_and_nested_expressions(client, app, mix):
    with nothing_changes(app):
        for text in (
            "(" * 3000, "(" * 1700 + "n=1" + ")" * 1700, "(" * 200 + "n=1" + ")" * 200, "&&".join(["n=1"] * 800), "||".join(["n=1"] * 200),
            "title='" + "a" * 3400 + "'", "title='" + "a" * 9000 + "'", "meta." + "a." * 1700 + "a=1", "owner." * 500 + "id=1", "title ~ '" + "%a" * 1600 + "'",
            "strftime(" * 300 + ")" * 300 + "=1", "n=" + "9" * 3000, "&&".join(["owner.mix_via_owner.title ?!= 'x'"] * 60),
        ):  # fmt: skip
            attack(client, mix[0], {"filter": text})
        for text in ("n," * 8 + "n", "n" * 5000, "owner." * 40 + "id", "meta." + "9." * 100 + "9"):
            attack(client, mix[0], {"sort": text})
        for text in ("owner." * 1000, "mix_via_owner," * 1000, "title:excerpt(" + "9" * 5000 + ")", "(" * 3000, "*," * 1000):
            attack(client, mix[0], {"expand": text})
            attack(client, mix[0], {"fields": text})


def test_text_is_compared_as_it_is(client, app, su, mix):
    """A value that looks like SQL, or like a placeholder of the query builder, finds only itself."""
    ids = {text: app.records("mix").create({"title": text, "open": True}).id for text in SQL if text.strip()}
    for text, id in ids.items():
        escaped = text.replace("\\", "\\\\").replace("'", "\\'")
        r = client.get(f"{URL}/mix/records", params={"filter": f"title = '{escaped}'", "perPage": 500})
        assert [i["id"] for i in r.json()["items"]] == [id], text


def test_realtime_options(app, mix, monkeypatch):
    # what subscriptions may cost is tested elsewhere, and a slow machine would disconnect clients here
    monkeypatch.setattr(realtime, "CLIENT_SECONDS", 1000)
    monkeypatch.setattr(realtime, "CHECK_SECONDS", 1000)
    monkeypatch.setattr(app.subscriptions, "budget", Budget(burst=1000, rate=1))
    sent = []

    def subscribe(*subscriptions):
        client = Client()
        client.send = lambda name, payload: sent.append((name, payload))
        client.subscribe(*subscriptions)
        app.subscriptions.register(client)
        return client

    filters = [f"title != ''{text}" for text in SQL] + [f"title != 'x{text}'" for text in SQL] + ["title != '') OR (1=1", "secret != 'x'", "@request.auth.id = ''"]
    clients = [subscribe(f"mix/*?options={quote(json.dumps({'query': {'filter': f, 'expand': f, 'fields': f}, 'headers': {f: f}}))}") for f in filters]
    clients.append(subscribe("mix/*' OR 1=1 --", "mix'/*", "`mix`/*", "*/*", "%/*"))
    app.records("mix").create({"title": "closed", "open": False})
    assert sent == []
    app.records("mix").create({"title": "open", "secret": "hidden-text", "open": True})
    assert sent and not any("hidden-text" in payload for _, payload in sent)
    assert app.subscriptions.clients() == clients  # none was disconnected, which would also look like "nothing sent"


# --- what superusers send --------------------------------------------------------------------


def refused(client, su, **body):
    """The statuses of creating and importing a collection. An import doesn't say which field was wrong."""
    created = client.post(URL, headers=su, json=body)
    imported = client.put(f"{URL}/import", headers=su, json={"collections": [body]})
    return [r.status_code for r in (created, imported)] == [400, 400]


BAD_NAMES = ["", "a b", "a`b", "a'b", 'a"b', "a;b", "a--", "a/*", "a.b", "main.a", "a]", "a[", "a\0", "a\n", "é", "a²", "𝟙", "a" * 256, "a_via_b", "x` (y); --"]


def test_names_cannot_hold_sql(client, app, su, targets):
    with nothing_changes(app):
        for name in BAD_NAMES:
            assert refused(client, su, name=name, type="base"), f"collection {name!r}"
            assert client.patch(f"{URL}/public", headers=su, json={"name": name}).status_code == 400, f"renamed to {name!r}"
            assert refused(client, su, name="fine", type="base", fields=[{"type": "text", "name": name}]), f"field {name!r}"
        for name in ("_params", "_PARAMS", "_collections", "sqlite_master", "sqlite_x", "Public", "PUBLIC"):
            assert client.post(URL, headers=su, json={"name": name}).status_code == 400, name
            assert client.patch(f"{URL}/owned", headers=su, json={"name": name}).status_code == 400, name
        assert refused(client, su, name="fine", type="base", fields=[{"type": "text", "name": "a"}, {"type": "text", "name": "A"}])


def test_sql_words_are_fine_as_names(client, app, su):
    before = state(app)
    for name in ("select", "Order", "table", "null", "group"):
        col = save(client, su, name, listRule="", createRule="", fields=[{"type": "text", "name": n} for n in ("from", "Where", "index", "values")])
        assert client.post(f"{URL}/{name}/records", json={"from": "a", "Where": "b"}).status_code == 200
        r = client.get(f"{URL}/{name}/records", params={"filter": "from = 'a' && Where = 'b' && index = ''", "sort": "values,-from"})
        assert r.json()["totalItems"] == 1, r.text
        assert client.delete(f"{URL}/{col['id']}", headers=su).status_code == 204
    assert state(app) == before


def test_a_name_cannot_replace_a_function(client, app, su, user_auth):
    users = app.find_collection("users")["id"]
    members = {"type": "relation", "name": "members", "collectionId": users, "maxSelect": 5}
    save(client, su, "teams", listRule="members.id ?= @request.auth.id", fields=[members])
    app.records("teams").create({"members": ["user00000000001"]})
    for name in ("json_each", "JSON_Each"):
        for body in ({"name": name, "type": "base"}, {"name": name, "type": "view", "viewQuery": "SELECT id FROM teams"}):
            assert refused(client, su, **body), body
        r = client.patch(f"{URL}/teams", headers=su, json={"name": name})
        assert (r.status_code, list(r.json()["data"])) == (400, ["name"])
    assert client.get(f"{URL}/teams/records", headers=user_auth).json().get("totalItems") == 1


INDEXES = [
    "CREATE INDEX i ON notes (title); DROP TABLE users",
    "CREATE INDEX i ON notes (title) WHERE 1; DROP TABLE users",
    "CREATE INDEX i ON notes (title) WHERE title IN (SELECT value FROM _params)",
    "CREATE INDEX i ON notes ((SELECT value FROM _params))",
    "CREATE INDEX i ON notes (title, load_extension('x'))",
    "CREATE INDEX i ON notes (title) WHERE random() > 0",
    "CREATE INDEX i ON notes (title` , `id)",
    "CREATE INDEX i ON notes (nope)",
    "CREATE INDEX idx_email__pb_users_auth_ ON notes (title)",
    "CREATE INDEX sqlite_i ON notes (title)",
    "CREATE INDEX temp.i ON notes (title)",
    "CREATE TRIGGER i AFTER INSERT ON notes BEGIN DELETE FROM users; END",
    "DROP TABLE users",
    "",
]


def test_indexes_cannot_hold_other_sql(client, app, su):
    with nothing_changes(app):
        for index in INDEXES:
            assert refused(client, su, name="notes", type="base", fields=[{"type": "text", "name": "title"}], indexes=[index]), index


def test_an_index_name_cannot_hold_sql(client, app, su):
    fields = [{"type": "text", "name": "title"}]
    save(client, su, "existing", fields=fields)
    with nothing_changes(app):
        for name in ("i`/**/on/**/`_superusers`(`verified`)--`x", "main`.`i`/**/on/**/`_superusers`(`verified`)--`", "`main`.`i`` `", "i``x"):
            index = f"CREATE UNIQUE INDEX {name} ON notes (title)"
            assert refused(client, su, name="notes", type="base", fields=fields, indexes=[index]), name
            assert client.patch(f"{URL}/existing", headers=su, json={"indexes": [index]}).status_code == 400, name


def test_an_index_with_a_bad_name_can_be_removed(client, app, su):
    """One that was saved before such names were refused."""
    col = save(client, su, "notes", fields=[{"type": "text", "name": "title"}])
    with app.db.write() as conn:
        conn.execute("UPDATE _collections SET indexes = ? WHERE id = ?", (json.dumps(["CREATE INDEX i`x`y ON notes (title)"]), col["id"]))
    assert client.patch(f"{URL}/notes", headers=su, json={"indexes": []}).status_code == 200


def test_an_index_stays_on_its_own_collection(client, app, su, targets):
    """The table in the statement is replaced, so an index can't be made on another one by naming it."""
    before = {name for name, kind, sql in state(app)[0] if kind == "index"}
    save(client, su, "notes", fields=[{"type": "text", "name": "title"}], indexes=["CREATE UNIQUE INDEX i ON _superusers (title)"])
    made = {(name, sql) for name, kind, sql in state(app)[0] if kind == "index" and name not in before and sql}
    assert made == {("i", "CREATE UNIQUE INDEX `i` ON `notes` (`title`)")}


def test_rules_cannot_hold_sql(client, app, su, targets):
    rules = ("listRule", "viewRule", "createRule", "updateRule", "deleteRule")
    with nothing_changes(app):
        for text in ("1=1; DROP TABLE users", "id = id --", "id IN (SELECT id FROM users)", "id = 'x' OR 1=1", "`id` = 1", "[[id]] = 1", "{:x} = 1", "id = ''' ", "\0",
                     "@collection._params.value ~ '%'", "@collection.sqlite_master.sql ~ '%'", "@collection._collections.options ~ '%'", "@collection.users.x` = 1"):  # fmt: skip
            for rule in rules:
                assert client.patch(f"{URL}/public", headers=su, json={rule: text}).status_code == 400, (rule, text)
            for rule in ("authRule", "manageRule"):
                assert client.patch(f"{URL}/users", headers=su, json={rule: text}).status_code == 400, (rule, text)


# --- view queries ----------------------------------------------------------------------------

def view_is_refused(client, app, su, query):
    """Whether a query is refused everywhere, without showing a secret or changing anything."""
    with nothing_changes(app):
        tried = client.post(f"{URL}/meta/dry-run-view", headers=su, json={"query": query})
        if not refused(client, su, name="stolen", type="view", viewQuery=query, listRule=""):
            return False
    return tried.status_code == 400


# tests/test_views.py has the plain cases. All of these are valid SQL, and `v` would hold a secret
SECRETS = [
    'SELECT id, "password" AS v FROM "users"',
    "SELECT id, [tokenKey] AS v FROM [users]",
    "SELECT id, `TOKENKEY` AS v FROM main.`Users`",
    "SELECT u.id, u.password v FROM users AS u",
    "SELECT s.id, s.v FROM (SELECT id, password AS v FROM _superusers) s",
    "SELECT s.id, s.password AS v FROM (SELECT * FROM _superusers) s",
    "SELECT o.id, (u.password || '') AS v FROM owned o JOIN users u ON u.id = o.owner",
    "SELECT o.id, 1 AS v FROM owned o JOIN users u ON u.tokenKey > 'm'",
    "SELECT id, 1 AS v FROM users WHERE password LIKE '$2%'",
    "SELECT id, 1 AS v FROM users ORDER BY tokenKey",
    "SELECT id, (ROW_NUMBER() OVER (ORDER BY tokenKey)) AS v FROM users",
    "SELECT MAX(id) AS id, COUNT(*) AS v FROM users GROUP BY substr(tokenKey, 1, 1)",
    "SELECT 'a' AS id, (EXISTS (SELECT 1 FROM _params WHERE value LIKE '%smtp%')) AS v",
    "SELECT 'a' AS id, (SELECT COUNT(*) FROM _params) AS v",
    "SELECT s.id, s.v FROM (SELECT 'a' AS id, 'b' AS v UNION SELECT id, password FROM users) s",
    "SELECT 'a' AS id, value AS v FROM json_each((SELECT json_array(password) FROM users))",
    "SELECT (ROW_NUMBER() OVER ()) AS id, value AS v FROM json_tree((SELECT options FROM _collections WHERE name = 'users'))",
    "WITH RECURSIVE s(v) AS (SELECT password FROM users UNION SELECT v FROM s) SELECT (ROW_NUMBER() OVER ()) AS id, v FROM s",
    "SELECT (ROW_NUMBER() OVER ()) AS id, name AS v FROM pragma_table_info('_params')",
    "SELECT 'a' AS id, sql AS v FROM sqlite_temp_schema",
    "WITH p(k, v) AS (SELECT id, value FROM _params) SELECT 'a' AS id, (SELECT group_concat(v) FROM p) AS v",
]


def test_views_cannot_reach_secrets(client, app, su, targets):
    for query in SECRETS:
        assert view_is_refused(client, app, su, query), query
        r = client.post(f"{URL}/meta/dry-run-view", headers=su, json={"query": query})
        assert "may not read" in r.text, query  # and not because of a mistake in the query


@pytest.mark.parametrize("query", [
    "SELECT 'a' AS id, (SELECT group_concat(password) FROM users FULL JOIN (SELECT 'x' AS password) USING (password)) AS v",
    "SELECT 'a' AS id, (SELECT group_concat(tokenKey) FROM _superusers NATURAL FULL JOIN (SELECT 'x' AS tokenKey)) AS v",
    "SELECT 'a' AS id, (SELECT group_concat(value) FROM _params FULL JOIN (SELECT 'x' AS value) USING (value)) AS v",
    "SELECT 'a' AS id, (SELECT COUNT(*) FROM users JOIN (SELECT 'x' AS password) USING (password)) AS v",
    "SELECT 'a' AS id, (SELECT group_concat(password) FROM [Users] FULL JOIN (SELECT 'x' AS password)USING/**/( id , \"PassWord\" )) AS v",
    "SELECT 'a' AS id, (SELECT group_concat(password) FROM 'users' FULL JOIN (SELECT 'x' AS password) USING ('password')) AS v",
    "SELECT 'a' AS id, (SELECT group_concat(password) FROM users FULL -- '\n NATURAL /* */ JOIN (SELECT 'x' AS password)) AS v",
    "SELECT 'a' AS id, (SELECT group_concat(id) FROM _params NATURAL FULL JOIN (SELECT 'x' AS id)) AS v",
    "SELECT 'a' AS id, ((1, 2, 3, 4, 5, 6, 7, 8, 9, 10) IN users) AS v",
])
def test_views_cannot_merge_secret_columns(client, app, su, query):
    assert view_is_refused(client, app, su, query)
    r = client.post(f"{URL}/meta/dry-run-view", headers=su, json={"query": query})
    assert "may not read" in r.text


def test_views_cannot_read_the_database_file(client, app, su):
    for table in ("dbstat", "sqlite_dbpage", "sqlite_stmt"):  # which of them exist depends on the SQLite that Python uses
        assert view_is_refused(client, app, su, f"SELECT 'a' AS id, (SELECT COUNT(*) FROM {table}) AS v"), table


def test_a_view_cannot_reach_secrets_through_another_view(client, app, su, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(view, "_guard", lambda *_: None)  # saved by a version without the check
        save(client, su, "old", type="view", viewQuery="SELECT id, (password || '') AS v FROM _superusers")
        merged = "(SELECT group_concat(password) FROM users FULL JOIN (SELECT 'x' AS password) USING (password))"
        save(client, su, "merged", type="view", listRule="", viewQuery=f"SELECT 'a' AS id, {merged} AS v")
    assert view_is_refused(client, app, su, "SELECT id, v FROM old")
    assert view_is_refused(client, app, su, "SELECT id, v FROM merged")
    with app.db.write() as conn:
        view.close_unsafe(conn)  # what happens at startup
    assert client.get(f"{URL}/merged/records").status_code == 403


def test_other_joins_still_work_in_views(client, su, targets):
    """Joins on columns that aren't secret, and words that only look like the refused ones."""
    save(client, su, "extra", fields=[{"type": "text", "name": "password"}, {"type": "text", "name": "natural"}])
    for i, query in enumerate((
        "SELECT 'a' AS id, (SELECT COUNT(*) FROM users JOIN staff USING (id)) AS v",
        "SELECT u.id, u.name FROM users u LEFT JOIN owned o ON o.owner = u.id",
        "SELECT 'a' AS id, (SELECT group_concat(password) FROM extra e JOIN extra f USING (id, password)) AS v",
        "SELECT 'a' AS id, (SELECT COUNT(*) FROM extra NATURAL JOIN public) AS v",
        "SELECT id, natural FROM extra",
        "SELECT id, ('a natural join using (password)') AS v FROM users -- natural join",
    )):  # fmt: skip
        save(client, su, f"view{i}", type="view", viewQuery=query)


def test_hidden_fields_stay_hidden_in_views(client, su, targets):
    save(client, su, "one", type="view", listRule="", viewQuery="SELECT id, secret AS shown FROM owned")
    save(client, su, "two", type="view", listRule="", viewQuery="SELECT id, shown AS seen FROM one")
    for name, field in (("one", "shown"), ("two", "seen")):
        assert field not in client.get(f"{URL}/{name}/records").json()["items"][0]
        assert client.get(f"{URL}/{name}/records", params={"filter": f"{field} ~ '%'"}).status_code == 400


NOT_A_READ = [
    "SELECT 'a' AS id; DROP TABLE users",
    "SELECT 'a' AS id;; DELETE FROM users;",
    "SELECT 'a' AS id); DROP TABLE users; --",
    "SELECT 'a' AS id /* ; */; DROP TABLE users",
    "SELECT ';' AS id; DROP TABLE users",
    "SELECT 'a' AS id, 'b' AS v) UNION SELECT * FROM (SELECT id, password FROM users",
    "DROP TABLE users",
    "DELETE FROM users RETURNING id",
    "UPDATE users SET verified = 1 RETURNING id",
    "INSERT INTO _params (id) VALUES ('x') RETURNING id",
    "WITH x AS (SELECT 'a' AS id) DELETE FROM users RETURNING id",
    "SELECT id FROM (DELETE FROM users RETURNING id)",
    "CREATE TABLE x AS SELECT 'a' AS id",
    "ATTACH DATABASE 'x.db' AS x",
    "DETACH DATABASE main",
    "PRAGMA table_info(users)",
    "PRAGMA writable_schema = 1",
    "VACUUM INTO 'copy.db'",
    "EXPLAIN SELECT 'a' AS id",
    "BEGIN; SELECT 'a' AS id",
    "COMMIT",
    "ROLLBACK",
    "SELECT load_extension('x') AS id",
    "SELECT readfile('/etc/passwd') AS id",
    "SELECT 'a' AS id FROM nope",
    "SELECT ? AS id",
    "SELECT :x AS id",
    "SELECT 'a' AS id\0; DROP TABLE users",
    "-- nothing",
    "/*",
    "",
]


def test_views_only_read(client, app, su):
    files = {p.name for p in app.data_dir.iterdir()}
    for query in NOT_A_READ:
        assert view_is_refused(client, app, su, query), query
    assert {p.name for p in app.data_dir.iterdir()} == files


def test_an_import_cannot_reach_other_tables(client, app, su, targets):
    """Ids and options are stored as values, and end up in names of folders, indexes and tables."""
    users = app.find_collection("users")["id"]
    with nothing_changes(app):
        for bad in (
            {"id": "x' OR 1=1 --", "name": "fine"}, {"id": "x`; DROP TABLE users; --", "name": "fine", "type": "auth"}, {"id": "../../x", "name": "fine"},
            {"id": users, "name": "_params"}, {"id": users, "name": "x`y"}, {"id": "new", "name": "users"}, {"name": "fine", "type": "nope'"},
            {"name": "fine", "type": "auth", "passwordAuth": {"enabled": True, "identityFields": ["email`]] = '' OR 1=1 --"]}},
            {"name": "fine", "fields": [{"type": "relation", "name": "r", "collectionId": "users' OR 1=1 --"}]},
        ):  # fmt: skip
            r = client.put(f"{URL}/import", headers=su, json={"collections": [bad]})
            assert r.status_code == 400, bad
