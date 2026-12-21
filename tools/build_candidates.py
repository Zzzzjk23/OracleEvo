"""T2：为每条候选定位出错版和修复版并批量构建。

版本规则：修复版 = 最后一个修复提交；出错版 = 第一个修复提交的第一父提交。
编译选项：默认不加；来源（标题、用例、修复提交信息）里提到 SQLITE_ENABLE_*，
或用例/修复用到默认可能没编进去的扩展时，按需加上，两个版本用同一组选项。
构建失败重试一次，仍失败记为 build_failed。

产出 corpus/builds.jsonl（每条候选一行）和 reports/t2_builds.{json,md}。只在容器里运行。
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from tools import build_sqlite  # noqa: E402

COMMAND = "make build-candidates"
RISK_FAILURE_RATE = 0.20  # 计划风险表：失败率超过它要调整构建方式

_FLAG = re.compile(r"(?:\b|(?<=-D))SQLITE_ENABLE_[A-Z0-9_]*[A-Z0-9]\b")
# 用例里出现这些写法时需要对应扩展。
_SQL_FEATURES = [
    (re.compile(r"\busing\s+fts5(vocab)?\b", re.I), ["SQLITE_ENABLE_FTS5"]),
    (re.compile(r"\busing\s+fts[34](aux|term|tokenize)?\b", re.I), ["SQLITE_ENABLE_FTS4"]),
    (re.compile(r"\busing\s+rtree(_i32)?\b", re.I), ["SQLITE_ENABLE_RTREE"]),
    (re.compile(r"\busing\s+geopoly\b|\bgeopoly_\w+\s*\(", re.I), ["SQLITE_ENABLE_RTREE", "SQLITE_ENABLE_GEOPOLY"]),
]
# 修复改动或回归测试位于这些路径时同样需要对应扩展。
_PATH_FEATURES = [
    (re.compile(r"^ext/fts5/"), ["SQLITE_ENABLE_FTS5"]),
    (re.compile(r"^ext/fts3/"), ["SQLITE_ENABLE_FTS4"]),
    (re.compile(r"^ext/rtree/geopoly"), ["SQLITE_ENABLE_RTREE", "SQLITE_ENABLE_GEOPOLY"]),
    (re.compile(r"^ext/rtree/"), ["SQLITE_ENABLE_RTREE"]),
]


def test_sql(candidate: dict) -> str:
    """候选里所有用例的 SQL 文本。"""
    parts = []
    for t in candidate.get("test", []):
        parts += t.get("statements") or []
        parts += [c["sql"] for c in t.get("cases") or []]
    return "\n".join(parts)


def detect_flags(candidate: dict, messages: list[str], fix_files: list[str]) -> dict[str, str]:
    """返回 {编译选项: 依据}。同一选项保留第一个依据。"""
    found: dict[str, str] = {}
    sql = test_sql(candidate)
    for where, text in (("title", candidate.get("title") or ""),
                        ("test", sql + "\n" + (candidate.get("expected_hint") or "")),
                        ("commit message", "\n".join(messages))):
        for flag in _FLAG.findall(text):
            found.setdefault(flag, f"mentioned in {where}")
    for pattern, flags in _SQL_FEATURES:
        if pattern.search(sql):
            for f in flags:
                found.setdefault(f, "test uses the extension")
    paths = list(fix_files) + [t["file"] for t in candidate.get("test", []) if t.get("file")]
    for path in paths:
        for pattern, flags in _PATH_FEATURES:
            if pattern.search(path):
                for f in flags:
                    found.setdefault(f, f"touches {path}")
                break
    return found


def plan_candidate(candidate: dict, repo: Path) -> dict:
    """确定一条候选的修复版、出错版、编译选项和需要注明的情况。"""
    fixes = candidate["fix"]["git"]  # 已按修复时间排序
    first, last = fixes[0], fixes[-1]
    parents = build_sqlite.git(repo, "log", "-1", "--format=%P", first).stdout.split()
    if not parents:
        raise ValueError(f"{first} has no parent")
    notes = []
    if len(fixes) > 1:
        notes.append(f"{len(fixes)} fix commits: fixed = last, buggy = first parent of the first")
        for sha in fixes[:-1]:
            if build_sqlite.git(repo, "merge-base", "--is-ancestor", sha, last, check=False).returncode:
                notes.append(f"fix {sha[:10]} is not an ancestor of the fixed version {last[:10]}")
    if len(parents) > 1:
        notes.append(f"first fix {first[:10]} is a merge commit; buggy = its first parent")
    messages, files = [], []
    for sha in fixes:
        messages.append(build_sqlite.git(repo, "log", "-1", "--format=%B", sha).stdout)
        files += build_sqlite.git(repo, "diff", "--name-only", f"{sha}^1", sha).stdout.split()
    flags = detect_flags(candidate, messages, files)
    return {"candidate_id": candidate["candidate_id"], "git_fixed": last, "git_buggy": parents[0],
            "flags": sorted(flags), "flags_from": flags, "notes": notes}


def build_with_retry(sha: str, flags: list[str], builder=build_sqlite.build, **kw) -> dict:
    """构建；失败则强制重建一次。异常也记为失败，不让一个版本拖垮整批。"""
    error = None
    for attempt in (1, 2):
        try:
            r = builder(sha, flags, force=attempt > 1, **kw)
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"
            continue
        if r.status in ("ok", "cached"):
            return {"status": "ok", "key": r.key, "attempts": attempt, "cached": r.status == "cached",
                    "error": None}
        error = r.error
    return {"status": "failed", "key": build_sqlite.build_key(sha, build_sqlite.normalize_flags(flags)),
            "attempts": 2, "cached": False, "error": error}


def candidate_record(plan: dict, results: dict[tuple[str, tuple], dict]) -> dict:
    flags = tuple(plan["flags"])
    sides = {side: results[(plan[f"git_{side}"], flags)] for side in ("buggy", "fixed")}
    ok = all(r["status"] == "ok" for r in sides.values())
    rec = {**plan, "build_status": "ok" if ok else "build_failed",
           "build_key_buggy": sides["buggy"]["key"], "build_key_fixed": sides["fixed"]["key"]}
    if not ok:
        rec["errors"] = {side: r["error"] for side, r in sides.items() if r["status"] != "ok"}
    return rec


def summarize(records: list[dict], results: dict, years: dict[str, str]) -> dict:
    failed = [r for r in records if r["build_status"] != "ok"]
    by_year: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for r in records:
        by_year[years[r["candidate_id"]]][r["build_status"]] += 1
    return {
        "candidates": len(records),
        "candidates_ok": len(records) - len(failed),
        "candidates_build_failed": len(failed),
        "candidate_failure_rate": round(len(failed) / len(records), 4) if records else 0.0,
        "versions": len(results),
        "versions_failed": sum(r["status"] != "ok" for r in results.values()),
        "versions_needing_retry": sum(r["status"] == "ok" and r["attempts"] > 1 for r in results.values()),
        "candidates_with_flags": sum(bool(r["flags"]) for r in records),
        "flag_counts": dict(collections.Counter(f for r in records for f in r["flags"]).most_common()),
        "candidates_with_notes": sum(bool(r["notes"]) for r in records),
        "by_fix_year": {y: dict(v) for y, v in sorted(by_year.items())},
        "failures": [{"candidate_id": r["candidate_id"], "errors": r["errors"]} for r in failed],
    }


def render_markdown(s: dict) -> str:
    rate = s["candidate_failure_rate"]
    lines = ["# T2 构建结果", "", f"重算命令：`{COMMAND}`。本文件由 `tools/build_candidates.py` 生成。", "",
             "| 项目 | 数量 |", "| --- | --- |",
             f"| 候选 | {s['candidates']} |",
             f"| 两个版本都构建成功 | {s['candidates_ok']} |",
             f"| build_failed | {s['candidates_build_failed']} |",
             f"| 候选构建失败率 | {rate:.1%}（风险线 {RISK_FAILURE_RATE:.0%}，"
             f"{'超过' if rate > RISK_FAILURE_RATE else '未超过'}） |",
             f"| 需要构建的不同版本（提交 + 编译选项） | {s['versions']} |",
             f"| 构建失败的版本 | {s['versions_failed']} |",
             f"| 重试后才成功的版本 | {s['versions_needing_retry']} |",
             f"| 用了额外编译选项的候选 | {s['candidates_with_flags']} |",
             f"| 版本取法有备注的候选（多个修复提交、合并提交） | {s['candidates_with_notes']} |",
             "", "## 按修复年份", "", "| 年份 | 成功 | build_failed |", "| --- | --- | --- |"]
    lines += [f"| {y} | {v.get('ok', 0)} | {v.get('build_failed', 0)} |" for y, v in s["by_fix_year"].items()]
    if s["flag_counts"]:
        lines += ["", "## 额外编译选项", "", "| 选项 | 候选数 |", "| --- | --- |"]
        lines += [f"| {k} | {v} |" for k, v in s["flag_counts"].items()]
    if s["failures"]:
        lines += ["", "## 构建失败", "", "| 候选 | 版本 | 原因 |", "| --- | --- | --- |"]
        for f in s["failures"]:
            for side, err in f["errors"].items():
                msg = " ".join(str(err).split()).replace("|", "\\|")[:200]
                lines.append(f"| {f['candidate_id']} | {side} | {msg} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--candidates", type=Path, default=REPO_ROOT / "corpus" / "candidates.jsonl")
    ap.add_argument("--repo", type=Path, default=build_sqlite.DEFAULT_REPO)
    ap.add_argument("--builds", type=Path, default=build_sqlite.DEFAULT_OUT, help="构建缓存根目录")
    ap.add_argument("--workers", type=int, default=10, help="同时构建的版本数")
    ap.add_argument("--jobs", type=int, default=2, help="每个构建的 make -j")
    ap.add_argument("--out", type=Path, default=REPO_ROOT / "corpus" / "builds.jsonl")
    ap.add_argument("--report", type=Path, default=REPO_ROOT / "reports" / "t2_builds")
    ap.add_argument("--only", nargs="*", help="只处理这些 candidate_id（调试用，不写结果文件）")
    ap.add_argument("--plan-only", action="store_true", help="只定位版本并打印统计，不构建")
    a = ap.parse_args(argv)

    candidates = [json.loads(line) for line in open(a.candidates, encoding="utf-8") if line.strip()]
    if a.only:
        candidates = [c for c in candidates if c["candidate_id"] in set(a.only)]
    plans = [plan_candidate(c, a.repo) for c in candidates]
    tasks = sorted({(p[k], tuple(p["flags"])) for p in plans for k in ("git_buggy", "git_fixed")})
    print(f"{len(plans)} candidates, {len(tasks)} distinct builds", flush=True)
    if a.plan_only:
        print(collections.Counter(f for p in plans for f in p["flags"]))
        print(sum(bool(p["notes"]) for p in plans), "candidates with notes")
        return 0

    results: dict[tuple[str, tuple], dict] = {}
    t0 = time.monotonic()
    with ThreadPoolExecutor(max_workers=a.workers) as pool:
        futures = {pool.submit(build_with_retry, sha, list(flags), repo=a.repo, out_root=a.builds,
                               jobs=a.jobs): (sha, flags) for sha, flags in tasks}
        for n, fut in enumerate(as_completed(futures), 1):
            results[futures[fut]] = fut.result()
            if n % 25 == 0 or n == len(tasks):
                bad = sum(r["status"] != "ok" for r in results.values())
                print(f"{n}/{len(tasks)} built, {bad} failed, {time.monotonic() - t0:.0f}s", flush=True)

    records = [candidate_record(p, results) for p in plans]
    years = {c["candidate_id"]: c["fix"]["date"][:4] for c in candidates}
    summary = summarize(records, results, years)
    if a.only:
        print(json.dumps(records, indent=2, ensure_ascii=False))
        return 0
    with open(a.out, "w", encoding="utf-8", newline="\n") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    a.report.with_suffix(".json").write_text(
        json.dumps({**summary, "command": COMMAND}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8", newline="\n")
    a.report.with_suffix(".md").write_text(render_markdown(summary), encoding="utf-8", newline="\n")
    print(f"ok {summary['candidates_ok']}/{summary['candidates']} candidates "
          f"(failure rate {summary['candidate_failure_rate']:.1%}) -> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
