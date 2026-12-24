"""Tests for pybase.core.db."""

import io
import os
import sqlite3
import stat
import threading

import pytest

from pybase.core import db as dbmod
from pybase.core.app import App
from pybase.core.db import DB


@pytest.fixture
def db(tmp_path):
    d = DB(tmp_path / "data.db")
    with d.write() as tx:
        tx.execute("CREATE TABLE t (v INTEGER)")
    yield d
    d.close()


def test_pragmas(db):
    for conn in (db._writer, db.reader()):
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 10000
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1  # NORMAL
        assert conn.execute("PRAGMA temp_store").fetchone()[0] == 2  # MEMORY
        assert conn.execute("PRAGMA cache_size").fetchone()[0] == -32000


def test_write_commits_and_readers_see_it(db):
    with db.write() as tx:
        tx.execute("INSERT INTO t VALUES (1)")
    assert db.reader().execute("SELECT count(*) FROM t").fetchone()[0] == 1


def test_write_rolls_back_on_error(db):
    with pytest.raises(ValueError):
        with db.write() as tx:
            tx.execute("INSERT INTO t VALUES (1)")
            raise ValueError
    assert db.reader().execute("SELECT count(*) FROM t").fetchone()[0] == 0


def test_nested_write_joins_outer_transaction(db):
    with pytest.raises(ValueError):
        with db.write() as tx:
            tx.execute("INSERT INTO t VALUES (1)")
            with db.write() as inner:
                assert inner is tx
                inner.execute("INSERT INTO t VALUES (2)")
            raise ValueError  # the inner insert must roll back too
    assert db.reader().execute("SELECT count(*) FROM t").fetchone()[0] == 0
    with db.write() as tx:  # depth is reset, so a new transaction starts cleanly
        tx.execute("INSERT INTO t VALUES (3)")
    assert db.reader().execute("SELECT count(*) FROM t").fetchone()[0] == 1


def test_reader_per_thread(db):
    seen = []
    t = threading.Thread(target=lambda: seen.append(db.reader()))
    t.start()
    t.join()
    assert seen[0] is not db.reader()
    assert db.reader() is db.reader()


def test_writes_from_threads_are_serialized(db):
    def work():
        for _ in range(50):
            with db.write() as tx:
                n = tx.execute("SELECT count(*) FROM t").fetchone()[0]
                tx.execute("INSERT INTO t VALUES (?)", (n,))

    threads = [threading.Thread(target=work) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    rows = [r[0] for r in db.reader().execute("SELECT v FROM t ORDER BY v")]
    assert rows == list(range(200))  # no two writers saw the same count


def test_old_sqlite_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(sqlite3, "sqlite_version_info", (3, 37, 2))
    with pytest.raises(RuntimeError, match="SQLite >= 3.38.0"):
        dbmod.connect(tmp_path / "x.db")


def test_after_commit_runs_after_outermost_commit(db):
    seen = []
    db.after_commit(lambda: seen.append("now"))  # outside a transaction: immediate
    with db.write():
        with db.write():
            db.after_commit(lambda: seen.append("ok"), lambda e: seen.append("err"))
        assert seen == ["now"]
    assert seen == ["now", "ok"]
    with pytest.raises(ValueError):
        with db.write():
            db.after_commit(lambda: seen.append("ok2"), lambda e: seen.append(type(e).__name__))
            raise ValueError
    assert seen == ["now", "ok", "ValueError"]


def test_conn_is_writer_only_inside_write(db):
    assert db.conn() is db.reader()
    with db.write() as tx:
        assert db.conn() is tx


def test_readers_of_finished_threads_are_closed(db):
    for _ in range(20):
        t = threading.Thread(target=db.reader)
        t.start()
        t.join()
    assert len(db._readers) <= 2


def test_failed_commit_rolls_back(db):
    with db.write() as tx:
        tx.execute("CREATE TABLE p (id INTEGER PRIMARY KEY)")
        tx.execute("CREATE TABLE c (p INTEGER REFERENCES p(id) DEFERRABLE INITIALLY DEFERRED)")
    seen = []
    with pytest.raises(sqlite3.IntegrityError):
        with db.write() as tx:
            tx.execute("INSERT INTO c VALUES (1)")  # only COMMIT notices the missing parent
            db.after_commit(lambda: seen.append("ok"), lambda e: seen.append(type(e).__name__))
    assert seen == ["IntegrityError"]
    with db.write() as tx:  # the writer is usable again
        assert tx.execute("SELECT count(*) FROM c").fetchone()[0] == 0


def test_callbacks_run_without_the_lock_and_all_of_them(db):
    seen = []

    def other_thread_writes():
        def work():
            with db.write() as tx:
                tx.execute("INSERT INTO t VALUES (1)")
            seen.append("other")

        t = threading.Thread(target=work, daemon=True)
        t.start()
        t.join(5)

    def boom():
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        with db.write():
            db.after_commit(boom)
            db.after_commit(other_thread_writes)
            db.after_commit(lambda: seen.append("last"))
    assert seen == ["other", "last"]


def test_snapshot_ignores_later_writes(db):
    count = lambda: db.conn().execute("SELECT count(*) FROM t").fetchone()[0]  # noqa: E731
    with db.snapshot():
        assert count() == 0
        with db.write() as tx:
            tx.execute("INSERT INTO t VALUES (1)")
        assert count() == 0
        with db.snapshot():  # a nested one starts from the current state
            assert count() == 1
        assert count() == 0
    assert count() == 1


def test_snapshot_inside_a_write_sees_the_state_before_it(db):
    count = lambda: db.conn().execute("SELECT count(*) FROM t").fetchone()[0]  # noqa: E731
    with db.write() as tx:
        tx.execute("INSERT INTO t VALUES (1)")
        with db.snapshot():
            assert count() == 0
            with db.write():  # e.g. a hook that saves while a broadcast is being built
                assert count() == 1
            assert count() == 0
        assert count() == 1


@pytest.mark.skipif(os.name == "nt", reason="Windows has no such modes")
def test_other_accounts_cannot_read_the_data(tmp_path):
    def modes():
        return {p.name: stat.S_IMODE(p.stat().st_mode) for p in (folder, *folder.iterdir())}

    old_umask = os.umask(0o022)  # what most systems use
    try:
        folder = tmp_path / "pb_data"
        app = App(folder)
        app.bootstrap()
        app.storage.write("a/b/c.txt", io.BytesIO(b"x"), "text/plain")
        app.backups.create("first.zip")
        new = modes()
        assert all(mode & 0o077 == 0 for mode in new.values()), new
        app.close()

        for path in (folder, *folder.iterdir()):  # as older versions left it
            path.chmod(0o755 if path.is_dir() else 0o644)
        app.bootstrap()
        old = modes()
        assert old.pop("pb_data") == 0o755  # it may be a folder that others use too
        assert {"data.db", "auxiliary.db", "storage", "backups"} <= set(old)
        assert all(mode & 0o007 == 0 for name, mode in old.items() if name != ".pb_temp_to_delete"), old
        app.close()
    finally:
        os.umask(old_umask)
