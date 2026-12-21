"""分歧信号第 0 步：改写式 oracle 抓到变异体，是否要求改写的两边在变异位置上执行不对称？
现有 oracle 抓不到的变异体，是否因为两边在那里执行得一模一样？

判定方法跑之前定在 logs/decisions.md（2026-12-13「分歧信号第 0 步」）。不调用模型，不碰留出集。都在容器里跑：

    build    用基线合并源码（builds/_mutprobe/sqlite3.c，SQLite 693d3460）编一个插桩版 sqlite3
             （gcc -O0 -g -fsanitize-coverage=trace-pc，运行时见 phase2/divcov_rt.c），
             把每个变异体改动跨过的源码行按 DWARF 行表对应到基本块，写 builds/_divcov/
    run      逐库：改写对在基线上是否成立、在每个变异体上是否被抓到；每条查询在变异位置上执行了几次
             （正序、倒序各一遍）；建库阶段执行了几次。每库一个文件，写 builds/_divcov/db/，可中断续跑
    report   汇总两项检验，写 phase2/results/divergence/summary.json 和 reports/divergence_step0.md
    check-gap  事后核查（看到结果后加）：标签漏掉的抓到，用旧 gap 方法重跑是否崩溃；写 phase2/results/divergence/gap_check.json。
             只在 gap 阶段修正前（提交 526b111）的标签上有意义，不在 make 流程里

分级（每个在基线上成立的、去重后的改写对 × 变异体）：
    N  两边都没执行变异位置          S  两边都执行，各基本块计数完全相同
    C  两边都执行，计数不同          P  只有一边执行
不对称 = P 或 C。

    python phase2/divergence.py build
    python phase2/divergence.py run --jobs 14 [--only sqlite-0042 ...] [--limit 3]
    python phase2/divergence.py report
"""
from __future__ import annotations

import argparse
import collections
import functools
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from bisect import bisect_left, bisect_right
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

WORK = REPO_ROOT / "builds" / "_divcov"
DB_DIR = WORK / "db"
BINARY = WORK / "cov_sqlite3"
SITES_TXT = WORK / "sites.txt"
SITES_JSON = WORK / "sites.json"
RT_SRC = REPO_ROOT / "phase2" / "divcov_rt.c"
RESULT = REPO_ROOT / "phase2" / "results" / "divergence" / "summary.json"
REPORT = REPO_ROOT / "reports" / "divergence_step0.md"
MARK = "SELECT cov_mark();"
COV_CHUNK = 300
COV_TIMEOUT = 120.0
TIERS = ("N", "S", "C", "P")
ASYM = frozenset({"P", "C"})
NECESSITY_MIN_FRAC, NECESSITY_MIN_PAIRS, NECESSITY_MIN_MUTANTS = 0.90, 30, 10
GAP_MIN_FRAC = 0.50
BASELINE_PREFIX = "baseline/"


# ---------------------------------------------------------------- 二进制 → 基本块 → 源码行

_FN = re.compile(r"^([0-9a-f]+) <([^>]+)>:$")
_INSN = re.compile(r"^\s*([0-9a-f]+):\s+(\S.*)$")
_ROW = re.compile(r"^(\S+)\s+(\d+|-)\s+(0x[0-9a-f]+)\b")


def parse_trace_calls(lines) -> tuple[list[tuple[int, int]], list[int]]:
    """objdump -d 的输出 → ([(调用地址, 返回地址)], [函数起点])。返回地址 = 调用后面那条指令的地址。"""
    calls, funcs, pending = [], [], None
    for line in lines:
        m = _FN.match(line)
        if m:
            funcs.append(int(m.group(1), 16))
            continue
        m = _INSN.match(line)
        if not m:
            continue
        addr = int(m.group(1), 16)
        if pending is not None:
            calls.append((pending, addr))
            pending = None
        if m.group(2).startswith("call") and "<__sanitizer_cov_trace_pc>" in m.group(2):
            pending = addr
    return calls, funcs


def make_blocks(calls: list[tuple[int, int]], funcs: list[int]) -> list[tuple[int, int, int]]:
    """每个计数调用开始一个基本块，到同一函数里下一个调用（或函数结尾）为止；
    函数开头到第一个调用之间的序言归第一个块。返回按起点排序的 (起, 止, 返回地址)。"""
    fstarts = sorted(set(funcs))
    calls = sorted(calls)
    out = []
    for i, (c, ret) in enumerate(calls):
        k = bisect_right(fstarts, c) - 1
        fstart = fstarts[k] if k >= 0 else c
        fend = fstarts[k + 1] if k + 1 < len(fstarts) else 1 << 64
        start = fstart if i == 0 or calls[i - 1][0] < fstart else c
        end = calls[i + 1][0] if i + 1 < len(calls) and calls[i + 1][0] < fend else fend
        out.append((start, end, ret))
    return out


def parse_line_table(lines, suffix: str = "sqlite3.c") -> list[tuple[int, int | None]]:
    """objdump --dwarf=decodedline 的输出 → [(地址, 行号)]；序列结束或别的文件的行记为 None。"""
    rows = []
    for line in lines:
        m = _ROW.match(line)
        if not m:
            continue
        ln = None if m.group(2) == "-" or not m.group(1).endswith(suffix) else int(m.group(2))
        rows.append((int(m.group(3), 16), ln))
    return rows


def line_ranges(rows: list[tuple[int, int | None]]) -> list[tuple[int, int, int]]:
    """相邻两行之间的地址区间归前一行；长度为 0 的行至少占它起点上的那条指令。返回 (起, 止, 行号)。"""
    out = []
    for (a, ln), nxt in zip(rows, rows[1:] + [(None, None)]):
        if ln is None:
            continue
        b = nxt[0] if nxt[0] is not None and nxt[0] > a else a + 1
        out.append((a, b, ln))
    return out


def line_blocks(ranges: list[tuple[int, int, int]], blocks: list[tuple[int, int, int]],
                wanted: set[int]) -> dict[int, set[int]]:
    """源码行 → 与它的指令有交集的基本块（用返回地址表示）。只算 wanted 里的行。"""
    starts = [b[0] for b in blocks]
    out: dict[int, set[int]] = collections.defaultdict(set)
    for a, b, ln in ranges:
        if ln not in wanted:
            continue
        i = max(0, bisect_right(starts, a) - 1)
        while i < len(blocks) and blocks[i][0] < b:
            if blocks[i][1] > a:
                out[ln].add(blocks[i][2])
            i += 1
    return out


def newline_offsets(src: str) -> list[int]:
    return [m.start() for m in re.finditer("\n", src)]


def site_lines(nl: list[int], start: int, end: int) -> list[int]:
    """源码偏移 [start, end) 跨过的行号（从 1 起）。nl 是全部换行符的偏移。"""
    first = bisect_left(nl, start) + 1
    last = bisect_left(nl, max(start, end - 1)) + 1
    return list(range(first, last + 1))


# ---------------------------------------------------------------- 分级与段

def classify(va: tuple[int, ...], vb: tuple[int, ...]) -> str:
    """两边在变异位置各基本块上的执行次数 → N / S / C / P。"""
    ra, rb = any(va), any(vb)
    if not ra and not rb:
        return "N"
    if ra != rb:
        return "P"
    return "S" if va == vb else "C"


def parse_segments(text: str) -> list[dict[int, int]]:
    """运行时写的 "S 段号 槽位:次数 ..." → 每段 {槽位: 次数}。"""
    segs = []
    for line in text.splitlines():
        if line.startswith("S "):
            segs.append({int(a): int(b) for a, b in (x.split(":") for x in line.split()[2:])})
    return segs


def subtract(seg: dict[int, int], overhead: dict[int, int]) -> tuple[dict[int, int], int]:
    """扣掉打点自身的固定开销。返回 (差, 出现负数的槽位数)；负数按 0 计。"""
    out, neg = {}, 0
    for s in set(seg) | set(overhead):
        d = seg.get(s, 0) - overhead.get(s, 0)
        if d < 0:
            neg += 1
        elif d:
            out[s] = d
    return out, neg


# ---------------------------------------------------------------- build

def load_mutant_records() -> list[dict]:
    """任务卡变异体考题里的 378 个可观察变异体，加上它们在合并源码里的偏移。"""
    from phase2 import card_mutant_score as cms
    from phase2 import mutant_probe as mp
    pos = {}
    for name, pre in (("mech", ""), ("mech2", "mech2:"), ("llm", "")):
        for m in json.loads((mp.RESULT_ROOT / name / "mutants.json").read_text(encoding="utf-8"))["mutants"]:
            pos[pre + m["id"]] = m
    out = []
    for m in cms.load_mutants():
        p = pos[m["id"]]
        out.append({**m, "start": int(p["start"]), "end": int(p["end"]), "line": int(p["line"]), "old": p["old"],
                    "op": p.get("op", "")})
    return out


def mutation_class(source: str, op: str, line_text: str) -> str:
    """事后分析用的变异类别。续行（以 && 或 || 开头的行）上的变异，短路跳转的指令可能记在上一行。"""
    if source.startswith("llm"):
        return "模型改写"
    if line_text.lstrip().startswith(("&&", "||")):
        return "机械：续行上的 &&/||"
    if op == "negate-if":
        return "机械：整个 if 条件取反"
    return "机械：其他（比较符、常量、单行内的逻辑运算）"


def sh(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode:
        sys.exit(f"{' '.join(cmd)} 失败:\n{r.stderr[-2000:]}")
    return r


def stage_build(args) -> None:
    from phase2 import mutant_probe as mp
    WORK.mkdir(parents=True, exist_ok=True)
    src_path = mp.WORK / "sqlite3.c"
    sh(["gcc", *mp.CFLAGS, "-g", "-fsanitize-coverage=trace-pc", "-DSQLITE_EXTRA_INIT=cov_extra_init",
        "-c", str(src_path), "-o", str(WORK / "cov.o")], cwd=mp.WORK)
    sh(["gcc", "-O0", "-I", str(mp.WORK), "-c", str(RT_SRC), "-o", str(WORK / "rt.o")])
    sh(["gcc", "-no-pie", str(mp.WORK / "shell.o"), str(WORK / "cov.o"), str(WORK / "rt.o"), "-lm", "-o", str(BINARY)])
    calls, funcs = parse_trace_calls(sh(["objdump", "-d", "--no-show-raw-insn", str(BINARY)]).stdout.splitlines())
    blocks = make_blocks(calls, funcs)
    ranges = line_ranges(parse_line_table(sh(["objdump", "--dwarf=decodedline", str(BINARY)]).stdout.splitlines()))
    src = src_path.read_bytes().decode("utf-8", "surrogateescape")
    nl = newline_offsets(src)
    muts = load_mutant_records()
    lines_of = {}
    for m in muts:
        lines_of[m["id"]] = site_lines(nl, m["start"], m["end"])
        if lines_of[m["id"]][0] != m["line"]:
            sys.exit(f"{m['id']}：偏移算出的行号 {lines_of[m['id']][0]} 与记录的 {m['line']} 不符")
        if not src[m["start"]:m["end"]].startswith(m["old"][:40]):
            sys.exit(f"{m['id']}：源码在记录的偏移处不是原文")
    lb = line_blocks(ranges, blocks, {ln for v in lines_of.values() for ln in v})
    slots = sorted({a for ls in lines_of.values() for ln in ls for a in lb.get(ln, ())})
    slot_id = {a: i + 1 for i, a in enumerate(slots)}
    sites = {mid: {"lines": ls, "slots": sorted({slot_id[a] for ln in ls for a in lb.get(ln, ())})}
             for mid, ls in lines_of.items()}
    SITES_TXT.write_text("".join(f"{a:x}\n" for a in slots))
    rev = (mp.WORK / "REV").read_text().strip()
    unmapped = sorted(mid for mid, s in sites.items() if not s["slots"])
    SITES_JSON.write_text(json.dumps({"rev": rev, "blocks_total": len(blocks), "slots": [f"{a:x}" for a in slots],
                                      "mutants": sites, "unmapped": unmapped}, indent=1), encoding="utf-8")
    print(f"插桩版 {BINARY}（SQLite {rev[:12]}）：基本块 {len(blocks)} 个；"
          f"变异体 {len(sites)} 个，对应到基本块的 {len(sites) - len(unmapped)} 个，计数槽位 {len(slots)} 个")


# ---------------------------------------------------------------- run

def run_cov(stmts: list[str], timeout: float):
    """在插桩版上跑一串语句，返回 (RunResult, 各段计数)。"""
    from tools.run_sql import run_sql
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "cov.txt")
        old = {k: os.environ.get(k) for k in ("COV_SITES", "COV_OUT")}
        os.environ["COV_SITES"], os.environ["COV_OUT"] = str(SITES_TXT), out
        try:
            r = run_sql(str(BINARY), stmts, timeout=timeout)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        segs = parse_segments(Path(out).read_text()) if os.path.exists(out) else []
    return r, segs


def coverage(texts: list[str], setup: list[str], expect: dict) -> tuple[dict[str, dict[int, int]], collections.Counter]:
    """每条查询自己的计数：语句之间插 cov_mark()，开头三个、结尾一个空段用来量打点开销。"""
    from tools import canon
    out: dict[str, dict[int, int]] = {}
    checks: collections.Counter = collections.Counter()

    def go(block: list[str], timeout: float) -> None:
        stmts = [*setup, MARK, MARK, MARK]
        for t in block:
            stmts += [t, MARK]
        stmts.append(MARK)
        r, segs = run_cov(stmts, timeout)
        if r.timed_out or r.returncode is None or r.returncode < 0 or len(segs) != len(block) + 5:
            if len(block) == 1:
                checks["text_failed"] += 1
                return
            half = len(block) // 2
            go(block[:half], timeout)
            go(block[half:], timeout)
            return
        e1, e2, e3 = segs[1], segs[2], segs[-2]
        checks["chunks"] += 1
        checks["overhead_mismatch_chunks"] += not (e1 == e2 == e3)
        for i, t in enumerate(block):
            v, neg = subtract(segs[3 + i], e1)
            checks["negative_slots"] += neg
            out[t] = v
            k = len(setup) + 3 + 2 * i
            got = None if r.errors[k] else tuple(sorted(canon.rows(r.per_statement[k])))
            checks["result_mismatch"] += got != expect.get(t)

    for start in range(0, len(texts), COV_CHUNK):
        go(texts[start:start + COV_CHUNK], COV_TIMEOUT)
    return out, checks


def setup_slots(setup: list[str]) -> set[int]:
    """建库阶段执行过的槽位 = 只跑建库语句的整段计数 − 什么都不跑的整段计数。"""
    _, with_setup = run_cov(list(setup), COV_TIMEOUT)
    _, empty = run_cov([], COV_TIMEOUT)
    a, b = (with_setup[-1] if with_setup else {}), (empty[-1] if empty else {})
    return {s for s, c in a.items() if c > b.get(s, 0)}


@functools.lru_cache(maxsize=1)
def _targets() -> dict[str, dict]:
    from phase2 import generalize
    return {t["id"]: t for t in generalize.targets()[0]}


def process_db(job: tuple[str, list[dict], list[tuple[str, object]]]) -> dict:
    from phase2 import mutant_probe as mp
    from phase2 import oracle as oracle_mod
    from phase2.query_parts import split_query
    from phase2.query_pool import build_pool
    from phase2.rescore import relations_of, run_queries
    tid, muts, oracles = job
    t0 = time.monotonic()
    tgt = _targets()[tid]
    base = str(mp.WORK / "base_sqlite3")
    setup = tgt["setup"]
    pool = build_pool(split_query(tgt["query"]), setup, relations_of(base, setup), f"{mp.SEED}/{tid}")
    pairs = {k: list(dict.fromkeys(p for q in pool for p in oracle_mod.instantiate(o, q.slots()))) for k, o in oracles}
    texts = list(dict.fromkeys(s for ps in pairs.values() for p in ps for s in p))
    on_base = run_queries(base, setup, texts)
    owners: dict[tuple[str, str], set[str]] = collections.defaultdict(set)
    for k, ps in pairs.items():
        for a, b in ps:
            if on_base[a] is not None and on_base[b] is not None and on_base[a] == on_base[b]:
                owners[tuple(sorted((a, b)))].add(k)
    need = list(dict.fromkeys(s for p in owners for s in p))
    fwd, c1 = coverage(need, setup, on_base)
    bwd, c2 = coverage(need[::-1], setup, on_base)
    in_setup = setup_slots(setup)
    uniq: collections.Counter = collections.Counter()      # (变异体, 级) → [对数, 有定义, 抓到]
    base_rows: collections.Counter = collections.Counter()
    excluded: collections.Counter = collections.Counter()
    killed_by, examples, setup_flag = set(), [], {}
    for m in muts:
        slots = m["slots"]
        setup_flag[m["id"]] = bool(in_setup & set(slots))
        got = run_queries(m["binary"], setup, need)

        def vec(t: str, cov: dict) -> tuple[int, ...] | None:
            return tuple(cov[t].get(s, 0) for s in slots) if t in cov else None

        shown = collections.Counter()
        for (a, b), keys in owners.items():
            va, vb = vec(a, fwd), vec(b, fwd)
            if va is None or vb is None or va != vec(a, bwd) or vb != vec(b, bwd):
                excluded[m["id"]] += 1
                continue
            tier = classify(va, vb)
            defined = got[a] is not None and got[b] is not None
            killed = defined and got[a] != got[b]
            for field, inc in (("n", 1), ("defined", defined), ("killed", killed)):
                uniq[(m["id"], tier, field)] += inc
                for k in keys:
                    if k.startswith(BASELINE_PREFIX):
                        base_rows[(k, m["id"], tier, field)] += inc
            if killed:
                killed_by.update((k, m["id"]) for k in keys)
                if tier in ("N", "S") and shown[tier] < 3:
                    shown[tier] += 1
                    examples.append({"db": tid, "mutant": m["id"], "tier": tier, "lhs": a, "rhs": b,
                                     "oracles": sorted(keys)[:5], "counts": [list(va), list(vb)]})
    checks = {f"fwd_{k}": v for k, v in c1.items()}
    checks.update({f"bwd_{k}": v for k, v in c2.items()})

    def rows(counter: collections.Counter, width: int) -> list[list]:
        keyset = sorted({k[:width] for k in counter})
        return [[*k, counter[(*k, "n")], counter[(*k, "defined")], counter[(*k, "killed")]] for k in keyset]

    return {"db": tid, "seconds": round(time.monotonic() - t0, 1), "texts": len(texts), "sound_texts": len(need),
            "unique_pairs": len(owners), "mutants": [m["id"] for m in muts], "setup_flag": setup_flag,
            "checks": checks, "excluded": dict(excluded), "uniq": rows(uniq, 2), "base": rows(base_rows, 3),
            "killed_by": sorted(map(list, killed_by)), "examples": examples}


def all_oracles() -> list[tuple[str, object]]:
    from phase2 import card_mutant_score as cms
    from phase2 import oracle as oracle_mod
    from phase2.rescore import NOWHERE
    out = [(BASELINE_PREFIX + o.name, o) for o in oracle_mod.load_oracles() + oracle_mod.load_oracles(NOWHERE)]
    out += [(c["key"], oracle_mod.Oracle(c["name"], tuple(tuple(p) for p in c["pairs"]))) for c in cms.load_candidates()]
    return out


def stage_run(args) -> None:
    sites = json.loads(SITES_JSON.read_text(encoding="utf-8"))["mutants"]
    muts = [{**m, "slots": sites[m["id"]]["slots"]} for m in load_mutant_records() if sites[m["id"]]["slots"]]
    oracles = all_oracles()
    by_db: dict[str, list[dict]] = collections.defaultdict(list)
    for m in muts:
        for tid in m["databases"]:
            by_db[tid].append(m)
    dbs = sorted(by_db)
    if args.only:
        dbs = [d for d in dbs if d in set(args.only)]
    if args.limit:
        dbs = dbs[:args.limit]
    DB_DIR.mkdir(parents=True, exist_ok=True)
    todo = [d for d in dbs if args.fresh or not (DB_DIR / f"{d}.json").exists()]
    print(f"变异体 {len(muts)} 个，oracle {len(oracles)} 个（现有 6 + 候选 {len(oracles) - 6}），"
          f"库 {len(dbs)} 个，待跑 {len(todo)} 个", flush=True)
    t0 = time.monotonic()
    with ProcessPoolExecutor(args.jobs) as ex:
        for i, res in enumerate(ex.map(process_db, [(d, by_db[d], oracles) for d in todo]), 1):
            (DB_DIR / f"{res['db']}.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
            print(f"{i}/{len(todo)} {res['db']}：{res['unique_pairs']} 个不同改写对，{len(res['mutants'])} 个变异体，"
                  f"{res['seconds']:.0f} 秒；累计 {time.monotonic() - t0:.0f} 秒", flush=True)


# ---------------------------------------------------------------- report

def tier_table(records: list[dict]) -> dict[str, list[int]]:
    """records：{tier, n, defined, killed} → 每级 [对数, 有定义, 抓到]。"""
    out = {t: [0, 0, 0] for t in TIERS}
    for r in records:
        row = out[r["tier"]]
        row[0] += r["n"]
        row[1] += r["defined"]
        row[2] += r["killed"]
    return out


def necessity(records: list[dict], asym: frozenset = ASYM) -> dict:
    """检验一：被抓到的改写对里，不对称的比例；同时数涉及几个变异体。"""
    killed = sum(r["killed"] for r in records)
    killed_asym = sum(r["killed"] for r in records if r["tier"] in asym)
    mutants = {r["mutant"] for r in records if r["killed"]}
    frac = killed_asym / killed if killed else None
    if killed < NECESSITY_MIN_PAIRS or len(mutants) < NECESSITY_MIN_MUTANTS:
        verdict = "不能判定"
    else:
        verdict = "满足" if frac >= NECESSITY_MIN_FRAC else "不满足"
    return {"killed_pairs": killed, "killed_asym": killed_asym, "frac": frac, "mutants": len(mutants), "verdict": verdict}


def gap_status(records: list[dict], asym: frozenset = ASYM) -> str:
    """一个变异体在现有 oracle 的全部成立改写对上：no_sound（一对都没有）| asym（有不对称的）| sym_only。"""
    if not any(r["n"] for r in records):
        return "no_sound"
    return "asym" if any(r["n"] for r in records if r["tier"] in asym) else "sym_only"


def gap_explained(status: dict[str, str]) -> dict:
    """检验二：现有 oracle 都抓不到的变异体里，两边在变异位置上从不不对称的比例（去掉 no_sound）。"""
    eligible = [s for s in status.values() if s != "no_sound"]
    sym = sum(s == "sym_only" for s in eligible)
    frac = sym / len(eligible) if eligible else None
    return {"eligible": len(eligible), "sym_only": sym, "no_sound": sum(s == "no_sound" for s in status.values()),
            "frac": frac, "verdict": ("满足" if frac is not None and frac >= GAP_MIN_FRAC else "不满足")}


def pct(x: float | None) -> str:
    return "—" if x is None else f"{x:.1%}"


def stage_report(args) -> None:
    from phase2 import card_mutant_score as cms
    sites = json.loads(SITES_JSON.read_text(encoding="utf-8"))
    muts = {m["id"]: m for m in load_mutant_records()}
    files = sorted(DB_DIR.glob("*.json"))
    dbs = [json.loads(p.read_text(encoding="utf-8")) for p in files]
    uniq, base, killed_by = [], [], set()
    checks: collections.Counter = collections.Counter()
    excluded = 0
    for d in dbs:
        for mid, tier, n, de, k in d["uniq"]:
            uniq.append({"db": d["db"], "mutant": mid, "tier": tier, "n": n, "defined": de, "killed": k,
                         "setup": d["setup_flag"][mid]})
        for key, mid, tier, n, de, k in d["base"]:
            base.append({"db": d["db"], "oracle": key, "mutant": mid, "tier": tier, "n": n, "defined": de, "killed": k})
        killed_by.update(map(tuple, d["killed_by"]))
        checks.update(d["checks"])
        excluded += sum(d["excluded"].values())
    mapped = [mid for mid in muts if sites["mutants"][mid]["slots"]]
    q_only = [r for r in uniq if not r["setup"]]
    t1 = necessity(q_only)
    t1_p = necessity(q_only, frozenset({"P"}))
    t1_all = necessity(uniq)
    missed = [mid for mid in mapped if not muts[mid]["existing"]]
    caught = [mid for mid in mapped if muts[mid]["existing"]]
    by_mut = collections.defaultdict(list)
    for r in base:
        by_mut[r["mutant"]].append(r)
    st = {mid: gap_status(by_mut[mid]) for mid in missed}
    st_p = {mid: gap_status(by_mut[mid], frozenset({"P"})) for mid in missed}
    st_caught = {mid: gap_status(by_mut[mid]) for mid in caught}
    t2, t2_p = gap_explained(st), gap_explained(st_p)
    # 一致性核对
    scores = json.loads(cms.RESULT.read_text(encoding="utf-8"))
    cand_keys, mapped_set = {c["key"] for c in scores["candidates"]}, set(mapped)
    old_c = {tuple(x) for x in scores["caught"] if x[1] in mapped_set}
    new_c = {(k, m) for k, m in killed_by if k in cand_keys}
    old_b = {(BASELINE_PREFIX + o, mid) for mid in mapped for o in muts[mid]["existing"]}
    new_b = {(k, m) for k, m in killed_by if k.startswith(BASELINE_PREFIX)}
    passed = t1["verdict"] == "满足" and t2["verdict"] == "满足"
    # 事后分析（看到结果后加，不改判定）
    from phase2 import mutant_probe as mp
    src_lines = (mp.WORK / "sqlite3.c").read_bytes().decode("utf-8", "surrogateescape").split("\n")
    klass = {mid: mutation_class(muts[mid]["source"], muts[mid]["op"], src_lines[muts[mid]["line"] - 1]) for mid in mapped}
    by_class: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    by_fn: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for r in q_only:
        if r["killed"]:
            by_class[klass[r["mutant"]]][r["tier"]] += r["killed"]
            by_fn[muts[r["mutant"]]["function"]][r["tier"]] += r["killed"]
    clean = [r for r in q_only if klass[r["mutant"]] != "机械：续行上的 &&/||"]
    posthoc = {"test1_without_continuation_lines": necessity(clean),
               "killed_by_class": {k: dict(v) for k, v in by_class.items()},
               "killed_by_function": {k: dict(v) for k, v in by_fn.items()}}
    summary = {"rev": sites["rev"], "databases": len(dbs), "mutants": len(muts), "mapped": len(mapped),
               "unmapped": sites["unmapped"], "test1": t1, "test1_p_only": t1_p, "test1_incl_setup": t1_all,
               "test2": t2, "test2_p_only": t2_p,
               "caught_mutants_status": collections.Counter(st_caught.values()),
               "tiers_query_only": tier_table(q_only), "tiers_setup": tier_table([r for r in uniq if r["setup"]]),
               "checks": dict(checks), "excluded_pairs": excluded,
               "consistency": {"candidates": [len(old_c), len(new_c), len(old_c - new_c), len(new_c - old_c)],
                               "baselines": [len(old_b), len(new_b), len(old_b - new_b), len(new_b - old_b)]},
               "passed": passed, "posthoc": posthoc}
    RESULT.parent.mkdir(parents=True, exist_ok=True)
    RESULT.write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    write_report(summary, uniq, base, muts, mapped, st, st_caught, dbs)
    print(f"检验一 {t1['verdict']}（{pct(t1['frac'])}），检验二 {t2['verdict']}（{pct(t2['frac'])}）→ {REPORT}")


def write_report(s: dict, uniq: list[dict], base: list[dict], muts: dict, mapped: list[str],
                 st: dict, st_caught: dict, dbs: list[dict]) -> None:
    t1, t2 = s["test1"], s["test2"]
    L = ["# 分歧信号第 0 步：抓到变异体是否要求两边执行不对称", "",
         "重算：`mingw32-make divergence`（不调用模型）。本文件由 `phase2/divergence.py report` 生成。"
         "判定方法跑之前定在 `logs/decisions.md`（2026-12-13「分歧信号第 0 步」）。", "",
         f"基线 SQLite `{s['rev'][:12]}`，合并源码用 gcc `-O0 -g -fsanitize-coverage=trace-pc` 插桩。"
         f"变异体 {s['mutants']} 个（任务卡变异体考题），对应到基本块的 {s['mapped']} 个；开发集库 {s['databases']} 个；"
         "oracle 为六个现有 oracle 加 2.1 开启思考四组的 187 个候选，查询池与任务卡变异体打分相同。", "",
         "分级（每个在基线上成立的、去重后的改写对 × 变异体）：**N** 两边都没执行变异位置；**S** 两边都执行，"
         "各基本块计数完全相同；**C** 两边都执行、计数不同；**P** 只有一边执行。不对称 = P 或 C。", "",
         "## 结论", "",
         f"**第 0 步{'通过' if s['passed'] else '未通过'}。**", "",
         "| 检验 | 通过线 | 结果 | 判定 |", "| --- | --- | --- | --- |",
         f"| 一：被抓到的改写对里不对称的比例（建库阶段没有执行变异位置的情形） | ≥ 90%，且 ≥ 30 对、≥ 10 个变异体 | "
         f"{t1['killed_asym']}/{t1['killed_pairs']} = {pct(t1['frac'])}，{t1['mutants']} 个变异体 | {t1['verdict']} |",
         f"| 二：现有 oracle 都抓不到的变异体里，两边在变异位置上从不不对称的比例 | ≥ 50% | "
         f"{t2['sym_only']}/{t2['eligible']} = {pct(t2['frac'])} | {t2['verdict']} |", "",
         f"检验二去掉了现有 oracle 一个成立改写对都没有的变异体 {t2['no_sound']} 个。", ""]
    L += ["## 各级的抓到率", "", "「有定义」= 变异体上两边都不报错；抓到率 = 抓到 / 有定义。", "",
          "| 级 | 建库阶段没执行：改写对 | 有定义 | 抓到 | 抓到率 | 建库阶段执行过：改写对 | 有定义 | 抓到 | 抓到率 |",
          "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for t in TIERS:
        a, b = s["tiers_query_only"][t], s["tiers_setup"][t]
        L.append(f"| {t} | {a[0]} | {a[1]} | {a[2]} | {pct(a[2] / a[1] if a[1] else None)} | "
                 f"{b[0]} | {b[1]} | {b[2]} | {pct(b[2] / b[1] if b[1] else None)} |")
    t1p, t1a = s["test1_p_only"], s["test1_incl_setup"]
    L += ["", "## 次要结果（只描述，不判定）", "",
          f"- 检验一只把 P 算作不对称：{t1p['killed_asym']}/{t1p['killed_pairs']} = {pct(t1p['frac'])}。",
          f"- 检验一把建库阶段执行过变异位置的情形也算进来：{t1a['killed_asym']}/{t1a['killed_pairs']} = {pct(t1a['frac'])}。",
          f"- 检验二只把 P 算作不对称：{s['test2_p_only']['sym_only']}/{s['test2_p_only']['eligible']} = "
          f"{pct(s['test2_p_only']['frac'])}。",
          f"- 对照：现有 oracle 抓到的变异体在现有 oracle 改写对上的状态："
          + "，".join(f"{k} {v}" for k, v in sorted(collections.Counter(st_caught.values()).items())) + "。"]
    # 现有 oracle 抓不到的变异体，按函数
    L += ["", "### 现有 oracle 都抓不到的变异体：按函数", "",
          "「两边从不不对称」= 在现有 oracle 的全部成立改写对上只有 N 或 S；「有不对称但没抓到」= 至少一对是 P 或 C。", "",
          "| 函数 | 变异体 | 两边从不不对称 | 有不对称但没抓到 | 没有成立的改写对 |", "| --- | --- | --- | --- | --- |"]
    by_fn = collections.defaultdict(collections.Counter)
    for mid, v in st.items():
        by_fn[muts[mid]["function"]][v] += 1
    for fn, c in sorted(by_fn.items(), key=lambda kv: -sum(kv[1].values())):
        L.append(f"| `{fn}` | {sum(c.values())} | {c['sym_only']} | {c['asym']} | {c['no_sound']} |")
    # 现有 oracle 各自的分级抓到率
    L += ["", "### 现有六个 oracle 各自的分级抓到率（全部库，含建库阶段执行过的）", "",
          "| oracle | " + " | ".join(f"{t}：抓到/有定义" for t in TIERS) + " |", "| --- | " + " | ".join("---" for _ in TIERS) + " |"]
    by_o = collections.defaultdict(list)
    for r in base:
        by_o[r["oracle"]].append(r)
    for o in sorted(by_o):
        tt = tier_table(by_o[o])
        L.append(f"| {o.removeprefix(BASELINE_PREFIX)} | " + " | ".join(f"{tt[t][2]}/{tt[t][1]}" for t in TIERS) + " |")
    # 例子
    ex = [e for d in dbs for e in d["examples"] if not d["setup_flag"][e["mutant"]]]
    L += ["", "### 两边执行相同（N 或 S）却被抓到的例子（建库阶段没执行变异位置的，最多 10 个）", ""]
    for e in ex[:10]:
        m = muts[e["mutant"]]
        L += [f"- `{e['mutant']}`（`{m['function']}` 第 {m['line']} 行，{e['tier']}，库 {e['db']}，计数 {e['counts']}）",
              f"  - `{e['lhs'][:200]}`", f"  - `{e['rhs'][:200]}`"]
    if not ex:
        L.append("没有。")
    L += posthoc_section(s["posthoc"])
    c = s["checks"]
    cons = s["consistency"]
    L += ["", "## 有效性核对", "",
          f"- 变异位置没有对应到任何基本块的变异体：{len(s['unmapped'])} 个，不参与分析"
          + (f"（{', '.join(s['unmapped'][:10])}{' 等' if len(s['unmapped']) > 10 else ''}）" if s["unmapped"] else "") + "。",
          f"- 打点开销不一致的批次：正序 {c.get('fwd_overhead_mismatch_chunks', 0)}/{c.get('fwd_chunks', 0)}，"
          f"倒序 {c.get('bwd_overhead_mismatch_chunks', 0)}/{c.get('bwd_chunks', 0)}；扣除开销后出现负数的槽位："
          f"{c.get('fwd_negative_slots', 0) + c.get('bwd_negative_slots', 0)} 次。",
          f"- 插桩版查询结果与基线不同：{c.get('fwd_result_mismatch', 0) + c.get('bwd_result_mismatch', 0)} 条次；"
          f"插桩版上单条也跑不完的查询：{c.get('fwd_text_failed', 0) + c.get('bwd_text_failed', 0)} 条次。",
          f"- 正序、倒序在变异位置上计数不一致（或缺失）而不计的（改写对，变异体）：{s['excluded_pairs']} 个。",
          f"- 抓到集合与任务卡变异体打分比对（候选）：旧 {cons['candidates'][0]}，新 {cons['candidates'][1]}，"
          f"只在旧里 {cons['candidates'][2]}，只在新里 {cons['candidates'][3]}。"
          f"与 `caught_by_existing_oracles` 比对（现有 oracle）：旧 {cons['baselines'][0]}，新 {cons['baselines'][1]}，"
          f"只在旧里 {cons['baselines'][2]}，只在新里 {cons['baselines'][3]}。",
          "", "## 局限", "",
          "- 「执行了几次」只到基本块，看不到数据：两边执行同一基本块同样多次，但处理的值不同，也会记为 S。",
          "- 变异位置按源码行对应基本块；一行跨几个基本块时都算进去，一个基本块跨几行时也算进去。",
          "- 建库阶段执行过变异位置的情形，变异体可能先改坏了库里的数据，再由查询暴露出来；这类情形不进检验一，单独列出。",
          "- 变异体主要是机械替换，不代表真实 bug 的分布；结论只适用于这 378 个变异体和这批查询池。", ""]
    REPORT.write_text("\n".join(L), encoding="utf-8")


GAP_CHECK = REPO_ROOT / "phase2" / "results" / "divergence" / "gap_check.json"


def stage_check_gap(args) -> None:
    """事后核查：只在本次重算里出现的（现有 oracle，变异体）抓到对，抽 n 组用旧 gap 阶段的方法
    （全部改写放进一个进程、超时 30 秒，见 mutant_probe.stage_gap）在同一个库上重跑，记下进程状态。"""
    import random
    from phase2 import mutant_probe as mp
    from phase2 import oracle as oracle_mod
    from phase2.query_parts import split_query
    from phase2.query_pool import build_pool
    from phase2.rescore import NOWHERE, relations_of
    muts = {m["id"]: m for m in load_mutant_records()}
    new_b: dict[tuple[str, str], set[str]] = collections.defaultdict(set)
    for p in sorted(DB_DIR.glob("*.json")):
        d = json.loads(p.read_text(encoding="utf-8"))
        for k, m in d["killed_by"]:
            if k.startswith(BASELINE_PREFIX):
                new_b[(k.removeprefix(BASELINE_PREFIX), m)].add(d["db"])
    old_b = {(o, mid) for mid, m in muts.items() for o in m["existing"]}
    only_new = sorted(set(new_b) - old_b)
    oracles = oracle_mod.load_oracles() + oracle_mod.load_oracles(NOWHERE)
    base = str(mp.WORK / "base_sqlite3")
    out = []
    if GAP_CHECK.exists() and not args.overwrite:
        sys.exit(f"{GAP_CHECK} 已存在（用修正前的标签生成），不覆盖；确要重写加 --overwrite")
    for o, mid in random.Random(1).sample(only_new, min(args.n, len(only_new))):
        tid = sorted(new_b[(o, mid)])[0]
        t = _targets()[tid]
        pool = build_pool(split_query(t["query"]), t["setup"], relations_of(base, t["setup"]), f"{mp.SEED}/{tid}")
        texts = list(dict.fromkeys(s for q in pool for oo in oracles for p in oracle_mod.instantiate(oo, q.slots())
                                   for s in p))
        status, _ = mp.outputs(muts[mid]["binary"], {"setup": t["setup"], "queries": texts}, timeout=30.0)
        out.append({"oracle": o, "mutant": mid, "db": tid, "old_method_status": status})
        print(out[-1], flush=True)
    GAP_CHECK.parent.mkdir(parents=True, exist_ok=True)
    GAP_CHECK.write_text(json.dumps({"only_new_pairs": len(only_new), "sampled": out}, ensure_ascii=False, indent=1),
                         encoding="utf-8")


def tier_row(c: dict[str, int]) -> str:
    t = sum(c.values())
    return (f"{t} | " + " | ".join(pct(c.get(k, 0) / t) for k in TIERS) + f" | {pct((c.get('P', 0) + c.get('C', 0)) / t)}"
            if t else "0 | — | — | — | — | —")


def posthoc_section(p: dict) -> list[str]:
    t1c = p["test1_without_continuation_lines"]
    gc = json.loads(GAP_CHECK.read_text(encoding="utf-8")) if GAP_CHECK.exists() else None
    check = ("" if gc is None else
             f"当时抽查只在本次重算里出现的 {gc['only_new_pairs']} 个（现有 oracle，变异体）抓到对中的 {len(gc['sampled'])} 个，"
             "在同一个库上用旧方法重跑，进程状态："
             + "，".join(f"{k} {v}" for k, v in sorted(collections.Counter(x["old_method_status"] for x in gc["sampled"]).items()))
             + "（`phase2/results/divergence/gap_check.json`，由 `check-gap` 用修正前的标签生成）。")
    L = ["", "## 事后分析（看到结果后加，不改判定）", "",
         "**1. 现有 oracle 的标签已修正。** 第一次汇总（提交 526b111）用的旧标签少算了现有 oracle 的抓到："
         "旧的 gap 阶段（`mutant_probe.py gap`）把一个库的全部改写放进一个进程，变异体只要在其中一条查询上崩溃或挂起，"
         "整个库就被跳过。" + check +
         "gap 阶段改用 `rescore.run_queries`（崩溃时对半拆开）并重新生成卡片后，本报告的检验二和有效性核对都用修正后的标签。"
         "修正前检验二为 34/177 = 19.2%（重算：检出提交 526b111 后 `python phase2/divergence.py report`）。", "",
         "**2. N 级的抓到来自续行上的 `&&`/`||` 变异。** 变异指令一次都没执行就不可能改变结果，所以 N 级的抓到说明变异位置漏掉了真正变了的指令。"
         "它们几乎都在下表的「续行上的 `&&`/`||`」一类：多行条件的续行上，短路跳转的指令记在上一行，不在变异位置里。"
         f"其余各类的 N 级合计 {sum(c.get('N', 0) for k, c in p['killed_by_class'].items() if '续行' not in k)} 对，"
         "说明那里的位置对应基本没有漏。"
         f"去掉这一类后，检验一为 {t1c['killed_asym']}/{t1c['killed_pairs']} = {pct(t1c['frac'])}，仍低于 90%。", "",
         "被抓到的改写对（建库阶段没执行变异位置的情形）按变异类别分级：", "",
         "| 变异类别 | 被抓到的改写对 | N | S | C | P | 不对称（P 或 C） |", "| --- | --- | --- | --- | --- | --- | --- |"]
    for k, c in sorted(p["killed_by_class"].items()):
        L.append(f"| {k} | {tier_row(c)} |")
    fns = {f: c for f, c in p["killed_by_function"].items() if sum(c.values()) >= 3000}
    share = {f: (c.get("P", 0) + c.get("C", 0)) / max(1, sum(c.values()) - c.get("N", 0)) for f, c in fns.items()}
    hi, lo = sorted(share, key=share.get)[-2:], sorted(share, key=share.get)[:2]
    L += ["", f"**3. 按函数差别很大。** 去掉 N 级（第 2 条的计量盲区）后，被抓到的改写对里不对称的比例，"
          f"最高的 `{hi[1]}`、`{hi[0]}` 为 {pct(share[hi[1]])}、"
          f"{pct(share[hi[0]])}，最低的 `{lo[0]}`、`{lo[1]}` 只有 {pct(share[lo[0]])}、{pct(share[lo[1]])}。"
          "下表只列被抓到的改写对 ≥ 3000 的函数。", "",
          "| 函数 | 被抓到的改写对 | N | S | C | P | 不对称（P 或 C） |", "| --- | --- | --- | --- | --- | --- | --- |"]
    for f, c in sorted(p["killed_by_function"].items(), key=lambda kv: -sum(kv[1].values())):
        if sum(c.values()) >= 3000:
            L.append(f"| `{f}` | {tier_row(c)} |")
    L += ["", "解读（未经检验）：对算值的代码（如 `computeNumericType`、`sqlite3AtoF`），两边常常以同样的次数执行出错的那一行，"
          "差别出在算出来的值随后被怎样使用（比较、取布尔值、输出）。分歧在下游，不在出错的位置。"
          "SQLite 又是编译器：代码生成函数在两边执行次数相同，但调用参数（跳转目标、遇到 NULL 时去哪）不同，"
          "生成的字节码在两边的执行就不同。这两种情况基本块计数都看不出来。"]
    return L


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="stage", required=True)
    sub.add_parser("build", help="编插桩版 sqlite3，把变异位置对应到基本块")
    p = sub.add_parser("run", help="逐库跑覆盖和抓到")
    p.add_argument("--jobs", type=int, default=14)
    p.add_argument("--only", nargs="+", default=[], help="只跑这些库（开发集 bug 编号）")
    p.add_argument("--limit", type=int, default=0, help="只跑前 N 个库（试跑用）")
    p.add_argument("--fresh", action="store_true", help="忽略已有的逐库结果重跑")
    sub.add_parser("report", help="汇总两项检验，写报告")
    p = sub.add_parser("check-gap", help="事后核查：旧 gap 标签漏掉的抓到，用旧方法重跑是否崩溃或挂起")
    p.add_argument("--n", type=int, default=8, help="抽几组（默认 8）")
    p.add_argument("--overwrite", action="store_true", help="覆盖已有的 gap_check.json")
    args = ap.parse_args(argv)
    {"build": stage_build, "run": stage_run, "report": stage_report, "check-gap": stage_check_gap}[args.stage](args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
