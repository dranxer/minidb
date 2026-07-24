"""
Write-Ahead Log (redo logging).

The golden rule of durability: **the log record hits the disk before the data page does.**
On COMMIT we append the transaction's changes plus a commit marker and `fsync()` the log.
Only then is the commit acknowledged. The actual B+tree pages can be flushed later, during
a checkpoint.

If the process dies after a commit is fsynced but before its pages were flushed, recovery
re-applies ("redoes") every committed transaction whose commit timestamp is newer than the
last checkpoint. Uncommitted transactions have no commit marker, so they are simply ignored.

Records are newline-delimited JSON so you can literally `cat wal.log` in a demo.
"""
from __future__ import annotations

import json
import os
from typing import Iterator


class WAL:
    def __init__(self, path: str):
        self.path = path
        self.f = open(path, "a+b")

    def append(self, record: dict):
        line = (json.dumps(record, separators=(",", ":")) + "\n").encode()
        self.f.write(line)

    def commit(self, record: dict):
        """Append a record and force it to stable storage (the durability point)."""
        self.append(record)
        self.f.flush()
        os.fsync(self.f.fileno())

    def replay(self) -> Iterator[dict]:
        """Yield every well-formed record. A torn final line (crash mid-write) is skipped."""
        self.f.seek(0)
        for raw in self.f.read().split(b"\n"):
            if not raw:
                continue
            try:
                yield json.loads(raw)
            except json.JSONDecodeError:
                return  # truncated tail record from a crash — stop here

    def truncate(self):
        self.f.seek(0)
        self.f.truncate()
        self.f.flush()
        os.fsync(self.f.fileno())

    def close(self):
        self.f.close()
