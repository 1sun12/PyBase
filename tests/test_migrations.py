"""System migrations compared with the reference pb_data in tests/fixtures."""

import json
import shutil
from pathlib import Path

import pytest

from pybase.core import migrations
from pybase.core.collection import add_field, add_index, new_collection, save
from pybase.core.db import DB
from pybase.core.fields import DEFAULTS, fits, new_field
from pybase.migrations import DATA, SYSTEM, run_system

FIXTURE = Path(__file__).parent / "fixtures" / "pb_data_v0406" / "data.db"


@pytest.fixture
def fresh(tmp_path):
    db = DB(tmp_path / "data.db")
    run_system(db)
    yield db
    db.close()


@pytest.fixture
def reference(tmp_path):
    path = tmp_path / "pb" / "data.db"
    path.parent.mkdir()
    shutil.copy(FIXTURE, path)
    db = DB(path)
    yield db
    db.close()


def collections(db):
    """``_collections`` rows keyed by name, with timestamps and token secrets removed."""
    out = {}
    for row in db.reader().execute("SELECT * FROM _collections"):
        col = dict(row)
        for key in ("fields", "indexes", "options"):
            col[key] = json.loads(col[key])
        del col["created"], col["updated"]
        for opt in col["options"].values():
            if isinstance(opt, dict):
                opt.pop("secret", None)
        out[col["name"]] = col
    return out


def table_columns(db, table):
    return [tuple(r) for r in db.reader().execute(f"PRAGMA table_info(`{table}`)")]


def test_collections_match_reference(fresh, reference):
    ours, theirs = collections(fresh), collections(reference)
    assert list(ours) == list(theirs)
    for name in theirs:
        assert ours[name] == theirs[name], name


def test_record_tables_match_reference(fresh, reference):
    for name in ["_params", "_collections", "_migrations", *collections(reference)]:
        assert table_columns(fresh, name) == table_columns(reference, name), name


def test_indexes_match_reference(fresh, reference):
    q = "SELECT name, tbl_name, sql FROM sqlite_master WHERE type = 'index' AND name NOT LIKE 'sqlite_autoindex%' ORDER BY name"
    assert fresh.reader().execute(q).fetchall() == reference.reader().execute(q).fetchall()


def test_auth_secrets_are_random_and_long(fresh):
    rows = fresh.reader().execute("SELECT options FROM _collections WHERE type = 'auth'").fetchall()
    secrets = [opt["secret"] for (raw,) in rows for opt in json.loads(raw).values() if isinstance(opt, dict) and "secret" in opt]
    assert len(secrets) == 10 and len(set(secrets)) == 10
    assert all(len(s) == 50 and s.isalnum() for s in secrets)


def test_migrations_recorded_like_reference(fresh, reference):
    q = "SELECT file FROM _migrations ORDER BY file"
    ours = [r[0] for r in fresh.reader().execute(q) if r[0] not in dict(DATA)]
    assert ours == [r[0] for r in reference.reader().execute(q)]


def test_opening_reference_data_runs_nothing(reference):
    before = collections(reference)
    assert run_system(reference) == []
    assert collections(reference) == before
    assert reference.reader().execute("SELECT count(*) FROM users").fetchone()[0] == 0  # the fixture holds no accounts


def test_rerun_is_a_noop(fresh):
    assert run_system(fresh) == []


def test_older_reference_data_is_refused(reference):
    with reference.write() as tx:
        tx.execute("DELETE FROM _migrations WHERE file = '1778828400_normalize_indexes.go'")
    with pytest.raises(RuntimeError, match="older data format"):
        run_system(reference)


def test_failed_migration_rolls_back_and_is_not_recorded(tmp_path):
    db = DB(tmp_path / "data.db")

    def broken(tx):
        tx.execute("CREATE TABLE half (x)")
        raise ValueError("boom")

    with pytest.raises(ValueError):
        migrations.run(db, [("1_ok.go", lambda tx: tx.execute("CREATE TABLE ok (x)")), ("2_broken.go", broken)])
    names = {r[0] for r in db.reader().execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "ok" in names and "half" not in names
    assert [r[0] for r in db.reader().execute("SELECT file FROM _migrations")] == ["1_ok.go"]
    db.close()


def test_system_list_matches_reference_names():
    assert [n for n, _ in SYSTEM] == sorted(n for n, _ in SYSTEM)


def test_old_lists_are_rewritten_once(fresh):
    col = new_collection("base", "tagged")
    add_field(col, new_field("select", "tags", values=["a", "é"], maxSelect=2))
    add_field(col, new_field("text", "note"))
    add_index(col, "idx_tags", True, "tags")
    old = '["a", "\\u00e9"]'
    with fresh.write() as tx:
        save(tx, col)
        rows = [("r1", old, old), ("r2", '["\\u00e9"]', ""), ("r3", '["é"]', ""), ("r4", "", ""), ("r5", "[]", "")]
        tx.executemany("INSERT INTO tagged (id, tags, note) VALUES (?, ?, ?)", rows)
        tx.execute("DELETE FROM _migrations WHERE file = ?", (DATA[0][0],))
    assert run_system(fresh) == []
    got = {r["id"]: (r["tags"], r["note"]) for r in fresh.reader().execute("SELECT * FROM tagged")}
    assert got["r1"] == ('["a","é"]', old)  # other fields keep their text
    assert got["r2"][0] == '["\\u00e9"]'  # r3 has the compact form already, and the index is unique
    assert [got[i][0] for i in ("r3", "r4", "r5")] == ['["é"]', "", "[]"]


def test_stored_settings_get_their_right_type(fresh):
    col = new_collection("base", "loose")
    wrong = [
        new_field("relation", "parent", collectionId="x", cascadeDelete="false", maxSelect=1.5, required="false"),
        new_field("number", "count", min="5", max="", hidden="false"),
        new_field("file", "doc", mimeTypes="image/png", maxSize=True, thumbs=None),
        new_field("date", "day", min=0, max=5),
    ]
    for f in wrong:
        add_field(col, f)
    with fresh.write() as tx:
        save(tx, new_collection("base", "loose"))
        tx.execute("UPDATE _collections SET fields = ? WHERE name = 'loose'", (json.dumps(col["fields"]),))
        tx.execute("DELETE FROM _migrations WHERE file = ?", (DATA[1][0],))
    before = collections(fresh)
    assert run_system(fresh) == []
    after = collections(fresh)
    fields = {f["name"]: f for f in after.pop("loose")["fields"]}
    parent, count, doc, day = (fields[f["name"]] for f in wrong)
    # what counted as true stays true, except that "false" no longer deletes records
    assert (parent["cascadeDelete"], parent["maxSelect"], parent["required"]) == (False, 2, True)
    assert (count["min"], count["max"], count["hidden"]) == (5, None, True)
    assert (doc["mimeTypes"], doc["maxSize"], doc["thumbs"]) == (["image/png"], 1, [])
    assert (day["min"], day["max"]) == ("1970-01-01 00:00:00.000Z", "1970-01-01 00:00:05.000Z")
    assert all(fits(default, f[k]) for f in fields.values() for k, default in DEFAULTS[f["type"]].items())
    assert after == {k: v for k, v in before.items() if k != "loose"}


def test_escaped_json_is_rewritten(fresh):
    col = new_collection("base", "noted")
    add_field(col, new_field("json", "data"))
    add_field(col, new_field("text", "note"))
    rows = {
        r'{"b":"caf\u00e9","a":1.50}': '{"b":"café","a":1.50}',  # only the escapes change
        r'["\ud83d\ude00\u00e9"]': '["😀é"]',
        r'["C:\\u00e9","\u0022\u000a"]': r'["C:\\u00e9","\"\n"]',  # an escaped backslash, a quote and a line break
        r'["\ud83d"]': r'["\ud83d"]',
    }
    with fresh.write() as tx:
        save(tx, col)
        tx.executemany("INSERT INTO noted (id, data, note) VALUES (?, ?, ?)", [(f"r{i}", old, old) for i, old in enumerate(rows)])
        tx.execute("DELETE FROM _migrations WHERE file = ?", (DATA[2][0],))
    assert run_system(fresh) == []
    got = [tuple(r) for r in fresh.reader().execute("SELECT data, note FROM noted ORDER BY id")]
    assert got == [(new, old) for old, new in rows.items()]
    assert all(json.loads(new) == json.loads(old) for new, old in got)
