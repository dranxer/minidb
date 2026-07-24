"""
A tiny SQL front-end.

Supported (enough to be genuinely useful, small enough to read):

    CREATE TABLE users (id, name, age)
    INSERT INTO users VALUES (1, 'alice', 30)
    SELECT * FROM users
    SELECT name, age FROM users WHERE id = 1
    SELECT * FROM users WHERE age > 18
    UPDATE users SET age = 31 WHERE id = 1
    DELETE FROM users WHERE id = 1
    BEGIN / COMMIT / ROLLBACK

The first column of every table is the integer primary key used to key the B+tree.
This is a hand-written recursive parser — no external dependencies.
"""
from __future__ import annotations

import re
from typing import List, Optional, Tuple

from .engine import Conflict, Database, Transaction

_NUM = re.compile(r"^-?\d+$")


class SQLError(Exception):
    pass


def _split_top(s: str) -> List[str]:
    """Split a comma list, ignoring commas inside quotes."""
    out, cur, q = [], "", None
    for ch in s:
        if q:
            cur += ch
            if ch == q:
                q = None
        elif ch in "'\"":
            q = ch
            cur += ch
        elif ch == ",":
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


def _literal(tok: str):
    tok = tok.strip()
    if len(tok) >= 2 and tok[0] in "'\"" and tok[-1] == tok[0]:
        return tok[1:-1]
    if _NUM.match(tok):
        return int(tok)
    try:
        return float(tok)
    except ValueError:
        return tok


def _parse_where(s: str) -> Optional[Tuple[str, str, object]]:
    s = s.strip()
    if not s:
        return None
    m = re.match(r"(\w+)\s*(<=|>=|!=|=|<|>)\s*(.+)", s)
    if not m:
        raise SQLError(f"bad WHERE clause: {s!r}")
    return m.group(1), m.group(2), _literal(m.group(3))


def _cmp(op: str, a, b) -> bool:
    if a is None:
        return False
    try:
        if op == "=":
            return a == b
        if op == "!=":
            return a != b
        if op == "<":
            return a < b
        if op == ">":
            return a > b
        if op == "<=":
            return a <= b
        if op == ">=":
            return a >= b
    except TypeError:
        return False
    raise SQLError(f"unknown operator {op}")


class Executor:
    """Runs SQL against a Database, with optional autocommit for single statements."""

    def __init__(self, db: Database):
        self.db = db
        self.txn: Optional[Transaction] = None  # set between BEGIN and COMMIT/ROLLBACK

    # -- transaction helpers --
    def _active(self) -> Tuple[Transaction, bool]:
        """Return (txn, autocommit). Autocommit txns are committed by the caller."""
        if self.txn is not None:
            return self.txn, False
        return self.db.begin(), True

    def execute(self, sql: str):
        sql = sql.strip().rstrip(";").strip()
        if not sql:
            return None
        head = sql.split(None, 1)[0].upper()
        handler = {
            "CREATE": self._create, "INSERT": self._insert, "SELECT": self._select,
            "UPDATE": self._update, "DELETE": self._delete,
            "BEGIN": self._begin, "COMMIT": self._commit, "ROLLBACK": self._rollback,
        }.get(head)
        if not handler:
            raise SQLError(f"unsupported statement: {head}")
        return handler(sql)

    # -- DDL --
    def _create(self, sql: str):
        m = re.match(r"CREATE\s+TABLE\s+(\w+)\s*\((.*)\)\s*$", sql, re.I | re.S)
        if not m:
            raise SQLError("syntax: CREATE TABLE name (col1, col2, ...)")
        name, cols = m.group(1), [c.strip() for c in _split_top(m.group(2))]
        self.db.create_table(name, cols)
        return f"table {name} created"

    # -- transactions --
    def _begin(self, sql):
        if self.txn is not None:
            raise SQLError("transaction already in progress")
        self.txn = self.db.begin()
        return "BEGIN"

    def _commit(self, sql):
        if self.txn is None:
            raise SQLError("no transaction in progress")
        self.txn.commit()
        self.txn = None
        return "COMMIT"

    def _rollback(self, sql):
        if self.txn is None:
            raise SQLError("no transaction in progress")
        self.txn.abort()
        self.txn = None
        return "ROLLBACK"

    # -- DML --
    def _insert(self, sql: str):
        m = re.match(r"INSERT\s+INTO\s+(\w+)\s*(?:\((.*?)\))?\s*VALUES\s*\((.*)\)\s*$",
                     sql, re.I | re.S)
        if not m:
            raise SQLError("syntax: INSERT INTO t VALUES (...)")
        table = m.group(1)
        cols = self.db.columns(table)
        given_cols = [c.strip() for c in _split_top(m.group(2))] if m.group(2) else cols
        values = [_literal(v) for v in _split_top(m.group(3))]
        if len(given_cols) != len(values):
            raise SQLError("column/value count mismatch")
        row = dict(zip(given_cols, values))
        pk_col = cols[0]
        if pk_col not in row:
            raise SQLError(f"primary key column '{pk_col}' is required")
        key = int(row[pk_col])
        txn, auto = self._active()
        try:
            if txn.get(table, key) is not None:
                raise SQLError(f"duplicate primary key {key}")
            txn.put(table, key, row)
            if auto:
                txn.commit()
        except Conflict as e:
            raise SQLError(str(e))
        return "1 row inserted"

    def _select(self, sql: str):
        m = re.match(r"SELECT\s+(.+?)\s+FROM\s+(\w+)(?:\s+WHERE\s+(.+))?$",
                     sql, re.I | re.S)
        if not m:
            raise SQLError("syntax: SELECT cols FROM t [WHERE ...]")
        cols_req = m.group(1).strip()
        table = m.group(2)
        where = _parse_where(m.group(3) or "")
        all_cols = self.db.columns(table)
        want = all_cols if cols_req == "*" else [c.strip() for c in _split_top(cols_req)]

        txn, auto = self._active()
        rows = []
        # WHERE on the primary key becomes a point/range lookup instead of a full scan.
        pk = all_cols[0]
        if where and where[0] == pk and where[1] == "=":
            r = txn.get(table, int(where[2]))
            candidates = [(int(where[2]), r)] if r is not None else []
        else:
            candidates = txn.scan(table)

        for _key, row in candidates:
            if where and not _cmp(where[1], row.get(where[0]), where[2]):
                continue
            rows.append([row.get(c) for c in want])
        if auto:
            txn.abort()
        return {"columns": want, "rows": rows}

    def _update(self, sql: str):
        m = re.match(r"UPDATE\s+(\w+)\s+SET\s+(.+?)(?:\s+WHERE\s+(.+))?$",
                     sql, re.I | re.S)
        if not m:
            raise SQLError("syntax: UPDATE t SET col = val [WHERE ...]")
        table, sets = m.group(1), m.group(2)
        where = _parse_where(m.group(3) or "")
        assignments = {}
        for part in _split_top(sets):
            k, _, v = part.partition("=")
            assignments[k.strip()] = _literal(v)
        txn, auto = self._active()
        n = 0
        try:
            for key, row in txn.scan(table):
                if where and not _cmp(where[1], row.get(where[0]), where[2]):
                    continue
                new = dict(row)
                new.update(assignments)
                txn.put(table, key, new)
                n += 1
            if auto:
                txn.commit()
        except Conflict as e:
            raise SQLError(str(e))
        return f"{n} row(s) updated"

    def _delete(self, sql: str):
        m = re.match(r"DELETE\s+FROM\s+(\w+)(?:\s+WHERE\s+(.+))?$", sql, re.I | re.S)
        if not m:
            raise SQLError("syntax: DELETE FROM t [WHERE ...]")
        table = m.group(1)
        where = _parse_where(m.group(2) or "")
        txn, auto = self._active()
        n = 0
        try:
            for key, row in txn.scan(table):
                if where and not _cmp(where[1], row.get(where[0]), where[2]):
                    continue
                txn.delete(table, key)
                n += 1
            if auto:
                txn.commit()
        except Conflict as e:
            raise SQLError(str(e))
        return f"{n} row(s) deleted"
