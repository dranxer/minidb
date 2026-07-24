import os
import tempfile

import pytest

from minidb.engine import Database
from minidb.sql import Executor, SQLError


def _ex():
    path = tempfile.mktemp(suffix=".db")
    db = Database(path)
    return path, db, Executor(db)


def _clean(path, db):
    db.close()
    for ext in ("", ".wal", ".meta", ".meta.tmp"):
        try:
            os.remove(path + ext)
        except OSError:
            pass


def test_crud_roundtrip():
    path, db, ex = _ex()
    ex.execute("CREATE TABLE users (id, name, age)")
    ex.execute("INSERT INTO users VALUES (1, 'alice', 30)")
    ex.execute("INSERT INTO users VALUES (2, 'bob', 17)")
    ex.execute("INSERT INTO users VALUES (3, 'carol', 25)")

    res = ex.execute("SELECT name, age FROM users WHERE id = 1")
    assert res["rows"] == [["alice", 30]]

    res = ex.execute("SELECT * FROM users WHERE age > 18")
    names = sorted(r[1] for r in res["rows"])
    assert names == ["alice", "carol"]

    ex.execute("UPDATE users SET age = 18 WHERE id = 2")
    assert ex.execute("SELECT age FROM users WHERE id = 2")["rows"] == [[18]]

    ex.execute("DELETE FROM users WHERE id = 3")
    assert ex.execute("SELECT * FROM users")["rows"].__len__() == 2
    _clean(path, db)


def test_duplicate_primary_key_rejected():
    path, db, ex = _ex()
    ex.execute("CREATE TABLE t (id, v)")
    ex.execute("INSERT INTO t VALUES (1, 'x')")
    with pytest.raises(SQLError):
        ex.execute("INSERT INTO t VALUES (1, 'y')")
    _clean(path, db)


def test_explicit_transaction_commit_and_rollback():
    path, db, ex = _ex()
    ex.execute("CREATE TABLE t (id, v)")
    ex.execute("BEGIN")
    ex.execute("INSERT INTO t VALUES (1, 'a')")
    ex.execute("ROLLBACK")
    assert ex.execute("SELECT * FROM t")["rows"] == []

    ex.execute("BEGIN")
    ex.execute("INSERT INTO t VALUES (2, 'b')")
    ex.execute("COMMIT")
    assert ex.execute("SELECT v FROM t WHERE id = 2")["rows"] == [["b"]]
    _clean(path, db)
