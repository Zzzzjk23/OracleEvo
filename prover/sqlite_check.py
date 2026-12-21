"""SQLite 实测（T9.2）：在随机小数据库上实际执行每个实例的两条查询，比较结果。

每套表结构生成 N 个随机数据库（默认 200，固定种子）：每张表 0–5 行，可空列约 1/4 取 NULL，
TEXT 列混入数字串（'1'、'01'、'1.0'、' 2' 等），主键列取不重复的值，NOT NULL 列不取 NULL。
同一个数据库上，一次 sqlite3 CLI 调用执行该表结构下全部实例的两条查询（tools/run_sql.py：
全新内存库、.mode quote），按 tools/canon.py 的规则比较：两条查询都有顶层 ORDER BY 时按列表比，
否则按多重集比。

同样的数据库也用 DuckDB（标准 SQL 语义的参照）跑一遍，供报告分析负对照用；DuckDB 的结果
不进 results.csv 的 sqlite_check 列。

计划只要求对判为 EQ 的对做实测；这里对全部实例都跑（开销很小），results.csv 只对 EQ 行填写。

    python prover/sqlite_check.py --binary builds/<sha>/sqlite3
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from prover.instantiate import DEFAULT_OUT, DEFAULT_TEMPLATES, Instance, load_instances, schema_ddl  # noqa: E402
from tools.canon import has_top_level_order_by, rows  # noqa: E402
from tools.run_sql import run_sql  # noqa: E402

DEFAULT_SEED = 20261210
DEFAULT_N = 200
MAX_ROWS = 5
NULL_PROB = 0.25
INT_POOL = [-1, 0, 1, 2, 3, 5]
TEXT_POOL = ["a", "abc", "A", "b", "ba", "", "1", "2", "5", "01", "1.0", " 2"]


# ------------------------------------------------------------------ 随机数据库

def _rand_value(rng: random.Random, col: dict, used: set | None = None):
    if not col.get("not_null") and rng.random() < NULL_PROB:
        return None
    pool = INT_POOL if col["type"].upper().startswith("INT") else TEXT_POOL
    if used is not None:
        pool = [v for v in pool if v not in used]
    return rng.choice(pool)


def random_table(rng: random.Random, table: dict) -> list[tuple]:
    n = rng.randint(0, MAX_ROWS)
    pk = set(table.get("primary_key") or [])
    used: dict[str, set] = {c: set() for c in pk}
    out = []
    for _ in range(n):
        row = []
        for col in table["columns"]:
            if col["name"] in pk:
                v = _rand_value(rng, {**col, "not_null": True}, used[col["name"]])
                used[col["name"]].add(v)
            else:
                v = _rand_value(rng, col)
            row.append(v)
        out.append(tuple(row))
    return out


def random_databases(schema: dict, n: int, seed: int) -> list[dict[str, list[tuple]]]:
    rng = random.Random(seed)
    return [{name: random_table(rng, t) for name, t in schema["tables"].items()} for _ in range(n)]


def sql_literal(v) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, int):
        return str(v)
    return "'" + str(v).replace("'", "''") + "'"


def insert_statements(db: dict[str, list[tuple]]) -> list[str]:
    return [f"INSERT INTO {t} VALUES ({', '.join(sql_literal(v) for v in r)})"
            for t, rs in db.items() for r in rs]


def check_constraints(schema: dict, db: dict[str, list[tuple]]) -> list[str]:
    """返回违反表结构约束的描述（空列表表示满足）。用于自检随机数据。"""
    problems = []
    for name, t in schema["tables"].items():
        cols = [c["name"] for c in t["columns"]]
        for r in db[name]:
            for c, v in zip(t["columns"], r):
                if c.get("not_null") and v is None:
                    problems.append(f"{name}.{c['name']} NULL")
        for k in t.get("primary_key") or []:
            vals = [r[cols.index(k)] for r in db[name]]
            if None in vals or len(vals) != len(set(vals)):
                problems.append(f"{name}.{k} not a key")
    return problems


# ------------------------------------------------------------------ 比较

def pair_equal(q1: str, q2: str, out1: str, out2: str) -> bool:
    """两条查询都有顶层 ORDER BY 时按列表比，否则按多重集比（tools/canon.py 的规则）。"""
    r1, r2 = rows(out1), rows(out2)
    if has_top_level_order_by(q1) and has_top_level_order_by(q2):
        return r1 == r2
    return sorted(r1) == sorted(r2)


@dataclass
class EngineCheck:
    instance_id: str
    engine: str
    dbs: int = 0
    differs: int = 0
    errors: int = 0
    witness: dict | None = None          # 第一个出现差异的数据库
    error_sample: str = ""

    @property
    def verdict(self) -> str:
        if self.differs:
            return "differs"
        if self.errors:
            return "error"
        return "agree"


@dataclass
class CheckRun:
    results: dict[tuple[str, str], EngineCheck] = field(default_factory=dict)

    def get(self, iid: str, engine: str) -> EngineCheck:
        return self.results.setdefault((iid, engine), EngineCheck(iid, engine))


def run_sqlite_db(binary: str, ddl: list[str], db: dict, insts: list[Instance], db_index: int,
                  run: CheckRun, timeout: float = 60.0) -> None:
    setup = ddl + insert_statements(db)
    stmts = list(setup)
    for inst in insts:
        stmts += [inst.q1, inst.q2]
    r = run_sql(binary, stmts, timeout=timeout)
    base = len(setup)
    setup_err = [e for e in r.errors[:base] if e]
    for k, inst in enumerate(insts):
        chk = run.get(inst.instance_id, "sqlite")
        chk.dbs += 1
        i1, i2 = base + 2 * k, base + 2 * k + 1
        e1, e2 = r.errors[i1], r.errors[i2]
        if r.timed_out or setup_err or e1 or e2:
            chk.errors += 1
            if not chk.error_sample:
                chk.error_sample = ("timeout" if r.timed_out else
                                    "; ".join(setup_err) or f"q1: {e1} | q2: {e2}")[:300]
            continue
        o1, o2 = r.per_statement[i1], r.per_statement[i2]
        if not pair_equal(inst.q1, inst.q2, o1, o2):
            chk.differs += 1
            if chk.witness is None:
                chk.witness = {"db_index": db_index, "inserts": insert_statements(db),
                               "q1_out": o1, "q2_out": o2}


def _duck_rows(con, q: str) -> list[str]:
    return [repr(tuple(row)) for row in con.execute(q).fetchall()]


def run_duckdb_db(ddl: list[str], db: dict, insts: list[Instance], db_index: int,
                  run: CheckRun) -> None:
    import duckdb
    con = duckdb.connect(":memory:")
    try:
        for s in ddl + insert_statements(db):
            con.execute(s)
        for inst in insts:
            chk = run.get(inst.instance_id, "duckdb")
            chk.dbs += 1
            try:
                o1, o2 = _duck_rows(con, inst.q1), _duck_rows(con, inst.q2)
            except Exception as e:  # noqa: BLE001 - 记录引擎报错，不中断
                chk.errors += 1
                if not chk.error_sample:
                    chk.error_sample = str(e).splitlines()[0][:300]
                continue
            ordered = has_top_level_order_by(inst.q1) and has_top_level_order_by(inst.q2)
            same = (o1 == o2) if ordered else (sorted(o1) == sorted(o2))
            if not same:
                chk.differs += 1
                if chk.witness is None:
                    w1, w2 = (o1, o2) if ordered else (sorted(o1), sorted(o2))  # DuckDB 行序不固定
                    chk.witness = {"db_index": db_index, "inserts": insert_statements(db),
                                   "q1_out": "\n".join(w1), "q2_out": "\n".join(w2)}
    finally:
        con.close()


def check_all(instances: list[Instance], schemas: dict, binary: str | None, n: int, seed: int,
              engines: tuple[str, ...] = ("sqlite", "duckdb"), jobs: int = 8) -> CheckRun:
    from concurrent.futures import ThreadPoolExecutor
    run = CheckRun()
    for idx, (sname, schema) in enumerate(sorted(schemas.items())):
        insts = [i for i in instances if i.schema_variant == sname]
        if not insts:
            continue
        dbs = random_databases(schema, n, seed + idx)
        for db in dbs:
            bad = check_constraints(schema, db)
            if bad:
                raise AssertionError(f"random db violates constraints: {bad}")
        ddl = schema_ddl(schema)
        if "sqlite" in engines:
            # 每个数据库一个 CLI 进程；结果写进各自的 CheckRun 再合并，避免线程间竞争。
            def one(k: int) -> CheckRun:
                part = CheckRun()
                run_sqlite_db(binary, ddl, dbs[k], insts, k, part)
                return part
            with ThreadPoolExecutor(max_workers=jobs) as ex:
                parts = list(ex.map(one, range(len(dbs))))
            for part in parts:  # 按数据库编号顺序合并，见证取编号最小的
                for key, c in part.results.items():
                    tgt = run.get(*key)
                    tgt.dbs += c.dbs
                    tgt.differs += c.differs
                    tgt.errors += c.errors
                    tgt.witness = tgt.witness or c.witness
                    tgt.error_sample = tgt.error_sample or c.error_sample
        if "duckdb" in engines:
            for k, db in enumerate(dbs):
                run_duckdb_db(ddl, db, insts, k, run)
    return run


def write_results(run: CheckRun, path: Path, meta: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps({"meta": meta}, ensure_ascii=False) + "\n")
        for (iid, eng), c in sorted(run.results.items()):
            fh.write(json.dumps({"instance_id": iid, "engine": eng, "dbs": c.dbs,
                                 "differs": c.differs, "errors": c.errors, "verdict": c.verdict,
                                 "witness": c.witness, "error_sample": c.error_sample},
                                ensure_ascii=False) + "\n")


def load_results(path: Path) -> tuple[dict, dict[tuple[str, str], dict]]:
    meta, out = {}, {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            d = json.loads(line)
            if "meta" in d:
                meta = d["meta"]
            else:
                out[(d["instance_id"], d["engine"])] = d
    return meta, out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--binary", required=True, help="sqlite3 CLI（最新版，见 tools/build_sqlite.py）")
    ap.add_argument("--instances", type=Path, default=DEFAULT_OUT / "instances.jsonl")
    ap.add_argument("--templates", type=Path, default=DEFAULT_TEMPLATES)
    ap.add_argument("--n", type=int, default=DEFAULT_N, help="每套表结构的随机数据库个数")
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED, help="随机种子（第 k 套表结构用 seed+k）")
    ap.add_argument("--jobs", type=int, default=8, help="并行的 sqlite3 进程数")
    ap.add_argument("--out", type=Path, default=Path(__file__).resolve().parent / "results" / "sqlite_check.jsonl")
    a = ap.parse_args(argv)
    import subprocess
    instances = load_instances(a.instances)
    schemas = yaml.safe_load((a.templates / "schemas.yaml").read_text(encoding="utf-8"))["schemas"]
    version = subprocess.run([a.binary, "-version"], capture_output=True, text=True).stdout.strip()
    import duckdb
    run = check_all(instances, schemas, a.binary, a.n, a.seed, jobs=a.jobs)
    meta = {"sqlite_binary": a.binary, "sqlite_version": version, "duckdb_version": duckdb.__version__,
            "n_per_schema": a.n, "seed": a.seed, "max_rows": MAX_ROWS, "null_prob": NULL_PROB,
            "int_pool": INT_POOL, "text_pool": TEXT_POOL}
    write_results(run, a.out, meta)
    cnt = Counter((eng, c.verdict) for (_, eng), c in run.results.items())
    print(json.dumps({f"{e}:{v}": n for (e, v), n in sorted(cnt.items())}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
