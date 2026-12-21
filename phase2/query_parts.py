"""把简单的 SELECT 查询切成 oracle 模板的槽位：{cols}、{from}、{p}。

只切原文，不重新生成 SQL（重新生成可能改变语义）。切不了的形状返回 None：
复合查询、WITH、DISTINCT、GROUP BY、HAVING、LIMIT、窗口函数、聚合、没有 FROM。
顶层 ORDER BY 被丢掉，模板比较按多重集进行。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_AGGREGATES = ("count", "sum", "min", "max", "avg", "total", "group_concat", "string_agg",
               "json_group_array", "json_group_object")
_BLOCKERS = ("UNION", "INTERSECT", "EXCEPT", "GROUP", "HAVING", "LIMIT", "WINDOW")
_QUOTED = re.compile(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|`[^`]*`|\[[^\]]*\]|--[^\n]*|/\*.*?\*/", re.S)


@dataclass
class Parts:
    cols: str
    from_: str
    p: str | None

    def slots(self) -> dict[str, str]:
        out = {"cols": self.cols, "from": self.from_}
        if self.p is not None:
            out["p"] = self.p
        return out


def mask(sql: str) -> str:
    """引号内容和注释换成等长的占位符，位置不变。"""
    return _QUOTED.sub(lambda m: "_" * len(m.group(0)), sql)


def top_level_words(masked: str) -> list[tuple[str, int, int]]:
    """括号深度为 0 的单词：(大写单词, 起点, 终点)。"""
    out, depth = [], 0
    for m in re.finditer(r"[()]|[A-Za-z_]\w*", masked):
        t = m.group(0)
        if t == "(":
            depth += 1
        elif t == ")":
            depth -= 1
        elif depth == 0:
            out.append((t.upper(), m.start(), m.end()))
    return out


def without_subqueries(text: str) -> str:
    """去掉 (select …) 子查询，里面的聚合不影响外层查询的形状。"""
    while m := re.search(r"\(\s*select\b", text):
        depth, i = 0, m.start()
        while i < len(text):
            depth += {"(": 1, ")": -1}.get(text[i], 0)
            i += 1
            if depth == 0:
                break
        text = text[:m.start()] + " " + text[i:]
    return text


def split_query(sql: str) -> Parts | None:
    sql = sql.strip().rstrip(";").strip()
    masked = mask(sql)
    # 注释整个去掉，避免拼进模板后把后半句注释掉
    sql = re.sub(r"--[^\n]*|/\*.*?\*/", lambda m: " " * len(m.group(0))
                 if masked[m.start():m.end()] == "_" * len(m.group(0)) else m.group(0), sql, flags=re.S)
    words = top_level_words(masked)
    if not words or words[0][0] != "SELECT" or any(w in _BLOCKERS for w, _, _ in words):
        return None
    if len(words) > 1 and words[1][0] == "DISTINCT":
        return None

    def first(keyword: str):
        return next(((s, e) for w, s, e in words if w == keyword), None)

    from_kw, where_kw, order_kw = first("FROM"), first("WHERE"), first("ORDER")
    if not from_kw:
        return None
    start = words[0][2]
    if len(words) > 1 and words[1][0] == "ALL":
        start = words[1][2]
    cols = sql[start:from_kw[0]].strip()
    lowered = without_subqueries(masked[start:from_kw[0]].lower())
    if re.search(r"\b(%s)\s*\(" % "|".join(_AGGREGATES), lowered) or re.search(r"\bover\b", lowered):
        return None
    end = order_kw[0] if order_kw else len(sql)
    from_end = where_kw[0] if where_kw else end
    from_ = sql[from_kw[1]:from_end].strip()
    p = sql[where_kw[1]:end].strip() if where_kw else None
    if not cols or not from_ or p == "":
        return None
    return Parts(" ".join(cols.split("\n")), " ".join(from_.split("\n")),
                 None if p is None else " ".join(p.split("\n")))
