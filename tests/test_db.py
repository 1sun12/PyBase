"""Tests for pybase.core.db."""

import sqlite3
import threading

import pytest

from pybase.core import db as dbmod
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
