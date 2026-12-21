"""0.2：测一个求值器在开发集或留出集上的覆盖率。

覆盖一个 bug = 能执行用例的全部语句（不报不支持），且在出错版与修复版有分歧的那条查询上，
规范化结果等于修复版的结果。其余分为 unsupported 和 wrong。

求值器：R0（修复版关闭全部优化、去掉索引）、R0-buggy（出错版同样处理，附带测量）、
R1（sqlglot 执行器）、R2（refsem）、R3（转 DuckDB）。

产出 refsem/results/<求值器>_<集合>.csv 和同名 .json 汇总。只在容器里运行。
留出集只在 T7 跑一次，必须加 --final。

    python refsem/run_coverage.py --evaluator R2 --split dev
"""
from __future__ import annotations

import argparse
import collections
import csv
import json
import re
import signal
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from refsem import evaluators  # noqa: E402
from refsem.common import Unsupported, canon_rows, parse_cli_rows, show_rows  # noqa: E402
from tools import build_sqlite, run_sql  # noqa: E402

EVALUATORS = ("R0", "R0-buggy", "R1", "R2", "R3")
COLUMNS = ("bug_id", "evaluator", "split", "status", "evaluator_output", "fixed_output", "diagnosis")
SECONDS_PER_BUG = 30


def bug_ids(corpus: Path, split: str) -> list[str]:
    with open(corpus / "index.csv", encoding="utf-8", newline="") as f:
        return [row["id"] for row in csv.DictReader(f) if row["split"] == split]


def load_bug(corpus: Path, bug_id: str) -> dict:
    d = corpus / "bugs" / bug_id
    meta = yaml.safe_load((d / "bug.yaml").read_text(encoding="utf-8"))
    meta["statements"] = run_sql.split_statements((d / "test.sql").read_text(encoding="utf-8"))
    return meta


def binary_for(sha: str, flags: list[str]) -> str:
    built = build_sqlite.build(sha, flags, jobs=2)
    if built.status not in ("ok", "cached"):
        raise RuntimeError(f"build of {sha} failed: {built.error}")
    return str(built.binary)


class Timeout(BaseException):
    pass


def _alarm(signum, frame):
    raise Timeout()


def evaluate(name: str, bug: dict, fixed: run_sql.RunResult) -> list:
    statements = bug["statements"]
    fixed_errors = {i for i, e in enumerate(fixed.errors) if e}
    if name in ("R0", "R0-buggy"):
        side = "git_fixed" if name == "R0" else "git_buggy"
        results = evaluators.run_r0(binary_for(bug["fix"][side], bug["build"]["flags"]), statements)
        for i, r in enumerate(results):
            if r.error and i not in fixed_errors:
                raise Unsupported(f"statement {i + 1}: error: {r.error[:200]}")
        return results
    if name == "R1":
        engine = evaluators.SqlglotExecutor()
    elif name == "R3":
        engine = evaluators.DuckDB()
    else:
        from refsem.engine import Database

        engine = Database()
    return evaluators.run_in_process(engine, statements, fixed_errors)


def judge(name: str, split: str, bug: dict, fixed: run_sql.RunResult) -> dict:
    """返回结果表的一行。"""
    d = bug["repro"]["diverging_query"] - 1
    stmt = bug["statements"][d]
    expected = parse_cli_rows(fixed.per_statement[d])
    row = {"bug_id": bug["id"], "evaluator": name, "split": split,
           "fixed_output": fixed.per_statement[d][:2000] if expected is None else show_rows(expected),
           "diagnosis": ""}
    if expected is None:
        return {**row, "status": "unsupported", "evaluator_output": "framework: cannot parse the fixed output"}
    previous = signal.signal(signal.SIGALRM, _alarm)
    signal.alarm(SECONDS_PER_BUG)
    try:
        results = evaluate(name, bug, fixed)
        got = results[d]
        same = not got.error and canon_rows(stmt, got.rows) == canon_rows(stmt, expected)
    except Unsupported as e:
        return {**row, "status": "unsupported", "evaluator_output": str(e)}
    except Timeout:
        return {**row, "status": "unsupported", "evaluator_output": f"timeout after {SECONDS_PER_BUG}s"}
    except Exception as e:  # 单个用例的意外异常不中断整批，按不支持计入分母
        return {**row, "status": "unsupported", "evaluator_output": f"crash: {type(e).__name__}: {str(e)[:200]}"}
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)
    if got.error:
        return {**row, "status": "unsupported", "evaluator_output": f"statement {d + 1}: error: {got.error}"}
    return {**row, "status": "covered" if same else "wrong", "evaluator_output": show_rows(got.rows)}


def _work(args: tuple) -> dict:
    name, split, corpus, bug_id = args
    bug = load_bug(corpus, bug_id)
    fixed = run_sql.run_sql(binary_for(bug["fix"]["git_fixed"], bug["build"]["flags"]), bug["statements"])
    return judge(name, split, bug, fixed)


def latest_sha() -> str:
    return subprocess.run(["git", "-C", str(REPO_ROOT / "third_party" / "sqlite"), "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()


def latest_disagrees(corpus: Path, bug_id: str, sha: str) -> bool | None:
    """最新版 SQLite 在分歧查询上的结果是否与该 bug 的修复版不同；无法执行时返回 None。"""
    bug = load_bug(corpus, bug_id)
    d = bug["repro"]["diverging_query"] - 1
    outputs = []
    for s in (bug["fix"]["git_fixed"], sha):
        r = run_sql.run_sql(binary_for(s, bug["build"]["flags"]), bug["statements"])
        if r.errors[d] or r.timed_out:
            return None
        rows = parse_cli_rows(r.per_statement[d])
        if rows is None:
            return None
        outputs.append(canon_rows(bug["statements"][d], rows))
    return outputs[0] != outputs[1]


def reason_group(reason: str) -> str:
    """把不支持的原因归类，便于统计。"""
    text = re.sub(r"^statement \d+: ", "", reason)
    text = re.sub(r"'[^']*'|\"[^\"]*\"|`[^`]*`|\x1b\[[0-9;]*m", "…", text)
    return text.split("\n")[0][:70]


def summarize(name: str, split: str, rows: list[dict]) -> dict:
    counts = collections.Counter(r["status"] for r in rows)
    reasons = collections.Counter(reason_group(r["evaluator_output"]) for r in rows if r["status"] == "unsupported")
    total = len(rows)
    return {"evaluator": name, "split": split, "bugs": total,
            "covered": counts["covered"], "unsupported": counts["unsupported"], "wrong": counts["wrong"],
            "coverage": round(counts["covered"] / total, 4) if total else 0.0,
            "unsupported_reasons": reasons.most_common(30),
            "wrong_bugs": [r["bug_id"] for r in rows if r["status"] == "wrong"]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--evaluator", required=True, choices=EVALUATORS)
    ap.add_argument("--split", required=True, choices=("dev", "heldout"))
    ap.add_argument("--final", action="store_true", help="确认这是 T7 的留出集评测")
    ap.add_argument("--corpus", type=Path, default=REPO_ROOT / "corpus")
    ap.add_argument("--out", type=Path, default=REPO_ROOT / "refsem" / "results")
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--no-check-latest", action="store_true", help="不用最新版 SQLite 复核算错的个例")
    a = ap.parse_args(argv)
    if a.split == "heldout" and not a.final:
        ap.error("留出集只在 T7 跑一次；确认要跑就加 --final")
    ids = bug_ids(a.corpus, a.split)
    with ProcessPoolExecutor(max_workers=a.jobs) as pool:
        rows = list(pool.map(_work, [(a.evaluator, a.split, a.corpus, i) for i in ids]))
    if not a.no_check_latest and a.evaluator != "R0-buggy":
        sha = latest_sha()
        for r in rows:
            if r["status"] == "wrong" and latest_disagrees(a.corpus, r["bug_id"], sha):
                r["diagnosis"] = "latest-sqlite-disagrees-with-fixed"
    a.out.mkdir(parents=True, exist_ok=True)
    stem = f"{a.evaluator}_{a.split}"
    with open(a.out / f"{stem}.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    s = summarize(a.evaluator, a.split, rows)
    (a.out / f"{stem}.json").write_text(json.dumps(s, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{a.evaluator} {a.split}: covered {s['covered']}/{s['bugs']} ({s['coverage']:.1%}), "
          f"unsupported {s['unsupported']}, wrong {s['wrong']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
