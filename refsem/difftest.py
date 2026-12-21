"""T6.3 差分自检：在随机小表上生成查询，比较 R2 和 R0（最新版 SQLite 关闭全部优化）。

R2 报不支持的查询不算分歧。每个分歧都打印出可直接重跑的用例。

    python refsem/difftest.py --cases 3000 --seed 1

只在容器里运行。产出 refsem/results/difftest.json。
"""
from __future__ import annotations

import argparse
import collections
import json
import random
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from refsem import evaluators, run_coverage  # noqa: E402
from refsem.common import Unsupported, canon_rows, show_rows  # noqa: E402

TYPES = ["INT", "INTEGER", "TEXT", "REAL", "NUMERIC", "BLOB", ""]
COLLATIONS = ["", "", "", " COLLATE NOCASE", " COLLATE RTRIM"]
LITERALS = ["NULL", "0", "1", "2", "-1", "3", "10", "0.5", "1.0", "-2.5", "''", "'1'", "'1.0'", "'01'", "' 1'",
            "'a'", "'A'", "'a '", "'ab'", "'abc'", "'1a'", "'%'", "x'31'", "TRUE", "FALSE", "9223372036854775807"]


class Generator:
    def __init__(self, seed: int):
        self.r = random.Random(seed)

    def column(self) -> str:
        return self.r.choice(self.columns)

    def literal(self) -> str:
        return self.r.choice(LITERALS)

    def expr(self, depth: int = 0) -> str:
        r = self.r
        if depth >= 3 or r.random() < 0.35:
            return self.column() if r.random() < 0.6 else self.literal()
        e = lambda: self.expr(depth + 1)
        choices = [
            lambda: f"({e()} {r.choice(['=', '<>', '<', '<=', '>', '>=', '==', '!='])} {e()})",
            lambda: f"({e()} {r.choice(['+', '-', '*', '/', '%', '||'])} {e()})",
            lambda: f"({e()} {r.choice(['AND', 'OR'])} {e()})",
            lambda: f"(NOT {e()})",
            lambda: f"({e()} IS {r.choice(['', 'NOT '])}{r.choice(['NULL', 'TRUE', 'FALSE'])})",
            lambda: f"({e()} IS {r.choice(['', 'NOT '])}{self.column()})",
            lambda: f"({e()} {r.choice(['', 'NOT '])}BETWEEN {e()} AND {e()})",
            lambda: f"({e()} {r.choice(['', 'NOT '])}IN ({', '.join(e() for _ in range(r.randint(0, 3)))}))",
            lambda: f"({e()} {r.choice(['', 'NOT '])}LIKE {r.choice([self.literal(), repr('a%'), repr('_'), repr('%1%')])})",
            lambda: f"({e()} GLOB {r.choice([repr('a*'), repr('?'), repr('[0-9]*'), repr('[^a]*')])})",
            lambda: f"CAST({e()} AS {r.choice(['INTEGER', 'TEXT', 'REAL', 'NUMERIC', 'BLOB'])})",
            lambda: f"({e()} COLLATE {r.choice(['NOCASE', 'RTRIM', 'BINARY'])})",
            lambda: f"CASE WHEN {e()} THEN {e()} ELSE {e()} END",
            lambda: f"CASE {e()} WHEN {e()} THEN {e()} END",
            lambda: f"{r.choice(['abs', 'length', 'typeof', 'upper', 'lower', 'quote', 'hex', 'trim', 'round'])}({e()})",
            lambda: f"{r.choice(['coalesce', 'ifnull', 'nullif', 'min', 'max', 'instr'])}({e()}, {e()})",
            lambda: f"substr({e()}, {r.randint(-3, 3)}, {r.randint(-3, 3)})",
            lambda: f"({r.choice(['-', '+', '~'])}{self.column()})",
            lambda: f"({e()} {r.choice(['&', '|', '<<', '>>'])} {r.randint(0, 3)})",
            lambda: f"({e()} IN (SELECT {self.r.choice(['x0', 'x1'])} FROM t1))",
            lambda: f"EXISTS (SELECT 1 FROM t1 WHERE x0 = {self.column()})",
            lambda: f"((SELECT {r.choice(['max', 'min', 'count', 'sum', 'total', 'avg'])}(x1) FROM t1) = {e()})",
        ]
        return r.choice(choices)()

    def schema(self) -> list[str]:
        r = self.r
        out = []
        for table, names in (("t0", ["c0", "c1", "c2"]), ("t1", ["x0", "x1"])):
            defs = [f"{n} {r.choice(TYPES)}{r.choice(COLLATIONS)}" for n in names]
            if r.random() < 0.15:
                defs[0] = f"{names[0]} INTEGER PRIMARY KEY"
            out.append(f"CREATE TABLE {table}({', '.join(defs)});")
            for _ in range(r.randint(0, 4)):
                values = [self.literal() for _ in names]
                out.append(f"INSERT OR IGNORE INTO {table} VALUES ({', '.join(values)});")
        return out

    def query(self) -> str:
        r = self.r
        self.columns = ["c0", "c1", "c2"]
        kind = r.randrange(8)
        if kind == 0:
            return f"SELECT {self.expr()}, {self.expr()} FROM t0;"
        if kind == 1:
            return f"SELECT * FROM t0 WHERE {self.expr()};"
        if kind == 2:
            join = r.choice(["JOIN", "LEFT JOIN", "RIGHT JOIN", "FULL JOIN", "CROSS JOIN"])
            self.columns = ["c0", "c1", "c2", "x0", "x1"]
            where = f" WHERE {self.expr()}" if r.random() < 0.5 else ""
            return f"SELECT * FROM t0 {join} t1 ON {self.expr()}{where};"
        if kind == 3:
            aggregates = ", ".join(f"{r.choice(['count', 'sum', 'total', 'avg', 'min', 'max', 'group_concat'])}"
                                   f"({r.choice(['', 'DISTINCT '])}{self.column()})" for _ in range(2))
            if r.random() < 0.5:
                key = self.column()
                having = f" HAVING count(*) > {r.randint(0, 1)}" if r.random() < 0.3 else ""
                return f"SELECT count(*), {aggregates} FROM t0 GROUP BY {key}{having};"
            return f"SELECT {aggregates} FROM t0 WHERE {self.expr()};"
        if kind == 4:
            return f"SELECT DISTINCT {self.column()} FROM t0 WHERE {self.expr()};"
        if kind == 5:
            op = r.choice(["UNION", "UNION ALL", "INTERSECT", "EXCEPT"])
            return f"SELECT {self.column()} FROM t0 {op} SELECT {r.choice(['x0', 'x1'])} FROM t1;"
        if kind == 6:
            order = ", ".join(f"{c} {r.choice(['', 'DESC'])}" for c in r.sample(["1", "2", "3"], 3))
            return f"SELECT c0, c1, c2 FROM t0 ORDER BY {order} LIMIT {r.randint(1, 3)};"
        return f"SELECT * FROM (SELECT {self.expr()} AS a, {self.column()} AS b FROM t0) WHERE a = b OR a;"


def make_case(seed: int) -> list[str]:
    g = Generator(seed)
    g.columns = ["c0"]
    statements = g.schema()
    statements.append(g.query())
    return statements


def run_case(args: tuple) -> tuple[int, str, str]:
    """返回 (种子, 结论, 说明)。结论：agree、unsupported、both-error、differ。"""
    seed, binary = args
    statements = make_case(seed)
    reference = evaluators.run_r0(binary, statements)
    errors = {i for i, r in enumerate(reference) if r.error}
    from refsem.engine import Database

    try:
        ours = evaluators.run_in_process(Database(), statements, errors)
    except Unsupported as e:
        return seed, "unsupported", str(e)
    if reference[-1].error:
        return seed, "both-error" if ours[-1].error else "differ", f"SQLite error: {reference[-1].error}"
    query = statements[-1]
    if not ours[-1].error and canon_rows(query, ours[-1].rows) == canon_rows(query, reference[-1].rows):
        return seed, "agree", ""
    got = ours[-1].error or show_rows(ours[-1].rows, 300)
    return seed, "differ", f"R2: {got}\nSQLite: {show_rows(reference[-1].rows, 300)}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cases", type=int, default=3000)
    ap.add_argument("--seed", type=int, default=1, help="第一个用例的种子")
    ap.add_argument("--show", type=int, default=0, help="打印前 N 个分歧")
    ap.add_argument("--binary", help="sqlite3 路径；默认构建 third_party/sqlite 的 HEAD")
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--out", type=Path, default=REPO_ROOT / "refsem" / "results" / "difftest.json")
    a = ap.parse_args(argv)
    sha = run_coverage.latest_sha()
    binary = a.binary or run_coverage.binary_for(sha, [])
    seeds = range(a.seed, a.seed + a.cases)
    with ProcessPoolExecutor(max_workers=a.jobs) as pool:
        results = list(pool.map(run_case, [(s, binary) for s in seeds], chunksize=20))
    counts = collections.Counter(kind for _, kind, _ in results)
    differing = [(s, why) for s, kind, why in results if kind == "differ"]
    summary = {"cases": a.cases, "first_seed": a.seed, "sqlite": sha,
               "agree": counts["agree"], "both_error": counts["both-error"],
               "unsupported": counts["unsupported"], "differ": counts["differ"],
               "differing_seeds": [s for s, _ in differing]}
    a.out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    for s, why in differing[:a.show]:
        print(f"=== seed {s}")
        print("\n".join(make_case(s)))
        print(why)
    reasons = collections.Counter(run_coverage.reason_group(w) for _, k, w in results if k == "unsupported")
    print({k: v for k, v in summary.items() if k != "differing_seeds"})
    for reason, n in reasons.most_common(8):
        print(f"  unsupported {n}: {reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
