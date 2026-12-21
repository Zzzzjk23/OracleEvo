"""从 C 源码里取出函数定义的行区间。按 SQLite 的排版习惯：函数签名顶格开始，结束的 `}` 顶格。

    python phase1/cfunctions.py <file.c>
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

_COMMENT_OR_STRING = re.compile(
    r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'', re.S)
_NOT_A_FUNCTION = {"if", "for", "while", "switch", "return", "sizeof", "defined", "do", "else"}


def blank_comments_and_strings(source: str) -> str:
    """注释和字面量内容换成空白，保留换行，行号不变。"""
    def repl(m: re.Match) -> str:
        text = m.group(0)
        if text[0] in "\"'":
            return text[0] * 2
        return "\n" * text.count("\n")
    return _COMMENT_OR_STRING.sub(repl, source)


def functions(source: str) -> list[tuple[str, int, int]]:
    """返回 (函数名, 起始行, 结束行)，行号从 1 开始，两端都含。"""
    lines = blank_comments_and_strings(source.replace("\r\n", "\n")).split("\n")
    out = []
    i, n = 0, len(lines)
    while i < n:
        if not re.match(r"[A-Za-z_]", lines[i]):
            i += 1
            continue
        # 收集签名，直到出现 { 或 ;
        header, j = [], i
        while j < n and j - i < 40:
            line = lines[j]
            if not line.startswith("#"):
                header.append(line)
                if "{" in line or ";" in line:
                    break
            j += 1
        text = " ".join(header)
        brace, semi = text.find("{"), text.find(";")
        if brace < 0 or (0 <= semi < brace):
            i += 1
            continue
        signature = text[:brace].rstrip()
        paren = signature.find("(")
        if paren < 0 or not signature.endswith(")") or "=" in signature[:paren]:
            i = j + 1
            continue
        names = re.findall(r"([A-Za-z_]\w*)\s*$", signature[:paren])
        if not names or names[0] in _NOT_A_FUNCTION:
            i = j + 1
            continue
        end = j
        tail = lines[j][lines[j].find("{"):]
        if tail.count("{") != tail.count("}"):  # 不是单行函数
            end = j + 1
            while end < n and not lines[end].startswith("}"):
                end += 1
        out.append((names[0], i + 1, min(end, n - 1) + 1))
        i = end + 1
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("file", type=Path)
    a = ap.parse_args(argv)
    for name, start, end in functions(a.file.read_text(encoding="utf-8", errors="replace")):
        print(f"{start}-{end}\t{name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
