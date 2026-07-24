"""MVCC / snapshot-isolation semantics — the concurrency guarantees."""
import os
import tempfile

import pytest

from minidb.engine import Conflict, Database


def _db():
    path = tempfile.mktemp(suffix=".db")
    db = Database(path)
    db.create_table("kv", ["id", "val"])
    return path, db


def _cleanup(path, db):
    db.close()
    for ext in ("", ".wal", ".meta", ".meta.tmp"):
        try:
            os.remove(path + ext)
        except OSError:
            pass


def test_snapshot_isolation_reads_are_stable():
    """A transaction sees the DB as of its start, even if others commit meanwhile."""
    path, db = _db()
    t0 = db.begin(); t0.put("kv", 1, {"id": 1, "val": "v1"}); t0.commit()

    reader = db.begin()                      # snapshot taken here
    assert reader.get("kv", 1)["val"] == "v1"

    writer = db.begin()
    writer.put("kv", 1, {"id": 1, "val": "v2"})
    writer.commit()                          # commits a newer version

    # reader still sees its snapshot, NOT the newer committed value
    assert reader.get("kv", 1)["val"] == "v1"
    # a brand-new transaction sees the latest
    assert db.begin().get("kv", 1)["val"] == "v2"
    _cleanup(path, db)


def test_write_write_conflict_is_detected():
    """Two txns start together and both write key 1 -> second committer aborts."""
    path, db = _db()
    seed = db.begin(); seed.put("kv", 1, {"id": 1, "val": "seed"}); seed.commit()

    a = db.begin()
    b = db.begin()
    a.put("kv", 1, {"id": 1, "val": "a"})
    b.put("kv", 1, {"id": 1, "val": "b"})
    a.commit()                               # first committer wins
    with pytest.raises(Conflict):
        b.commit()                           # lost-update prevented
    assert db.begin().get("kv", 1)["val"] == "a"
    _cleanup(path, db)


def test_uncommitted_writes_are_invisible():
    path, db = _db()
    t = db.begin()
    t.put("kv", 5, {"id": 5, "val": "dirty"})
    # another transaction must not see t's uncommitted write (no dirty reads)
    assert db.begin().get("kv", 5) is None
    t.abort()
    assert db.begin().get("kv", 5) is None
    _cleanup(path, db)


def test_read_your_own_writes():
    path, db = _db()
    t = db.begin()
    t.put("kv", 9, {"id": 9, "val": "mine"})
    assert t.get("kv", 9)["val"] == "mine"   # sees its own uncommitted write
    _cleanup(path, db)
