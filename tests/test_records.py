"""The Record model and the save/delete pipeline: hooks, validation, autodate, auth and cascades."""

import re
import secrets
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from pybase.core import collection as C
from pybase.core.app import App
from pybase.core.record import Record, random_from_pattern
from pybase.tools.filesystem import File
from pybase.tools.hook import Handler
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


def test_random_from_pattern_understands_escapes():
    value = random_from_pattern(r"\d{5}")
    assert len(value) == 5 and value.isdigit()
    assert random_from_pattern(r"a\.b") == "a.b"
    assert re.fullmatch(r"\d-\w{40}[\d_]{40}", random_from_pattern(r"\d-\w{40}[\d_]{40}"), re.ASCII)


def test_create_sets_id_and_autodates(app):
    p = app.records("posts").create({"title": "Hi"})
    assert len(p.id) == 15 and not p.is_new
    out = p.public_export()
    assert out["created"] and out["created"] == out["updated"]
    assert list(out) == sorted(out)  # Go's deterministic JSON sorts keys
    assert out["collectionName"] == "posts"


def test_all_dates_of_one_save_are_the_same(app, monkeypatch):
    times = iter(f"2026-01-01 00:00:00.{i:03d}Z" for i in range(100))
    monkeypatch.setattr("pybase.core.records.datetime_now", lambda: next(times))
    p = app.records("posts").create({"title": "Hi"})
    assert p.get("created") == p.get("updated")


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


def test_a_long_cascade_chain_can_be_deleted(app):
    with app.db.write() as tx:
        col = C.new_collection("base", "nodes")
        C.save(tx, col, auto_id=True)
        C.bind(col, {"fields": [*col["fields"], {"type": "relation", "name": "parent", "collectionId": col["id"], "maxSelect": 1, "cascadeDelete": True}]})
        C.save(tx, col)
    nodes = app.records("nodes")
    first = last = nodes.create({})
    with app.db.write():
        for _ in range(1000):
            last = nodes.create({"parent": last.id})
    nodes.update(first.id, {"parent": last.id})  # a circle must end too
    left = []

    def execute(e):
        e.next()
        if e.record.id == first.id:
            left.extend(nodes.all())

    app.on_record_delete_execute("nodes")(execute)
    nodes.delete(first.id)
    assert left == []  # the hook of the deleted record still runs after the whole cascade
    assert nodes.all() == []


def test_passwords_are_hashed_with_enough_work(app, monkeypatch):
    """The tests themselves use less, see conftest.py, so this looks at what is asked for."""
    import bcrypt

    asked, cheap = [], bcrypt.gensalt
    monkeypatch.setattr(bcrypt, "gensalt", lambda cost: asked.append(cost) or cheap(cost))
    app.records("users").create({"email": "a@example.com", "password": PASSWORD})
    users = app.find_collection("users")
    next(f for f in users["fields"] if f["name"] == "password")["cost"] = 13
    Record(users).set("password", PASSWORD)
    assert asked == [10, 13]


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


def test_a_stale_save_cannot_bring_back_an_old_password(app):
    # an edit that overlaps a password reset must not undo it
    user = app.records("users").create({"email": "ann@x.com", "password": secrets.token_hex(8), "name": "ann"})
    stale = app.records("users").get(user.id)
    app.records("users").update(user.id, {"password": secrets.token_hex(8)})
    reset = app.records("users").get(user.id)
    stale.set("name", "ann b")
    app.save(stale)
    now = app.records("users").get(user.id)
    assert (now.get("name"), now.get_raw("password").hash, now.get("tokenKey")) == ("ann b", reset.get_raw("password").hash, reset.get("tokenKey"))
    stale.set("name", "ann c")  # the next save of the same object compares with what it saved, not what it loaded
    app.save(stale)
    assert app.records("users").get(user.id).get_raw("password").hash == reset.get_raw("password").hash


def test_a_stale_save_keeps_files_another_request_added(app, client, su):
    r = client.post("/api/collections", headers=su, json={"name": "docs", "fields": [
        {"type": "text", "name": "title"}, {"type": "file", "name": "f", "maxSelect": 5}]})  # fmt: skip
    assert r.status_code == 200, r.text
    doc = app.records("docs").create({"title": "a"})
    stale = app.records("docs").get(doc.id)
    app.records("docs").update(doc.id, {"f": [File.from_bytes(b"x", "x.txt")]})
    [name] = app.records("docs").get(doc.id).get("f")
    stale.set("title", "b")
    app.save(stale)
    after = app.records("docs").get(doc.id)
    assert (after.get("title"), after.get("f")) == ("b", [name])
    assert (app.storage.root / doc.files_path / name).read_bytes() == b"x"


def test_parallel_modifiers_lose_no_steps(app, client, su):
    r = client.post("/api/collections", headers=su, json={"name": "counters", "updateRule": "", "fields": [
        {"type": "number", "name": "n"}, {"type": "select", "name": "tags", "values": [str(i) for i in range(40)], "maxSelect": 40}]})  # fmt: skip
    assert r.status_code == 200, r.text
    c = app.records("counters").create({"n": 0})
    url = f"/api/collections/counters/records/{c.id}"
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda i: client.patch(url, json={"n+": 1, "tags+": str(i)}).status_code, range(40)))
    assert codes == [200] * 40
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda i: app.records("counters").update(c.id, {"n+": 1}), range(40)))
    after = app.records("counters").get(c.id)
    assert (after.get("n"), len(after.get("tags"))) == (80, 40)


def test_a_list_changed_in_place_is_saved(app, client, su):
    rec = app.records("posts").create({"title": "a", "tags": ["a"]})
    loaded = app.records("posts").get(rec.id)
    loaded.get_raw("tags").append("b")
    app.save(loaded)
    assert app.records("posts").get(rec.id).get("tags") == ["a", "b"]


def test_a_rolled_back_save_can_be_retried(app):
    rec = app.records("posts").create({"title": "x"})
    rec.set("title", "new")
    with pytest.raises(RuntimeError):
        with app.db.write():
            app.save(rec)
            raise RuntimeError("the outer transaction fails")
    assert app.records("posts").get(rec.id).get("title") == "x"
    app.save(rec)
    assert app.records("posts").get(rec.id).get("title") == "new"


def test_an_update_request_does_not_hold_the_write_lock_in_its_hooks(app, client, su):
    # slow work in a request hook (or bcrypt for a password) must not stop every other write
    r = client.post("/api/collections", headers=su, json={"name": "notes", "updateRule": "", "fields": [{"type": "number", "name": "n"}]})
    assert r.status_code == 200, r.text
    note = app.records("notes").create({"n": 1})
    other = []

    def hook(e):
        t = threading.Thread(target=lambda: other.append(app.records("notes").create({"n": 9})))
        t.start()
        t.join(3)
        return e.next()

    app.hooks.record_update_request.bind(Handler(hook))
    assert client.patch(f"/api/collections/notes/records/{note.id}", json={"n+": 1}).json()["n"] == 2
    assert len(other) == 1


def test_a_long_value_saved_before_the_pattern_cap_does_not_block_other_changes(app):
    with app.db.write() as tx:
        col = C.new_collection("base", "notes")
        C.bind(col, {"fields": [{"type": "text", "name": "t", "pattern": "^a+$", "max": 1000}, {"type": "text", "name": "u"}]})
        C.save(tx, col, auto_id=True)
    rec = app.records("notes").create({"t": "a"})
    with app.db.write() as tx:
        tx.execute("UPDATE notes SET t = ? WHERE id = ?", ("a" * 400, rec.id))
    assert app.records("notes").update(rec.id, {"u": "x"}).get("t") == "a" * 400
    with pytest.raises(ValidationErrors):
        app.records("notes").update(rec.id, {"t": "a" * 401})


def test_an_address_saved_before_the_url_checks_does_not_block_other_changes(app):
    with app.db.write() as tx:
        col = C.new_collection("base", "links")
        C.bind(col, {"fields": [{"type": "url", "name": "a", "onlyDomains": ["good.example"]}, {"type": "text", "name": "u"}]})
        C.save(tx, col, auto_id=True)
    rec = app.records("links").create({"a": "https://good.example"})
    old = "https://evil.example\\@good.example"
    with app.db.write() as tx:
        tx.execute("UPDATE links SET a = ? WHERE id = ?", (old, rec.id))
    assert app.records("links").update(rec.id, {"u": "x", "a": old}).get("a") == old
    with pytest.raises(ValidationErrors):
        app.records("links").update(rec.id, {"a": old + "/"})


def test_setting_a_value_back_in_the_same_transaction_is_saved(app):
    with app.db.write():
        new = app.records("posts").create({"title": "draft", "views": 5})
        new.set("views", 0)
        app.save(new)
    assert app.records("posts").get(new.id).get("views") == 0

    loaded = app.records("posts").get(new.id)
    with app.db.write():
        for title in ("B", "draft"):
            loaded.set("title", title)
            app.save(loaded)
    assert app.records("posts").get(new.id).get("title") == "draft"

    with pytest.raises(RuntimeError), app.db.write():
        for title in ("B", "draft", "B"):
            loaded.set("title", title)
            app.save(loaded)
        raise RuntimeError
    app.save(loaded)  # nothing of the rolled back transaction counts as saved
    assert app.records("posts").get(new.id).get("title") == "B"


def test_a_unique_error_names_only_its_own_field(app, client, su):
    r = client.post("/api/collections", headers=su, json={
        "name": "codes", "fields": [{"type": "text", "name": "code"}, {"type": "text", "name": "code2"}],
        "indexes": ["CREATE UNIQUE INDEX `idx_code2` ON `codes` (`code2`)"]})  # fmt: skip
    assert r.status_code == 200, r.text
    app.records("codes").create({"code": "a", "code2": "x"})
    with pytest.raises(ValidationErrors) as e:
        app.records("codes").create({"code": "b", "code2": "x"})
    assert set(e.value.to_data()) == {"code2"}


def test_modifiers_keep_what_a_hook_decided(app, client, su):
    r = client.post("/api/collections", headers=su, json={"name": "counters", "updateRule": "", "fields": [
        {"type": "number", "name": "n"}, {"type": "select", "name": "tags", "values": ["a", "admin"], "maxSelect": 2}]})  # fmt: skip
    assert r.status_code == 200, r.text
    c = app.records("counters").create({"n": 0})
    url = f"/api/collections/counters/records/{c.id}"
    assert client.patch(url, json={"n": 5, "n+": 1}).json()["n"] == 6

    @app.on_record_update_request("counters")
    def limit(e):
        e.record.set("n", min(e.record.get("n"), 10))
        e.record.set("tags", [t for t in e.record.get("tags") if t != "admin"])
        return e.next()

    r = client.patch(url, json={"n+": 100, "tags+": ["a", "admin"]})
    assert (r.json()["n"], r.json()["tags"]) == (10, ["a"])


def test_numbers_and_dates_out_of_range(app, client, su):
    r = client.post("/api/collections", headers=su, json={"name": "limits", "updateRule": "", "viewRule": "", "fields": [
        {"type": "number", "name": "n"}, {"type": "date", "name": "d"}]})  # fmt: skip
    assert r.status_code == 200, r.text
    url = f"/api/collections/limits/records/{app.records('limits').create({'n': 5}).id}"
    huge = "1" + "0" * 400
    for body in (f'{{"n": {huge}}}', f'{{"n+": {huge}}}'):
        r = client.patch(url, content=body, headers={"Content-Type": "application/json"})
        assert r.status_code == 400 and set(r.json()["data"]) == {"n"}, r.text
    assert client.get(url).json()["n"] == 5
    assert client.patch(url, json={"d": "0999-05-05 00:00:00Z"}).json()["d"] == "0999-05-05 00:00:00.000Z"
    assert client.patch(url, json={"d": "0001-01-01T00:00:00+14:00"}).json()["d"] == ""  # before year 1 in UTC


def test_a_step_back_to_the_old_value_is_saved(app, client, su):
    r = client.post("/api/collections", headers=su, json={"name": "counters", "updateRule": "", "fields": [{"type": "number", "name": "n"}]})
    assert r.status_code == 200, r.text
    c = app.records("counters").create({"n": 5})

    @app.on_record_update_request("counters")
    def another_request_is_faster(e):
        app.records("counters").update(c.id, {"n-": 1})
        return e.next()

    assert client.patch(f"/api/collections/counters/records/{c.id}", json={"n+": 1}).json()["n"] == 5
    assert app.records("counters").get(c.id).get("n") == 5  # 5 - 1 + 1, not 4


def test_wrong_fields_are_refused_before_anything_is_saved(app, client, su):
    r = client.post("/api/collections", headers=su, json={"name": "notes", "createRule": "", "updateRule": "", "fields": [{"type": "text", "name": "t"}]})
    assert r.status_code == 200, r.text
    url = "/api/collections/notes/records"
    assert client.post(f"{url}?fields=t:bogus(1)", json={"t": "a"}).status_code == 400
    assert app.records("notes").all() == []
    rec = client.post(f"{url}?fields=id", json={"t": "a"}).json()
    assert list(rec) == ["id"]
    assert client.patch(f"{url}/{rec['id']}?fields=t:excerpt", json={"t": "b"}).status_code == 400
    assert app.records("notes").get(rec["id"]).get("t") == "a"
