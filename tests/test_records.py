"""The Record model and the save/delete pipeline: hooks, validation, autodate, auth and cascades."""

import secrets
import sqlite3

import pytest

from pybase.core import collection as C
from pybase.core.app import App
from pybase.core.record import Record, random_from_pattern
from pybase.tools.validation import ValidationErrors

PASSWORD = secrets.token_hex(8)  # random per run: the repo holds no credentials
NEW_PASSWORD = secrets.token_hex(8)  # random per run: the repo holds no credentials


@pytest.fixture
def app(tmp_path):
    a = App(tmp_path / "pb_data")
    a.bootstrap()
    with a.db.write() as tx:

        def make(name, fields, type="base"):
            col = C.new_collection(type, name)
            C.bind(col, {"fields": fields})
            C.save(tx, col, auto_id=True)
            return col

        posts = make("posts", [
            {"type": "text", "name": "title", "required": True},
            {"type": "number", "name": "views"},
            {"type": "select", "name": "tags", "values": ["a", "b", "c"], "maxSelect": 3},
            {"type": "autodate", "name": "created", "onCreate": True},
            {"type": "autodate", "name": "updated", "onCreate": True, "onUpdate": True},
        ])  # fmt: skip
        make("comments", [
            {"type": "relation", "name": "post", "collectionId": posts["id"], "maxSelect": 1, "cascadeDelete": True},
        ])  # fmt: skip
        make("pins", [{"type": "relation", "name": "post", "collectionId": posts["id"], "maxSelect": 1, "required": True}])
        make("lists", [{"type": "relation", "name": "posts", "collectionId": posts["id"], "maxSelect": 9}])
    yield a
    a.close()


def test_random_from_pattern():
    assert len(random_from_pattern("[a-z0-9]{15}")) == 15
    assert random_from_pattern("[a-z0-9]{15}").isalnum()
    assert random_from_pattern("ab[x]{3}") == "abxxx"


def test_create_sets_id_and_autodates(app):
    p = app.records("posts").create({"title": "Hi"})
    assert len(p.id) == 15 and not p.is_new
    out = p.public_export()
    assert out["created"] and out["created"] == out["updated"]
    assert list(out) == sorted(out)  # Go's deterministic JSON sorts keys
    assert out["collectionName"] == "posts"


def test_update_touches_updated_only(app):
    p = app.records("posts").create({"title": "Hi"})
    created = p.get("created")
    p2 = app.records("posts").update(p.id, {"title": "Hey"})
    assert p2.get("created") == created
    assert p2.get("updated") >= created


def test_modifiers(app):
    p = app.records("posts").create({"title": "Hi", "views": 5, "tags": ["a"]})
    p = app.records("posts").update(p.id, {"views+": 3, "tags+": "b", "+tags": "c"})
    assert p.get("views") == 8.0 and p.get("tags") == ["c", "a", "b"]
    p = app.records("posts").update(p.id, {"views-": 10, "tags-": ["a", "c"]})
    assert p.get("views") == -2.0 and p.get("tags") == ["b"]
    assert p.public_export()["views"] == -2  # whole numbers are exported without ".0"


def test_validation_errors(app):
    with pytest.raises(ValidationErrors) as e:
        app.records("posts").create({"tags": ["z"]})
    data = e.value.to_data()
    assert data["title"]["code"] == "validation_required"
    assert data["tags"]["code"] == "validation_invalid_value"
    with pytest.raises(ValidationErrors) as e:
        app.records("comments").create({"post": "missing"})
    assert e.value.to_data()["post"]["code"] == "validation_missing_rel_records"


def test_hook_order_and_short_circuit(app):
    order = []

    @app.on_record_create("posts")
    def a(e):
        order.append("create")
        e.next()
        order.append("after-next")

    @app.on_record_validate()
    def v(e):
        order.append("validate")
        e.next()

    @app.on_record_create_execute("posts")
    def x(e):
        order.append("execute")
        e.next()

    @app.on_record_after_create_success("posts")
    def s(e):
        order.append("success")
        e.next()

    @app.on_record_create("comments")
    def other(e):
        order.append("never")

    app.records("posts").create({"title": "x"})
    assert order == ["create", "validate", "execute", "after-next", "success"]

    @app.on_record_create("posts", priority=-200)
    def block(e):
        pass  # no e.next(): the record is not saved

    app.records("posts").create({"title": "blocked"})
    assert app.records("posts").all("title = 'blocked'") == []


def test_after_success_waits_for_outer_transaction(app):
    seen = []
    app.on_record_after_create_success("posts")(lambda e: (seen.append(e.record.id), e.next()))
    app.on_record_after_create_error("posts")(lambda e: (seen.append("error"), e.next()))
    with pytest.raises(RuntimeError):
        with app.db.write():
            app.records("posts").create({"title": "x"})
            assert seen == []
            raise RuntimeError
    assert seen == ["error"]
    assert app.records("posts").all() == []


def test_hook_error_rolls_back(app):
    @app.on_record_create_execute("posts")
    def boom(e):
        e.next()
        raise ValueError("after insert")

    with pytest.raises(ValueError):
        app.records("posts").create({"title": "x"})
    assert app.records("posts").all() == []


def test_auth_records(app):
    users = app.records("users")
    u = users.create({"email": "a@b.co", "password": PASSWORD})
    out = u.public_export()
    assert "password" not in out and "tokenKey" not in out and "email" not in out  # emailVisibility is off
    assert u.validate_password(PASSWORD) and not u.validate_password("nope")
    key = u.get_raw("tokenKey")
    u = users.update(u.id, {"name": "A"})
    assert u.get_raw("tokenKey") == key
    u = users.update(u.id, {"password": NEW_PASSWORD})
    assert u.get_raw("tokenKey") != key  # a password change logs out existing sessions
    with pytest.raises(ValidationErrors) as e:
        users.create({"email": "a@b.co", "password": PASSWORD})
    assert e.value.to_data()["email"]["code"] == "validation_not_unique"
    with pytest.raises(ValidationErrors) as e:
        users.create({"email": "c@b.co", "password": "short"})
    assert e.value.to_data()["password"]["code"] == "validation_min_text_constraint"


def test_superusers(app):
    su = app.records("_superusers").create({"email": "admin@x.co", "password": PASSWORD})
    assert su.get("verified") is True
    with pytest.raises(Exception, match="only existing superuser"):
        app.records("_superusers").delete(su.id)


def test_cascade_delete(app):
    posts = app.records("posts")
    p1, p2 = posts.create({"title": "1"}), posts.create({"title": "2"})
    app.records("comments").create({"post": p1.id})
    lst = app.records("lists").create({"posts": [p1.id, p2.id]})
    pin = app.records("pins").create({"post": p2.id})

    posts.delete(p1.id)
    assert app.records("comments").all() == []  # cascadeDelete
    assert app.records("lists").get(lst.id).get("posts") == [p2.id]  # id removed from the multi relation

    with pytest.raises(Exception, match="required reference"):
        posts.delete(p2.id)
    assert posts.get(p2.id)  # rolled back
    app.records("pins").delete(pin.id)
    posts.delete(p2.id)


def test_2a_password_hashes_verify(app):
    # Go servers write "$2a$" bcrypt hashes; Python's bcrypt writes "$2b$". Both must verify.
    import bcrypt

    hashed = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(10, prefix=b"2a")).decode()
    with app.db.write() as tx:
        tx.execute("INSERT INTO users (id, email, password, tokenKey) VALUES ('pbuser000000001', 'pb@x.co', ?, 'k')", (hashed,))
    assert hashed.startswith("$2a$") and app.records("users").get("pbuser000000001").validate_password(PASSWORD)


def test_record_copies():
    col = C.new_collection("base", "x")
    rec = Record(col)
    rec.set("id", "abc")
    assert rec.clone().id == "abc" and rec.is_new


def test_error_hooks_fire_once_and_never_after_a_commit(app):
    with app.db.write() as tx:
        tx.execute("CREATE TABLE p (id INTEGER PRIMARY KEY)")
        tx.execute("CREATE TABLE c (p INTEGER REFERENCES p(id) DEFERRABLE INITIALLY DEFERRED)")
    seen = []
    fail_commit = True

    @app.on_record_create("users")
    def orphan(e):
        if fail_commit:
            app.db.conn().execute("INSERT INTO c VALUES (1)")
        e.next()

    @app.on_record_after_create_success("users")
    def success(e):
        seen.append("success")
        raise ValueError("after commit")

    @app.on_record_after_create_error("users")
    def error(e):
        seen.append("error")
        e.next()

    data = {"email": "u@example.com", "password": secrets.token_hex(8)}
    with pytest.raises(sqlite3.IntegrityError):
        app.records("users").create(data)
    assert seen == ["error"] and app.records("users").all() == []
    fail_commit, seen[:] = False, []
    with pytest.raises(ValueError, match="after commit"):
        app.records("users").create(data)
    assert seen == ["success"] and len(app.records("users").all()) == 1
