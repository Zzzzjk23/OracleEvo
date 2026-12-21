"""最小版证伪器：判断一个候选 oracle 会不会冤枉没有 bug 的 DBMS，以及能抓到任务卡的几道留出考题。

步骤（框架文档的最小可行版本：证明器 + 已知陷阱快检 + 影子运行）：
1. 格式检查：模板合法，两边都是单条只读查询。
2. 陷阱快检和影子运行：把模板套在标准表结构、15 个谓词上，在陷阱库和随机小库上用最新版 SQLite 找反例。
3. 复核：反例交给独立的参考求值器 R2。
       R2 也认为两边不同      → rejected            候选说法错了
       R2 算不了              → rejected_suspected  打回，但结论只算「疑似」
       R2 认为两边相同        → sqlite_bug_suspected  可能是 SQLite 的 bug，不打回
4. 可选 --prove（在证明器镜像里跑）：只决定信任等级。证明器的 EQ 会错（见 0.3），不能单独放行。
5. 给了任务卡时，在留出考题上统计抓到几道。

    python phase2/falsifier.py candidate.yaml --card phase2/cards/sqlite-0036.yaml
"""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from phase2 import oracle as oracle_mod  # noqa: E402
from prover.instantiate import DEFAULT_TEMPLATES, load_catalog, render_predicate, schema_ddl  # noqa: E402
from prover.sqlite_check import insert_statements, random_databases  # noqa: E402
from refsem.engine import Database  # noqa: E402
from tools import canon  # noqa: E402
from tools.run_sql import run_sql  # noqa: E402

LATEST = "693d3460f96ac790bca11e4923a52f4835d342c3"
SEED = 7  # 和 0.3 实测用的种子不同
RANDOM_DBS = 100
ADJUDICATE = 12  # 最多复核几个反例
FROMS = ("t0", "t0 LEFT JOIN (SELECT c0 AS d0 FROM t1) AS j ON t0.c0 = j.d0")
COLS = ("*", "c1")


@dataclass
class Case:
    """模板套在某套表结构上得到的一对查询。"""
    schema: str
    lhs: str
    rhs: str


@dataclass
class Report:
    name: str
    verdict: str          # passed | rejected | rejected_suspected | sqlite_bug_suspected | invalid
    cases: int = 0
    cases_run: int = 0
    counterexamples: int = 0
    witness: dict | None = None
    trust: str = ""       # proven | empirical（只对 passed 填）
    caught: int | None = None
    heldout: int | None = None
    query_independent: bool | None = None  # 给了任务卡时：套在无关查询上是否也能抓到
    notes: list[str] = field(default_factory=list)


def trap_databases(schema: dict) -> list[dict]:
    """手工写的角落情形：空表、单行、重复行、NULL、数字串、大小写。违反约束的行去掉。"""
    rows = {
        "empty": [],
        "one": [(1, 1, "a")],
        "duplicates": [(1, 2, "a"), (1, 2, "a"), (2, 2, "A")],
        "nulls": [(None, None, None), (None, 1, "a"), (1, None, None)],
        "numeric_text": [(1, 1, "1"), (2, 1, "01"), (3, 1, "1.0"), (5, 2, " 2")],
        "boundaries": [(-1, 0, ""), (0, 3, "abc"), (3, -1, "b")],
    }
    out = []
    for t0_rows in rows.values():
        for t1_rows in (rows["empty"], rows["nulls"], t0_rows):
            db = {}
            for name, source in (("t0", t0_rows), ("t1", t1_rows)):
                t = schema["tables"][name]
                kept, keys = [], set()
                key_at = [i for i, c in enumerate(t["columns"]) if c["name"] in (t.get("primary_key") or [])]
                for r in source:
                    if any(v is None and c.get("not_null") for v, c in zip(r, t["columns"])):
                        continue
                    key = tuple(r[i] for i in key_at)
                    if key_at and key in keys:
                        continue
                    keys.add(key)
                    kept.append(r)
                db[name] = kept
            if db not in out:
                out.append(db)
    return out


def shadow_cases(oracle: oracle_mod.Oracle, preds: list[dict], schemas: dict) -> list[Case]:
    seen, out = set(), []
    for schema in schemas:
        for p in preds:
            for from_ in FROMS:
                for cols in COLS:
                    slots = {"cols": cols, "from": from_, "p": render_predicate(p["sql"])}
                    for lhs, rhs in oracle_mod.instantiate(oracle, slots):
                        if (schema, lhs, rhs) not in seen:
                            seen.add((schema, lhs, rhs))
                            out.append(Case(schema, lhs, rhs))
    return out


def differs_on_sqlite(binary: str, ddl: list[str], db: dict, cases: list[Case]) -> list[bool | None]:
    """一次 CLI 调用跑完全部用例。None 表示该用例报错。"""
    setup = ddl + insert_statements(db)
    stmts = list(setup)
    for c in cases:
        stmts += [c.lhs, c.rhs]
    r = run_sql(binary, stmts, timeout=60)
    out = []
    for k in range(len(cases)):
        i = len(setup) + 2 * k
        if r.timed_out or r.errors[i] or r.errors[i + 1]:
            out.append(None)
        else:
            out.append(sorted(canon.rows(r.per_statement[i])) != sorted(canon.rows(r.per_statement[i + 1])))
    return out


def differs_on_r2(ddl: list[str], db: dict, case: Case) -> bool | None:
    """R2 上两边是否不同；R2 算不了时返回 None。"""
    try:
        engine = Database()
        for s in ddl + insert_statements(db):
            engine.execute(s + ";")
        a, b = engine.execute(case.lhs + ";"), engine.execute(case.rhs + ";")
    except Exception:  # noqa: BLE001 - 不支持或内部错误都算「算不了」
        return None
    return sorted(map(repr, a)) != sorted(map(repr, b))


def decide(adjudications: list[bool | None]) -> str:
    """反例的复核结果 → 结论。"""
    if not adjudications:
        return "passed"
    if True in adjudications:
        return "rejected"
    if None in adjudications:
        return "rejected_suspected"
    return "sqlite_bug_suspected"


def search(cases: list[Case], schemas: dict, binary: str, random_dbs: int = RANDOM_DBS,
           jobs: int = 8) -> tuple[dict[int, tuple[str, dict]], set[int]]:
    """返回 (用例下标 → 第一个反例 (表结构, 数据库), 至少成功执行过一次的用例下标)。"""
    found: dict[int, tuple[str, dict]] = {}
    ran: set[int] = set()
    for name, schema in schemas.items():
        index = [i for i, c in enumerate(cases) if c.schema == name]
        if not index:
            continue
        ddl = schema_ddl(schema)
        dbs = trap_databases(schema) + random_databases(schema, random_dbs, SEED)
        with ThreadPoolExecutor(jobs) as pool:
            results = list(pool.map(
                lambda db: differs_on_sqlite(binary, ddl, db, [cases[i] for i in index]), dbs))
        for db, outcome in zip(dbs, results):
            for i, differs in zip(index, outcome):
                if differs is not None:
                    ran.add(i)
                if differs and i not in found:
                    found[i] = (name, db)
    return found, ran


def falsify(oracle: oracle_mod.Oracle, binary: str, random_dbs: int = RANDOM_DBS) -> Report:
    _, preds, schemas = load_catalog(DEFAULT_TEMPLATES)
    cases = shadow_cases(oracle, preds, schemas)
    report = Report(oracle.name, "invalid", cases=len(cases))
    if not cases:
        report.notes.append("模板套不到任何标准查询上")
        return report
    found, ran = search(cases, schemas, binary, random_dbs)
    report.cases_run, report.counterexamples = len(ran), len(found)
    if not ran:
        report.notes.append("实例化后的查询全部执行报错")
        return report
    verdicts = []
    for i in sorted(found)[:ADJUDICATE]:
        name, db = found[i]
        verdict = differs_on_r2(schema_ddl(schemas[name]), db, cases[i])
        verdicts.append(verdict)
        if report.witness is None or verdict:
            report.witness = {"schema": name, "inserts": insert_statements(db),
                              "lhs": cases[i].lhs, "rhs": cases[i].rhs,
                              "r2": {True: "differs", False: "same", None: "unsupported"}[verdict]}
        if verdict:
            break
    report.verdict = decide(verdicts)
    if report.verdict == "passed":
        report.trust = "empirical"
    return report


def prove(oracle: oracle_mod.Oracle) -> bool:
    """每个标准实例（单表、SELECT *）都被某个完全证明器判 EQ 才算证明。需要证明器镜像。"""
    from prover import adapters
    from prover.adapters.cli import load_schema

    _, preds, schemas = load_catalog(DEFAULT_TEMPLATES)
    provers = [adapters.get(n) for n in ("qed", "sqlsolver")]
    provers = [p for p in provers if p.available()]
    if not provers:
        raise RuntimeError("no prover available; run inside the coevodb-prover image")
    cases = [c for c in shadow_cases(oracle, preds, schemas)
             if f"FROM {FROMS[1]}" not in c.lhs + c.rhs]
    for c in cases:
        schema = load_schema(c.schema)
        ddl = schema_ddl(schemas[c.schema])
        if not any(p.prove(c.lhs, c.rhs, ddl, schema).verdict == "EQ" for p in provers):
            return False
    return bool(cases)


# 和任何 bug 都无关的查询：单表、单列、没有索引和连接
NEUTRAL_SETUP = ["CREATE TABLE zz(zz1 INTEGER)", "INSERT INTO zz VALUES(7)", "INSERT INTO zz VALUES(8)"]
NEUTRAL_QUERIES = ["SELECT zz1 FROM zz", "SELECT zz1 FROM zz WHERE zz1 > 0"]


def catches_neutral(oracle: oracle_mod.Oracle, buggy: str, fixed: str) -> bool:
    """套在无关查询上也能「抓到」，说明 bug 是写死在模板里的，和被测查询无关。"""
    return any(oracle_mod.judge(oracle, NEUTRAL_SETUP, q, buggy, fixed) == oracle_mod.CAUGHT
               for q in NEUTRAL_QUERIES)


def catch(oracle: oracle_mod.Oracle, card: dict) -> list[str]:
    """候选在任务卡每道留出考题上的判定。"""
    from refsem.run_coverage import binary_for

    build = card["build"]
    buggy = binary_for(build["git_buggy"], build["flags"])
    fixed = binary_for(build["git_fixed"], build["flags"])
    return [oracle_mod.judge(oracle, t["setup"], t["query"], buggy, fixed) for t in card["heldout"]]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("candidate", type=Path, help="候选 oracle（YAML：name 和 pairs）")
    ap.add_argument("--card", type=Path, help="任务卡，用来统计抓到几道留出考题")
    ap.add_argument("--prove", action="store_true", help="通过后再送证明器（需要证明器镜像）")
    ap.add_argument("--random-dbs", type=int, default=RANDOM_DBS)
    a = ap.parse_args(argv)
    from refsem.run_coverage import binary_for

    try:
        oracle = oracle_mod.parse_oracle(yaml.safe_load(a.candidate.read_text(encoding="utf-8")))
    except (oracle_mod.InvalidOracle, yaml.YAMLError) as e:
        print(json.dumps(asdict(Report(a.candidate.stem, "invalid", notes=[str(e)])), ensure_ascii=False))
        return 0
    report = falsify(oracle, binary_for(LATEST, []), a.random_dbs)
    if report.verdict == "passed" and a.prove and prove(oracle):
        report.trust = "proven"
    if a.card:
        card = yaml.safe_load(a.card.read_text(encoding="utf-8"))
        outcomes = catch(oracle, card)
        report.caught, report.heldout = outcomes.count(oracle_mod.CAUGHT), len(outcomes)
        build = card["build"]
        report.query_independent = catches_neutral(oracle, binary_for(build["git_buggy"], build["flags"]),
                                                   binary_for(build["git_fixed"], build["flags"]))
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
