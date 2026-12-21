"""Run a test case in a fresh in-memory DB with a given sqlite3 CLI binary."""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass

MARKER = "##STMT"
_MARKER_RE = re.compile(r"^##STMT (\d+)$")


@dataclass
class RunResult:
    stdout: str
    stderr: str
    returncode: int | None
    timed_out: bool
    statements: list[str]
    per_statement: list[str]
    script: str
    errors: list[str]  # 每条语句的报错信息（没有报错为空串）


def _skip_trivia(s: str) -> str:
    """Strip leading whitespace and SQL comments."""
    while True:
        s = s.lstrip()
        if s.startswith("--"):
            nl = s.find("\n")
            s = "" if nl < 0 else s[nl + 1:]
        elif s.startswith("/*"):
            end = s.find("*/")
            s = "" if end < 0 else s[end + 2:]
        else:
            return s


def split_statements(sql_text: str) -> list[str]:
    """Split into complete statements; dot-command lines are their own items."""
    out: list[str] = []
    buf = ""
    for line in sql_text.splitlines(keepends=True):
        if not _skip_trivia(buf) and line.lstrip().startswith("."):
            buf = ""
            out.append(line.strip())
            continue
        for ch in line:
            buf += ch
            if ch == ";" and sqlite3.complete_statement(buf):
                stmt = _skip_trivia(buf).strip()
                if stmt:
                    out.append(stmt)
                buf = ""
    tail = _skip_trivia(buf).strip()
    if tail:
        out.append(tail)
    return out


def _terminated(stmt: str) -> str:
    """补上缺少的分号，否则后面的标记行会被并进这条语句。"""
    if stmt.startswith(".") or (stmt.endswith(";") and sqlite3.complete_statement(stmt)):
        return stmt
    return stmt + "\n;"


def build_script(statements: list[str]) -> str:
    parts = [".mode quote", ".headers off"]
    for i, s in enumerate(statements):
        parts.append(f".print {MARKER} {i}")
        parts.append(_terminated(s))
    return "\n".join(parts) + "\n"


# 3.3x 起写作 "Error: near line N:"，新版为 "Parse error near line N:" / "Runtime error near line N:"。
_ERROR_RE = re.compile(r"^(?:\w+ )?[Ee]rror:? (?:near |at )?line (\d+):\s*(.*)$")


def statement_errors(stderr: str, script: str, n: int) -> list[str]:
    """按 CLI 报错里的行号把错误归到语句上。"""
    starts: list[tuple[int, int]] = []  # (语句首行号, 语句下标)
    for lineno, line in enumerate(script.split("\n"), 1):
        m = _MARKER_RE.match(line.removeprefix(".print "))
        if line.startswith(".print ") and m:
            starts.append((lineno + 1, int(m.group(1))))
    errors = [""] * n
    for line in stderr.split("\n"):
        m = _ERROR_RE.match(line.rstrip("\r"))
        if not m:
            continue
        at = int(m.group(1))
        owner = next((i for first, i in reversed(starts) if first <= at), None)
        if owner is not None:
            errors[owner] = (errors[owner] + "\n" + m.group(2)).strip() or "error"
    return errors


def parse_per_statement(stdout: str, n: int) -> list[str]:
    chunks: list[list[str]] = [[] for _ in range(n)]
    cur = -1
    for line in stdout.split("\n"):
        m = _MARKER_RE.match(line.rstrip("\r"))
        if m:
            cur = int(m.group(1))
        elif 0 <= cur < n:
            chunks[cur].append(line)
    res = []
    for c in chunks:
        while c and c[-1] == "":  # drop trailing newline(s)
            c.pop()
        res.append("\n".join(c))
    return res


def _dec(b: bytes | str | None) -> str:
    if b is None:
        return ""
    return b.decode("utf-8", "replace") if isinstance(b, bytes) else b


def run_sql(binary: str, sql_text: str | list[str], timeout: float = 10.0,
            extra_args: tuple[str, ...] = ()) -> RunResult:
    """sql_text 可以是整段脚本，也可以是已经切好的语句列表。extra_args 传给 CLI。"""
    statements = split_statements(sql_text) if isinstance(sql_text, str) else list(sql_text)
    script = build_script(statements)
    with tempfile.TemporaryDirectory() as home:
        init = os.path.join(home, "empty.init")
        open(init, "w").close()
        env = dict(os.environ, HOME=home)
        cmd = [os.path.abspath(binary), *extra_args, "-batch", "-init", init, ":memory:"]
        timed_out = False
        try:
            p = subprocess.run(cmd, input=script.encode("utf-8"), capture_output=True,
                               env=env, cwd=home, timeout=timeout)
            stdout, stderr, rc = _dec(p.stdout), _dec(p.stderr), p.returncode
        except subprocess.TimeoutExpired as e:
            timed_out = True
            stdout, stderr, rc = _dec(e.stdout), _dec(e.stderr), None
    return RunResult(stdout, stderr, rc, timed_out, statements,
                     parse_per_statement(stdout, len(statements)), script,
                     statement_errors(stderr, script, len(statements)))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run a SQL test case on a sqlite3 binary "
                                 "in a fresh in-memory database (quote mode, no headers).")
    ap.add_argument("binary", help="path to sqlite3 CLI binary")
    ap.add_argument("test", help="SQL file")
    ap.add_argument("--timeout", type=float, default=10.0, help="seconds (default 10)")
    ap.add_argument("--json", action="store_true", help="print RunResult as JSON")
    a = ap.parse_args(argv)
    with open(a.test, encoding="utf-8") as f:
        text = f.read()
    r = run_sql(a.binary, text, a.timeout)
    if a.json:
        print(json.dumps(asdict(r), ensure_ascii=False, indent=2))
        return 0
    for i, (s, o) in enumerate(zip(r.statements, r.per_statement)):
        print(f"--- [{i}] {s}")
        if o:
            print(o)
    if r.stderr:
        print("--- stderr ---")
        print(r.stderr.rstrip("\n"))
    print(f"--- returncode={r.returncode} timed_out={r.timed_out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
