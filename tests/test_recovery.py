"""
Crash-recovery test.

We commit data in a child process that hard-exits with os._exit() *before* checkpointing,
so the B+tree pages never reach disk — only the fsynced WAL does. A fresh Database opened
on the same file must reconstruct every committed row via WAL replay.
"""
import os
import subprocess
import sys
import tempfile

from minidb.engine import Database

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CHILD = r"""
import os, sys
from minidb.engine import Database
db = Database(sys.argv[1])
if "acct" not in db.tables:
    db.create_table("acct", ["id", "bal"])
txn = db.begin()
for i in range(500):
    txn.put("acct", i, {"id": i, "bal": i * 10})
txn.commit()                 # fsynced WAL == durable
os._exit(0)                  # crash before checkpoint()/close()
"""


def test_wal_recovers_committed_data_after_crash():
    path = tempfile.mktemp(suffix=".db")
    env = dict(os.environ, PYTHONPATH=_ROOT)
    subprocess.run([sys.executable, "-c", _CHILD, path], check=True, env=env)

    db = Database(path)  # _recover() runs in the constructor
    txn = db.begin()
    rows = txn.scan("acct")
    assert len(rows) == 500, f"expected 500 recovered rows, got {len(rows)}"
    assert txn.get("acct", 321) == {"id": 321, "bal": 3210}
    db.close()
    for ext in ("", ".wal", ".meta", ".meta.tmp"):
        try:
            os.remove(path + ext)
        except OSError:
            pass


def test_checkpoint_truncates_wal_and_survives_reopen():
    path = tempfile.mktemp(suffix=".db")
    db = Database(path)
    db.create_table("t", ["id", "v"])
    tx = db.begin()
    for i in range(100):
        tx.put("t", i, {"id": i, "v": f"v{i}"})
    tx.commit()
    db.checkpoint()
    assert os.path.getsize(path + ".wal") == 0, "WAL should be truncated after checkpoint"
    db.close()

    db2 = Database(path)  # clean reopen from checkpointed B+tree
    assert db2.begin().get("t", 50) == {"id": 50, "v": "v50"}
    db2.close()
    for ext in ("", ".wal", ".meta", ".meta.tmp"):
        try:
            os.remove(path + ext)
        except OSError:
            pass
