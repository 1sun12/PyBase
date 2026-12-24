"""`pybase migrate collections`: a file that brings the collections of another server in line."""

import ast
import json
import secrets

import pytest
from conftest import make_auth

from pybase import PyBase
from pybase.cli import main
from pybase.core import collection as C
from pybase.core import migrations
from pybase.core.migrations import MigrationError
from pybase.tools.subscriptions import Client

POSTS = {
    "name": "posts",
    "listRule": "title != \"it's \\\"quoted\\\" ''' \\\\ \"",
    "fields": [{"name": "title", "type": "text", "required": True}, {"name": "rank", "type": "number"}],
    "indexes": ["CREATE INDEX `idx_rank` ON `posts` (`rank`)"],
}
MEMBERS = {"name": "members", "type": "auth", "oauth2": {"mappedFields": {"name": ""}}}
STATS = {"name": "stats", "type": "view", "listRule": "", "viewQuery": "SELECT id, title FROM posts"}


@pytest.fixture
def source(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    app = PyBase(tmp_path / "source")
    app.migrations_dir = tmp_path / "migrations"
    app.bootstrap()
    app.import_collections([POSTS, MEMBERS, STATS])
    yield app
    app.close()


@pytest.fixture
def target(tmp_path):
    app = PyBase(tmp_path / "target")
    app.migrations_dir = tmp_path / "migrations"
    app.bootstrap()
    yield app
    app.close()


def compared(app, name):
    col = C.to_json(C.find(app.db.reader(), name))
    drop = ("created", "updated", "authToken", "fileToken", "verificationToken", "passwordResetToken", "emailChangeToken")
    if col["type"] == "view":  # the fields of a view get new ids each time
        col["fields"] = [{k: v for k, v in f.items() if k != "id"} for f in col["fields"]]
    return {k: v for k, v in col.items() if k not in drop}


def test_the_file_recreates_the_collections_on_another_server(source, target):
    file = migrations.snapshot(source)
    assert file.name.endswith("_collections_snapshot.py")
    assert migrations.up(target) == [file.name]
    for name in ("posts", "members", "stats"):
        assert compared(target, name) == compared(source, name)
    target.records("posts").create({"title": "works"})
    assert [r["title"] for r in target.db.reader().execute("SELECT title FROM stats")] == ["works"]


def test_it_counts_as_run_where_it_was_made(source):
    file = migrations.snapshot(source)
    source.import_collections([{"id": C.find(source.db.reader(), "posts")["id"], "listRule": None}])
    assert migrations.up(source) == []
    assert C.find(source.db.reader(), "posts")["listRule"] is None
    assert (file.name,) in [tuple(r) for r in source.db.reader().execute("SELECT file FROM _migrations")]


def test_system_collections_stay_as_they_are(source, target):
    target.import_collections([{"name": "_superusers", "otp": {"enabled": True}, "mfa": {"enabled": True}}])
    text = migrations.snapshot(source).read_text()
    assert "'_superusers'" not in text and "'_otps'" not in text
    migrations.up(target)
    options = C.find(target.db.reader(), "_superusers")["options"]
    assert options["otp"]["enabled"] and options["mfa"]["enabled"]


def test_what_the_target_has_more_stays(source, target):
    target.import_collections([{"name": "own", "fields": [{"name": "x", "type": "text"}]}, {"name": "posts", "fields": [{"name": "extra", "type": "text"}]}])
    target.records("own").create({"x": "kept"})
    migrations.snapshot(source)
    migrations.up(target)
    assert target.records("own").all()[0].get("x") == "kept"
    names = [f["name"] for f in C.find(target.db.reader(), "posts")["fields"]]
    assert "extra" in names and "title" in names


def test_the_file_has_no_secrets(source):
    source.save_settings({"meta": {"appName": "x"}})
    col = C.find(source.db.reader(), "members")
    col["options"]["oauth2"]["providers"] = [{"name": "google", "clientId": "client-id-value", "clientSecret": "client-secret-value"}]
    col["options"]["oauth2"]["enabled"] = True
    with source.db.write() as tx:
        C.save(tx, col)
    text = migrations.snapshot(source).read_text()
    tree = ast.parse(text).body[0]
    assert isinstance(tree, ast.Assign)
    items = ast.literal_eval(tree.value)
    assert all("created" not in item and "updated" not in item for item in items)
    assert "providers" not in next(i for i in items if i["name"] == "members")["oauth2"]
    col = C.find(source.db.reader(), "members")
    for key in ("authToken", "fileToken", "verificationToken", "passwordResetToken", "emailChangeToken"):
        assert col["options"][key]["secret"] not in text
    assert "client-id-value" not in text and "client-secret-value" not in text


def test_the_target_keeps_its_own_secrets(source, target):
    target.import_collections([{"name": "members", "type": "auth"}])
    secret = C.find(target.db.reader(), "members")["options"]["authToken"]["secret"]
    user = make_auth(target, "members")
    migrations.snapshot(source)
    migrations.up(target)
    assert C.find(target.db.reader(), "members")["options"]["authToken"]["secret"] == secret
    assert user


def test_a_new_auth_collection_gets_its_own_secrets(source, target):
    migrations.snapshot(source)
    migrations.up(target)
    ours, theirs = (C.find(a.db.reader(), "members")["options"]["authToken"]["secret"] for a in (source, target))
    assert ours and theirs and ours != theirs


def test_it_cannot_be_undone(source, target):
    file = migrations.snapshot(source)
    migrations.up(target)
    with pytest.raises(MigrationError, match=f"{file.name} has no down"):
        migrations.down(target)
    assert C.find(target.db.reader(), "posts")


def test_a_file_that_fails_changes_nothing(source, target):
    file = migrations.snapshot(source)
    file.write_text(file.read_text().replace("SELECT id, title FROM posts", "SELECT id, nope FROM posts"))
    with pytest.raises(MigrationError, match="rolled back"):
        migrations.up(target)
    assert C.find(target.db.reader(), "posts") is None


def test_a_renamed_collection_keeps_its_rate_limit(source):
    source.save_settings({"rateLimits": {"rules": [{"label": "members:create", "audience": "", "duration": 5, "maxRequests": 20}]}})
    source.import_collections([{"id": C.find(source.db.reader(), "members")["id"], "name": "people"}])
    assert source.settings["rateLimits"]["rules"][0]["label"] == "people:create"


def test_two_renames_in_one_import_keep_both_rate_limits(source):
    source.import_collections([{"name": "aa"}, {"name": "bb"}])
    rule = {"audience": "", "duration": 5, "maxRequests": 20}
    source.save_settings({"rateLimits": {"rules": [{"label": "aa:create", **rule}, {"label": "bb:create", **rule}]}})
    ids = {n: C.find(source.db.reader(), n)["id"] for n in ("aa", "bb")}
    source.import_collections([{"id": ids["aa"], "name": "aa2"}, {"id": ids["bb"], "name": "bb2"}])
    assert [r["label"] for r in source.settings["rateLimits"]["rules"]] == ["aa2:create", "bb2:create"]


def test_a_name_that_is_used_again_does_not_mix_up_the_rate_limits(source):
    """`aa` becomes `bb`, and `bb` becomes `cc`: the limit for `bb` stays with the collection it was made for."""
    source.import_collections([{"name": "aa"}, {"name": "bb"}])
    rule = {"audience": "", "duration": 5, "maxRequests": 20}
    source.save_settings({"rateLimits": {"rules": [{"label": f"{name}:create", **rule} for name in ("aa", "bb", "*")]}})
    ids = {n: C.find(source.db.reader(), n)["id"] for n in ("aa", "bb")}
    source.import_collections([{"id": ids["bb"], "name": "cc"}, {"id": ids["aa"], "name": "bb"}])
    assert [r["label"] for r in source.settings["rateLimits"]["rules"]] == ["bb:create", "cc:create", "*:create"]


def test_deleting_through_the_app_removes_the_files(source):
    folder = source.data_dir / "storage" / C.find(source.db.reader(), "posts")["id"]
    folder.mkdir(parents=True)
    (folder / "a.txt").write_text("x")
    keep = [C.to_json(c) for c in C.find_all(source.db.reader()) if c["system"]]
    source.import_collections(keep, delete_missing=True)
    assert C.find(source.db.reader(), "posts") is None
    assert not folder.exists()


def test_the_command_prints_the_file_and_makes_no_changes(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["migrate", "collections"]) == 0
    file = next((tmp_path / "migrations").iterdir())
    assert str(file.relative_to(tmp_path)) in capsys.readouterr().out
    assert main(["migrate", "up"]) == 0  # it imports the same again
    assert file.name in json.dumps([r[0] for r in _applied(tmp_path)])


def _applied(folder):
    app = PyBase(folder / "pb_data")
    app.bootstrap()
    try:
        return app.db.reader().execute("SELECT file FROM _migrations").fetchall()
    finally:
        app.close()


@pytest.mark.parametrize("change", ["secret", "delete"])
def test_realtime_logins_end_with_a_new_secret_or_a_deleted_collection(source, change):
    client = Client()
    client.auth = source.records("members").create({"email": "ann@example.com", "password": secrets.token_hex(8)})
    source.subscriptions.register(client)
    source.import_collections([{"name": "members", "listRule": ""}])
    assert client.auth is not None
    if change == "secret":
        source.import_collections([{"name": "members", "authToken": {"secret": secrets.token_hex(25)}}])
    else:
        source.import_collections([{"name": "other"}], delete_missing=True)
    assert client.auth is None
