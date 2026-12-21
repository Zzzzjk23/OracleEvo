"""T3：判断修复版输出是否符合来源写的预期。全部由程序比较，判不出来返回 None。

- 回归测试：把 CLI 的 quote 模式输出解析成值列表，与 TCL 结果列表比较（支持 /正则/）。
- 注释预期：认 "expected: X, actual: Y" 和「row is (not) fetched」一类固定说法。
"""
from __future__ import annotations

import argparse
import math
import re
import sys

NULL = None


def parse_quote_output(output: str) -> list[list[str | None]] | None:
    """解析 .mode quote 的输出为行列表。字符串去引号，NULL 为 None。格式不认识时返回 None。"""
    rows: list[list[str | None]] = []
    row: list[str | None] = []
    i, n = 0, len(output)

    def string_at(j: int) -> tuple[str, int] | None:
        buf = []
        j += 1
        while j < n:
            if output[j] == "'":
                if output.startswith("''", j):
                    buf.append("'")
                    j += 2
                    continue
                return "".join(buf), j + 1
            buf.append(output[j])
            j += 1
        return None

    while i < n:
        if output.startswith("unistr('", i):  # 新版 CLI 对控制字符的写法
            s = string_at(i + 7)
            if not s or not output.startswith(")", s[1]):
                return None
            value = re.sub(r"\\(\\|u[0-9a-fA-F]{4})",
                           lambda m: "\\" if m.group(1) == "\\" else chr(int(m.group(1)[1:], 16)), s[0])
            i = s[1] + 1
        elif output[i] == "'":
            s = string_at(i)
            if not s:
                return None
            value, i = s
        elif output[i:i + 2] in ("X'", "x'"):
            s = string_at(i + 1)
            if not s:
                return None
            try:
                value = bytes.fromhex(s[0]).decode("utf-8", "replace")
            except ValueError:
                return None
            i = s[1]
        else:
            m = re.compile(r"[^,\n]*").match(output, i)
            token = m.group(0).strip()
            value = NULL if token == "NULL" else token
            i = m.end()
        row.append(value)
        if i >= n:
            break
        if output[i] == ",":
            i += 1
            if i >= n:
                row.append("")
        elif output[i] == "\n":
            rows.append(row)
            row = []
            i += 1
        else:
            return None
    if row:
        rows.append(row)
    return rows


def parse_tcl_list(text: str) -> list[str] | None:
    """把 TCL 列表拆成元素。含变量或命令替换时返回 None（[list a b] 除外）。"""
    text = text.strip()
    m = re.fullmatch(r"\[\s*list\b(.*)\]", text, re.S)
    if m:
        text = m.group(1).replace("\\\n", " ")
    items: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
            continue
        if text.startswith("\\\n", i):
            i += 2
            continue
        if c == "{":
            depth, j = 0, i
            while j < n:
                if text[j] == "\\":
                    j += 2
                    continue
                depth += {"{": 1, "}": -1}.get(text[j], 0)
                if depth == 0:
                    break
                j += 1
            if j >= n:
                return None
            items.append(text[i + 1:j])
            i = j + 1
            continue
        if c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            if j >= n:
                return None
            word, i = text[i + 1:j], j + 1
        else:
            j = i
            while j < n and not text[j].isspace():
                j += 2 if text[j] == "\\" else 1
            word, i = text[i:j], j
        if re.search(r"(?<!\\)[$\[]", word):
            return None
        items.append(re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), word))
    return items


def same_value(actual: str, expected: str) -> bool:
    """文本相同，或两者都是浮点写法且数值相同（不同版本打印的有效位数不同）。整数与实数不混同。"""
    if actual == expected:
        return True
    real = re.compile(r"[+-]?(\d+\.\d*([eE][+-]?\d+)?|\.\d+([eE][+-]?\d+)?|\d+[eE][+-]?\d+|Inf)")
    if real.fullmatch(actual) and real.fullmatch(expected):
        a, b = float(actual), float(expected)
        return a == b or math.isclose(a, b, rel_tol=1e-14)
    return False


def check_tcl(outputs: list[str], expected: str, nullvalue: str = "") -> bool | None:
    """目标语句的输出（按顺序）是否等于 TCL 预期。判不出来返回 None。"""
    values: list[str] = []
    for out in outputs:
        rows = parse_quote_output(out)
        if rows is None:
            return None
        values += [nullvalue if v is None else v for r in rows for v in r]
    regex = re.fullmatch(r"(~?)/(.*)/", expected.strip(), re.S)
    if regex:
        try:
            found = re.search(regex.group(2), " ".join(values)) is not None
        except re.error:
            return None
        return found != bool(regex.group(1))
    want = parse_tcl_list(expected)
    if want is None:
        return None
    return len(want) == len(values) and all(same_value(a, b) for a, b in zip(values, want))


_NO_ROW = re.compile(r"^(no rows?( (is|are))? (fetched|returned)|rows? (is|are) not (fetched|returned)|"
                     r"(fetches|returns) no rows?|(returns |fetches )?(an )?empty( result( set)?)?|\(empty\)|nothing)$")
_SOME_ROW = re.compile(r"^((the |a )?rows? (is|are) (fetched|returned)|(fetches|returns) (a |the )?rows?|rows? fetched)$")


def _phrase(text: str) -> str | None:
    t = text.strip().rstrip(".").lower()
    if _NO_ROW.match(t):
        return "no-row"
    if _SOME_ROW.match(t):
        return "some-row"
    return None


def _literal_rows(text: str) -> list[str] | None:
    """'0|', '{0|0}', "' ', 1" 这类写法归一成 'a|b' 行列表。看起来是句子时返回 None。"""
    t = text.strip().rstrip(".")
    if t.startswith("{") and t.endswith("}"):
        t = t[1:-1]
    if re.search(r"\b(row|rows|fetch\w*|return\w*|instead|rather|result)\b", t, re.I):
        return None
    parts = [p.strip() for p in re.split(r",\s*|\s+and\s+", t)] if t else [""]
    return ["|".join(_bare(c) for c in p.split("|")) for p in parts]


def _bare(cell: str) -> str:
    c = cell.strip()
    if len(c) >= 2 and c[0] == c[-1] == "'":
        c = c[1:-1]
    return "" if c == "NULL" else c


def _matches(rows: list[list[str | None]], text: str) -> bool | None:
    """输出行是否符合一段预期描述。"""
    kind = _phrase(text)
    if kind:
        return (len(rows) == 0) == (kind == "no-row")
    want = _literal_rows(text)
    if want is None:
        return None
    have = ["|".join(_bare("NULL" if v is None else v) for v in r) for r in rows]
    if sorted(have) == sorted(want):
        return True
    # 单行多列时来源常用逗号分隔列
    return len(have) == 1 and have[0] == "|".join(want)


def check_comment(comment: str, fixed_output: str, buggy_output: str) -> bool | None:
    """根据语句行尾注释判断修复版是否给出了预期结果。

    True：修复版符合预期；False：修复版表现出来源描述的错误行为；None：判不出来。
    """
    fixed, buggy = parse_quote_output(fixed_output), parse_quote_output(buggy_output)
    if fixed is None or buggy is None:
        return None
    text = comment.strip()
    pair = re.search(r"\bexpected\s*:\s*(.*?)\s*[,;:]?\s*\b(?:actual|unexpected)\s*:\s*(.*)", text, re.I)
    swapped = re.search(r"\bactual\s*:\s*(.*?)\s*[,;:]?\s*\bexpected\s*:\s*(.*)", text, re.I)
    if pair or swapped:
        want, bad = (pair.group(1), pair.group(2)) if pair else (swapped.group(2), swapped.group(1))
        if _matches(fixed, want):
            return True
        return False if _matches(fixed, bad) else None
    single = re.search(r"\bexpect(?:ed)?\s*:\s*(.*)", text, re.I)
    if single and "unexpected" not in text.lower():
        return True if _matches(fixed, single.group(1)) else None
    # 其余固定说法描述的是出错版看到的现象：要求出错版符合、修复版不符合。
    described = re.sub(r"^unexpected\s*:\s*", "", text, flags=re.I)
    kind = _phrase(described)
    if kind == "no-row" and not buggy and fixed:
        return True
    if kind == "some-row" and buggy and not fixed:
        return True
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("output", help="quote 模式输出的文件")
    ap.add_argument("expected", help="TCL 结果列表")
    a = ap.parse_args(argv)
    with open(a.output, encoding="utf-8") as f:
        result = check_tcl([f.read().rstrip("\n")], a.expected)
    print({True: "MATCH", False: "MISMATCH", None: "UNDECIDED"}[result])
    return 0 if result else 1


if __name__ == "__main__":
    sys.exit(main())
