"""T3：在出错版和修复版上运行用例，按计划的三条规则判定是否复现。

复现成功（reproduced）要同时满足：
1. 两个版本至少在一条语句上输出不同（两边都没有报错的结果差异）；
2. 修复版的输出符合来源写的预期（回归测试结果、用例注释），来源没写时重算 NoREC 关系：
   修复版上成立、出错版上不成立；
3. 两个版本各连跑 3 次结果一致。

其余状态：needs_human（有稳定差异但第 2 条无法自动判定）、excluded（差异只是报错、崩溃
或超时，不是逻辑 bug）、not_reproduced。超过 30 条语句的用例做语句级删减。

产出 corpus/repro.jsonl 和 reports/t3_repro.{json,md}。只在容器里运行。
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from tools import canon, expect, run_sql, testcases  # noqa: E402

COMMAND = "make reproduce"
RUNS = 3
REDUCE_ABOVE = 30
REDUCE_SECONDS = 60.0
HUMAN_LIMIT = 0.10
_RANK = {"reproduced": 3, "needs_human": 2, "excluded": 1, "not_reproduced": 0}


@dataclass
class Outcome:
    status: str
    reason: str = ""
    expected_from: str | None = None
    diverging: int | None = None  # 语句下标（从 0 起）


def crashed(r: run_sql.RunResult) -> bool:
    return r.timed_out or (r.returncode is not None and r.returncode < 0)


def signature(r: run_sql.RunResult) -> tuple:
    """判断两次运行是否一致：规范化后的各语句输出和是否报错。"""
    return (r.timed_out, tuple(bool(e) for e in r.errors),
            tuple(canon.canonicalize(s, o) for s, o in zip(r.statements, r.per_statement)))


def differences(buggy: run_sql.RunResult, fixed: run_sql.RunResult) -> tuple[list[int], list[int], list[int]]:
    """返回 (结果不同的语句, 只有出错版报错的语句, 只有修复版报错的语句)。

    只有出错版报错之后出现的结果差异是报错的后果，不算结果差异。
    """
    buggy_only = [i for i, (b, f) in enumerate(zip(buggy.errors, fixed.errors)) if b and not f]
    fixed_only = [i for i, (b, f) in enumerate(zip(buggy.errors, fixed.errors)) if f and not b]
    cutoff = buggy_only[0] if buggy_only else len(fixed.statements)
    diverging = [
        i for i, s in enumerate(fixed.statements)
        if i < cutoff and not buggy.errors[i] and not fixed.errors[i]
        and not s.lstrip().upper().startswith("EXPLAIN")
        and not canon.equal(s, buggy.per_statement[i], fixed.per_statement[i])
    ]
    return diverging, buggy_only, fixed_only


def _mask(sql: str) -> str:
    """把字符串、引号标识符和注释换成等长的下划线，便于按位置找关键字。"""
    pattern = r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|`[^`]*`|\[[^\]]*\]|--[^\n]*|/\*.*?\*/"
    return re.sub(pattern, lambda m: "_" * len(m.group(0)), sql, flags=re.S)


def norec_query(stmt: str) -> str | None:
    """把 SELECT … FROM f WHERE p 改写成不走 WHERE 优化的计数查询；形式不合适时返回 None。"""
    sql = stmt.strip().rstrip(";").rstrip()
    masked = _mask(sql)
    if not re.match(r"SELECT\b", masked, re.I):
        return None
    if re.search(r"\b(count|sum|total|avg|min|max|group_concat)\s*\(|\bOVER\b", masked, re.I):
        return None
    depth, top = 0, {}
    for m in re.finditer(r"[()]|\b(FROM|WHERE|GROUP|HAVING|ORDER|LIMIT|UNION|INTERSECT|EXCEPT|DISTINCT|WINDOW)\b",
                         masked, re.I):
        t = m.group(0)
        if t == "(":
            depth += 1
        elif t == ")":
            depth -= 1
        elif depth == 0:
            top.setdefault(t.upper(), m.span())
    if set(top) - {"FROM", "WHERE", "ORDER"} or not {"FROM", "WHERE"} <= set(top):
        return None
    end = top["ORDER"][0] if "ORDER" in top else len(sql)
    source = sql[top["FROM"][1]:top["WHERE"][0]].strip()
    predicate = sql[top["WHERE"][1]:end].strip()
    if not source or not predicate:
        return None
    return f"SELECT TOTAL(({predicate}\n) IS TRUE) FROM {source}\n;"


def norec_holds(binary: str, statements: list[str], i: int) -> bool | None:
    """在该版本上，第 i 条查询返回的行数是否等于未优化计数。"""
    query = norec_query(statements[i])
    if query is None:
        return None
    r = run_sql.run_sql(binary, statements[:i + 1] + [query])
    if r.errors[i] or r.errors[i + 1] or crashed(r):
        return None
    rows = expect.parse_quote_output(r.per_statement[i])
    total = expect.parse_quote_output(r.per_statement[i + 1])
    if rows is None or not total:
        return None
    return len(rows) == int(float(total[0][0]))


def check_expectation(v: testcases.Variant, buggy: run_sql.RunResult, fixed: run_sql.RunResult,
                      diverging: list[int], binaries: tuple[str, str]) -> Outcome:
    """复现规则第 2 条。"""
    if v.expected_tcl is not None:
        failing = [fixed.errors[t] for t in v.targets if fixed.errors[t]]
        if failing:
            return Outcome("not_reproduced", f"fixed version fails on the regression query: {failing[0][:150]}")
        match = expect.check_tcl([fixed.per_statement[t] for t in v.targets], v.expected_tcl, v.nullvalue)
        hit = [i for i in diverging if i in v.targets]
        if match is False:
            return Outcome("not_reproduced", "fixed output does not match the regression test's expected result")
        if match is None:
            return Outcome("needs_human", "cannot evaluate the regression test's expected result",
                           diverging=diverging[0])
        if not hit:
            return Outcome("needs_human", "versions differ only outside the statements the source gives a result for",
                           diverging=diverging[0])
        return Outcome("reproduced", expected_from="regression-test", diverging=hit[0])

    verdicts = {i: expect.check_comment(v.comments[i], fixed.per_statement[i], buggy.per_statement[i])
                for i in diverging if i in v.comments}
    wrong = [i for i, ok in verdicts.items() if ok is False]
    right = [i for i, ok in verdicts.items() if ok]
    if right and not wrong:
        return Outcome("reproduced", expected_from="source", diverging=right[0])
    if wrong and not right:
        return Outcome("not_reproduced", "fixed version shows the behaviour the source describes as wrong")
    for i in diverging:
        buggy_bin, fixed_bin = binaries
        if norec_holds(fixed_bin, fixed.statements, i) is True and \
                norec_holds(buggy_bin, fixed.statements, i) is False:
            return Outcome("reproduced", expected_from="oracle-recheck", diverging=i)
    return Outcome("needs_human", "source gives no machine-checkable expected result", diverging=diverging[0])


def classify(v: testcases.Variant, buggy_runs: list, fixed_runs: list, binaries: tuple[str, str]) -> Outcome:
    buggy, fixed = buggy_runs[0], fixed_runs[0]
    if crashed(fixed):
        return Outcome("not_reproduced", "fixed version crashes or times out")
    if crashed(buggy):
        return Outcome("excluded", "buggy version crashes or times out")
    if len({signature(r) for r in buggy_runs}) > 1 or len({signature(r) for r in fixed_runs}) > 1:
        return Outcome("not_reproduced", f"output differs between {RUNS} runs of the same version")
    diverging, buggy_only, fixed_only = differences(buggy, fixed)
    if not diverging:
        if buggy_only:
            return Outcome("excluded", f"only the buggy version raises an error: {buggy.errors[buggy_only[0]][:150]}")
        if fixed_only:
            return Outcome("excluded", f"only the fixed version raises an error: {fixed.errors[fixed_only[0]][:150]}")
        failed = [fixed.errors[t] for t in v.targets if fixed.errors[t]]
        if failed:
            return Outcome("not_reproduced", f"query fails in both versions: {failed[0][:150]}")
        return Outcome("not_reproduced", "both versions give the same output")
    return check_expectation(v, buggy, fixed, diverging, binaries)


def run_variant(v: testcases.Variant, binaries: tuple[str, str], runs: int = RUNS):
    buggy = [run_sql.run_sql(binaries[0], v.statements)]
    fixed = [run_sql.run_sql(binaries[1], v.statements)]
    # 没有任何差异时不必重复运行
    if signature(buggy[0]) != signature(fixed[0]):
        buggy += [run_sql.run_sql(binaries[0], v.statements) for _ in range(runs - 1)]
        fixed += [run_sql.run_sql(binaries[1], v.statements) for _ in range(runs - 1)]
    return classify(v, buggy, fixed, binaries), buggy[0], fixed[0]


def subset(v: testcases.Variant, keep: list[int]) -> testcases.Variant:
    new = {old: n for n, old in enumerate(keep)}
    return testcases.Variant(v.origin, v.label, [v.statements[i] for i in keep],
                             [new[t] for t in v.targets if t in new], v.expected_tcl, v.nullvalue,
                             {new[i]: c for i, c in v.comments.items() if i in new})


def reduce_variant(v: testcases.Variant, outcome: Outcome, binaries: tuple[str, str],
                   seconds: float = REDUCE_SECONDS) -> testcases.Variant:
    """语句级删减：删掉一段语句后，目标语句在两个版本上的输出都不变就保留删减。"""
    protected = set(v.targets) | {outcome.diverging} if v.expected_tcl is not None else {outcome.diverging}

    def observed(keep: list[int]) -> tuple | None:
        stmts = [v.statements[i] for i in keep]
        out = []
        for binary in binaries:
            r = run_sql.run_sql(binary, stmts)
            if crashed(r):
                return None
            for old in sorted(protected):
                n = keep.index(old)
                out.append((bool(r.errors[n]), canon.canonicalize(stmts[n], r.per_statement[n])))
        return tuple(out)

    keep = list(range(len(v.statements)))
    goal = observed(keep)
    deadline = time.monotonic() + seconds
    chunk = max(1, len(keep) // 2)
    while chunk and time.monotonic() < deadline:
        removable = [i for i in keep if i not in protected]
        changed = False
        for start in range(0, len(removable), chunk):
            if time.monotonic() >= deadline:
                break
            drop = set(removable[start:start + chunk])
            trial = [i for i in keep if i not in drop]
            if observed(trial) == goal:
                keep, changed = trial, True
        if not changed or chunk > 1:
            chunk //= 2
    targets_kept = subset(v, keep)
    if v.expected_tcl is None:
        targets_kept.targets = sorted(targets_kept.comments) or [keep.index(outcome.diverging)]
    return targets_kept


def reproduce_candidate(candidate: dict, build: dict, read_file, builds_dir: Path) -> dict:
    binaries = (str(builds_dir / build["build_key_buggy"] / "sqlite3"),
                str(builds_dir / build["build_key_fixed"] / "sqlite3"))
    variants = testcases.variants_of(candidate, read_file)
    best = None
    tried = 0
    queue = list(variants)
    while queue:
        v = queue.pop(0)
        tried += 1
        outcome, buggy, fixed = run_variant(v, binaries)
        # 扩大前置后目标语句不再报错时，以它的结论（和原因）为准
        repaired = (best is not None and v.label == f"{best[1].label} (full prefix)"
                    and _RANK[outcome.status] == _RANK[best[0].status]
                    and not any(fixed.errors[t] for t in v.targets))
        if best is None or repaired or _RANK[outcome.status] > _RANK[best[0].status]:
            best = (outcome, v, buggy, fixed)
        if outcome.status == "reproduced":
            break
        # 前置语句不够时，改为从文件开头取
        if v.origin == "regression-test" and "full prefix" not in v.label and any(
                "no such table" in e for e in fixed.errors):
            wider = _full_prefix(candidate, v, read_file)
            if wider and wider.statements != v.statements:
                queue.insert(0, wider)
    rec = {"candidate_id": candidate["candidate_id"], "variants_tried": tried}
    if best is None:
        return {**rec, "status": "not_reproduced", "reason": "no executable test case could be extracted"}
    outcome, v, buggy, fixed = best
    original_length = len(v.statements)
    if outcome.status in ("reproduced", "needs_human") and original_length > REDUCE_ABOVE:
        smaller = reduce_variant(v, outcome, binaries)
        again, b2, f2 = run_variant(smaller, binaries)
        if again.status == outcome.status:
            outcome, v, buggy, fixed = again, smaller, b2, f2
    rec.update(status=outcome.status, reason=outcome.reason, expected_from=outcome.expected_from,
               test_origin=v.origin, test_label=v.label)
    if outcome.status in ("reproduced", "needs_human"):
        rec.update(diverging_query=outcome.diverging + 1, stable_runs=RUNS, statements=v.statements,
                   original_statements=original_length, buggy_output=buggy.per_statement,
                   fixed_output=fixed.per_statement,
                   errors={"buggy": {i + 1: e for i, e in enumerate(buggy.errors) if e},
                           "fixed": {i + 1: e for i, e in enumerate(fixed.errors) if e}})
        if v.expected_tcl is not None:
            rec.update(expected_tcl=v.expected_tcl, targets=v.targets, nullvalue=v.nullvalue)
        else:
            rec["source_comments"] = {i + 1: c for i, c in v.comments.items()}
    return rec


def _full_prefix(candidate: dict, v: testcases.Variant, read_file) -> testcases.Variant | None:
    path, name = v.label.rsplit(":", 1)
    for t in candidate["test"]:
        if t.get("file") == path:
            for case in t.get("cases", []):
                if case["name"] == name:
                    return testcases.from_regression(path, read_file(t["commit"], path), case, full_prefix=True)
    return None


def reason_group(reason: str) -> str:
    return reason.split(":")[0]


def summarize(records: list[dict], candidates: dict[str, dict]) -> dict:
    def source(c: dict) -> str:
        kinds = {s["kind"] for s in c["source"]}
        return next(k for k in ("sqlancer-bugs", "paper", "git-log") if k in kinds)

    status = collections.Counter(r["status"] for r in records)
    cross: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    years: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    found: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for r in records:
        c = candidates[r["candidate_id"]]
        cross[source(c)][r["status"]] += 1
        years[c["fix"]["date"][:4]][r["status"]] += 1
        found[c["found_by"]][r["status"]] += 1
    reasons: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for r in records:
        if r["status"] != "reproduced":
            reasons[r["status"]][reason_group(r["reason"])] += 1
    reproduced = [r for r in records if r["status"] == "reproduced"]
    return {
        "candidates": len(records),
        "status": dict(status),
        "reproduced": len(reproduced),
        "reproduced_non_sqlancer": sum(source(candidates[r["candidate_id"]]) != "sqlancer-bugs" for r in reproduced),
        "expected_from": dict(collections.Counter(r["expected_from"] for r in reproduced)),
        "by_source": {k: dict(v) for k, v in cross.items()},
        "by_found_by": {k: dict(v) for k, v in found.items()},
        "by_fix_year": {k: dict(v) for k, v in sorted(years.items())},
        "reasons": {k: dict(v.most_common()) for k, v in reasons.items()},
        "needs_human": [r["candidate_id"] for r in records if r["status"] == "needs_human"],
        "human_limit": int(len(reproduced) * HUMAN_LIMIT / (1 - HUMAN_LIMIT)),
    }


def render_markdown(s: dict) -> str:
    cols = ["reproduced", "needs_human", "excluded", "not_reproduced"]

    def table(title: str, name: str, data: dict) -> list[str]:
        out = ["", f"## {title}", "", f"| {name} | " + " | ".join(cols) + " |", "|" + " --- |" * (len(cols) + 1)]
        out += [f"| {k} | " + " | ".join(str(v.get(c, 0)) for c in cols) + " |" for k, v in data.items()]
        return out

    lines = ["# T3 复现结果", "", f"重算命令：`{COMMAND}`。本文件由 `tools/reproduce.py` 生成。", "",
             f"复现成功 **{s['reproduced']}** / {s['candidates']} 条候选（通过线 ≥ 50）；"
             f"其中非 sqlancer/bugs 来源 {s['reproduced_non_sqlancer']} 个。",
             f"待人工确认 {len(s['needs_human'])} 条；按「不超过语料 10%」最多可计入 {s['human_limit']} 条。"]
    lines += table("按来源", "来源", s["by_source"])
    lines += table("按发现方式", "found_by", s["by_found_by"])
    lines += table("按修复年份", "年份", s["by_fix_year"])
    lines += ["", "## 预期结果取自哪里（仅复现成功）", "", "| 依据 | 数量 |", "| --- | --- |"]
    lines += [f"| {k} | {v} |" for k, v in s["expected_from"].items()]
    lines += ["", "## 未计入的原因", "", "| 状态 | 原因 | 数量 |", "| --- | --- | --- |"]
    lines += [f"| {st} | {k} | {v} |" for st, d in s["reasons"].items() for k, v in d.items()]
    return "\n".join(lines) + "\n"


def make_reader(repo: Path):
    @lru_cache(maxsize=None)
    def read_file(commit: str, path: str) -> str:
        return subprocess.run(["git", "-C", str(repo), "show", f"{commit}:{path}"], capture_output=True,
                              check=True).stdout.decode("utf-8", "replace")

    return read_file


def load_jsonl(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--candidates", type=Path, default=REPO_ROOT / "corpus" / "candidates.jsonl")
    ap.add_argument("--build-list", type=Path, default=REPO_ROOT / "corpus" / "builds.jsonl")
    ap.add_argument("--builds", type=Path, default=REPO_ROOT / "builds")
    ap.add_argument("--repo", type=Path, default=REPO_ROOT / "third_party" / "sqlite")
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--out", type=Path, default=REPO_ROOT / "corpus" / "repro.jsonl")
    ap.add_argument("--report", type=Path, default=REPO_ROOT / "reports" / "t3_repro")
    ap.add_argument("--only", nargs="*", help="只跑这些 candidate_id，打印结果，不写文件")
    a = ap.parse_args(argv)

    candidates = {c["candidate_id"]: c for c in load_jsonl(a.candidates)}
    builds = {b["candidate_id"]: b for b in load_jsonl(a.build_list)}
    ids = a.only or sorted(candidates)
    read_file = make_reader(a.repo)

    def one(cid: str) -> dict:
        if builds[cid]["build_status"] != "ok":
            return {"candidate_id": cid, "status": "not_reproduced", "reason": "build_failed"}
        try:
            return reproduce_candidate(candidates[cid], builds[cid], read_file, a.builds)
        except Exception as exc:  # noqa: BLE001  单条出错不影响整批，原因写进记录
            return {"candidate_id": cid, "status": "not_reproduced",
                    "reason": f"script error: {type(exc).__name__}: {exc}"}

    results = {}
    t0 = time.monotonic()
    with ThreadPoolExecutor(max_workers=a.workers) as pool:
        futures = {pool.submit(one, cid): cid for cid in ids}
        for n, fut in enumerate(as_completed(futures), 1):
            results[futures[fut]] = fut.result()
            if n % 50 == 0 or n == len(ids):
                ok = sum(r["status"] == "reproduced" for r in results.values())
                print(f"{n}/{len(ids)} done, {ok} reproduced, {time.monotonic() - t0:.0f}s", flush=True)
    records = [results[cid] for cid in ids]
    summary = summarize(records, candidates)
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
    print(summary["status"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
