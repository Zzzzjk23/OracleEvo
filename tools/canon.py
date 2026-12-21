"""Normalize sqlite3 quote-mode output before comparing."""
from __future__ import annotations

import argparse
import logging
import os
import re
import sys
from dataclasses import dataclass

import sqlglot
from sqlglot import exp

# 遇到不认识的语法时 sqlglot 逐条打警告；这里本来就有后备扫描，不需要。
logging.getLogger("sqlglot").setLevel(logging.ERROR)


def _strip_literals_comments(s: str) -> str:
    """Replace string literals / quoted identifiers / comments with spaces."""
    out = []
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c in "'\"`":
            j = i + 1
            while j < n:
                if s[j] == c:
                    if j + 1 < n and s[j + 1] == c:
                        j += 2
                        continue
                    break
                j += 1
            i = j + 1
            out.append(" ")
        elif c == "[":
            j = s.find("]", i)
            i = n if j < 0 else j + 1
            out.append(" ")
        elif s.startswith("--", i):
            j = s.find("\n", i)
            i = n if j < 0 else j
            out.append(" ")
        elif s.startswith("/*", i):
            j = s.find("*/", i + 2)
            i = n if j < 0 else j + 2
            out.append(" ")
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _scan_order_by(stmt: str) -> bool:
    s = _strip_literals_comments(stmt)
    depth = 0
    for m in re.finditer(r"[()]|\bORDER\s+BY\b", s, re.I):
        t = m.group(0)
        if t == "(":
            depth += 1
        elif t == ")":
            depth -= 1
        elif depth == 0:
            return True
    return False


def has_top_level_order_by(stmt: str) -> bool:
    try:
        root = sqlglot.parse_one(stmt, read="sqlite")
    except Exception:
        return _scan_order_by(stmt)
    while isinstance(root, exp.Subquery):  # (SELECT ...) wrapper
        if root.args.get("order"):
            return True
        root = root.this
    if not isinstance(root, (exp.Select, exp.SetOperation if hasattr(exp, "SetOperation")
                             else exp.Union)):
        return False
    return root.args.get("order") is not None


def rows(output: str) -> list[str]:
    lines = output.split("\n")
    while lines and lines[-1] == "":
        lines.pop()
    return lines


@dataclass(frozen=True)
class Canon:
    mode: str  # "list" | "multiset"
    rows: tuple[str, ...]


def canonicalize(stmt: str, output: str) -> Canon:
    r = rows(output)
    if has_top_level_order_by(stmt):
        return Canon("list", tuple(r))
    return Canon("multiset", tuple(sorted(r)))


def equal(stmt: str, out_a: str, out_b: str) -> bool:
    return canonicalize(stmt, out_a) == canonicalize(stmt, out_b)


def compare_runs(statements: list[str], per_stmt_a: list[str],
                 per_stmt_b: list[str]) -> list[int]:
    return [i for i, s in enumerate(statements)
            if not equal(s, per_stmt_a[i], per_stmt_b[i])]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Compare two statement outputs after "
                                 "canonicalization (multiset unless top-level ORDER BY).")
    ap.add_argument("stmt", help="SQL statement text, or path to a .sql file")
    ap.add_argument("output_a", help="file with output A")
    ap.add_argument("output_b", help="file with output B")
    a = ap.parse_args(argv)
    stmt = a.stmt
    if os.path.isfile(stmt):
        with open(stmt, encoding="utf-8") as f:
            stmt = f.read()
    outs = []
    for p in (a.output_a, a.output_b):
        with open(p, encoding="utf-8") as f:
            outs.append(f.read())
    ca, cb = canonicalize(stmt, outs[0]), canonicalize(stmt, outs[1])
    print("EQUAL" if ca == cb else "DIFFERENT")
    if ca != cb:
        for name, c in (("A", ca), ("B", cb)):
            print(f"{name} ({c.mode}):")
            for r in c.rows:
                print("  " + r)
    return 0 if ca == cb else 1


if __name__ == "__main__":
    sys.exit(main())
