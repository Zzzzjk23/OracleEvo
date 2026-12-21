"""变异体探针：在 SQLite 最新版的几个热点函数里造源码变异体，看有多少能被查询观察到。

只回答「产出率和有效性」，不调用模型，不属于 2.1。流程（都在容器里跑）：

    prepare   用最新版生成合并源码 sqlite3.c、shell.c，编出基线（-O0，单文件编译约 3 秒）
    generate  在选定函数体内找变异位置，抽样，写 mutants.json
    build     每个变异体只重编 sqlite3.c，和基线 shell.o 链接；目标文件和基线逐字节相同的记为「无代码变化」
    run       用开发集 104 个 bug 的建库语句和随机查询池，比较变异体和基线的输出
    report    汇总，写 reports/mutant_probe.md

「变异体可被观察」= 至少一条查询在基线和变异体上都不报错、结果多重集不同。
基线本身就是正确答案，所以不需要参考语义。
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import functools
import hashlib
import json
import os
import random
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

WORK = REPO_ROOT / "builds" / "_mutprobe"
RESULT_ROOT = REPO_ROOT / "phase2" / "results" / "mutant_probe"
SET = "mech"      # 变异体来源：mech（机械替换）| llm（模型按补丁或自由生成，见 mutant_llm.py）
RESULT_DIR = RESULT_ROOT / SET
REPORT = REPO_ROOT / "reports" / "mutant_probe.md"


def use_set(name: str) -> None:
    """切换变异体来源；各阶段读写 results/mutant_probe/<name>/。"""
    global SET, RESULT_DIR, REPORT
    SET = name
    RESULT_DIR = RESULT_ROOT / name
    REPORT = REPO_ROOT / "reports" / ("mutant_probe.md" if name == "mech" else f"mutant_probe_{name}.md")
SEED = 20261212
CFLAGS = ["-O0", "-DSQLITE_THREADSAFE=0", "-DSQLITE_OMIT_LOAD_EXTENSION", "-DSQLITE_ENABLE_MATH_FUNCTIONS"]
# 来自任务卡的几个「出错最密」的函数，分属表达式、排序、查询计划、子查询优化
FUNCTIONS = ["sqlite3ExprCodeTarget", "generateSortTail", "whereLoopAddAll",
             "disableUnusedSubqueryResultColumns"]
PER_FUNCTION = 60
RUN_TIMEOUT = 10.0
MAX_BAD_TARGETS = 3     # 一个变异体在这么多个库上崩溃或挂起就不再往下跑


# ---------------------------------------------------------------- 源码处理

_NOISE = re.compile(r"/\*.*?\*/|//[^\n]*|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'", re.S)


def mask(src: str) -> str:
    """注释、字符串、字符常量换成等长空格（保留换行），位置不变。"""
    return _NOISE.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), src)


def function_span(src: str, masked: str, name: str) -> tuple[int, int] | None:
    """函数体 { … } 的 [起, 止) 偏移。只认定义（名字后面第一个 { 之前没有分号）。"""
    for m in re.finditer(r"^[A-Za-z_][^\n;{}]*\b%s\(" % re.escape(name), masked, re.M):
        j, depth = m.end(), 1
        while j < len(masked) and depth:        # 参数列表
            depth += {"(": 1, ")": -1}.get(masked[j], 0)
            j += 1
        k = j
        while k < len(masked) and masked[k] in " \t\r\n":
            k += 1
        if k >= len(masked) or masked[k] != "{":
            continue                              # 原型或调用
        depth, i = 0, k
        while i < len(masked):
            depth += {"{": 1, "}": -1}.get(masked[i], 0)
            i += 1
            if depth == 0:
                return k, i
    return None


@dataclass(frozen=True)
class Site:
    op: str
    start: int
    end: int
    new: str
    line: int
    function: str = ""


_SKIP_LINE = re.compile(r"^\s*#|\b(assert|testcase|ALWAYS|NEVER|VVA_ONLY|sqlite3VdbeComment|"
                        r"sqlite3ExplainBreakpoint|sqlite3VdbeExplain|sqlite3TreeViewExpr)\s*\(")
_SIMPLE = [
    ("eq->ne", r"==", "!="), ("ne->eq", r"!=", "=="),
    ("le->lt", r"<=", "<"), ("ge->gt", r">=", ">"),
    ("lt->le", r"(?<![<=\-])<(?![<=])", "<="), ("gt->ge", r"(?<![>=\-])>(?![>=])", ">="),
    ("and->or", r"&&", "||"), ("or->and", r"\|\|", "&&"),
]


def _matching_paren(masked: str, open_at: int) -> int:
    depth = 0
    for i in range(open_at, len(masked)):
        depth += {"(": 1, ")": -1}.get(masked[i], 0)
        if depth == 0:
            return i
    return -1


def find_sites(src: str, masked: str, lo: int, hi: int, function: str = "") -> list[Site]:
    """[lo, hi) 里的变异位置。跳过预处理行、断言和调试语句。"""
    sites: list[Site] = []
    line_start = masked.rfind("\n", 0, lo) + 1
    while line_start < hi:
        line_end = masked.find("\n", line_start)
        line_end = len(masked) if line_end < 0 else line_end
        line = masked[line_start:line_end]
        # 跳过的是整行，但 #if 里面的代码我们不知道是否编进去，交给「目标文件相同」去判断
        if not _SKIP_LINE.search(line):
            a, b = max(lo, line_start), min(hi, line_end)
            seg = masked[a:b]
            lineno = src.count("\n", 0, line_start) + 1
            for op, pat, new in _SIMPLE:
                for m in re.finditer(pat, seg):
                    sites.append(Site(op, a + m.start(), a + m.end(), new, lineno, function))
            for m in re.finditer(r"(?<![\w.>])(\d+)(?![\w.])", seg):
                n = int(m.group(1))
                if m.start() > 1 and seg[m.start() - 2:m.start()].lower() == "0x":
                    continue
                sites.append(Site("const+1" if n > 1 else ("0->1" if n == 0 else "1->0"),
                                  a + m.start(), a + m.end(), str(1 if n == 0 else (0 if n == 1 else n + 1)),
                                  lineno, function))
            for m in re.finditer(r"\bif\s*\(", seg):
                open_at = a + m.end() - 1
                close = _matching_paren(masked, open_at)
                if 0 < close < hi:
                    sites.append(Site("negate-if", open_at, close + 1,
                                      "(!" + src[open_at:close + 1] + ")", lineno, function))
        line_start = line_end + 1
    return sites


def apply_site(src: str, site: Site) -> str:
    return src[:site.start] + site.new + src[site.end:]


def sample_sites(sites: list[Site], k: int, seed: str) -> list[Site]:
    """按变异类型分层抽样，保证每种类型都有；同一位置同一种改动只留一个。"""
    rng = random.Random(seed)
    by_op: dict[str, list[Site]] = {}
    for s in sites:
        by_op.setdefault(s.op, []).append(s)
    for v in by_op.values():
        rng.shuffle(v)
    out: list[Site] = []
    while len(out) < min(k, len(sites)):
        for op in sorted(by_op):
            if by_op[op] and len(out) < k:
                out.append(by_op[op].pop())
    return sorted(out, key=lambda s: s.start)


# ---------------------------------------------------------------- 阶段：prepare / generate / build

def sh(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def stage_prepare(args) -> None:
    from tools import build_sqlite as bs
    WORK.mkdir(parents=True, exist_ok=True)
    wt = Path(os.environ.get("SQLITE_WORKTREE_ROOT", "/tmp/sqlite-wt")) / "mutprobe"
    sha = bs.resolve_sha(bs.DEFAULT_REPO, args.rev)
    bs.add_worktree(bs.DEFAULT_REPO, wt, sha)
    for cmd in (["./configure"], ["make", f"-j{os.cpu_count()}", "sqlite3.c", "shell.c"]):
        r = sh(cmd, cwd=wt)
        if r.returncode:
            sys.exit(f"{' '.join(cmd)} 失败:\n{r.stderr[-2000:]}")
    for f in ("sqlite3.c", "sqlite3.h", "sqlite3ext.h", "shell.c"):
        (WORK / f).write_bytes((wt / f).read_bytes())
    bs.remove_worktree(bs.DEFAULT_REPO, wt)
    for cmd in (["gcc", *CFLAGS, "-c", "sqlite3.c", "-o", "base.o"], ["gcc", *CFLAGS, "-c", "shell.c", "-o", "shell.o"],
                ["gcc", "shell.o", "base.o", "-lm", "-o", "base_sqlite3"]):
        r = sh(cmd, cwd=WORK)
        if r.returncode:
            sys.exit(f"{' '.join(cmd)} 失败:\n{r.stderr[-2000:]}")
    (WORK / "REV").write_text(sha + "\n")
    print(f"基线就绪：{sha}  {WORK / 'base_sqlite3'}")


def corpus_functions(n: int, src: str, masked: str) -> list[str]:
    """开发集 bug 的补丁改过的引擎函数里，按出现次数排前 n、且在合并源码里有定义的。"""
    import csv
    import collections
    w: collections.Counter = collections.Counter()
    with open(REPO_ROOT / "phase1" / "results" / "bug_functions.csv", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            if r["split"] == "dev" and r["function"].startswith("src/"):
                w[r["function"].split(":")[-1]] += 1
    out = []
    for name, _ in sorted(w.items(), key=lambda kv: (-kv[1], kv[0])):
        if function_span(src, masked, name) is not None:
            out.append(name)
        if len(out) >= n:
            break
    return out


def used_sites(set_name: str) -> set[tuple[int, int, str]]:
    path = RESULT_ROOT / set_name / "mutants.json"
    if not path.exists():
        return set()
    return {(m["start"], m["end"], m["new"]) for m in json.loads(path.read_text(encoding="utf-8"))["mutants"]}


def stage_generate(args) -> None:
    src = (WORK / "sqlite3.c").read_text(encoding="utf-8", errors="surrogateescape")
    masked = mask(src)
    mutants, summary = [], {}
    if args.from_corpus:
        args.functions = corpus_functions(args.from_corpus, src, masked)
    taken = used_sites(args.exclude_set) if args.exclude_set else set()
    for fn in args.functions:
        span = function_span(src, masked, fn)
        if span is None:
            summary[fn] = {"error": "没找到定义"}
            continue
        sites = [x for x in find_sites(src, masked, span[0], span[1], fn) if (x.start, x.end, x.new) not in taken]
        chosen = sample_sites(sites, args.per_function, f"{SEED}/{fn}")
        summary[fn] = {"lines": src.count("\n", span[0], span[1]), "sites": len(sites), "sampled": len(chosen),
                       "by_op": {op: sum(s.op == op for s in sites) for op in sorted({s.op for s in sites})}}
        for i, s in enumerate(chosen):
            mutants.append({"id": f"{fn}#{i:03d}", "function": fn, "op": s.op, "line": s.line,
                            "start": s.start, "end": s.end, "new": s.new,
                            "old": src[s.start:s.end][:80], "context": src[src.rfind(chr(10), 0, s.start) + 1:
                                                                          src.find(chr(10), s.end)].strip()[:160]})
    RESULT_DIR.mkdir(parents=True, exist_ok=True)
    (RESULT_DIR / "mutants.json").write_text(json.dumps({"summary": summary, "mutants": mutants}, ensure_ascii=False,
                                                       indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    print(f"共 {len(mutants)} 个变异体 → {RESULT_DIR / 'mutants.json'}")


def build_one(m: dict) -> dict:
    d = WORK / "m" / SET / re.sub(r"\W", "_", m["id"])      # 不同来源的编号可能重叠，所以按来源分目录
    d.mkdir(parents=True, exist_ok=True)
    src = (WORK / "sqlite3.c").read_bytes().decode("utf-8", "surrogateescape")
    (d / "sqlite3.c").write_bytes(apply_site(src, Site(m["op"], m["start"], m["end"], m["new"], 0)
                                              ).encode("utf-8", "surrogateescape"))
    for h in ("sqlite3.h", "sqlite3ext.h"):
        (d / h).write_bytes((WORK / h).read_bytes())
    r = sh(["gcc", *CFLAGS, "-I", str(d), "-c", str(d / "sqlite3.c"), "-o", str(d / "m.o")], cwd=d)
    (d / "sqlite3.c").unlink()
    if r.returncode:
        return {"id": m["id"], "build": "compile_error", "error": r.stderr[-300:]}
    base_hash = hashlib.sha1((WORK / "base.o").read_bytes()).hexdigest()
    if hashlib.sha1((d / "m.o").read_bytes()).hexdigest() == base_hash:
        return {"id": m["id"], "build": "same_object"}
    r = sh(["gcc", str(WORK / "shell.o"), str(d / "m.o"), "-lm", "-o", str(d / "sqlite3")])
    (d / "m.o").unlink(missing_ok=True)
    if r.returncode:
        return {"id": m["id"], "build": "link_error", "error": r.stderr[-300:]}
    return {"id": m["id"], "build": "ok", "binary": str(d / "sqlite3")}


def stage_build(args) -> None:
    data = json.loads((RESULT_DIR / "mutants.json").read_text(encoding="utf-8"))
    todo = data["mutants"]
    old = {}
    if args.only_observable:            # 只重编跑过 run 且可观察的；其余保留旧记录
        runs = {r["id"] for r in json.loads((RESULT_DIR / "runs.json").read_text(encoding="utf-8"))["results"] if r["diverge"]}
        old = {b["id"]: b for b in json.loads((RESULT_DIR / "builds.json").read_text(encoding="utf-8"))}
        todo = [m for m in todo if m["id"] in runs]
    t0 = time.monotonic()
    with cf.ThreadPoolExecutor(args.jobs) as ex:
        res = list(ex.map(build_one, todo))
    merged = {**old, **{r["id"]: r for r in res}}
    res = [merged[m["id"]] for m in data["mutants"] if m["id"] in merged]
    (RESULT_DIR / "builds.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    from collections import Counter
    print(Counter(r["build"] for r in res), f"{time.monotonic() - t0:.0f} 秒")


# ---------------------------------------------------------------- 阶段：run

def render(q) -> str:
    return f"SELECT {q.cols} FROM {q.from_}" + (f" WHERE {q.p}" if q.p is not None else "")


def prepare_targets(n_targets: int) -> list[dict]:
    from phase2 import generalize
    from phase2.query_parts import split_query
    from phase2.query_pool import build_pool
    from phase2.rescore import relations_of
    base = str(WORK / "base_sqlite3")
    tgts, _ = generalize.targets()
    rng = random.Random(SEED)
    rng.shuffle(tgts)
    out = []
    for t in tgts:
        if len(out) >= n_targets:
            break
        setup = t["setup"]
        rel = relations_of(base, setup)
        if not rel:
            continue
        pool = build_pool(split_query(t["query"]), setup, rel, f"{SEED}/{t['id']}")
        out.append({"id": t["id"], "setup": setup, "queries": list(dict.fromkeys(render(q) for q in pool))})
    return out


def outputs(binary: str, target: dict, timeout: float = RUN_TIMEOUT):
    """返回 (状态, 每条查询的结果多重集或 None)。状态：ok | crash | hang。"""
    from tools import canon
    from tools.run_sql import run_sql
    setup, qs = target["setup"], target["queries"]
    r = run_sql(binary, [*setup, *qs], timeout=timeout)
    if r.timed_out:
        return "hang", None
    if r.returncode is None or r.returncode < 0:
        return "crash", None
    res = []
    for i in range(len(setup), len(setup) + len(qs)):
        res.append(None if r.errors[i] or i >= len(r.per_statement)
                   else tuple(sorted(canon.rows(r.per_statement[i]))))
    return "ok", res


def judge_mutant(args: tuple[dict, str, list[dict], dict]) -> dict:
    m, binary, targets, baseline = args
    diverge, error_diff, bad = {}, 0, []
    for t in targets:
        status, got = outputs(binary, t)
        if status != "ok":
            bad.append({"target": t["id"], "status": status})
            if len(bad) >= MAX_BAD_TARGETS:
                break
            continue
        want = baseline[t["id"]]
        idx = [i for i, (a, b) in enumerate(zip(want, got)) if a is not None and b is not None and a != b]
        if idx:
            diverge[t["id"]] = idx
        error_diff += sum((a is None) != (b is None) for a, b in zip(want, got))
    return {"id": m["id"], "diverge": diverge, "error_diff": error_diff, "bad": bad}


def stage_run(args) -> None:
    data = json.loads((RESULT_DIR / "mutants.json").read_text(encoding="utf-8"))
    builds = {b["id"]: b for b in json.loads((RESULT_DIR / "builds.json").read_text(encoding="utf-8"))}
    targets = prepare_targets(args.targets)
    base = str(WORK / "base_sqlite3")
    baseline, flaky = {}, []
    for t in targets:
        s1, o1 = outputs(base, t)
        s2, o2 = outputs(base, t)
        if s1 != "ok" or s2 != "ok" or o1 != o2:
            flaky.append(t["id"])
        baseline[t["id"]] = o1
    targets = [t for t in targets if t["id"] not in flaky]
    n_queries = sum(len(t["queries"]) for t in targets)
    print(f"目标库 {len(targets)} 个（基线不稳定或失败而丢弃 {len(flaky)} 个），查询共 {n_queries} 条")
    jobs = [(m, builds[m["id"]]["binary"], targets, baseline) for m in data["mutants"]
            if builds[m["id"]]["build"] == "ok"]
    t0 = time.monotonic()
    with cf.ThreadPoolExecutor(args.jobs) as ex:
        res = list(ex.map(judge_mutant, jobs))
    (RESULT_DIR / "runs.json").write_text(json.dumps({"targets": len(targets), "queries": n_queries,
                                                      "flaky_dropped": flaky, "results": res},
                                                     ensure_ascii=False), encoding="utf-8")
    print(f"{len(res)} 个变异体跑完，{time.monotonic() - t0:.0f} 秒")
    if args.prune:                      # 看不出差异的变异体不会再用到，删掉二进制省磁盘
        import shutil
        gone = 0
        for r in res:
            if not r["diverge"]:
                shutil.rmtree(Path(builds[r["id"]]["binary"]).parent, ignore_errors=True)
                gone += 1
        print(f"删掉 {gone} 个不可观察变异体的二进制")


# ---------------------------------------------------------------- 阶段：gap（现有 oracle 能不能抓到）

def caught_names(pairs: list[tuple[str, str, str]], base: dict, got: dict) -> set[str]:
    """pairs 是 (oracle 名, lhs, rhs)；返回基线上两边相等、变异体上两边都不报错且不等的 oracle 名。
    结果为 None 表示那条查询报错、超时或崩溃，这一对不算。"""
    out = set()
    for name, a, b in pairs:
        ba, bb, ma, mb = base.get(a), base.get(b), got.get(a), got.get(b)
        if None not in (ba, bb, ma, mb) and ba == bb and ma != mb:
            out.add(name)
    return out


@functools.lru_cache(maxsize=None)
def _gap_context(tid: str) -> dict:
    """一个库上六个现有 oracle 的全部改写对和它们在基线上的结果（每个进程算一次）。"""
    from phase2 import oracle as oracle_mod
    from phase2.generalize import targets as gen_targets
    from phase2.query_parts import split_query
    from phase2.query_pool import build_pool
    from phase2.rescore import NOWHERE, relations_of, run_queries
    base = str(WORK / "base_sqlite3")
    t = next(x for x in gen_targets()[0] if x["id"] == tid)
    oracles = oracle_mod.load_oracles() + oracle_mod.load_oracles(NOWHERE)
    pool = build_pool(split_query(t["query"]), t["setup"], relations_of(base, t["setup"]), f"{SEED}/{tid}")
    pairs = [(o.name, a, b) for o in oracles for q in pool for a, b in oracle_mod.instantiate(o, q.slots())]
    texts = list(dict.fromkeys(s for _, a, b in pairs for s in (a, b)))
    return {"setup": t["setup"], "pairs": pairs, "texts": texts, "base": run_queries(base, t["setup"], texts)}


def gap_one(job: tuple[str, str, list[str]]) -> tuple[str, list[str]]:
    from phase2.rescore import run_queries
    mid, binary, tids = job
    caught: set[str] = set()
    for tid in tids:
        ctx = _gap_context(tid)
        caught |= caught_names(ctx["pairs"], ctx["base"], run_queries(binary, ctx["setup"], ctx["texts"]))
    return mid, sorted(caught)


def stage_gap(args) -> None:
    """对可观察的变异体：TLP/NoREC/EET 加三个不需要 WHERE 的基线，在同一批查询上能否抓到。

    执行器用 rescore.run_queries（每 400 条一批，崩溃或超时就对半拆开，直到定位到出问题的那一条），
    只把出问题的查询记为无结果。2026-12-13 之前是整库一个进程，变异体在任一查询上崩溃就丢掉整个库，
    会少算现有 oracle 的抓到（见 reports/divergence_step0.md 事后分析）。"""
    runs = json.loads((RESULT_DIR / "runs.json").read_text(encoding="utf-8"))
    builds = {b["id"]: b for b in json.loads((RESULT_DIR / "builds.json").read_text(encoding="utf-8"))}
    jobs = [(r["id"], builds[r["id"]]["binary"], sorted(r["diverge"])) for r in runs["results"] if r["diverge"]]
    t0 = time.monotonic()
    with cf.ProcessPoolExecutor(args.jobs) as ex:
        out = dict(ex.map(gap_one, jobs))
    out = {mid: out[mid] for mid, _, _ in jobs}
    (RESULT_DIR / "gap.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(out)} 个可观察的变异体；现有 oracle 一个都没抓到的 "
          f"{sum(not v for v in out.values())} 个；{time.monotonic() - t0:.0f} 秒")


# ---------------------------------------------------------------- 阶段：report

def stage_report(args) -> None:
    from collections import Counter, defaultdict
    data = json.loads((RESULT_DIR / "mutants.json").read_text(encoding="utf-8"))
    builds = {b["id"]: b for b in json.loads((RESULT_DIR / "builds.json").read_text(encoding="utf-8"))}
    runs = json.loads((RESULT_DIR / "runs.json").read_text(encoding="utf-8"))
    res = {r["id"]: r for r in runs["results"]}
    gap_path = RESULT_DIR / "gap.json"
    gap = json.loads(gap_path.read_text(encoding="utf-8")) if gap_path.exists() else None
    mut = {m["id"]: m for m in data["mutants"]}

    def klass(mid: str) -> str:
        b = builds[mid]["build"]
        if b != "ok":
            return {"compile_error": "编译失败", "link_error": "编译失败", "same_object": "无代码变化"}[b]
        r = res[mid]
        if r["diverge"]:
            return "可观察（结果不同）"
        if len(r["bad"]) >= 1 and not r["diverge"]:
            return "崩溃或挂起"
        if r["error_diff"]:
            return "只改变报错"
        return "没有查询看得出差异"

    order = ["编译失败", "无代码变化", "崩溃或挂起", "只改变报错", "没有查询看得出差异", "可观察（结果不同）"]
    lines = ["# 变异体探针", "",
             "重算：`mingw32-make mutant-probe`（容器内约几分钟，不调用模型）。本文件由 `phase2/mutant_probe.py report` 生成。",
             "", f"基线：SQLite `{(WORK / 'REV').read_text().strip()[:12]}`（合并源码，-O0）。"
             f"目标库 {runs['targets']} 个（取自开发集 bug 的建库语句），查询共 {runs['queries']} 条（原查询、同 FROM 变体、随机查询）。",
             "「可观察」= 至少一条查询在基线和变异体上都不报错且结果多重集不同。", ""]
    by_fn = defaultdict(Counter)
    for mid, m in mut.items():
        by_fn[m["function"]][klass(mid)] += 1
    tot = Counter(klass(mid) for mid in mut)
    lines += ["## 产出率", "", "| 函数 | 变异体 | " + " | ".join(order) + " |", "| --- | --- | " + " | ".join("---" for _ in order) + " |"]
    for fn in sorted(by_fn):
        c = by_fn.get(fn)
        if c:
            lines.append(f"| `{fn}` | {sum(c.values())} | " + " | ".join(str(c[k]) for k in order) + " |")
    lines.append(f"| 合计 | {len(mut)} | " + " | ".join(str(tot[k]) for k in order) + " |")
    obs = [mid for mid in mut if klass(mid) == "可观察（结果不同）"]
    valid = [mid for mid in mut if builds[mid]["build"] == "ok"]
    lines += ["", f"- 能编译且代码确实变了的 {len(valid)} 个；其中可观察 {len(obs)} 个（{len(obs) / max(1, len(valid)):.0%}），"
              f"占全部变异体的 {len(obs) / max(1, len(mut)):.0%}。"]
    sigs = Counter(json.dumps(sorted((t, tuple(i)) for t, i in res[mid]["diverge"].items())) for mid in obs)
    lines.append(f"- 可观察变异体里，行为签名（在哪些库的哪些查询上不同）互不相同的有 {len(sigs)} 种。")
    lines += ["", "## 按变异类型", "", "| 类型 | 变异体 | 不同的改动位置 | 可编译且有变化 | 可观察 | 其中现有 oracle 抓不到 |",
              "| --- | --- | --- | --- | --- | --- |"]
    by_op = defaultdict(lambda: [0, set(), 0, 0, 0])
    for mid, m in mut.items():
        row = by_op[m["op"]]
        row[0] += 1
        row[1].add((m["start"], m["end"]))
        row[2] += builds[mid]["build"] == "ok"
        row[3] += mid in obs
        row[4] += mid in obs and gap is not None and not gap.get(mid)
    for op, (a, locs, b, c, d) in sorted(by_op.items()):
        lines.append(f"| {op} | {a} | {len(locs)} | {b} | {c} | {d if gap is not None else '-'} |")
    lines += ["", "## 可观察变异体的暴露程度", "",
              "| 变异体 | 位置 | 改动 | 暴露它的库数 | 不同的查询条数 |" + (" 现有 oracle 抓到 |" if gap is not None else ""),
              "| --- | --- | --- | --- | --- |" + (" --- |" if gap is not None else "")]
    for mid in sorted(obs, key=lambda x: -len(res[x]["diverge"]))[:40]:
        r, m = res[mid], mut[mid]
        old, new = (re.sub(r"\s+", " ", x).strip()[:40].replace("|", "\\|") for x in (m["old"], m["new"]))
        row = (f"| `{mid}` | 第 {m['line']} 行 | `{old}` → `{new}` | {len(r['diverge'])} | "
               f"{sum(len(v) for v in r['diverge'].values())} |")
        if gap is not None:
            row += " " + (", ".join(gap.get(mid, [])) or "无") + " |"
        lines.append(row)
    if len(obs) > 40:
        lines.append(f"（只列暴露最广的 40 个，共 {len(obs)} 个）")
    if gap is not None:
        miss = sum(not gap.get(mid) for mid in obs)
        lines += ["", f"现有 oracle（TLP、NoREC、EET、SubqueryBarrier、DistinctUnion、CountWrap）在同一批查询上"
                  f"**抓不到**的可观察变异体：{miss}/{len(obs)}。"]
    lines += ["", "## 局限", "",
              "- 机械变异：在 C 源码上做替换（比较符、逻辑运算、整数常量、`if` 取反），不是真实 bug 的分布。模型变异见 `mutant_llm.py`。",
              "- 「没有查询看得出差异」既包含等价变异体，也包含现有简单查询池触及不到的路径（没有聚合、分组、窗口函数、复合查询）。",
              "- 查询建在开发集 bug 的数据库上，不是随机生成的库。",
              "- 编译用 -O0，和发布构建的优化级别不同；基线用同样的选项，所以比较是自洽的。",
              "- 每个函数最多抽样 60 个位置，按变异类型分层，种子固定。", ""]
    REPORT.write_text("\n".join(lines), encoding="utf-8")
    print(f"报告 → {REPORT}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--set", default="mech", help="变异体来源目录名（默认 mech；模型生成的是 llm）")
    sub = ap.add_subparsers(dest="stage", required=True)
    p = sub.add_parser("prepare", help="生成合并源码并编出基线")
    p.add_argument("--rev", default="HEAD")
    p = sub.add_parser("generate", help="找变异位置并抽样")
    p.add_argument("--functions", nargs="+", default=FUNCTIONS)
    p.add_argument("--per-function", type=int, default=PER_FUNCTION)
    p.add_argument("--from-corpus", type=int, default=0, help="改用开发集 bug 补丁改过最多的前 N 个引擎函数")
    p.add_argument("--exclude-set", default="", help="不重复这个来源里已有的变异位置（如 mech）")
    p = sub.add_parser("build", help="编译变异体")
    p.add_argument("--jobs", type=int, default=os.cpu_count() or 4)
    p.add_argument("--only-observable", action="store_true", help="只重编 runs.json 里可观察的")
    p = sub.add_parser("run", help="跑查询、比较输出")
    p.add_argument("--targets", type=int, default=104, help="用几个目标库")
    p.add_argument("--prune", action="store_true", help="跑完后删掉不可观察变异体的二进制")
    p.add_argument("--jobs", type=int, default=os.cpu_count() or 4)
    p = sub.add_parser("gap", help="现有 oracle 能不能抓到可观察的变异体")
    p.add_argument("--jobs", type=int, default=os.cpu_count() or 4)
    sub.add_parser("report", help="写报告")
    args = ap.parse_args(argv)
    use_set(args.set)
    {"prepare": stage_prepare, "generate": stage_generate, "build": stage_build, "run": stage_run,
     "gap": stage_gap, "report": stage_report}[args.stage](args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
