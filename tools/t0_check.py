"""T0 验收：fossil 索引命中检查 + 3 个不同年份修复提交的「建出错版 → 建修复版 → 两边跑用例」计时。

结果写到 reports/t0_check.json，并在标准输出打印摘要。用例全部取自来源原文：
sqlancer/bugs 的 bugs.json，或修复提交里新增的回归测试（按测试名从 test/*.test 抽取）。
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from tools import build_sqlite, canon, fossil_index, run_sql  # noqa: E402

SQLITE_REPO = REPO_ROOT / "third_party" / "sqlite"
BUGS_JSON = REPO_ROOT / "third_party" / "sqlancer-bugs" / "bugs.json"
INDEX = REPO_ROOT / "data" / "fossil_index.tsv"
TIME_LIMIT = 180.0

# 三个分布在不同年份的修复提交。
SAMPLES = [
    {"year": 2019, "kind": "sqlancer-bugs", "fix_url": "https://www.sqlite.org/src/info/1b1dd4d48cd79a58"},
    {"year": 2020, "kind": "sqlancer-bugs", "fix_url": "https://www.sqlite.org/src/info/4236103379df0b3d"},
    {"year": 2023, "kind": "git-log", "fix_git": "90b7af77152f2b39ee3de40777487862a83597f3",
     "test_file": "test/selectC.test", "test_names": ["selectC-4.1", "selectC-4.2b"]},
]


def eligible_sqlancer(bugs: list[dict]) -> list[dict]:
    """计划 T1 的筛选条件：SQLite；PQS/NoREC/TLP*；fixed 但非 in documentation；有修复链接。"""
    out = []
    for b in bugs:
        links = b.get("links") or {}
        if str(b.get("dbms", "")).lower() != "sqlite":
            continue
        oracle = b.get("oracle", "")
        if not (oracle in ("PQS", "NoREC") or oracle.startswith("TLP")):
            continue
        status = b.get("status", "")
        if not status.startswith("fixed") or status == "fixed (in documentation)":
            continue
        if not any(re.fullmatch(r"fix\d*|commit", k) for k in links):
            continue
        out.append(b)
    return out


def fix_links(b: dict) -> list[str]:
    return [v for k, v in (b.get("links") or {}).items() if re.fullmatch(r"fix\d*|commit", k)]


def check_index(bugs: list[dict], index: fossil_index.FossilIndex, n: int = 5, seed: int = 0) -> dict:
    links = [u for b in eligible_sqlancer(bugs) for u in fix_links(b)]
    sample = random.Random(seed).sample(links, n)
    rows = []
    for url in sample:
        h = fossil_index.fossil_hash_from_url(url)
        try:
            e = index.resolve(h)
            rows.append({"url": url, "git": e.git, "date": e.date, "hit": True})
        except (LookupError, ValueError, TypeError) as exc:
            rows.append({"url": url, "error": str(exc), "hit": False})
    total_hits = 0
    for url in links:
        try:
            index.resolve(fossil_index.fossil_hash_from_url(url))
            total_hits += 1
        except (LookupError, ValueError, TypeError):
            pass
    return {"sample": rows, "sample_hits": sum(r["hit"] for r in rows),
            "all_links": len(links), "all_hits": total_hits, "seed": seed}


def extract_execsql_tests(text: str, names: list[str]) -> str:
    """从 .test 文件里取出指定 do_execsql_test 的 SQL 体（花括号配对）。"""
    parts = []
    for name in names:
        m = re.search(r"do_execsql_test\s+" + re.escape(name) + r"\s*\{", text)
        if not m:
            raise ValueError(f"test {name} not found")
        i, depth = m.end(), 1
        start = i
        while depth:
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
            i += 1
        parts.append(text[start:i - 1].strip())
    return "\n".join(p if p.rstrip().endswith(";") else p + ";" for p in parts) + "\n"


def sample_case(s: dict, bugs: list[dict], index: fossil_index.FossilIndex) -> dict:
    if s["kind"] == "sqlancer-bugs":
        bug = next(b for b in bugs if s["fix_url"] in fix_links(b))
        entry = index.resolve(fossil_index.fossil_hash_from_url(s["fix_url"]))
        return {"title": bug["title"], "source": "https://github.com/sqlancer/bugs (bugs.json)",
                "fix": entry.git, "buggy": entry.parent, "sql": "\n".join(bug["test"]) + "\n"}
    text = subprocess.run(["git", "-C", str(SQLITE_REPO), "show", f"{s['fix_git']}:{s['test_file']}"],
                          capture_output=True, text=True, check=True).stdout
    parent = subprocess.run(["git", "-C", str(SQLITE_REPO), "rev-parse", f"{s['fix_git']}^1"],
                            capture_output=True, text=True, check=True).stdout.strip()
    subject = subprocess.run(["git", "-C", str(SQLITE_REPO), "log", "-1", "--format=%s", s["fix_git"]],
                             capture_output=True, text=True, check=True).stdout.strip()
    return {"title": subject, "source": f"{s['fix_git']}:{s['test_file']} {' + '.join(s['test_names'])}",
            "fix": s["fix_git"], "buggy": parent, "sql": extract_execsql_tests(text, s["test_names"])}


def run_pipeline(case: dict, *, cold: bool, jobs: int) -> dict:
    t0 = time.monotonic()
    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = {role: pool.submit(build_sqlite.build, case[role], [], force=cold, jobs=jobs)
                for role in ("buggy", "fix")}
        builds = {role: f.result() for role, f in futs.items()}
    t_build = time.monotonic() - t0
    out = {"build_seconds": round(t_build, 1),
           "builds": {r: {"sha": b.sha, "status": b.status, "seconds": b.seconds,
                          "version": b.sqlite_version, "error": b.error} for r, b in builds.items()}}
    if any(b.status not in ("ok", "cached") for b in builds.values()):
        out.update(total_seconds=round(time.monotonic() - t0, 1), ok=False)
        return out
    runs = {r: run_sql.run_sql(builds[r].binary, case["sql"], timeout=10.0) for r in builds}
    diverging = canon.compare_runs(runs["fix"].statements, runs["buggy"].per_statement,
                                   runs["fix"].per_statement)
    total = time.monotonic() - t0
    out.update(
        total_seconds=round(total, 1),
        within_limit=total <= TIME_LIMIT,
        diverging_statements=diverging,
        outputs={r: {"per_statement": runs[r].per_statement, "stderr": runs[r].stderr,
                     "returncode": runs[r].returncode, "timed_out": runs[r].timed_out}
                 for r in runs},
        ok=total <= TIME_LIMIT,
    )
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--warm", action="store_true",
                    help="允许使用 builds/ 缓存和 ccache（默认冷启动：强制重建且关闭 ccache）")
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2),
                    help="每个构建的 make -j 数（两个版本并行构建）")
    ap.add_argument("--out", type=Path, default=REPO_ROOT / "reports" / "t0_check.json")
    args = ap.parse_args(argv)
    cold = not args.warm
    if cold:
        os.environ["CCACHE_DISABLE"] = "1"

    bugs = json.loads(BUGS_JSON.read_text(encoding="utf-8"))
    index = fossil_index.load_index(INDEX)
    report = {"mode": "cold" if cold else "warm", "time_limit_seconds": TIME_LIMIT,
              "index_check": check_index(bugs, index), "samples": []}
    ic = report["index_check"]
    print(f"[index] 抽样命中 {ic['sample_hits']}/5；全部 {ic['all_hits']}/{ic['all_links']} 个修复链接可解析")

    for s in SAMPLES:
        case = sample_case(s, bugs, index)
        res = run_pipeline(case, cold=cold, jobs=args.jobs)
        report["samples"].append({**s, **case, **res})
        print(f"[{s['year']}] {case['title'][:60]}\n"
              f"        fix={case['fix'][:12]} buggy={case['buggy'][:12]} "
              f"build={res['build_seconds']}s total={res['total_seconds']}s "
              f"diverging={res.get('diverging_statements')} -> {'PASS' if res['ok'] else 'FAIL'}")

    report["pass"] = ic["sample_hits"] == 5 and all(x["ok"] for x in report["samples"])
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"T0 验收：{'通过' if report['pass'] else '未通过'}（详情：{args.out.relative_to(REPO_ROOT)}）")
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
