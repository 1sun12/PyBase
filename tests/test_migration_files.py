"""Migration files: `pybase migrate` and the files that run when the server starts."""

import sys

import pytest

from pybase import PyBase
from pybase.cli import main
from pybase.core import migrations
from pybase.core.collection import add_field, new_collection, save
from pybase.core.fields import new_field
from pybase.core.migrations import MigrationError
from pybase.migrations import DATA, SYSTEM

ADD = """
def up(app):
    app.records("notes").create({{"title": "{0}"}})

def down(app):
    for note in app.records("notes").all("title = '{0}'"):
        app.delete(note)
"""


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    app = PyBase()
    app.bootstrap()
    col = new_collection("base", "notes")
    add_field(col, new_field("text", "title"))
    with app.db.write() as tx:
        save(tx, col)
    app.migrations_dir.mkdir()
    yield app
    app.close()


def write(app, name, text):
    (app.migrations_dir / name).write_text(text)


def titles(app):
    return [r[0] for r in app.db.reader().execute("SELECT title FROM notes ORDER BY rowid")]


def recorded(app):
    own = dict(SYSTEM) | dict(DATA)
    return [r[0] for r in app.db.reader().execute("SELECT file FROM _migrations ORDER BY rowid") if r[0] not in own]


def test_create_writes_an_empty_file(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["migrate", "create", "add_status"]) == 0
    assert main(["migrate", "create", "../a b"]) == 0  # the name can't leave the folder
    first, second = sorted((tmp_path / "migrations").iterdir())
    assert first.name.endswith("_add_status.py") and first.name.split("_")[0].isdigit()
    assert second.name.endswith("_a_b.py") and str(second.relative_to(tmp_path)) in capsys.readouterr().out
    assert not (tmp_path / "pb_data").exists()
    assert main(["migrate", "create", "/"]) == 1
    assert main(["migrate", "up"]) == 0
    assert main(["migrate", "down", "2"]) == 0


def test_new_files_run_once_and_in_order(app):
    write(app, "2_b.py", ADD.format("b"))
    write(app, "1_a.py", ADD.format("a"))
    write(app, "_helpers.py", "raise RuntimeError")
    assert migrations.up(app) == ["1_a.py", "2_b.py"]
    assert migrations.up(app) == []
    write(app, "0_late.py", ADD.format("late"))  # e.g. from a branch that was merged later
    assert migrations.up(app) == ["0_late.py"]
    assert titles(app) == ["a", "b", "late"]
    assert migrations.down(app) == ["0_late.py"]  # the last one that ran, not the highest name
    assert migrations.down(app, 5) == ["2_b.py", "1_a.py"]
    assert titles(app) == [] and recorded(app) == []


def test_a_failed_file_is_rolled_back_and_stops_the_rest(app):
    write(app, "1_a.py", ADD.format("a"))
    write(app, "2_broken.py", ADD.format("half").replace("\ndef down", "    1 / 0\n\ndef down"))
    write(app, "3_c.py", ADD.format("c"))
    with pytest.raises(MigrationError, match=r"2_broken\.py failed") as err:
        migrations.up(app)
    assert isinstance(err.value.__cause__, ZeroDivisionError)
    assert titles(app) == ["a"] and recorded(app) == ["1_a.py"]


def test_a_failed_undo_is_rolled_back(app):
    write(app, "1_a.py", ADD.format("a") + "    1 / 0\n")
    migrations.up(app)
    with pytest.raises(MigrationError, match=r"1_a\.py failed"):
        migrations.down(app)
    assert titles(app) == ["a"] and recorded(app) == ["1_a.py"]


def test_a_hook_that_fails_after_the_commit(app):
    @app.on_record_after_create_success("notes")
    def broken(e):
        raise RuntimeError("no mail today")

    write(app, "1_a.py", ADD.format("a"))
    with pytest.raises(MigrationError, match=r"1_a\.py was applied, but a hook failed"):
        migrations.up(app)
    assert titles(app) == ["a"] and recorded(app) == ["1_a.py"]


def test_nothing_is_undone_if_one_file_cannot_be(app):
    write(app, "1_a.py", ADD.format("a").split("def down")[0])
    write(app, "2_b.py", ADD.format("b"))
    migrations.up(app)
    with pytest.raises(MigrationError, match=r"1_a\.py has no down"):
        migrations.down(app, 2)
    (app.migrations_dir / "1_a.py").unlink()
    with pytest.raises(MigrationError, match=r"1_a\.py doesn't exist"):
        migrations.down(app, 2)
    assert titles(app) == ["a", "b"] and recorded(app) == ["1_a.py", "2_b.py"]


@pytest.mark.parametrize(
    ("name", "text", "message"),
    [
        ("1_x.py", "", "has no up"),
        ("1_x.py", "async def up(app): ...", "not async"),
        ("1_x.py", "def up(app:", "SyntaxError"),
        (DATA[0][0], "def up(app): ...", "reserved"),  # it would count as applied
    ],
)
def test_unusable_files_are_refused(app, name, text, message):
    write(app, name, text)
    with pytest.raises(MigrationError, match=message) as err:
        migrations.up(app)
    assert name in str(err.value) and recorded(app) == []


def test_own_migrations_cannot_be_undone(app, capsys):
    with app.db.write() as tx:
        tx.execute("INSERT INTO _migrations (file, applied) VALUES ('1700000000_other.js', 1)")
    assert migrations.down(app, 100) == []
    with app.db.write() as tx:
        assert migrations.applied(tx) == {n for n, _ in SYSTEM + DATA} | {"1700000000_other.js"}
    with pytest.raises(SystemExit):
        main(["migrate", "down", "0"])


def test_the_server_runs_new_files_before_it_starts(app, monkeypatch, capsys):
    import pybase.apis.serve as serve_mod

    app.close()
    started = []
    monkeypatch.setattr(serve_mod.uvicorn, "run", lambda *a, **k: started.append(titles(sys.modules["main"].app)))
    (app.data_dir.parent / "main.py").write_text('from pybase import PyBase\n\napp = PyBase(migrations_dir="changes")\n')
    app.migrations_dir.rename("changes")
    app.migrations_dir = app.migrations_dir.with_name("changes")
    write(app, "1_a.py", ADD.format("a"))
    assert main(["serve"]) == 0
    assert started == [["a"]]
    write(app, "2_broken.py", "def up(app): 1 / 0\n")
    assert main(["serve"]) == 1
    assert len(started) == 1
    err = capsys.readouterr().err
    assert "ZeroDivisionError" in err and "Error: changes/2_broken.py failed" in err.replace("\\", "/")
    app.bootstrap()  # the fixture closes it


def test_settings_changed_twice_in_one_file(app):
    save = '    app.save_settings({"meta": {"%s": "%s"}})\n'
    write(app, "1_s.py", "def up(app):\n" + save % ("appName", "x") + save % ("appURL", "https://x.example"))
    migrations.up(app)
    assert (app.settings["meta"]["appName"], app.settings["meta"]["appURL"]) == ("x", "https://x.example")
