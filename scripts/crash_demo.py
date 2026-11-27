"""
Crash-recovery demo — the money shot.

    python scripts/crash_demo.py

It runs a child process that inserts and COMMITs 1,000 rows, then hard-kills itself
with os._exit(0) *before checkpointing* — so the B+tree pages were never flushed and
only the write-ahead log made it to disk. The parent then reopens the database and shows
that WAL replay has fully reconstructed the committed data.
"""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))  # run from repo root: python scripts/<name>.py
import os
import subprocess
import sys
import tempfile

CHILD = r"""
import os, sys
from minidb.engine import Database
db = Database(sys.argv[1])
if "users" not in db.tables:
    db.create_table("users", ["id", "name"])
txn = db.begin()
for i in range(1000):
    txn.put("users", i, {"id": i, "name": f"user{i}"})
txn.commit()          # WAL is fsynced here -> durable
print("child: committed 1000 rows, WAL fsynced; crashing WITHOUT checkpoint")
sys.stdout.flush()
os._exit(0)           # simulate power loss: no checkpoint(), no clean close()
"""


def main():
    path = tempfile.mktemp(suffix=".db")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, PYTHONPATH=root)

    print("=== running child that commits then crashes ===")
    subprocess.run([sys.executable, "-c", CHILD, path], check=True, env=env)

    print("\n=== reopening database in a fresh process (recovery runs) ===")
    from minidb.engine import Database
    db = Database(path)
    txn = db.begin()
    rows = txn.scan("users")
    print(f"recovered rows: {len(rows)}")
    assert len(rows) == 1000, "recovery FAILED"
    assert txn.get("users", 777) == {"id": 777, "name": "user777"}
    print("sample row 777:", txn.get("users", 777))
    print("\n✅ RECOVERY SUCCEEDED — WAL replay restored every committed row.")
    db.close()
    for ext in ("", ".wal", ".meta"):
        try:
            os.remove(path + ext)
        except OSError:
            pass


if __name__ == "__main__":
    main()
