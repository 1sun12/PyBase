"""Tests for pybase.core.collection: bind, validation, save, table sync and delete."""

import pytest

from pybase.core import collection as C
from pybase.core.db import DB
from pybase.core.fields import new_field
from pybase.migrations import run_system
from pybase.tools.dbutils import parse_index
from pybase.tools.validation import ValidationErrors


@pytest.fixture
def db(tmp_path):
    d = DB(tmp_path / "data.db")
    run_system(d)
    yield d
    d.close()


def create(db, body, type="base"):
    col = C.new_collection(body.get("type", type), body.get("name", ""))
    C.bind(col, body)
    with db.write() as tx:
        C.save(tx, col, auto_id="id" not in body)
    return col


def errors(db, body, update=None):
    try:
        if update:
            col = C.find(db.reader(), update)
            C.bind(col, body)
            with db.write() as tx:
                C.save(tx, col)
        else:
            create(db, body)
    except ValidationErrors as e:
        return e.to_data()
    return {}


def columns(db, table):
    return {r["name"]: r["type"] for r in db.reader().execute(f"PRAGMA table_info(`{table}`)")}


def test_create_base_collection(db):
    col = create(db, {"name": "posts", "fields": [{"type": "text", "name": "title"}, {"type": "number", "name": "views"}]})
    assert col["id"] == "pbc_" + __import__("pybase.core.fields", fromlist=["crc32"]).crc32("baseposts")
    assert [f["name"] for f in col["fields"]] == ["id", "title", "views"]  # id is prepended
    assert columns(db, "posts") == {"id": "TEXT", "title": "TEXT", "views": "NUMERIC"}
    assert C.find(db.reader(), "POSTS")["id"] == col["id"]  # names match ignoring case


def test_create_auth_collection_adds_system_fields_and_indexes(db):
    col = create(db, {"name": "members", "type": "auth", "fields": [{"type": "text", "name": "nick"}]})
    names = [f["name"] for f in col["fields"]]
    assert names == ["id", "nick", "password", "tokenKey", "email", "emailVisibility", "verified"]
    assert {parse_index(i).columns[0].name for i in col["indexes"]} == {"tokenKey", "email"}
    assert all(f"idx_" in i and col["id"] in i for i in col["indexes"])


def test_to_json_hides_secrets_and_flattens_options(db):
    out = C.to_json(C.find(db.reader(), "users"))
    assert list(out)[:13] == ["id", "listRule", "viewRule", "createRule", "updateRule", "deleteRule", "name", "type",
                              "fields", "indexes", "created", "updated", "system"]  # fmt: skip
    assert out["authToken"] == {"duration": 432000}
    assert "options" not in out and out["passwordAuth"]["identityFields"] == ["email"]
    assert list(out["fields"][0]) == sorted(out["fields"][0])


def test_bind_merges_nested_options(db):
    col = C.find(db.reader(), "users")
    secret = col["options"]["authToken"]["secret"]
    C.bind(col, {"authToken": {"duration": 60}, "mfa": {"enabled": True}, "unknown": 1})
    assert col["options"]["authToken"] == {"secret": secret, "duration": 60}
    assert col["options"]["mfa"]["duration"] == 600


@pytest.mark.parametrize(
    "body",
    [{"name": 5}, {"fields": "x"}, {"fields": [{"type": "nope", "name": "a"}]}, {"listRule": 1}, {"system": "yes"}],
)
def test_bind_rejects_bad_shapes(db, body):
    with pytest.raises(C.BindError):
        C.bind(C.new_collection("base", "x"), body)


@pytest.mark.parametrize(
    "body, path, code",
    [
        ({"name": ""}, ("name",), "validation_required"),
        ({"name": "bad name"}, ("name",), "validation_match_invalid"),
        ({"name": "a_via_b"}, ("name",), "validation_found_via"),
        ({"name": "USERS"}, ("name",), "validation_collection_name_exists"),
        ({"name": "_migrations"}, ("name",), "validation_collection_name_invalid"),
        ({"name": "pbc_3142635823"}, ("name",), "validation_collection_name_id_duplicate"),
        ({"name": "x", "type": "view"}, ("type",), "validation_view_not_supported"),
        ({"name": "x", "id": "bad id"}, ("id",), "validation_match_invalid"),
        ({"name": "x", "id": "_pb_users_auth_"}, ("id",), "validation_invalid_or_existing_id"),
        ({"name": "x", "fields": [{"type": "text", "name": "a"}, {"type": "bool", "name": "A"}]},
         ("fields", "2", "name"), "validation_duplicated_field_name"),
        ({"name": "x", "fields": [{"type": "select", "name": "s"}]}, ("fields", "1", "values"), "validation_required"),
        ({"name": "x", "indexes": ["nonsense"]}, ("indexes", "0"), "validation_invalid_index_expression"),
        ({"name": "x", "indexes": ["CREATE INDEX idx_a ON x (id)", "CREATE INDEX IDX_A ON x (id)"]},
         ("indexes", "1"), "validation_duplicated_index_name"),
        ({"name": "x", "indexes": ["CREATE INDEX idx_mfas_collectionRef_recordRef ON x (id)"]},
         ("indexes", "0"), "validation_existing_index_name"),
        ({"name": "x", "type": "auth", "fields": [{"type": "text", "name": "passwordConfirm"}]},
         ("fields", "1", "name"), "validation_reserved_field_name"),
        ({"name": "x", "type": "auth", "passwordAuth": {"identityFields": ["nope"]}},
         ("passwordAuth", "identityFields"), "validation_missing_field"),
        ({"name": "x", "type": "auth", "manageRule": ""}, ("manageRule",), "validation_nil_or_not_empty_required"),
        ({"name": "x", "listRule": "nope = 1"}, ("listRule",), "validation_invalid_rule"),
        ({"name": "x", "viewRule": "id = "}, ("viewRule",), "validation_invalid_rule"),
        ({"name": "x", "type": "auth", "authRule": "verified = maybe"}, ("authRule",), "validation_invalid_rule"),
    ],
)  # fmt: skip
def test_create_validation(db, body, path, code):
    data = errors(db, body)
    for key in path:
        data = data[key]
    assert data["code"] == code


def test_system_collection_protections(db):
    assert errors(db, {"name": "admins"}, update="_superusers")["name"]["code"] == "validation_collection_system_name_change"
    assert errors(db, {"listRule": ""}, update="_superusers")["listRule"]["code"] == "validation_collection_system_rule_change"
    assert errors(db, {"system": False}, update="_mfas")["system"]["code"] == "validation_collection_system_flag_change"
    assert errors(db, {"type": "base"}, update="users")["type"]["code"] == "validation_collection_type_change"
    users = C.find(db.reader(), "users")
    fields = [f | {"name": "checked"} if f["name"] == "verified" else f for f in users["fields"]]
    assert errors(db, {"fields": fields}, update="users")["fields"]["code"] == "validation_system_field_change"


def test_duplicate_field_ids_are_rejected(db):
    col = C.new_collection("base", "x")
    col["fields"] += [new_field("text", "a") | {"id": "f1"}, new_field("bool", "b") | {"id": "f1"}]
    with pytest.raises(ValidationErrors) as e:
        with db.write() as tx:
            C.save(tx, col)
    assert e.value.to_data()["fields"]["2"]["id"]["code"] == "validation_duplicated_field_id"


def test_field_type_change_is_rejected(db):
    col = create(db, {"name": "posts", "fields": [{"type": "text", "name": "title"}]})
    fields = col["fields"][:1] + [{"type": "number", "name": "title", "id": col["fields"][1]["id"]}]
    assert errors(db, {"fields": fields}, update="posts")["fields"]["1"]["code"] == "validation_field_type_change"


def test_update_syncs_table(db):
    col = create(db, {"name": "posts", "fields": [{"type": "text", "name": "a"}, {"type": "text", "name": "b"},
                                                  {"type": "select", "name": "tags", "values": ["x", "y"]}]})  # fmt: skip
    with db.write() as tx:
        tx.execute("INSERT INTO posts (id, a, b, tags) VALUES ('r1', 'A', 'B', 'y')")
    ids = {f["name"]: f["id"] for f in col["fields"]}
    body = {
        "name": "articles",
        "fields": [
            {"type": "text", "name": "id", "id": ids["id"]},
            {"type": "text", "name": "b", "id": ids["a"]},  # swap names: a -> b
            {"type": "text", "name": "a", "id": ids["b"]},  # b -> a
            {"type": "select", "name": "tags", "id": ids["tags"], "values": ["x", "y"], "maxSelect": 2},  # single -> multi
            {"type": "bool", "name": "done"},
        ],
        "indexes": ["CREATE INDEX idx_done ON whatever (done)"],
    }
    assert errors(db, body, update="posts") == {}
    row = dict(db.reader().execute("SELECT * FROM articles").fetchone())
    assert row == {"id": "r1", "a": "B", "b": "A", "tags": '["y"]', "done": 0}
    sql = db.reader().execute("SELECT sql FROM sqlite_master WHERE name = 'idx_done'").fetchone()[0]
    assert sql == "CREATE INDEX `idx_done` ON `articles` (`done`)"  # table name rewritten

    col = C.find(db.reader(), "articles")
    tags = next(f for f in col["fields"] if f["name"] == "tags")
    tags["maxSelect"] = 1  # multi -> single keeps the last value
    with db.write() as tx:
        tx.execute("""UPDATE articles SET tags = '["x","y"]'""")
        C.save(tx, col)
    assert db.reader().execute("SELECT tags FROM articles").fetchone()[0] == "y"

    col["fields"] = [f for f in col["fields"] if f["name"] != "done"]
    col["indexes"] = []
    with db.write() as tx:
        C.save(tx, col)
    assert "done" not in columns(db, "articles")


def test_failed_save_rolls_back(db):
    col = create(db, {"name": "posts"})
    col["indexes"] = ["CREATE INDEX idx_bad ON posts (nope)"]  # valid SQL shape, missing column
    with pytest.raises(ValidationErrors) as e:
        with db.write() as tx:
            C.save(tx, col)
    assert e.value.to_data()["indexes"]["0"]["code"] == "validation_invalid_index_expression"
    assert C.find(db.reader(), "posts")["indexes"] == []


def test_relation_and_delete(db):
    posts = create(db, {"name": "posts"})
    create(db, {"name": "comments", "fields": [{"type": "relation", "name": "post", "collectionId": posts["id"]}]})
    with pytest.raises(ValueError, match="existing relation references: comments"):
        with db.write() as tx:
            C.delete(tx, posts)
    with pytest.raises(ValueError, match="system collections cannot be deleted"):
        with db.write() as tx:
            C.delete(tx, C.find(tx, "_superusers"))
    with db.write() as tx:
        C.delete(tx, C.find(tx, "comments"))
        C.delete(tx, posts)
    assert not C.has_table(db.reader(), "posts") and C.find(db.reader(), "posts") is None


def test_auth_rule_change_rotates_secret(db):
    col = C.find(db.reader(), "users")
    before = col["options"]["authToken"]["secret"]
    C.bind(col, {"authRule": "verified = true"})
    with db.write() as tx:
        C.save(tx, col)
    assert C.find(db.reader(), "users")["options"]["authToken"]["secret"] != before


def test_add_field_ids():
    col = C.new_collection("base", "x")
    C.add_field(col, new_field("text", "a"))
    C.add_field(col, new_field("text", "a", max=5))  # same name: replaced, id kept
    assert [f["name"] for f in col["fields"]] == ["id", "a"] and col["fields"][1]["max"] == 5
    col["fields"][1]["name"] = "renamed"
    C.add_field(col, new_field("text", "a"))  # same base id is taken, so it gets a suffix
    assert col["fields"][2]["id"] == col["fields"][1]["id"] + "2"
