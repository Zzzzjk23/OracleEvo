"""给一个目标 bug 造一批被测查询（切好槽位的 Parts），供重新打分用。

三种来源：
    original  bug 的分歧查询本身
    variant   沿用它的 FROM，换投影和谓词
    random    在它的数据库（表和视图）上随机拼单表、连接、子查询

全部由固定种子决定，只依赖建库语句里的表结构和字面量。
"""
from __future__ import annotations

import random
import re
from dataclasses import dataclass

from phase2.query_parts import Parts

N_VARIANT = 20
N_RANDOM = 40
DEFAULT_CONSTANTS = ("0", "1", "-1", "NULL", "''", "'a'", "'1'", "1.5")
MAX_CONSTANTS = 12


@dataclass(frozen=True)
class Query:
    source: str  # original | variant | random
    cols: str
    from_: str
    p: str | None

    def slots(self) -> dict[str, str]:
        return Parts(self.cols, self.from_, self.p).slots()


def quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def constants(statements: list[str]) -> list[str]:
    """建库语句里出现过的字面量（保持出现顺序），后面补固定的几个。"""
    found: list[str] = []
    for s in statements:
        for m in re.finditer(r"'(?:''|[^'\n]){0,20}'|(?<![\w.])\d+(?:\.\d+)?(?![\w.])", s):
            if m.group(0) not in found:
                found.append(m.group(0))
    found = found[:MAX_CONSTANTS]
    return found + [c for c in DEFAULT_CONSTANTS if c not in found]


def atom(rng: random.Random, cols: list[str], consts: list[str]) -> str:
    c, d = rng.choice(cols), rng.choice(cols)
    k, k2 = rng.choice(consts), rng.choice(consts)
    return rng.choice([
        f"{c} IS NULL", f"{c} IS NOT NULL", f"{c} = {k}", f"{c} <> {k}", f"{c} < {k}", f"{c} >= {k}",
        f"{c} IN ({k}, {k2})", f"{c} BETWEEN {k} AND {k2}", f"{c}", f"NOT {c}", f"{c} = {d}", f"{c} IS {d}",
        f"{c} IS {k}", f"+{c} = {k}", f"{c} LIKE {k}", f"{c} COLLATE NOCASE = {k}",
    ])


def predicate(rng: random.Random, cols: list[str], consts: list[str]) -> str:
    first = atom(rng, cols, consts)
    if rng.random() < 0.3:
        return f"({first}) {rng.choice(['AND', 'OR'])} ({atom(rng, cols, consts)})"
    return first


def projection(rng: random.Random, cols: list[str]) -> str:
    c, d = rng.choice(cols), rng.choice(cols)
    return rng.choice(["*", "*", c, f"{c}, {d}", f"{c} IS NULL", f"typeof({c}), {c}", f"{c} + 0",
                       f"CAST({c} AS TEXT)", f"coalesce({c}, {d})"])


def random_source(rng: random.Random, relations: dict[str, list[str]], consts: list[str]) -> tuple[str, list[str]]:
    """返回 (FROM 子句, 其中可引用的列)。"""
    names = sorted(relations)
    a = rng.choice(names)
    qa = [f"qa.{quote(c)}" for c in relations[a]]
    shape = rng.choice(["single", "single", "subquery", "comma", "inner", "left", "left", "right", "full", "cross"])
    if shape == "single":
        return f"{quote(a)} AS qa", qa
    if shape == "subquery":
        inner = rng.choice(["", " LIMIT -1", " WHERE 1", " ORDER BY 1"])
        return f"(SELECT * FROM {quote(a)}{inner}) AS qa", qa
    b = rng.choice(names)
    qb = [f"qb.{quote(c)}" for c in relations[b]]
    left, right = f"{quote(a)} AS qa", f"{quote(b)} AS qb"
    if shape == "comma":
        return f"{left}, {right}", qa + qb
    if shape == "cross":
        return f"{left} CROSS JOIN {right}", qa + qb
    keyword = {"inner": "JOIN", "left": "LEFT JOIN", "right": "RIGHT JOIN", "full": "FULL JOIN"}[shape]
    x, y = rng.choice(qa), rng.choice(qb)
    on = rng.choice([f"{x} = {y}", f"{x} IS {y}", "1", "0", predicate(rng, qa + qb, consts)])
    return f"{left} {keyword} {right} ON {on}", qa + qb


def referenced_columns(text: str, relations: dict[str, list[str]]) -> list[str]:
    """FROM 文本里提到的关系的列名。不加限定词；有歧义的查询执行时报错，自然跳过。"""
    out: list[str] = []
    for name, cols in sorted(relations.items()):
        if re.search(r"(?<![\w])%s(?![\w])" % re.escape(name), text, re.I):
            out += [quote(c) for c in cols if quote(c) not in out]
    return out


def build_pool(original: Parts, setup: list[str], relations: dict[str, list[str]], seed: str,
               n_variant: int = N_VARIANT, n_random: int = N_RANDOM) -> list[Query]:
    """第 0 条一定是原查询。重复的查询只留一条，所以实际条数可能少于上限。"""
    rng = random.Random(seed)
    consts = constants(setup)
    relations = {k: v for k, v in relations.items() if v}
    out = [Query("original", original.cols, original.from_, original.p)]
    seen = {(original.cols, original.from_, original.p)}

    def add(source: str, cols: str, from_: str, p: str | None) -> None:
        if (cols, from_, p) not in seen:
            seen.add((cols, from_, p))
            out.append(Query(source, cols, from_, p))

    columns = referenced_columns(original.from_, relations)
    fixed_variants = [("*", original.p), (original.cols, None), ("*", None)]
    if original.p is not None:
        fixed_variants += [(original.cols, f"NOT ({original.p})"), (original.cols, f"({original.p}) IS NULL")]
    for cols, p in fixed_variants:
        add("variant", cols, original.from_, p)
    for _ in range(n_variant * 3):
        if sum(q.source == "variant" for q in out) >= n_variant or not columns:
            break
        cols = rng.choice([original.cols, "*", projection(rng, columns)])
        p = predicate(rng, columns, consts)
        if original.p is not None:
            p = rng.choice([original.p, p, f"({original.p}) AND ({p})", f"({original.p}) OR ({p})"])
        elif rng.random() < 0.25:
            p = None
        add("variant", cols, original.from_, p)
    for _ in range(n_random * 3):
        if sum(q.source == "random" for q in out) >= n_random or not relations:
            break
        from_, cols_in = random_source(rng, relations, consts)
        p = predicate(rng, cols_in, consts) if rng.random() < 0.6 else None
        add("random", projection(rng, cols_in), from_, p)
    return out
