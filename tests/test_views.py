"""View collections, the dry run, collections import, and query time limits."""

import json
import sqlite3
import time

import pytest

from pybase.core import collection as C
from pybase.core import view
from pybase.core.fields import new_field
from pybase.tools import dbx
from pybase.tools.dbx import SelectQuery

ALL = [("text", "text"), ("bool", "bool"), ("url", "url"), ("select_one", "select"), ("select_many", "select"), ("file_one", "file"),
       ("file_many", "file"), ("number", "number"), ("email", "email"), ("datetime", "date"), ("json", "json"), ("created", "autodate"), ("updated", "autodate")]  # fmt: skip


@pytest.fixture
def demo(app):
    with app.db.write() as tx:
        for name in ("demo1", "demo2", "demo3", "demo4"):
            col = C.new_collection("base", name)
            for field, kind in ALL:
                extra = {"select": {"values": ["a", "b"]}, "autodate": {"onCreate": True}}.get(kind, {})
                C.add_field(col, new_field(kind, field, **extra, **({"maxSelect": 2} if field.endswith("_many") else {})))
            C.save(tx, col, auto_id=True)
    return {c["name"]: c for c in C.find_all(app.db.reader())}


def types(app, query):
    with app.db.write() as tx:
        before = C.find_all(tx)
        fields = view.fields_of(tx, query)
        assert tx.execute("SELECT count(*) FROM sqlite_master WHERE name LIKE '%temp%'").fetchone()[0] == 0 and C.find_all(tx) == before
    assert len({f["id"] for f in fields}) == len(fields)
    return {f["name"]: f["type"] for f in fields}


@pytest.mark.parametrize("query, expected", [
    ("""select
          -- it's a single line
          demo1.id, demo1.text,
          /* multi
           * line */
          demo1.url, demo1.created from/* no spaces */demo1
          -- before the join
          join demo2 ON ( demo2.id = demo1.id )
          where ( demo2.id = demo1.id )""", {"id": "text", "text": "text", "url": "url", "created": "autodate"}),
    ("""select "id", "created", [text], `bool`, "url", "select_one", "select_many", "file_one", "demo1"."file_many", `demo1`.`number` number_alias,
          "email", "datetime", "json", 'literal' as 'quoted' from demo1""",
     {"id": "text", "created": "autodate", "text": "text", "bool": "bool", "url": "url", "select_one": "select", "select_many": "select", "file_one": "file",
      "file_many": "file", "number_alias": "number", "email": "email", "datetime": "date", "json": "json", "quoted": "json"}),
    ("select a.id, b.id as bid, b.created from demo1 as a left join demo2 b", {"id": "text", "bid": "relation", "created": "autodate"}),
    ("""select a.id as id, b.id as bid, lj.id cid, ij.id as did, a.bool, _superusers.id as eid, _superusers.email
          from demo1 a, demo2 as b left join demo3 lj on lj.id = 123 inner join demo4 as ij on ij.id = 123 join _superusers
          where 1=1 group by a.id limit 10""",
     {"id": "text", "bid": "relation", "cid": "relation", "did": "relation", "bool": "bool", "eid": "relation", "email": "email"}),
    ("""select a.id, count(a.id) count, cast(a.id as int) i1, cast(a.id as integer) i2, cast(a.id as real) r1, cast(a.id as decimal) r2,
          cast(a.id as numeric) r3, cast(a.id as text) t, cast(a.id as bool) b1, cast(a.id as boolean) b2, avg(a.id) avg, sum(a.id) sum,
          total(a.id) total, min(a.id) min, max(a.id) max from demo1 a""",
     {"id": "text", "count": "number", "i1": "number", "i2": "number", "r1": "number", "r2": "number", "r3": "number", "t": "text", "b1": "bool",
      "b2": "bool", "total": "number", "avg": "json", "sum": "json", "min": "json", "max": "json"}),
    ("select id, CaSt( \n (case when count(a.id) = 1 then 21 else 0 end) \n aS iNt ) as n from demo1 a", {"id": "text", "n": "number"}),
    ("select distinct id as id2, id, 123 as custom from demo1", {"id2": "relation", "id": "text", "custom": "json"}),
    ("select a.id as id, a.text as x1, a.text as x2, b.text as x3 from demo1 a left join demo1 as b", {"id": "text", "x1": "text", "x2": "text", "x3": "text"}),
    ("select (ROW_NUMBER() OVER()) as id, 1 as one", {"id": "text", "one": "json"}),
    ("select a.id, a.email, a.verified, demo1.id relid from users a left join demo1;", {"id": "text", "email": "email", "verified": "bool", "relid": "relation"}),
    ("with t as (select id, text from demo1) select id, text from t", {"id": "text", "text": "json"}),
])  # fmt: skip
def test_fields(app, demo, query, expected):
    assert types(app, query) == expected


@pytest.mark.parametrize("query", [
    "", "test 123", "select id from missing", "select id, nope from demo1", "select a.id, a.* from demo1 a", "select * from (select 1 as id)", "select text from demo1",
    "select id from demo1; drop table demo1", "select 1 as id); drop table demo1; --", "drop table demo1", "delete from demo1", "select (1 as id",
    "insert into demo1 (id) values ('x') returning id", "pragma user_version = 5",
])  # fmt: skip
def test_bad_queries(client, app, su, demo, query):
    r = client.post("/api/collections/meta/dry-run-view", headers=su, json={"query": query})
    assert r.status_code == 400, r.text
    assert client.post("/api/collections", headers=su, json={"name": "v", "type": "view", "viewQuery": query}).status_code == 400
    assert C.has_table(app.db.reader(), "demo1") and not C.has_table(app.db.reader(), "v")
    assert app.db.reader().execute("PRAGMA user_version").fetchone()[0] == 0


def make_view(client, su, name, query, **kw):
    r = client.post("/api/collections", headers=su, json={"name": name, "type": "view", "viewQuery": query, "listRule": "", "viewRule": "", **kw})
    assert r.status_code == 200, r.text
    return r.json()


def items(client, name, **params):
    r = client.get(f"/api/collections/{name}/records", params=params)
    assert r.status_code == 200, r.text
    return json.loads(r.content, parse_constant=lambda c: pytest.fail(f"{c} isn't JSON"))["items"]


def test_records(client, app, su, demo):
    a, b = (app.records("demo1").create({"text": t, "number": n, "select_many": ["a", "b"], "bool": True}) for t, n in (("x", 1), ("y", 2)))
    made = make_view(client, su, "stats", "select id, id as demo, text, (number * 2) as double, select_many, bool from demo1")
    assert (made["viewQuery"], [f["name"] for f in made["fields"]]) == ("select id, id as demo, text, (number * 2) as double, select_many, bool from demo1", ["id", "demo", "text", "double", "select_many", "bool"])
    rows = items(client, "stats", sort="-text", expand="demo")
    assert [(r["id"], r["double"], r["bool"], r["select_many"], r["collectionName"]) for r in rows] == [(b.id, 4, True, ["a", "b"], "stats"), (a.id, 2, True, ["a", "b"], "stats")]
    assert rows[0]["expand"] == {}  # demo1 has no view rule, and the answer does not say that something is there
    client.patch("/api/collections/demo1", headers=su, json={"viewRule": ""})
    assert items(client, "stats", sort="-text", expand="demo")[0]["expand"]["demo"]["text"] == "y"
    assert [r["id"] for r in items(client, "stats", filter="double > 2 && select_many:each ?= 'a'")] == [b.id]
    assert client.get(f"/api/collections/stats/records/{a.id}").json()["text"] == "x"
    for method, path in (("POST", ""), ("PATCH", f"/{a.id}"), ("DELETE", f"/{a.id}")):
        assert client.request(method, f"/api/collections/stats/records{path}", headers=su, **({} if method == "DELETE" else {"json": {}})).status_code == 400
    assert client.delete("/api/collections/stats/truncate", headers=su).status_code == 400
    client.patch("/api/collections/stats", headers=su, json={"listRule": "text = 'x'"})
    assert [r["id"] for r in items(client, "stats")] == [a.id]


def test_ids_that_are_not_text(client, su, app, demo):
    app.records("demo1").create({"text": "x"})
    make_view(client, su, "v", "select count(*) as n, 7 as id from demo1")
    assert items(client, "v")[0] | {"collectionId": ""} == {"id": "7", "n": 1, "collectionName": "v", "collectionId": ""}
    assert client.get("/api/collections/v/records/7").status_code == 200


def test_strange_values_never_break_a_list(client, su):
    make_view(client, su, "v", "select 'a' as id, 9e999 as inf, cast(-9e999 as real) as ninf, x'ff00' as blob, '[NaN]' as nan, null as empty, '{\"a\":1}' as obj, 0.5 as f")
    (row,) = items(client, "v")
    assert (row["inf"], row["ninf"], row["nan"], row["empty"], row["obj"], row["f"]) == (None, 0, "[NaN]", None, {"a": 1}, 0.5)


@pytest.mark.parametrize("query", [
    "select id, (tokenKey || '') as k from users",
    "select id, password as p from users",
    "select id, password as p from _superusers",
    "select 'a' as id, value as v from _params",
    "select id, options as o from _collections",  # OAuth2 client secrets
    "select id, code as c from _otps",
    "select 'a' as id, sql as s from sqlite_master",
    "select 'a' as id, sql as s from sqlite_schema",
    "select u.id, (select group_concat(value) from _params) as v from users u",
    "with s as (select tokenKey as t from users) select 'a' as id, t from s",
    "select 'a' as id, file as f from pragma_database_list",  # the server's data path
])
def test_views_cannot_read_secrets(client, su, query):
    r = client.post("/api/collections", headers=su, json={"name": "v", "type": "view", "viewQuery": query})
    assert (r.status_code, r.json()["data"]["viewQuery"]["code"]) == (400, "validation_invalid_view_query"), r.text
    assert "may not read" in r.json()["data"]["viewQuery"]["message"]


def test_views_can_read_other_auth_fields(client, app, su):
    app.records("users").create({"email": "a@example.com", "password": "12345678"})
    make_view(client, su, "v", "select id, email, verified from users")
    assert items(client, "v")[0]["verified"] is False


def test_a_stored_view_that_reads_secrets_is_closed_at_startup(client, app, su, monkeypatch, caplog):
    user = app.records("users").create({"email": "a@example.com", "password": "12345678"})
    with monkeypatch.context() as m:
        m.setattr(view, "_guard", lambda *_: None)  # saved by a version without the check
        make_view(client, su, "v", "select id, (tokenKey || '') as k from users")
        make_view(client, su, "nested", "select id, k from v")
    make_view(client, su, "safe", "select id, verified from users")
    assert user.get("tokenKey") in client.get("/api/collections/v/records").text
    app.bootstrap()
    assert user.get("tokenKey") not in client.get("/api/collections/v/records").text
    for name in ("v", "nested"):
        assert client.get(f"/api/collections/{name}/records").status_code == 403
        assert client.get(f"/api/collections/{name}/records/{user.id}").status_code == 403
        assert any(f"'{name}'" in r.getMessage() and "users.tokenKey" in r.getMessage() for r in caplog.records)
    assert len(items(client, "safe")) == 1


def test_validation(client, su, demo):
    base = {"name": "v", "type": "view", "viewQuery": "select id from demo1"}
    for extra, key, code in (({"createRule": ""}, "createRule", "validation_nil"), ({"indexes": ["create index a on v (id)"]}, "indexes", "validation_indexes_not_supported"),
                             ({"viewQuery": "select 'a' as id union all select 'a'"}, "viewQuery", "validation_invalid_view_query"), ({"listRule": "nope = 1"}, "listRule", "validation_invalid_rule")):
        r = client.post("/api/collections", headers=su, json=base | extra)
        assert (r.status_code, r.json()["data"][key]["code"]) == (400, code)
    assert client.post("/api/collections", headers=su, json=base | {"name": "demo2"}).status_code == 400


def test_dry_run(client, app, su, user_auth, demo):
    url = "/api/collections/meta/dry-run-view"
    app.records("demo1").create({"text": "x"})
    body = client.post(url, headers=su, json={"query": "select id, text from demo1"}).json()
    assert [f["name"] for f in body["fields"]] == ["id", "text"] and [r["text"] for r in body["sample"]] == ["x"]
    assert client.post(url, json={"query": "x"}).status_code == 401 and client.post(url, headers=user_auth, json={"query": "x"}).status_code == 403
    assert client.post(url, headers=su, json={"query": "x" * 5001}).json()["data"]["query"]["code"] == "validation_length_too_long"


ENDLESS = "with recursive t(id) as (select 1 union all select id + 1 from t) select id from t where id < 0"


def test_slow_queries_are_stopped(client, app, su, monkeypatch):
    monkeypatch.setattr(view, "SAMPLE_SECONDS", 0.2)
    start = time.monotonic()
    r = client.post("/api/collections/meta/dry-run-view", headers=su, json={"query": ENDLESS})
    assert r.status_code == 400 and "too slow" in r.json()["message"] and time.monotonic() - start < 5
    app.records("users").create({"email": "a@example.com", "password": "12345678"})  # the write lock is free again
    monkeypatch.setattr(dbx, "QUERY_SECONDS", 0.2)
    with pytest.raises(sqlite3.OperationalError, match="interrupted"):
        SelectQuery(f"({ENDLESS})").all(app.db.reader())
    assert app.db.reader().execute("SELECT 1").fetchone()[0] == 1


def test_a_slow_dry_run_does_not_block_writes(client, app, su, monkeypatch):
    import threading

    monkeypatch.setattr(view, "SAMPLE_SECONDS", 3)
    preview = threading.Thread(target=client.post, args=("/api/collections/meta/dry-run-view",), kwargs={"headers": su, "json": {"query": ENDLESS}})
    preview.start()
    time.sleep(0.5)
    start = time.monotonic()
    app.records("users").create({"email": "a@example.com", "password": "12345678"})
    waited = time.monotonic() - start
    preview.join()
    assert waited < 1.5


@pytest.mark.parametrize("action", ["create", "update", "import"])
def test_saving_a_slow_view_does_not_block_writes(client, app, su, monkeypatch, action):
    import threading

    monkeypatch.setattr(view, "SAMPLE_SECONDS", 3)
    monkeypatch.setattr(view, "LOCKED_SECONDS", 0.2)
    make_view(client, su, "v", "select id from users")
    method, url, body = {
        "create": ("POST", "/api/collections", {"name": "slow", "type": "view", "viewQuery": ENDLESS}),
        "update": ("PATCH", "/api/collections/v", {"viewQuery": ENDLESS}),
        "import": ("PUT", "/api/collections/import", {"collections": [{"name": "slow", "type": "view", "viewQuery": ENDLESS}]}),
    }[action]
    responses = []
    saving = threading.Thread(target=lambda: responses.append(client.request(method, url, headers=su, json=body)))
    saving.start()
    time.sleep(0.5)
    start = time.monotonic()
    app.records("users").create({"email": "a@example.com", "password": "12345678"})
    waited = time.monotonic() - start
    saving.join()
    assert waited < 1.5
    assert responses[0].status_code == 400 and "too slow" in responses[0].text
    assert client.get("/api/collections/slow", headers=su).status_code == 404
    assert client.get("/api/collections/v", headers=su).json()["viewQuery"] == "select id from users"


def test_a_slow_view_of_an_imported_collection_is_stopped_soon(client, su, monkeypatch):
    monkeypatch.setattr(view, "LOCKED_SECONDS", 0.2)
    new = {"name": "fresh", "type": "base", "fields": [{"name": "text", "type": "text"}]}
    slow = ENDLESS.replace("where id < 0", "where id < 0 union all select id from fresh")
    start = time.monotonic()
    r = client.put("/api/collections/import", headers=su, json={"collections": [new, {"name": "v", "type": "view", "viewQuery": slow}]})
    assert r.status_code == 400 and "too slow" in r.text and time.monotonic() - start < 5
    good = {"name": "v", "type": "view", "viewQuery": "select id, text from fresh"}
    assert client.put("/api/collections/import", headers=su, json={"collections": [new, good]}).status_code == 204


def test_checking_a_query_does_not_run_it(app):
    query = "with m as materialized (select count(*) n from (" + ENDLESS + ")) select u.id, m.n from users u join m join m m2"
    with dbx.time_limit(app.db.reader(), 2):
        assert [f["name"] for f in view.fields_of(app.db.reader(), query)] == ["id", "n"]


def test_views_follow_their_collections(client, app, su, demo):
    app.records("demo1").create({"text": "x", "select_many": ["a", "b"]})
    make_view(client, su, "v", "select id, text, select_many from demo1")
    make_view(client, su, "w", "select id, text as again from v")
    col = client.get("/api/collections/demo1", headers=su).json()
    for f in col["fields"]:
        if f["name"] == "text":
            f["max"] = 77
        if f["name"] == "select_many":
            f["maxSelect"] = 1  # rebuilds the column under the view
    assert client.patch("/api/collections/demo1", headers=su, json={"fields": col["fields"]}).status_code == 200
    fields = {f["name"]: f for f in client.get("/api/collections/v", headers=su).json()["fields"]}
    assert (fields["text"]["max"], fields["select_many"]["maxSelect"]) == (77, 1)
    assert client.get("/api/collections/w", headers=su).json()["fields"][1]["max"] == 77  # a view of a view
    assert items(client, "v")[0]["select_many"] == "b" and items(client, "w")[0]["again"] == "x"
    without = [f for f in col["fields"] if f["name"] != "text"]
    assert client.patch("/api/collections/demo1", headers=su, json={"fields": without}).status_code == 400  # the view needs it
    renamed = [f | {"name": "label"} if f["name"] == "text" else f for f in col["fields"]]
    r = client.patch("/api/collections/demo1", headers=su, json={"fields": renamed})
    assert r.status_code == 400 and "error in view" in r.json()["message"]  # SQLite refuses it for stacked views
    assert client.patch("/api/collections/v", headers=su, json={"viewQuery": "select id, select_many from demo1"}).status_code == 400  # w needs text
    assert items(client, "v")[0]["text"] == "x" and items(client, "w")[0]["again"] == "x"
    both = [{"name": "demo1", "fields": renamed}, {"name": "v", "viewQuery": "select id, label as text, select_many from demo1"}]
    assert client.put("/api/collections/import", headers=su, json={"collections": both}).status_code == 204
    assert items(client, "w")[0]["again"] == "x"
    r = client.delete("/api/collections/v", headers=su)
    assert r.status_code == 400 and "existing view w" in r.json()["message"]
    assert client.delete("/api/collections/demo1", headers=su).status_code == 400
    assert [client.delete(f"/api/collections/{n}", headers=su).status_code for n in ("w", "v", "demo1")] == [204] * 3


def test_renaming_a_used_field_is_refused(client, app, su, demo):
    """SQLite allows it, and the view would go on with empty values."""
    app.records("demo1").create({"text": "x"})
    make_view(client, su, "v", "select id, text from demo1")
    fields = client.get("/api/collections/demo1", headers=su).json()["fields"]
    r = client.patch("/api/collections/demo1", headers=su, json={"fields": [f | {"name": "label"} if f["name"] == "text" else f for f in fields]})
    assert r.status_code == 400 and "the view 'v' uses it" in r.json()["message"]
    assert items(client, "v")[0]["text"] == "x" and app.records("demo1").all()[0].get("text") == "x"


def test_changing_a_view(client, app, su, demo):
    app.records("demo1").create({"text": "x"})
    make_view(client, su, "v", "select id, id as rel from demo1")
    r = client.patch("/api/collections/v", headers=su, json={"name": "v2", "viewQuery": "select a.id, a.text as rel, b.id as other from demo1 a left join demo2 b"})
    assert r.status_code == 200, r.text
    assert {f["name"]: f["type"] for f in r.json()["fields"]} == {"id": "text", "rel": "text", "other": "relation"}
    assert items(client, "v2")[0]["rel"] == "x" and not C.has_table(app.db.reader(), "v")
    assert client.patch("/api/collections/v2", headers=su, json={"viewQuery": "select id from missing"}).status_code == 400
    assert items(client, "v2")[0]["rel"] == "x"


def test_files_through_views(client, app, su, demo):
    r = client.post("/api/collections/demo1/records", headers=su, files=[("file_one", ("a.txt", b"one")), ("file_many", ("b.txt", b"two"))])
    rec = r.json()
    make_view(client, su, "v", "select (ROW_NUMBER() OVER()) as id, file_one as f1, file_many as f2 from demo1")
    make_view(client, su, "w", "select id, f1 as g1, f2 as g2 from v")
    assert client.get(f"/api/files/w/1/{rec['file_one']}").content == b"one"
    assert client.get(f"/api/files/w/1/{rec['file_many'][0]}").content == b"two"
    assert client.get("/api/files/w/1/nope.txt").status_code == 404


# --- import ----------------------------------------------------------------------------------


def do_import(client, su, collections, delete=False, status=204):
    r = client.put("/api/collections/import", headers=su, json={"collections": collections, "deleteMissing": delete})
    assert r.status_code == status, r.text
    return r.json() if status != 204 else None


def export(client, su):
    return client.get("/api/collections", headers=su, params={"perPage": 200}).json()["items"]


def test_import_round_trip(client, app, su, demo):
    rec = app.records("demo1").create({"text": "keep me"})
    make_view(client, su, "v", "select id, text from demo1")
    secret = app.find_collection("users")["options"]["authToken"]["secret"]
    before = export(client, su)
    for delete in (False, True):
        do_import(client, su, before, delete)
        after = export(client, su)
        strip = lambda cols: [{k: v for k, v in c.items() if k not in ("updated", "fields")} | {"f": [{**f, "id": ""} for f in c["fields"]]} for c in cols]  # noqa: E731
        assert strip(sorted(after, key=lambda c: c["id"])) == strip(sorted(before, key=lambda c: c["id"]))
    assert app.records("demo1").get(rec.id).get("text") == "keep me" and items(client, "v")[0]["text"] == "keep me"
    assert app.find_collection("users")["options"]["authToken"]["secret"] == secret
    assert client.get("/api/collections", headers=su).status_code == 200  # logins survive


def test_import_new_collections_in_any_order(client, app, su):
    one, two = "pbc_one", "pbc_two"
    do_import(client, su, [
        {"name": "w", "type": "view", "viewQuery": "select id, n from v", "listRule": ""},
        {"name": "v", "type": "view", "viewQuery": "select id, title as n from one"},
        {"id": one, "name": "one", "fields": [{"name": "title", "type": "text"}, {"name": "two", "type": "relation", "collectionId": two}]},
        {"id": two, "name": "two", "fields": [{"name": "one", "type": "relation", "collectionId": one}]},
    ])  # fmt: skip
    app.records("one").create({"title": "t"})
    assert items(client, "w")[0]["n"] == "t"


def test_import_refuses_bad_ids(client, app, su):
    for bad in ("../../x", "a b", "a/b", "x" * 101):
        do_import(client, su, [{"id": bad, "name": "fine", "fields": [{"name": "a", "type": "text"}]}], status=400)
    assert C.find(app.db.reader(), "fine") is None


def test_import_keeps_or_deletes_what_is_missing(client, app, su, demo, user_auth):
    rec = app.records("demo1").create({"text": "x", "number": 5})
    make_view(client, su, "v", "select id, text from demo2")
    part = [{"name": "demo1", "fields": [{"name": "text", "type": "text", "max": 9}, {"name": "extra", "type": "bool"}]}]
    do_import(client, su, part)
    names = {f["name"] for f in app.find_collection("demo1")["fields"]}
    assert {"text", "extra", "number", "url"} <= names and app.records("demo1").get(rec.id).get("number") == 5
    assert C.has_table(app.db.reader(), "demo2") and items(client, "v") == []
    do_import(client, su, part, delete=True)
    assert {f["name"] for f in app.find_collection("demo1")["fields"]} == {"id", "text", "extra"}
    assert app.records("demo1").get(rec.id).get("text") == "x"  # matched by name, so its data is kept
    left = {c["name"] for c in C.find_all(app.db.reader())}
    assert left == {"demo1", "_superusers", "_mfas", "_otps", "_externalAuths", "_authOrigins"}
    assert client.post("/api/collections/users/auth-refresh", headers=user_auth).status_code == 401  # its account is gone


def test_failed_imports_change_nothing(client, app, su, demo):
    rec = app.records("demo1").create({"text": "x"})
    make_view(client, su, "v", "select id, text from demo1")
    before = export(client, su)
    good = {"name": "fine", "fields": [{"name": "a", "type": "text"}]}
    for bad in ({"name": "demo9", "listRule": "nope = 1"}, {"name": "a`; drop table users; --"}, {"name": "x", "fields": [{"name": "a b", "type": "text"}]},
                {"name": "x", "fields": [{"name": "r", "type": "relation", "collectionId": "missing"}]}, {"name": "x", "type": "view", "viewQuery": "select id from nope"},
                {"name": "_migrations"}, {"name": "DEMO2", "id": "other"}, {"name": "demo1", "fields": [{"name": "t", "type": "nope"}]},
                {"name": "_superusers", "authRule": None}, {"name": 5}):  # fmt: skip
        r = do_import(client, su, [good, bad], status=400)
        assert r["data"]["collections"]["code"] == "validation_collections_import_failure", bad
    do_import(client, su, [], status=400)
    do_import(client, su, [], delete=True, status=400)
    do_import(client, su, ["x"], status=400)
    assert export(client, su) == before and app.records("demo1").get(rec.id).get("text") == "x" and items(client, "v")[0]["text"] == "x"
    assert client.put("/api/collections/import", json={}).status_code == 401


def test_a_broken_view_does_not_block_other_imports(client, app, su, demo):
    make_view(client, su, "v", "select id, text from demo1")
    with app.db.write() as tx:  # broken before the import
        tx.execute("UPDATE `_collections` SET `options` = replace(`options`, 'text', 'gone') WHERE `name` = 'v'")
    do_import(client, su, [{"name": "fine", "fields": [{"name": "a", "type": "text"}]}])
    assert C.find(app.db.reader(), "fine") and C.find(app.db.reader(), "v")
    do_import(client, su, [{"name": "v", "type": "view", "viewQuery": "select id, gone from demo1"}], status=400)


def test_an_import_keeps_a_skipped_view_that_still_runs(client, app, su):
    query = "select id, name as text from _collections"  # allowed before 0.2.7, superusers can still read it
    do_import(client, su, [{"name": "src", "fields": [{"name": "name", "type": "text"}]}])
    make_view(client, su, "v", "select id, name as text from src")
    with app.db.write() as tx:  # the way it was stored back then
        tx.execute("DROP VIEW `v`")
        tx.execute(f"CREATE VIEW `v` AS SELECT * FROM ({query})")
        tx.execute("UPDATE `_collections` SET `options` = ? WHERE `name` = 'v'", (json.dumps({"viewQuery": query}),))
    assert client.get("/api/collections/v/records", headers=su).status_code == 200
    do_import(client, su, [{"name": "fine", "fields": [{"name": "a", "type": "text"}]}])
    assert client.get("/api/collections/v/records", headers=su).status_code == 200


def test_comment_signs_in_a_text_stay(app, demo):
    assert types(app, "select id, ('a -- b') as sep from demo1 where text != '--' and text != '/*' -- the end") == {"id": "text", "sep": "json"}
