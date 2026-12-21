"""从 SQLite 的 TCL 测试文件里抽取 do_execsql_test 用例（名字、SQL、预期结果原文）。"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

_START = re.compile(r"^[ \t]*do_execsql_test[ \t]+(?:-db[ \t]+\S+[ \t]+)?(\S+)[ \t]*", re.M)


@dataclass(frozen=True)
class Case:
    name: str
    sql: str
    expected: str


def _read_word(text: str, i: int) -> tuple[str | None, int]:
    """从位置 i 读一个 TCL 词（{...}、"..."、[...] 或裸词）。到行尾/文件尾返回 None。

    反斜杠换行视为词间空白。括号不配对时返回 None。
    """
    n = len(text)
    while i < n:
        if text[i] in " \t":
            i += 1
        elif text.startswith("\\\n", i):
            i += 2
        else:
            break
    if i >= n or text[i] in "\n;":
        return None, i
    opener = text[i]
    if opener in "{[":
        closer = "}" if opener == "{" else "]"
        depth, j = 0, i
        while j < n:
            c = text[j]
            if c == "\\":
                j += 2
                continue
            if c == opener:
                depth += 1
            elif c == closer:
                depth -= 1
                if depth == 0:
                    inner = text[i + 1:j]
                    return (inner if opener == "{" else text[i:j + 1]), j + 1
            j += 1
        return None, n
    if opener == '"':
        j = i + 1
        while j < n:
            if text[j] == "\\":
                j += 2
                continue
            if text[j] == '"':
                return text[i + 1:j], j + 1
            j += 1
        return None, n
    j = i
    while j < n and text[j] not in " \t\n;":
        j += 1
    return text[i:j], j


def extract_cases(text: str) -> list[Case]:
    """返回文件里所有能解析的 do_execsql_test。预期缺省时为空串（TCL 里表示无输出行）。"""
    text = text.replace("\r\n", "\n")
    cases = []
    for m in _START.finditer(text):
        sql, i = _read_word(text, m.end())
        if sql is None:
            continue
        expected, _ = _read_word(text, i)
        cases.append(Case(m.group(1), sql.strip(), (expected or "").strip()))
    return cases


def new_cases(before: str, after: str) -> list[Case]:
    """after 里有而 before 里没有的用例（名字、SQL、预期任一不同即算新）。"""
    old = set(extract_cases(before))
    return [c for c in extract_cases(after) if c not in old]


def is_query(sql: str) -> bool:
    """SQL 里是否含查询（去掉注释和字符串后出现 SELECT 或 VALUES 开头的语句）。"""
    stripped = re.sub(r"--[^\n]*|/\*.*?\*/|'(?:[^']|'')*'", " ", sql, flags=re.S)
    return bool(re.search(r"\bSELECT\b|(?:^|;)\s*VALUES\b", stripped, re.I))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("file", type=Path, help=".test 文件")
    a = ap.parse_args(argv)
    cases = extract_cases(a.file.read_text(encoding="utf-8", errors="replace"))
    print(json.dumps([asdict(c) for c in cases], indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
