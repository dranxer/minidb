"""Interactive SQL shell:  python -m minidb mydb.db"""
import sys

from .engine import Database
from .sql import Executor, SQLError


def render(result) -> str:
    if not isinstance(result, dict):
        return str(result)
    cols, rows = result["columns"], result["rows"]
    widths = [len(c) for c in cols]
    for r in rows:
        for i, cell in enumerate(r):
            widths[i] = max(widths[i], len(str("" if cell is None else cell)))
    line = "+".join("-" * (w + 2) for w in widths)
    out = ["+" + line + "+"]
    out.append("| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(cols)) + " |")
    out.append("+" + line + "+")
    for r in rows:
        out.append("| " + " | ".join(
            str("" if c is None else c).ljust(widths[i]) for i, c in enumerate(r)
        ) + " |")
    out.append("+" + line + "+")
    out.append(f"{len(rows)} row(s)")
    return "\n".join(out)


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "minidb.db"
    db = Database(path)
    ex = Executor(db)
    print(f"minidb — {path}")
    print("Type SQL statements ending in ';'. Commands: .tables  .exit\n")
    buf = ""
    try:
        while True:
            prompt = "minidb> " if not buf else "     -> "
            try:
                line = input(prompt)
            except EOFError:
                break
            if not buf and line.strip() in (".exit", ".quit"):
                break
            if not buf and line.strip() == ".tables":
                print(" ".join(db.tables) or "(none)")
                continue
            buf += " " + line
            if ";" not in line:
                continue
            for stmt in buf.split(";"):
                if not stmt.strip():
                    continue
                try:
                    print(render(ex.execute(stmt)))
                except (SQLError, Exception) as e:
                    print(f"error: {e}")
            buf = ""
    finally:
        db.close()
        print("\nbye.")


if __name__ == "__main__":
    main()
