"""各求值器共用的结果表示和比较。

结果行统一成「带类型的单元格」元组：NULL、整数、实数、文本、BLOB。实数按 15 位有效数字
归一（不同版本的 CLI 在 quote 模式下打印的位数不同）；整数 1 和实数 1.0 仍然算不同。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

from tools import canon

Cell = tuple  # ('n',) | ('i', int) | ('r', str) | ('t', str) | ('b', str)


class Unsupported(Exception):
    """求值器不支持某个功能。"""


class SqlError(Exception):
    """语句按 SQL 语义应当报错（约束冲突、表不存在等）。"""


def real_key(v: float) -> str:
    if math.isinf(v):
        return "inf" if v > 0 else "-inf"
    if v == 0:
        return "0"
    return "%.15g" % v


def cell(v) -> Cell:
    """Python 值 → 单元格。"""
    if v is None:
        return ("n",)
    if isinstance(v, bool):
        return ("i", int(v))
    if isinstance(v, int):
        return ("i", v)
    if isinstance(v, float):
        return ("n",) if math.isnan(v) else ("r", real_key(v))
    if isinstance(v, str):
        return ("t", v.split("\x00")[0])  # CLI 打印文本时遇 NUL 截断
    if isinstance(v, (bytes, bytearray)):
        return ("b", bytes(v).hex())
    raise Unsupported(f"result value of type {type(v).__name__}")


_NUMBER = re.compile(r"[-+]?(\d+(\.\d*)?([eE][-+]?\d+)?|Inf)")


def _string_at(s: str, i: int) -> tuple[str, int] | None:
    """s[i] 是开引号；返回 (内容, 结束引号之后的位置)。"""
    buf, j = [], i + 1
    while True:
        k = s.find("'", j)
        if k < 0:
            return None
        buf.append(s[j:k])
        if s.startswith("''", k):
            buf.append("'")
            j = k + 2
            continue
        return "".join(buf), k + 1


def parse_cli_rows(output: str) -> list[tuple[Cell, ...]] | None:
    """解析 sqlite3 CLI `.mode quote` 的输出。格式不认识时返回 None。"""
    rows: list[tuple[Cell, ...]] = []
    row: list[Cell] = []
    s = output.rstrip("\n")
    i, n = 0, len(s)
    if not s:
        return []
    while True:
        if s.startswith("unistr('", i):
            got = _string_at(s, i + 7)
            if not got or not s.startswith(")", got[1]):
                return None
            text = re.sub(r"\\(\\|u[0-9a-fA-F]{4})",
                          lambda m: "\\" if m.group(1) == "\\" else chr(int(m.group(1)[1:], 16)), got[0])
            row.append(("t", text))
            i = got[1] + 1
        elif s.startswith("'", i):
            got = _string_at(s, i)
            if not got:
                return None
            row.append(("t", got[0]))
            i = got[1]
        elif s[i:i + 2] in ("X'", "x'"):
            got = _string_at(s, i + 1)
            if not got:
                return None
            row.append(("b", got[0].lower()))
            i = got[1]
        elif s.startswith("NULL", i):
            row.append(("n",))
            i += 4
        else:
            m = _NUMBER.match(s, i)
            if not m:
                return None
            token = m.group(0)
            if re.fullmatch(r"[-+]?\d+", token):
                row.append(("i", int(token)))
            else:
                row.append(("r", real_key(float(token))))
            i = m.end()
        if i >= n:
            rows.append(tuple(row))
            return rows
        if s[i] == ",":
            i += 1
        elif s[i] == "\n":
            rows.append(tuple(row))
            row = []
            i += 1
        else:
            return None


def canon_rows(stmt: str, rows: list) -> list:
    """没有顶层 ORDER BY 时按多重集比较。"""
    rows = [tuple(r) for r in rows]
    if canon.has_top_level_order_by(stmt):
        return rows
    return sorted(rows, key=repr)


def show_cell(c: Cell) -> str:
    if c[0] == "n":
        return "NULL"
    if c[0] == "t":
        return "'" + c[1].replace("'", "''") + "'"
    if c[0] == "b":
        return f"X'{c[1]}'"
    if c[0] == "r" and re.fullmatch(r"-?\d+", c[1]):
        return c[1] + ".0"
    return str(c[1])


def show_rows(rows: list, limit: int = 2000) -> str:
    text = "\n".join(",".join(show_cell(c) for c in r) for r in rows)
    return text if len(text) <= limit else text[:limit] + "…"


@dataclass
class StatementResult:
    """一条语句的结果：rows 为结果行；error 非空表示按 SQL 语义报错。"""
    rows: list
    error: str = ""
