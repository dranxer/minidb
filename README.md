# minidb — a database engine from scratch 🗄️

![Python](https://img.shields.io/badge/Python-3.9+-3776AB?logo=python&logoColor=white)
[![CI](https://github.com/dranxer/minidb/actions/workflows/ci.yml/badge.svg)](https://github.com/dranxer/minidb/actions/workflows/ci.yml)
![Coverage](https://img.shields.io/badge/coverage-83%25-green)
![Dependencies](https://img.shields.io/badge/runtime%20deps-0-success)
![License](https://img.shields.io/badge/License-MIT-green)

A small but **real** relational storage engine, written in pure Python with **zero runtime
dependencies**. It has the parts a production database actually has — a disk-backed
**B+tree** index, a **write-ahead log** for crash recovery, **MVCC** transactions with
**snapshot isolation**, and a **SQL** front-end — each kept small enough to read in an
afternoon.

> Built to *understand* databases by building one. Every design decision below is one I can
> defend in an interview — see [Interview talking points](#interview-talking-points).

```sql
minidb> CREATE TABLE users (id, name, age);
minidb> INSERT INTO users VALUES (1, 'alice', 30);
minidb> SELECT name, age FROM users WHERE age > 18;
+-------+-----+
| name  | age |
+-------+-----+
| alice | 30  |
+-------+-----+
```


<p align="center"><img src="docs/architecture.svg" alt="minidb architecture" width="100%"></p>

## Architecture

```
          SQL text
             │
   ┌─────────▼─────────┐   hand-written parser + executor
   │      sql.py        │   CREATE / INSERT / SELECT / UPDATE / DELETE / BEGIN..COMMIT
   └─────────┬─────────┘
   ┌─────────▼─────────┐   MVCC: snapshot-isolation reads, first-committer-wins conflicts
   │     engine.py      │   commit = append WAL + fsync, then apply
   └───┬───────────┬────┘
   ┌───▼────┐  ┌───▼────┐
   │ wal.py │  │btree.py│   redo log (durability)   +   B+tree index (fast lookup/range)
   └───┬────┘  └───┬────┘
       └─────┬─────┘
        ┌────▼────┐         4 KB paged file; page 0 = header
        │ pager.py│
        └─────────┘
```

## What's inside

| Component | File | Highlights |
|-----------|------|------------|
| **Pager** | `pager.py` | Fixed 4 KB pages, file header, `fsync` durability |
| **B+tree** | `btree.py` | Node splits, leaf chaining for range scans, disk persistence, ~3-level height at 50k rows |
| **WAL** | `wal.py` | Redo logging; commit fsyncs the log *before* data pages are flushed |
| **Engine** | `engine.py` | MVCC version chains, snapshot isolation, write-write conflict detection, checkpoint + recovery |
| **SQL** | `sql.py` | Dependency-free parser + executor; PK lookups skip the full scan |
| **Shell** | `__main__.py` | `python -m minidb mydb.db` |

## Quickstart

```bash
git clone https://github.com/dranxer/minidb && cd minidb
python -m minidb mydb.db          # interactive SQL shell
```

```sql
CREATE TABLE accounts (id, owner, balance);
INSERT INTO accounts VALUES (1, 'alice', 100);
INSERT INTO accounts VALUES (2, 'bob', 50);
UPDATE accounts SET balance = 80 WHERE id = 1;
SELECT * FROM accounts WHERE balance > 60;
```

## The crash-recovery demo 💥

The single best thing to show off. A child process commits 1,000 rows and then **hard-kills
itself before checkpointing** — so only the fsynced WAL survived, not the B+tree pages. A
fresh process then rebuilds everything from the log:

```bash
python scripts/crash_demo.py
```

```
child: committed 1000 rows, WAL fsynced; crashing WITHOUT checkpoint
=== reopening database in a fresh process (recovery runs) ===
recovered rows: 1000
✅ RECOVERY SUCCEEDED — WAL replay restored every committed row.
```

## Tests & benchmarks

```bash
pip install -r requirements-dev.txt
python -m pytest -q          # 13 passing: btree, MVCC, SQL, crash recovery
python scripts/bench.py
```

Indicative benchmark (50,000 rows, pure Python, single core, on a laptop):

| Metric | Result |
|--------|--------|
| B+tree height | 3 |
| Bulk load + checkpoint | ~5,500 rows/s |
| Point lookups | ~10,000 ops/s (~100 µs/op) |
| Range scan (10k rows) | ~6 ms |

## Interview talking points

Concrete answers I can give because I built the thing:

- **“Why is a database index a B+tree, not a hash map?”** Range queries and ordered scans.
  All rows live in the leaves, and leaves are linked, so `WHERE id BETWEEN a AND b` is one
  descent + a linear walk (`btree.py: scan()`). Wide nodes (one page each) keep the tree ~3
  levels deep at 50k rows → ~3 disk reads per lookup.
- **“What is a write-ahead log and why does it make commits durable?”** The commit record is
  `fsync`ed to the log *before* the data pages are written (`engine.py: _commit` →
  `wal.commit`). Recovery redoes committed transactions the pages never received. See the
  crash demo.
- **“Explain snapshot isolation / MVCC.”** Each transaction reads at the timestamp it began,
  so it sees a stable snapshot; writers create new versions instead of overwriting, so
  readers never block writers (`engine.py: Table.visible`).
- **“How do you prevent lost updates?”** First-committer-wins: at commit I check whether any
  key in the write set was committed after my start timestamp, and abort if so
  (`engine.py: _commit`, `test_mvcc.py: test_write_write_conflict_is_detected`).
- **“What does a checkpoint do?”** Materialises the in-memory committed versions into the
  B+tree, flushes, records the checkpoint timestamp, and truncates the WAL — bounding
  recovery time (`engine.py: checkpoint`).

## Design decisions & limits (deliberately scoped)

- **Committed data between checkpoints lives in the WAL + an in-memory version store**, not
  in the tree. This keeps the on-disk B+tree always structurally consistent — a half-written
  split can never survive a crash, because tree pages are only written in bulk at checkpoint.
- **No B+tree node merging on delete** — deletions leave slack until a compaction pass, which
  is exactly how real engines behave (they VACUUM later).
- **Single integer primary key** per table; one process at a time (the MVCC clock and version
  store are in-memory). These are scope choices, not hidden bugs — each is a clean extension
  point.

## What I learned (the hardest bug)

My WAL is a **logical** redo log, but I was also writing B+tree pages eagerly on commit. A
crash test then recovered *935* rows instead of 500 — because Python's I/O buffer had flushed
*some* tree pages, leaving a half-written split on disk that a scan wandered into. The fix
matched the architecture to its own promise: **the on-disk B+tree only ever holds
checkpointed, consistent state**; between checkpoints, committed data lives in the WAL plus an
in-memory version store, and tree pages are materialised in bulk at checkpoint. This is the
"the log is the database, the tree is a cache of it" insight that real engines are built on.

## License

MIT — see [LICENSE](LICENSE).
