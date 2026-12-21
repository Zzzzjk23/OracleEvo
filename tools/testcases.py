"""T3：把候选里的各种用例变成可直接执行的「语句序列 + 目标语句 + 预期」。

三种来源：
- sqlancer/bugs 和论文的语句列表：原样执行，预期写在行尾注释里；
- 回归测试：从修复版的 .test 文件里取出自最近一次 reset_db 以来的全部 SQL 作为前置，
  加上目标 do_execsql_test；预期是它的 TCL 结果列表。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from tools import run_sql, tcltest  # noqa: E402

_EVENT = re.compile(
    r"(?P<reset>^[ \t]*(?:reset_db\b|forcedelete\s+test\.db\b|sqlite3\s+db\s))"
    r"|(?P<test>^[ \t]*do_(?:execsql|catchsql)_test[ \t]+(?:-db[ \t]+\S+[ \t]+)?\S+[ \t]*)"
    r"|(?P<block>\b(?:execsql|catchsql|db[ \t]+eval)[ \t]*(?=\{))",
    re.M)
_NULLVALUE = re.compile(r"^[ \t]*db[ \t]+null(?:value)?[ \t]+(\S+)", re.M)


@dataclass
class Variant:
    origin: str                      # sqlancer-bugs | paper:X | regression-test
    label: str                       # 出处：条目号，或 文件:用例名
    statements: list[str]
    targets: list[int]               # 预期所指的语句下标
    expected_tcl: str | None = None  # 回归测试的预期原文
    nullvalue: str = ""
    comments: dict[int, str] = field(default_factory=dict)  # 语句下标 -> 行尾注释


def from_statements(origin: str, label: str, elements: list[str]) -> Variant:
    """语句列表用例。每个元素行尾的注释挂在它最后一条语句上。"""
    statements: list[str] = []
    comments: dict[int, str] = {}
    for element in elements:
        parts = run_sql.split_statements(element)
        statements += parts
        found = re.findall(r"--[ \t]*([^\n]*)", re.sub(r"'(?:[^'\n]|'')*'", "''", element))
        if found and statements:
            i = len(statements) - 1
            comments[i] = " ".join(filter(None, [comments.get(i), *[c.strip() for c in found]]))
    return Variant(origin, label, statements, sorted(comments), comments=comments)


def sql_blocks(text: str) -> list[tuple[int, str, str]]:
    """按出现顺序返回 (位置, 'reset'|'test'|'block', SQL)。"""
    out = []
    for m in _EVENT.finditer(text):
        kind = m.lastgroup
        if kind == "reset":
            out.append((m.start(), "reset", ""))
            continue
        sql, _ = tcltest._read_word(text, m.end())
        if sql is not None:
            out.append((m.start(), kind, sql.strip()))
    return out


def _statements_of(sql: str) -> list[str]:
    return run_sql.split_statements(sql)


def from_regression(path: str, text: str, case: dict, full_prefix: bool = False) -> Variant | None:
    """为一个回归用例拼出完整脚本。full_prefix 时忽略 reset_db，从文件开头取起。"""
    text = text.replace("\r\n", "\n")
    target_pos = None
    for m in tcltest._START.finditer(text):
        sql, i = tcltest._read_word(text, m.end())
        if m.group(1) == case["name"] and sql is not None and sql.strip() == case["sql"]:
            expected, _ = tcltest._read_word(text, i)
            if (expected or "").strip() == case["expected"]:
                target_pos = m.start()
                break
    if target_pos is None:
        return None
    setup: list[str] = []
    for pos, kind, sql in sql_blocks(text):
        if pos >= target_pos:
            break
        if kind == "reset":
            if not full_prefix:
                setup = []
        else:
            setup += _statements_of(sql)
    target = _statements_of(case["sql"])
    if not target:
        return None
    nulls = _NULLVALUE.findall(text[:target_pos])
    nullvalue = nulls[-1].strip('{}"') if nulls else ""
    return Variant("regression-test", f"{path}:{case['name']}" + (" (full prefix)" if full_prefix else ""),
                   setup + target, list(range(len(setup), len(setup) + len(target))),
                   expected_tcl=case["expected"], nullvalue=nullvalue)


def variants_of(candidate: dict, read_file, max_cases: int = 40) -> list[Variant]:
    """候选的全部可执行用例。read_file(commit, path) 返回该提交里文件的内容。

    顺序即优先级：语句列表用例在前，回归测试在后。
    """
    lists, regress = [], []
    for t in candidate.get("test", []):
        if t.get("statements"):
            lists.append(from_statements(t["origin"], f"entry {t.get('entry')}", t["statements"]))
        elif t.get("cases"):
            text = read_file(t["commit"], t["file"])
            for case in t["cases"]:
                if len(regress) >= max_cases:
                    break
                if not tcltest.is_query(case["sql"]):
                    continue
                v = from_regression(t["file"], text, case)
                if v:
                    regress.append(v)
    return lists + regress


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", type=Path, help=".test 文件")
    ap.add_argument("name", help="do_execsql_test 的名字")
    a = ap.parse_args(argv)
    text = a.file.read_text(encoding="utf-8", errors="replace")
    for c in tcltest.extract_cases(text):
        if c.name == a.name:
            print(json.dumps(asdict(from_regression(str(a.file), text, asdict(c))), indent=2, ensure_ascii=False))
            return 0
    print(f"case {a.name} not found", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
