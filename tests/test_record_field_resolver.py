"""RecordFieldResolver against real tables: relations, back-relations, modifiers, @request and rules."""

import json

import pytest

from pybase.core import collection as C
from pybase.core.db import DB
from pybase.core.record_field_resolver import RecordFieldResolver, RequestInfo, ResolveError, can_access_record
from pybase.migrations import run_system
from pybase.tools.dbx import SelectQuery
from pybase.tools.search.filter import build_filter


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    d = DB(tmp_path_factory.mktemp("r") / "data.db")
    run_system(d)
    with d.write() as tx:
        users = C.find(tx, "users")
        users["fields"].append({"type": "text", "name": "secret", "hidden": True, "id": ""})
        C.bind(users, {"fields": users["fields"], "listRule": "", "viewRule": ""})
        C.save(tx, users)

        def make(name, fields, **rules):
            col = C.new_collection("base", name)
            C.bind(col, {"fields": fields, **rules})
            C.save(tx, col, auto_id=True)
            return col

        posts = make("posts", [
            {"type": "text", "name": "title"},
            {"type": "relation", "name": "author", "collectionId": users["id"], "maxSelect": 1},
            {"type": "relation", "name": "editors", "collectionId": users["id"], "maxSelect": 5},
            {"type": "select", "name": "tags", "values": ["a", "b", "c"], "maxSelect": 3},
            {"type": "json", "name": "meta"},
            {"type": "number", "name": "views"},
        ], listRule="", viewRule="")  # fmt: skip
        make("comments", [
            {"type": "relation", "name": "post", "collectionId": posts["id"], "maxSelect": 1},
            {"type": "text", "name": "text"},
            {"type": "bool", "name": "public"},
        ], listRule="public = true")  # fmt: skip
        make("private", [{"type": "text", "name": "note"}])  # nil list rule
        tx.executemany(
            "INSERT INTO users (id, email, emailVisibility, name, secret, tokenKey) VALUES (?, ?, ?, ?, ?, ?)",
            [("u1", "ann@x.com", 1, "Ann", "s1", "k1"), ("u2", "bob@x.com", 0, "Bob", "s2", "k2"), ("u3", "cy@x.com", 1, "Cy", "s3", "k3")],
        )
        tx.executemany(
            "INSERT INTO posts (id, title, author, editors, tags, meta, views) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("p1", "Hello", "u1", '["u1","u2"]', '["a","b"]', '{"lang":"en","n":[1,2]}', 10),
                ("p2", "World", "u2", '["u1"]', '["a"]', '{"lang":"de"}', 20),
                ("p3", "Empty", "", "[]", "[]", None, 0),
            ],
        )
        tx.executemany(
            "INSERT INTO comments (id, post, text, public) VALUES (?, ?, ?, ?)",
            [("c1", "p1", "hi", 1), ("c2", "p1", "yo", 0), ("c3", "p2", "hi", 1)],
        )
    yield d
    d.close()


def ids(db, filter, info=None, allow_hidden=False, collection="posts"):
    conn = db.reader()
    col = C.find(conn, collection)
    r = RecordFieldResolver(conn, col, info, allow_hidden)
    q = SelectQuery(collection, select=[f"[[{collection}.id]]"])
    q.and_where(build_filter(filter, r))
    r.update_query(q)
    q.order_by.append(f"[[{collection}.id]] ASC")
    return [row[0] for row in q.all(conn)]


@pytest.mark.parametrize(
    "filter, expected",
    [
        ("title = 'Hello'", ["p1"]),
        ("author = 'u1'", ["p1"]),
        ("author.id = 'u2'", ["p2"]),  # no join needed
        ("author.name = 'Bob'", ["p2"]),
        ("editors.name = 'Ann'", ["p2"]),  # ALL editors must match
        ("editors.name ?= 'Bob'", ["p1"]),  # ANY editor
        ("editors.name != 'Bob'", ["p2", "p3"]),
        ("tags ~ '\"b\"'", ["p1"]),  # without :each a multi select compares its raw JSON
        ("tags:length = 2", ["p1"]),
        ("tags:length = 0", ["p3"]),
        ("tags:each ?= 'a'", ["p1", "p2"]),
        ("tags:each = 'a'", ["p2"]),
        ("meta.lang = 'de'", ["p2"]),
        ("meta.n.1 = 2", ["p1"]),
        ("views > 5 && views < 15", ["p1"]),
        ("comments_via_post.text ?= 'hi'", ["p1", "p2"]),
        ("comments_via_post.text = 'hi'", ["p2"]),  # p1's other public comment... and the list rule hides private ones
        ("title:lower = 'hello'", ["p1"]),
        ("@collection.comments.text = 'yo' && @collection.comments.post = id", []),  # 'yo' is private: list rule applies
    ],
)
def test_filters(db, filter, expected):
    assert ids(db, filter) == expected


def test_back_relation_respects_list_rule_only_without_allow_hidden(db):
    assert ids(db, "comments_via_post.text ?= 'yo'") == []
    assert ids(db, "comments_via_post.text ?= 'yo'", allow_hidden=True) == ["p1"]


def test_request_fields(db):
    ann = {"id": "u1", "collectionId": "_pb_users_auth_", "collectionName": "users", "email": "ann@x.com", "name": "Ann"}
    info = RequestInfo(
        method="POST",
        query={"q": "World"},
        headers={"x_token": "abc"},
        body={"title": "Hello", "editors": ["u2"], "tags": ["a", "b"]},
        auth=ann,
    )
    assert ids(db, "author = @request.auth.id", info) == ["p1"]
    assert ids(db, "@request.auth.name = 'Ann' && author.name = @request.auth.name", info) == ["p1"]
    assert ids(db, "title = @request.body.title", info) == ["p1"]
    assert ids(db, "title = @request.query.q", info) == ["p2"]
    assert ids(db, "@request.headers.x_token = 'abc' && views = 0", info) == ["p3"]
    assert ids(db, "@request.method = 'POST' && @request.body.title:isset = true && views = 0", info) == ["p3"]
    assert ids(db, "@request.body.nope:isset = true", info) == []
    assert ids(db, "@request.body.tags:length = 2 && views = 0", info) == ["p3"]
    assert ids(db, "@request.body.editors.name = 'Bob' && views = 0", info) == ["p3"]
    assert ids(db, "@request.body.title:changed = true", info) == ["p2", "p3"]
    assert ids(db, "@request.auth.id = ''") == ["p1", "p2", "p3"]  # no request info: NULL
    assert ids(db, "@request.auth.id != ''", RequestInfo()) == []  # guest


@pytest.mark.parametrize(
    "filter, error",
    [
        ("nope = 1", "unknown field"),
        ("editors.secret = 's1'", "non-filterable"),
        ("author.secret = 's1'", "non-filterable"),
        ("title.x = 1", "not a valid relation"),
        ("tags:upper = 1", "unknown modifier"),
        ("@collection.private.note = 'x'", "allowHiddenFields"),
        ("@collection.nope.x = 1", "failed to load collection"),
        ("a.b.c.d.e.f.g.h = 1", "failed to resolve field"),
    ],
)
def test_errors(db, filter, error):
    with pytest.raises(Exception, match=error):
        ids(db, filter)


def test_hidden_fields_allowed_for_superuser_style_queries(db):
    assert ids(db, "author.secret = 's1'", allow_hidden=True) == ["p1"]


def test_email_visibility(db):
    assert ids(db, "email ~ '@x.com'", collection="users") == ["u1", "u3"]  # bob hides his email
    assert ids(db, "email ~ '@x.com'", allow_hidden=True, collection="users") == ["u1", "u2", "u3"]


def test_can_access_record(db):
    conn = db.reader()
    posts = C.find(conn, "posts")
    ann = RequestInfo(auth={"id": "u1", "collectionId": "_pb_users_auth_", "collectionName": "users"})
    su = RequestInfo(auth={"id": "x", "collectionId": "pbc_3142635823", "collectionName": "_superusers"})
    assert can_access_record(conn, posts, "p1", ann, "author = @request.auth.id")
    assert not can_access_record(conn, posts, "p2", ann, "author = @request.auth.id")
    assert can_access_record(conn, posts, "p2", ann, "")
    assert not can_access_record(conn, posts, "p2", ann, None)
    assert can_access_record(conn, posts, "p2", su, None)
