"""
The database engine: tables, MVCC transactions, durability, and recovery.

Concurrency model — **snapshot isolation via multi-version concurrency control (MVCC):**

  * A monotonically increasing commit clock stamps every committed transaction.
  * `begin()` captures a read timestamp. Reads return the newest version whose
    `begin_ts <= read_ts` — so a transaction sees a *stable snapshot* of the database
    as of the moment it started. Readers never block writers and writers never block
    readers (no read locks — the win of MVCC).
  * Writes are buffered privately until commit.
  * `commit()` uses **first-committer-wins** conflict detection: if any key in the write
    set was committed by someone else after our read timestamp, we abort with a
    write-write conflict (this is what prevents lost updates under snapshot isolation).

Durability: commit appends the write set + a commit marker to the WAL and fsyncs it. The
B+tree pages are flushed lazily at `checkpoint()`. On startup, `_recover()` replays any
committed transaction newer than the last checkpoint, so an un-checkpointed crash loses
nothing.
"""
from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .btree import BPlusTree
from .pager import Pager
from .wal import WAL

TOMBSTONE = "__deleted__"


class Conflict(Exception):
    """Raised when a commit would overwrite a change made after this txn started."""


@dataclass
class _Version:
    begin_ts: int
    value: Optional[dict]  # None == deleted (tombstone)


class Table:
    def __init__(self, name: str, tree: BPlusTree):
        self.name = name
        self.tree = tree
        # In-memory version chains for MVCC: key -> [oldest..newest] versions.
        self.versions: Dict[int, List[_Version]] = {}
        # Last committer per key, for write-write conflict detection.
        self.last_commit_ts: Dict[int, int] = {}

    def visible(self, key: int, read_ts: int) -> Optional[dict]:
        chain = self.versions.get(key)
        if chain:
            for v in reversed(chain):
                if v.begin_ts <= read_ts:
                    return v.value
            return None
        # Not in the in-memory chain -> fall back to the durable B+tree base image.
        raw = self.tree.get(key)
        return json.loads(raw) if raw is not None else None

    def install(self, key: int, value: Optional[dict], commit_ts: int):
        # Memory only. The B+tree is NOT touched here: between checkpoints the durable
        # record of a commit is the fsynced WAL. Writing tree pages eagerly would risk a
        # torn/half-split page surviving a crash while the matching WAL is the real source
        # of truth. Tree pages are materialised in bulk at checkpoint() from a consistent
        # state, so the on-disk tree is always structurally valid.
        self.versions.setdefault(key, []).append(_Version(commit_ts, value))
        self.last_commit_ts[key] = commit_ts

    def flush_to_tree(self):
        """Materialise the newest committed version of every key into the B+tree.
        Called only at checkpoint, when no torn state can be observed."""
        for key, chain in self.versions.items():
            value = chain[-1].value
            if value is None:
                self.tree.delete(key)
            else:
                self.tree.put(key, json.dumps(value, separators=(",", ":")).encode())

    def all_keys(self):
        keys = set(self.versions.keys())
        for k, _ in self.tree.scan():
            keys.add(k)
        return keys


class Transaction:
    def __init__(self, db: "Database", read_ts: int):
        self.db = db
        self.read_ts = read_ts
        self.writes: Dict[Tuple[str, int], Optional[dict]] = {}
        self.active = True

    # ---- reads see (own writes) over (snapshot) ----
    def get(self, table: str, key: int) -> Optional[dict]:
        if (table, key) in self.writes:
            return self.writes[(table, key)]
        return self.db._table(table).visible(key, self.read_ts)

    def put(self, table: str, key: int, row: dict):
        self.db._table(table)  # validate table exists
        self.writes[(table, key)] = row

    def delete(self, table: str, key: int):
        self.db._table(table)
        self.writes[(table, key)] = None

    def scan(self, table: str):
        """Snapshot-consistent ordered scan (own writes layered on top)."""
        t = self.db._table(table)
        keys = t.all_keys()
        for (tb, k) in self.writes:
            if tb == table:
                keys.add(k)
        rows = []
        for key in sorted(keys):
            if (table, key) in self.writes:
                val = self.writes[(table, key)]
            else:
                val = t.visible(key, self.read_ts)
            if val is not None:
                rows.append((key, val))
        return rows

    def commit(self):
        if not self.active:
            raise RuntimeError("transaction already finished")
        self.db._commit(self)
        self.active = False

    def abort(self):
        self.active = False


class Database:
    def __init__(self, path: str):
        self.path = path
        self.wal_path = path + ".wal"
        self.meta_path = path + ".meta"
        self._lock = threading.RLock()
        self.pager = Pager(path)
        self.wal = WAL(self.wal_path)
        self.tables: Dict[str, Table] = {}
        self.commit_clock = 0
        self.checkpoint_ts = 0
        self._catalog: Dict[str, dict] = {}  # table -> {"root": pno, "columns": [...]}
        self._load_meta()
        self._recover()

    # ---------------- catalog / meta ----------------
    def _load_meta(self):
        if os.path.exists(self.meta_path):
            with open(self.meta_path) as f:
                meta = json.load(f)
            self._catalog = meta.get("catalog", {})
            self.commit_clock = meta.get("commit_clock", 0)
            self.checkpoint_ts = meta.get("checkpoint_ts", 0)
            for name, info in self._catalog.items():
                self.tables[name] = Table(name, BPlusTree(self.pager, info["root"]))

    def _save_meta(self):
        # A B+tree's root page can move when the root splits — persist the live root
        # for every table so recovery/reopen descends from the correct page.
        for name, tbl in self.tables.items():
            self._catalog[name]["root"] = tbl.tree.root
        tmp = self.meta_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump({
                "catalog": self._catalog,
                "commit_clock": self.commit_clock,
                "checkpoint_ts": self.checkpoint_ts,
            }, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.meta_path)  # atomic on POSIX

    def create_table(self, name: str, columns: List[str]):
        with self._lock:
            if name in self.tables:
                raise ValueError(f"table {name} already exists")
            tree = BPlusTree(self.pager)
            self._catalog[name] = {"root": tree.root, "columns": columns}
            self.tables[name] = tree_tbl = Table(name, tree)
            self.pager.flush()
            self._save_meta()
            return tree_tbl

    def _table(self, name: str) -> Table:
        if name not in self.tables:
            raise KeyError(f"no such table: {name}")
        return self.tables[name]

    def columns(self, name: str) -> List[str]:
        return self._catalog[name]["columns"]

    # ---------------- transactions ----------------
    def begin(self) -> Transaction:
        with self._lock:
            return Transaction(self, self.commit_clock)

    def _commit(self, txn: Transaction):
        with self._lock:
            if not txn.writes:  # read-only: nothing to persist
                return
            # ---- write-write conflict detection (first committer wins) ----
            for (table, key) in txn.writes:
                last = self.tables[table].last_commit_ts.get(key, 0)
                if last > txn.read_ts:
                    raise Conflict(
                        f"write-write conflict on {table}:{key} "
                        f"(committed at {last} > read_ts {txn.read_ts})"
                    )
            # ---- durability: WAL first, fsync, THEN apply ----
            commit_ts = self.commit_clock + 1
            record = {
                "ts": commit_ts,
                "w": [[t, k, v] for (t, k), v in txn.writes.items()],
            }
            self.wal.commit(record)          # fsynced here == the commit point
            self._apply(record)              # install versions + write B+tree pages
            self.commit_clock = commit_ts

    def _apply(self, record: dict):
        ts = record["ts"]
        for table, key, value in record["w"]:
            self.tables[table].install(key, value, ts)

    # ---------------- durability plumbing ----------------
    def checkpoint(self):
        """Materialise committed versions into the B+tree, flush pages, record the
        checkpoint, and truncate the WAL. After this the on-disk tree is a complete,
        consistent image up to commit_clock, so the WAL is no longer needed."""
        with self._lock:
            for tbl in self.tables.values():
                tbl.flush_to_tree()
            self.pager.flush()
            self.checkpoint_ts = self.commit_clock
            self._save_meta()          # persists updated roots + checkpoint_ts
            self.pager.flush()
            self.wal.truncate()

    def _recover(self):
        """Redo committed transactions newer than the last checkpoint."""
        replayed = 0
        for record in self.wal.replay():
            if record["ts"] > self.checkpoint_ts:
                # tables referenced must already exist in the catalog
                self._apply(record)
                self.commit_clock = max(self.commit_clock, record["ts"])
                replayed += 1
        if replayed:
            self.pager.flush()

    def close(self):
        with self._lock:
            self.checkpoint()
            self.wal.close()
            self.pager.close()
