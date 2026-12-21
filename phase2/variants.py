"""给一道真实考题派生更多考题：对查询或数据做小改动，保留仍能区分出错版和修复版的。

判定完全靠执行：两版都不报错、结果多重集不同、再跑一次结果一致。
派生题还必须和原题、和彼此不重样：（查询, 修复版结果, 出错版结果）这个组合要是新的。
比如往查询用不到的表里插数据，三项都不变，不算新题。
"""
from __future__ import annotations

import re

from phase2.query_parts import mask, split_query
from tools import canon
from tools.run_sql import run_sql

_SWAPS = [
    ("op", r"(?<![<>=!])>=", ">"), ("op", r"(?<![<>=!])<=", "<"),
    ("op", r"(?<![<>=!-])>(?![>=])", ">="), ("op", r"(?<![<>=!])<(?![<=>])", "<="),
    ("op", r"(?<![<>=!])==?(?!=)", "!="),
    ("bool", r"\bAND\b", "OR"), ("bool", r"\bOR\b", "AND"),
    ("null", r"\bIS\s+NOT\s+NULL\b", "IS NULL"), ("null", r"\bIS\s+NULL\b", "IS NOT NULL"),
    ("join", r"\bLEFT\s+(OUTER\s+)?JOIN\b", "JOIN"), ("join", r"\bJOIN\b", "LEFT JOIN"),
]
# JOIN 前面已经有连接类型时不能再插 LEFT（SQLite 会接受一些怪写法，别的解析器不认）
_JOIN_TYPE_BEFORE = re.compile(r"\b(LEFT|RIGHT|FULL|OUTER|INNER|CROSS|NATURAL)\s+$", re.I)


def _replace_at(text: str, start: int, end: int, new: str) -> str:
    return text[:start] + new + text[end:]


def query_mutations(query: str) -> list[tuple[str, str]]:
    """返回 (改动类别, 新查询)。每个新查询只改一处。"""
    q = query.strip().rstrip(";")
    masked = mask(q)
    out: list[tuple[str, str]] = []
    for kind, pattern, new in _SWAPS:
        for m in re.finditer(pattern, masked, re.I):
            if new == "LEFT JOIN" and _JOIN_TYPE_BEFORE.search(masked[:m.start()]):
                continue
            out.append((kind, _replace_at(q, m.start(), m.end(), new)))
    for m in re.finditer(r"(?<![\w.])\d+(?![\w.])", masked):
        value = int(m.group(0))
        for new in {value + 1, 0} - {value}:
            out.append(("const", _replace_at(q, m.start(), m.end(), str(new))))
    parts = split_query(q)
    if parts:
        where = f" WHERE {parts.p}" if parts.p else ""
        if parts.cols != "*":
            out.append(("cols", f"SELECT * FROM {parts.from_}{where}"))
        if parts.p:
            out.append(("where", f"SELECT {parts.cols} FROM {parts.from_} WHERE ({parts.p}) AND 1"))
            out.append(("where", f"SELECT {parts.cols} FROM {parts.from_} WHERE NOT ({parts.p})"))
            out.append(("project", f"SELECT ({parts.p}) FROM {parts.from_}"))
        out.append(("count", f"SELECT count(*) FROM {parts.from_}{where}"))
    seen, unique = {q}, []
    for kind, new in out:
        if new not in seen:
            seen.add(new)
            unique.append((kind, new + ";"))
    return unique


def data_mutations(setup: list[str]) -> list[tuple[str, list[str]]]:
    """返回 (改动类别, 新建库语句)。新数据紧跟在原语句后面，让后续的 UPDATE、DELETE 也作用到它。"""
    def after(i: int, stmt: str) -> list[str]:
        return [*setup[:i + 1], stmt, *setup[i + 1:]]

    out = []
    inserts = [(i, s) for i, s in enumerate(setup) if re.match(r"\s*INSERT\b", s, re.I)]
    for i, s in inserts[:4]:
        out.append(("data-duplicate", after(i, s)))
    tables = [(i, m.group(1)) for i, s in enumerate(setup)
              if (m := re.match(r"\s*CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([\w\"\[\]`]+)", s, re.I))]
    for i, t in tables[:4]:
        out.append(("data-default-row", after(i, f"INSERT INTO {t} DEFAULT VALUES;")))
    return out


def outputs(binary: str, setup: list[str], query: str) -> list[str] | None:
    r = run_sql(binary, [*setup, query])
    n = len(setup)
    if r.timed_out or (r.returncode or 0) < 0 or r.errors[n]:
        return None
    return sorted(canon.rows(r.per_statement[n]))


def distinguishes(buggy: str, fixed: str, setup: list[str], query: str) -> bool:
    good, bad = outputs(fixed, setup, query), outputs(buggy, setup, query)
    if good is None or bad is None or good == bad:
        return False
    return outputs(fixed, setup, query) == good and outputs(buggy, setup, query) == bad


def signature(buggy: str, fixed: str, setup: list[str], query: str) -> tuple:
    good, bad = outputs(fixed, setup, query), outputs(buggy, setup, query)
    return (query.strip().rstrip(";"), tuple(good or ()), tuple(bad or ()))


def minimize(buggy: str, fixed: str, setup: list[str], query: str) -> list[str]:
    """从后往前逐条删建库语句，只要两版对这条查询的结果都不变就删掉。"""
    target = signature(buggy, fixed, setup, query)
    kept = list(setup)
    for i in range(len(kept) - 1, -1, -1):
        trial = kept[:i] + kept[i + 1:]
        if signature(buggy, fixed, trial, query) == target:
            kept = trial
    return kept


def derive(buggy: str, fixed: str, setup: list[str], query: str, limit: int = 6) -> list[dict]:
    """派生考题。先按改动类别轮流取，让结果尽量多样。"""
    seen = {signature(buggy, fixed, setup, query)}
    candidates = [(kind, setup, q) for kind, q in query_mutations(query)]
    candidates += [(kind, s, query) for kind, s in data_mutations(setup)]
    by_kind: dict[str, list] = {}
    for c in candidates:
        by_kind.setdefault(c[0], []).append(c)
    found: list[dict] = []
    while by_kind and len(found) < limit:
        for kind in sorted(by_kind):
            while by_kind[kind]:
                _, s, q = by_kind[kind].pop(0)
                if distinguishes(buggy, fixed, s, q) and (sig := signature(buggy, fixed, s, q)) not in seen:
                    seen.add(sig)
                    found.append({"mutation": kind, "setup": s, "query": q})
                    break
            if not by_kind[kind]:
                del by_kind[kind]
            if len(found) >= limit:
                break
    return found
