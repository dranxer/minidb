"""Rough benchmarks. Numbers are indicative (pure-Python, single core)."""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))  # run from repo root: python scripts/<name>.py
import os
import random
import tempfile
import time

from minidb.engine import Database


def main():
    path = tempfile.mktemp(suffix=".db")
    db = Database(path)
    db.create_table("t", ["id", "payload"])

    N = 50_000
    # bulk load in one transaction
    t0 = time.perf_counter()
    txn = db.begin()
    for i in range(N):
        txn.put("t", i, {"id": i, "payload": "x" * 32})
    txn.commit()
    db.checkpoint()
    load = time.perf_counter() - t0

    tree = db.tables["t"].tree

    # point lookups from the durable B+tree
    ks = [random.randrange(N) for _ in range(20_000)]
    t0 = time.perf_counter()
    for k in ks:
        tree.get(k)
    look = time.perf_counter() - t0

    # range scan
    t0 = time.perf_counter()
    c = sum(1 for _ in tree.scan(10_000, 20_000))
    rng = time.perf_counter() - t0

    print(f"rows                : {N:,}")
    print(f"B+tree height       : {tree.height()}")
    print(f"bulk load + checkpoint: {load:.2f}s  ({N/load:,.0f} rows/s)")
    print(f"point lookups       : {len(ks)/look:,.0f} ops/s  ({look/len(ks)*1e6:.1f} us/op)")
    print(f"range scan {c:,} rows : {rng*1e3:.1f} ms")

    db.close()
    for ext in ("", ".wal", ".meta"):
        try:
            os.remove(path + ext)
        except OSError:
            pass


if __name__ == "__main__":
    main()
