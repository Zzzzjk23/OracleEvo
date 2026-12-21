"""实验 2.3：只用开发集的 bug 让模型写一批 oracle，在留出集上一次性检验它们能补多少现有 oracle 的漏洞。

判定方法见 docs/exp2.3_gapfill.md，实现细节见 logs/decisions.md（2026-12-13「实验 2.3」）。

两组请求，系统提示词都是 experiment21.SYSTEM：
    T  每个种子 bug 2 个请求；用户提示词 = 2.1「只给触发查询」原文（建库语句 + 出错的那条查询）
    N  70 个请求；用户提示词 = 2.1「什么都不给」原文
种子 = 10 张任务卡的可见考题 + 重新打分里六个基线都漏掉的开发集 bug。留出集从不进提示词。
模型输出只当数据解析（YAML + SQL 模板检查），从不执行其中的代码。

    python phase2/gapfill.py seeds                     # 列出种子（只读开发集）
    python phase2/gapfill.py generate --smoke          # 需要 N1N_API_KEY（docker run -e N1N_API_KEY）：冒烟，前 4 个请求
    python phase2/gapfill.py generate                  # 全量 140 个请求；回复缓存，已有的不重发
    python phase2/gapfill.py falsify                   # 容器：解析 + 证伪器 → candidates.json
    python phase2/gapfill.py score --split dev --limit 3                 # 容器：用开发集试跑打分，结果不进仓库
    python phase2/gapfill.py score --split heldout --frozen-commit SHA   # 容器：留出集，只能跑一次
    python phase2/gapfill.py mutants                   # 容器：次要结果，变异体打分
    python phase2/gapfill.py report                    # 写 reports/2.3_gapfill.md
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import random
import statistics
import sys
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from phase2 import experiment21 as exp  # noqa: E402
from phase2 import generalize, rescore  # noqa: E402
from phase2 import mutant_llm as ml  # noqa: E402
from phase2 import oracle as oracle_mod  # noqa: E402
from phase2.query_parts import split_query  # noqa: E402

RESULTS = REPO_ROOT / "phase2" / "results" / "gapfill"
RAW = RESULTS / "raw"
CANDIDATES = RESULTS / "candidates.json"
HELDOUT = RESULTS / "heldout_scores.json"
MUTANTS = RESULTS / "mutant_scores.json"
DETERMINISM = RESULTS / "determinism.json"
DEBUG_DIR = REPO_ROOT / "builds" / "_gapfill"
REPORT = REPO_ROOT / "reports" / "2.3_gapfill.md"
FROZEN_TAG = "gapfill-frozen"
SAMPLES_T = 2
MAX_TOKENS = 100000
TIMEOUT = 3600
BATCH = 20
SMOKE = 4
MAX_COST = 12.0
SEED = 20261213
ROUNDS = 10000
PASS_K, PASS_FRAC, MIN_M = 3, 0.20, 5
GROUPS = {"T": "看过去的 bug（只给触发查询）", "N": "什么都不给"}


# ---------------------------------------------------------------- 种子和请求

def baselines() -> list[dict]:
    """六个现有 oracle：TLP、NoREC、EET，加上不需要 WHERE 的 SubqueryBarrier、DistinctUnion、CountWrap。"""
    return [{"key": f"baseline/{o.name}", "name": o.name, "pairs": [list(p) for p in o.pairs]}
            for o in [*oracle_mod.load_oracles(), *oracle_mod.load_oracles(rescore.NOWHERE)]]


def baseline_keys() -> list[str]:
    return [b["key"] for b in baselines()]


def rescore_missed(data: dict) -> set[str]:
    """重新打分里六个基线用全部查询都漏掉的 bug（与 reports/2.1_rescore.md 同一算法）。"""
    ids = {t["id"] for t in data["targets"] if "results" in t}
    return ids - rescore.union(baseline_keys(), rescore.catches(data))


def seeds() -> list[dict]:
    out = []
    for cid in sorted(generalize.card_ids()):
        card, _ = exp.load_card(cid)
        v = card["visible"][0]
        out.append({"id": cid, "source": "任务卡", "setup": list(v["setup"]), "query": v["query"]})
    by_id = {t["id"]: t for t in generalize.targets()[0]}
    for bid in sorted(rescore_missed(json.loads(rescore.RESULT.read_text(encoding="utf-8")))):
        out.append({"id": bid, "source": "重新打分漏掉", "setup": by_id[bid]["setup"], "query": by_id[bid]["query"]})
    return out


def trigger_prompt(seed: dict) -> str:
    return exp.user_prompt("trigger", {"visible": [{"setup": seed["setup"], "query": seed["query"]}]}, "")


def plan(seed_list: list[dict]) -> list[dict]:
    """第 k 轮、第 i 个种子：T(i, k)，N(n·k + i)。交替排列，中途停下时两组数量仍然均衡。"""
    n = len(seed_list)
    out = []
    for k in range(SAMPLES_T):
        for i, s in enumerate(seed_list):
            out.append({"stem": f"T__{s['id']}__{k}", "group": "T", "seed": s["id"], "prompt": trigger_prompt(s)})
            out.append({"stem": f"N__{n * k + i:03d}", "group": "N", "seed": None,
                        "prompt": exp.user_prompt("none", {}, "")})
    return out


def truncated(record: dict) -> bool:
    return record["response"]["choices"][0].get("finish_reason") == "length"


def parse(record: dict) -> tuple[oracle_mod.Oracle | None, str]:
    """解析出合规模板（2.1 的格式规则）→ (oracle, "")；否则 (None, 原因)。"""
    choice = record["response"]["choices"][0]
    try:
        return exp.extract_oracle(choice["message"].get("content") or ""), ""
    except oracle_mod.InvalidOracle as e:
        return None, f"{e}" + ("（输出被截断）" if truncated(record) else "")


def read_raw() -> list[dict]:
    """缓存的回复，按请求计划的顺序。"""
    order = {it["stem"]: i for i, it in enumerate(plan(seeds()))}
    recs = [json.loads(p.read_text(encoding="utf-8")) for p in RAW.glob("*.json")] if RAW.exists() else []
    unknown = [r["stem"] for r in recs if r["stem"] not in order]
    if unknown:
        raise SystemExit(f"缓存里有不在请求计划里的回复：{unknown[:5]}")
    return sorted(recs, key=lambda r: order[r["stem"]])


# ---------------------------------------------------------------- 调用模型

def send(item: dict, key: str, budget: ml.Budget, failed: list[str]) -> dict | None:
    path = RAW / f"{item['stem']}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    messages = [{"role": "system", "content": exp.SYSTEM}, {"role": "user", "content": item["prompt"]}]
    amount = ml.worst_case(sum(len(m["content"]) for m in messages), MAX_TOKENS)
    if not budget.reserve(amount):
        failed.append(f"{item['stem']}: 到了费用上限，没有发")
        return None
    actual = 0.0
    try:
        resp = ml.call_model(messages, key, max_tokens=MAX_TOKENS, timeout=TIMEOUT)
        actual = ml.cost(resp.get("usage", {}))
        if not resp.get("choices"):
            raise RuntimeError(f"回复里没有 choices：{str(resp)[:200]}")
        rec = {"stem": item["stem"], "group": item["group"], "seed": item["seed"], "api": ml.API_URL,
               "model": ml.MODEL, "max_tokens": MAX_TOKENS, "messages": messages, "response": resp}
        RAW.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rec, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
        print(f"{item['stem']}: 输出 {resp['usage'].get('completion_tokens')} token，${actual:.4f}", flush=True)
        return rec
    except RuntimeError as e:
        failed.append(f"{item['stem']}: {e}")
        return None
    finally:
        budget.settle(amount, actual)


def generate(max_cost: float, jobs: int, smoke: bool) -> int:
    key = os.environ.get(ml.KEY_ENV)
    if not key:
        print(f"环境变量 {ml.KEY_ENV} 没有设置", file=sys.stderr)
        return 2
    items = plan(seeds())
    if smoke:
        items = items[:SMOKE]
    spent = sum(ml.cost(r["response"]["usage"]) for r in read_raw())
    budget = ml.Budget(max_cost, spent)
    print(f"{len(items)} 个请求（已缓存 {sum((RAW / (i['stem'] + '.json')).exists() for i in items)} 个），"
          f"已花 ${spent:.3f}，上限 ${max_cost}（按假定价格）", flush=True)
    size = SMOKE if smoke else BATCH
    for start in range(0, len(items), size):
        batch = items[start:start + size]
        failed: list[str] = []
        with ThreadPoolExecutor(jobs) as pool:
            recs = list(pool.map(lambda it: send(it, key, budget, failed), batch))
        for f in failed:
            print(f, file=sys.stderr)
        if failed:
            print("有请求失败或因费用上限没发，停止", file=sys.stderr)
            return 1
        bad = [(r["stem"], parse(r)[1]) for r in recs if parse(r)[0] is None]
        cut = [r["stem"] for r in recs if truncated(r)]
        print(f"第 {start // size + 1} 批：{len(batch)} 个请求，解析不出合规模板 {len(bad)} 个，截断 {len(cut)} 个；"
              f"累计 ${budget.spent:.3f}", flush=True)
        for stem, why in bad:
            print(f"  {stem}: {why}", flush=True)
        if smoke and (bad or cut):
            print("冒烟有截断或解析失败，按规则停止", file=sys.stderr)
            return 1
        if len(bad) * 2 > len(batch):
            print("一批里一半以上无效，按规则停止", file=sys.stderr)
            return 1
    return 0


# ---------------------------------------------------------------- 证伪器

def falsify_one(record: dict) -> dict:
    from phase2 import falsifier
    from refsem.run_coverage import binary_for

    usage = record["response"]["usage"]
    o, note = parse(record)
    row = {"key": f"{record['group']}/{record['stem']}", "stem": record["stem"], "group": record["group"],
           "seed": record["seed"], "cost": ml.cost(usage), "completion_tokens": usage.get("completion_tokens", 0),
           "truncated": truncated(record), "verdict": "invalid", "note": note, "name": None, "pairs": []}
    if o is None:
        return row
    row["name"], row["pairs"] = o.name, [list(p) for p in o.pairs]
    binary = binary_for(falsifier.LATEST, [])
    # 逐对证伪：否则一个在标准表结构上跑不起来的对可以躲过检查（与 2.1 相同）
    reports = [falsifier.falsify(oracle_mod.Oracle(o.name, (pair,)), binary) for pair in o.pairs]
    row["verdict"] = exp.combine([r.verdict for r in reports])
    bad = next((r for r in reports if r.verdict != "passed"), None)
    if bad:
        row["note"] = "; ".join(bad.notes)
        row["witness"] = bad.witness
    return row


def falsify(jobs: int) -> int:
    records = read_raw()
    with ProcessPoolExecutor(jobs) as ex:
        rows = list(ex.map(falsify_one, records))
    RESULTS.mkdir(parents=True, exist_ok=True)
    CANDIDATES.write_text(json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    for g in GROUPS:
        c = collections.Counter(r["verdict"] for r in rows if r["group"] == g)
        print(f"{g}: {dict(c)}")
    print(f"→ {CANDIDATES}")
    return 0


# ---------------------------------------------------------------- 打分

def split_targets(split: str) -> tuple[list[dict], dict[str, int]]:
    """考题：分歧查询能切成模板槽位的 bug。dev 用于调试（不含任务卡用过的）；heldout 只在最后用一次。"""
    if split == "dev":
        return generalize.targets()
    from refsem.run_coverage import bug_ids, load_bug

    corpus = REPO_ROOT / "corpus"
    ids = bug_ids(corpus, "heldout")
    out, no_query = [], 0
    for bid in ids:
        bug = load_bug(corpus, bid)
        d = (bug.get("repro") or {}).get("diverging_query")
        if not d:
            no_query += 1
            continue
        if split_query(bug["statements"][d - 1]):
            out.append({"id": bid, "setup": bug["statements"][:d - 1], "query": bug["statements"][d - 1],
                        "git_buggy": bug["fix"]["git_buggy"], "git_fixed": bug["fix"]["git_fixed"],
                        "flags": bug["build"]["flags"]})
    return out, {"留出集": len(ids), "没有分歧查询": no_query, "分歧查询能切成模板槽位": len(out)}


def passed_candidates() -> list[dict]:
    rows = json.loads(CANDIDATES.read_text(encoding="utf-8"))
    return [{"key": r["key"], "name": r["name"], "pairs": r["pairs"]} for r in rows if r["verdict"] == "passed"]


def score(split: str, jobs: int, limit: int | None = None, frozen: str | None = None) -> int:
    if split == "heldout":
        if HELDOUT.exists():
            print(f"{HELDOUT} 已存在：留出集只能打一次分，拒绝重跑", file=sys.stderr)
            return 2
        if not frozen or limit:
            print("留出集打分要 --frozen-commit（标签 gapfill-frozen 的提交号），且不能用 --limit", file=sys.stderr)
            return 2
    cands = passed_candidates() + baselines()
    targets, funnel = split_targets(split)
    targets = targets[:limit] if limit else targets
    print(f"{split}: {len(targets)} 个考题，{len(cands)} 个候选（含 6 个基线）", flush=True)
    t0, results = time.time(), []
    with ProcessPoolExecutor(jobs) as ex:
        for r in ex.map(rescore.score_target, [(t, cands, True) for t in targets]):
            results.append(r)
            print(f"{len(results)}/{len(targets)}", flush=True)
    data = {"split": split, "frozen_commit": frozen, "seed": rescore.SEED, "funnel": funnel, "candidates": cands,
            "targets": results, "seconds": round(time.time() - t0)}
    out = HELDOUT if split == "heldout" else DEBUG_DIR / f"{split}_scores.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(f"→ {out}（{data['seconds']} 秒）")
    return 0


def mutants(jobs: int) -> int:
    """次要结果：过了证伪器的候选在变异体上抓到哪些（规则同任务卡变异体打分）。有效性在汇总时再筛。"""
    from phase2 import card_mutant_score as csc

    muts = csc.with_current_labels(csc.load_mutants(), csc.current_labels())
    cands = passed_candidates()
    by_db: dict[str, list[dict]] = collections.defaultdict(list)
    for m in muts:
        for tid in m["databases"]:
            by_db[tid].append(m)
    print(f"变异体 {len(muts)} 个，候选 {len(cands)} 个，库 {len(by_db)} 个", flush=True)
    t0, caught = time.time(), set()
    with ProcessPoolExecutor(jobs) as ex:
        for i, hits in enumerate(ex.map(csc.score_database, [(t, ms, cands) for t, ms in sorted(by_db.items())]), 1):
            caught.update(hits)
            if i % 10 == 0:
                print(f"{i}/{len(by_db)} 库", flush=True)
    MUTANTS.write_text(json.dumps({"candidates": [c["key"] for c in cands], "mutants": [m["id"] for m in muts],
                                   "caught": sorted(caught), "seconds": round(time.time() - t0)},
                                  ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(f"抓到的（候选，变异体）对 {len(caught)} 个 → {MUTANTS}")
    return 0


# ---------------------------------------------------------------- 事后检查：建库是否确定

def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def snapshot(binary: str, setup: list[str]) -> dict | None:
    """在一个新进程里跑建库语句，再导出全部表和视图的内容（多重集）。"""
    names = sorted(rescore.relations_of(binary, setup))
    if not names:
        return {}
    return rescore.run_queries(binary, setup, [f"SELECT * FROM {_ident(n)}" for n in names])


def determinism_one(target: dict) -> dict:
    """同一段建库语句在两个独立进程里跑出来的库是否相同（修复版和最新版各比一次）。"""
    from phase2 import falsifier
    from refsem.run_coverage import binary_for

    out = {"id": target["id"], "deterministic": True, "differs_on": []}
    for label, binary in (("fixed", binary_for(target["git_fixed"], target["flags"])),
                          ("latest", binary_for(falsifier.LATEST, []))):
        if snapshot(binary, target["setup"]) != snapshot(binary, target["setup"]):
            out["deterministic"] = False
            out["differs_on"].append(label)
    return out


def determinism(jobs: int) -> int:
    """看到留出集结果后加的检查（见 logs/decisions.md 2026-12-13）。不涉及任何候选。"""
    out = {}
    for split in ("dev", "heldout"):
        targets, _ = split_targets(split)
        with ProcessPoolExecutor(jobs) as ex:
            rows = list(ex.map(determinism_one, targets))
        out[split] = {r["id"]: r for r in rows}
        bad = [r["id"] for r in rows if not r["deterministic"]]
        print(f"{split}: {len(rows)} 个考题，建库不确定的 {len(bad)} 个：{bad}")
    DETERMINISM.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(f"→ {DETERMINISM}")
    return 0


def without(data: dict, drop: set[str]) -> dict:
    return {**data, "targets": [t for t in data["targets"] if t["id"] not in drop]}


# ---------------------------------------------------------------- 判定

def union_of(sets) -> set:
    return set().union(*sets)


def perm_p(a: list[set], b: list[set], rounds: int = ROUNDS, seed: int = SEED) -> tuple[int, float]:
    """单侧置换检验：a 组合起来抓到的多于 b 组。把全部请求随机重排成同样大小的两组。返回 (观测差, p)。"""
    observed = len(union_of(a)) - len(union_of(b))
    pool, n = a + b, len(a)
    rng = random.Random(seed)
    above = 0
    for _ in range(rounds):
        order = rng.sample(range(len(pool)), len(pool))
        above += len(union_of(pool[i] for i in order[:n])) - len(union_of(pool[i] for i in order[n:])) >= observed
    return observed, (1 + above) / (1 + rounds)


def verdict(k: int, m: int) -> str:
    if m < MIN_M:
        return f"只描述（M < {MIN_M}，不判通过与否）"
    return "通过" if k >= PASS_K and k / m >= PASS_FRAC else "未通过"


def analyze(rows: list[dict], data: dict) -> dict:
    """rows：candidates.json；data：打分结果。全部判定都在这里算。"""
    scored = [t for t in data["targets"] if "results" in t]
    ids = {t["id"] for t in scored}
    alarms: collections.Counter = collections.Counter()
    example: dict[str, tuple[str, list[str]]] = {}
    for t in scored:
        for key, r in t["results"].items():
            if r.get("latest_alarms"):
                alarms[key] += r["latest_alarms"]
                example.setdefault(key, (t["id"], r["latest_alarm_example"]))
    hit = rescore.catches(data)                       # 不算写死的抓到
    caught_by_base = rescore.union(baseline_keys(), hit)
    gap = ids - caught_by_base
    passed = {r["key"] for r in rows if r["verdict"] == "passed"}
    valid = {k for k in passed if not alarms[k]}
    sets = {r["key"]: (hit.get(r["key"], set()) if r["key"] in valid else set()) for r in rows}
    groups = {g: [r["key"] for r in rows if r["group"] == g] for g in GROUPS}
    k = len(union_of(sets[x] for x in groups["T"]) & gap)
    diff, p = perm_p([sets[x] & gap for x in groups["T"]], [sets[x] & gap for x in groups["N"]])
    return {"ids": ids, "gap": gap, "caught_by_base": caught_by_base, "hit": hit, "alarms": alarms,
            "example": example, "passed": passed, "valid": valid, "sets": sets, "groups": groups,
            "k": k, "M": len(gap), "verdict": verdict(k, len(gap)), "diff": diff, "p": p,
            "errors": [t for t in data["targets"] if "error" in t]}


# ---------------------------------------------------------------- 报告

def short(s: str, n: int = 150) -> str:
    s = " ".join(s.split()).replace("|", "\\|")
    return s if len(s) <= n else s[:n] + "…"


def render(rows: list[dict], data: dict, mut: dict | None, labels: dict[str, list[str]] | None) -> str:
    a = analyze(rows, data)
    gap, sets, groups = a["gap"], a["sets"], a["groups"]
    f = data["funnel"]
    out = ["# 实验 2.3：用过去的 bug 写一批 oracle，补将来的漏洞", "",
           "判定方法：`docs/exp2.3_gapfill.md`；实现细节：`logs/decisions.md`（2026-12-13「实验 2.3」）。"
           f"本文件由 `phase2/gapfill.py report` 生成。留出集打分用的代码是标签 `{FROZEN_TAG}`"
           f"（提交 {data.get('frozen_commit') or '无（这是开发集试跑）'}）。", "",
           "重算：生成（调用模型，回复已缓存在 `phase2/results/gapfill/raw/`）`python phase2/gapfill.py generate`；"
           "证伪器 `python phase2/gapfill.py falsify`；留出集打分 `python phase2/gapfill.py score --split heldout "
           "--frozen-commit <提交号>`（结果文件已存在时拒绝重跑）；变异体 `python phase2/gapfill.py mutants`；"
           "汇总 `python phase2/gapfill.py report`。除生成外都在容器里跑，不调用模型。", ""]

    out += ["## 考题", "",
            "| 项 | 个数 |", "| --- | --- |", *[f"| {k} | {v} |" for k, v in f.items()],
            f"| 出错版或修复版编译不了、排除 | {len(a['errors'])} |",
            f"| 打了分的考题 | {len(a['ids'])} |",
            f"| 六个基线合起来抓到 | {len(a['caught_by_base'])} |",
            f"| **漏洞 M**（六个基线都抓不到） | **{a['M']}** |", ""]
    if a["errors"]:
        out += ["排除的考题：" + "、".join(f"{t['id']}（{short(t['error'], 80)}）" for t in a["errors"]), ""]
    base_hit = [(k.split("/", 1)[1], len(a["hit"].get(k, set()))) for k in baseline_keys()]
    out += ["各基线抓到的考题数：" + "，".join(f"{n} {c}" for n, c in base_hit) + "。", ""]

    out += ["## 请求和有效候选", "",
            "| 组 | 请求 | 解析出合规模板 | 过证伪器 | 最新版零误报（有效） | 截断 | 输出 token 中位数 | 费用上界（美元） |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for g, name in GROUPS.items():
        rs = [r for r in rows if r["group"] == g]
        out.append(f"| {name} | {len(rs)} | {sum(bool(r['pairs']) for r in rs)} | "
                   f"{sum(r['key'] in a['passed'] for r in rs)} | {sum(r['key'] in a['valid'] for r in rs)} | "
                   f"{sum(r['truncated'] for r in rs)} | "
                   f"{statistics.median([r['completion_tokens'] for r in rs]) if rs else 0:.0f} | "
                   f"{sum(r['cost'] for r in rs):.2f} |")
    out += ["", "费用按假定价格（每百万 token 输入 0.60、输出 2.40 美元，未核实）算，是上界。"
            "没有有效候选的请求按「什么也没抓到」计入，不从分母里去掉。", ""]

    t_union = union_of(sets[x] for x in groups["T"])
    n_union = union_of(sets[x] for x in groups["N"])
    out += ["## 主要结论", "",
            f"T 组有效候选合起来抓到的漏洞 **k = {a['k']}**，漏洞 M = {a['M']}"
            + (f"，k / M = {a['k'] / a['M']:.1%}" if a["M"] else "") + "。",
            "", f"通过线：k ≥ {PASS_K} 且 k / M ≥ {PASS_FRAC:.0%}（M < {MIN_M} 时只描述）。**判定：{a['verdict']}。**", ""]
    out += ["## 预定的第二个检验：T 多于 N", "",
            f"合起来抓到的漏洞：T {len(t_union & gap)}，N {len(n_union & gap)}，差 {a['diff']:+d}。"
            f"单侧置换检验（把 {len(rows)} 个请求随机重排成两组，{ROUNDS} 次，种子 {SEED}）p = {a['p']:.4f}；"
            f"标准 p < 0.05，**{'满足' if a['p'] < 0.05 else '不满足'}**。这项不影响主要结论。", ""]

    out += ["## 次要结果（探索性）", "",
            "| 组 | 合起来抓到的漏洞 | 合起来抓到的考题（全部） | 抓到至少一个漏洞的请求 | 不同模板数 |",
            "| --- | --- | --- | --- | --- |"]
    for g, name in GROUPS.items():
        keys = groups[g]
        templates = {json.dumps(r["pairs"]) for r in rows if r["group"] == g and r["key"] in a["valid"]}
        out.append(f"| {name} | {len(union_of(sets[x] for x in keys) & gap)} | {len(union_of(sets[x] for x in keys))} | "
                   f"{sum(bool(sets[x] & gap) for x in keys)} | {len(templates)} |")
    both = union_of(sets[x] for x in groups["T"] + groups["N"])
    out += ["", f"两组合起来（{len(rows)} 个请求）抓到漏洞 {len(both & gap)}/{a['M']}，考题 {len(both)}/{len(a['ids'])}。", ""]

    caught_gap = sorted(both & gap)
    if caught_gap:
        out += ["抓到的漏洞（格子里是该组有几个有效候选抓到它）：", "", "| 漏洞 | T | N | 抓到它的候选 |", "| --- | --- | --- | --- |"]
        for b in caught_gap:
            who = [x for x in groups["T"] + groups["N"] if b in sets[x]]
            out.append(f"| {b} | {sum(x in groups['T'] for x in who)} | {sum(x in groups['N'] for x in who)} | "
                       f"{', '.join(who[:6])}{' …' if len(who) > 6 else ''} |")
        out.append("")

    if mut and labels is not None:
        missed_m = {m for m in mut["mutants"] if not labels.get(m)}
        mhit: dict[str, set[str]] = collections.defaultdict(set)
        for key, mid in mut["caught"]:
            mhit[key].add(mid)
        det = json.loads(DETERMINISM.read_text(encoding="utf-8")) if DETERMINISM.exists() else None
        valids = [("预定口径的有效候选", a["valid"])]
        if det:
            drop = {i for i, r in det.get(data.get("split", "heldout"), {}).items() if not r["deterministic"]}
            valids.append(("事后口径（去掉建库不确定的考题）的有效候选", analyze(rows, without(data, drop))["valid"]))
        out += ["变异体（任务卡变异体打分的同一批可观察变异体，规则相同；变异体的库都在开发集，建库全部确定）：", "",
                "| 组 | 候选口径 | 有效候选 | 合起来抓到（/" + str(len(mut["mutants"])) + "） | 其中现有 oracle 抓不到的（/"
                + str(len(missed_m)) + "） |", "| --- | --- | --- | --- | --- |"]
        for g, name in GROUPS.items():
            for label, ok in valids:
                keys = [x for x in groups[g] if x in ok]
                u = union_of(mhit[x] for x in keys)
                out.append(f"| {name} | {label} | {len(keys)} | {len(u)} | {len(u & missed_m)} |")
        out += ["", "变异体用的库就是开发集 bug 的库，T 组提示词里有其中一些库的建库语句，所以这张表对 T 组有利。", ""]

    reasons: dict[str, collections.Counter] = {g: collections.Counter() for g in GROUPS}
    names = {"unparsed": "解析不出合规模板", "invalid": "证伪器无法检查（套上后的查询全部报错）",
             "rejected": "证伪器找到反例", "rejected_suspected": "证伪器：疑似反例",
             "sqlite_bug_suspected": "证伪器：疑似 SQLite 自己的 bug", "latest": "最新版上有误报", "valid": "有效"}
    for r in rows:
        why = ("valid" if r["key"] in a["valid"] else "latest" if r["key"] in a["passed"]
               else "unparsed" if not r["pairs"] else r["verdict"])
        reasons[r["group"]][why] += 1
    out += ["作废原因：", "", "| 原因 | T | N |", "| --- | --- | --- |"]
    out += [f"| {names.get(w, w)} | {reasons['T'][w]} | {reasons['N'][w]} |" for w in names
            if reasons["T"][w] or reasons["N"][w]]
    out.append("")

    flagged = sorted(k for k in a["passed"] if a["alarms"][k])
    if flagged:
        out += ["## 最新版上有误报、作废的候选（供人工查看，不向 SQLite 报告）", "",
                "| 候选 | 误报的查询对数 | 第一处（考题） | 左边 | 右边 |", "| --- | --- | --- | --- | --- |"]
        for k in flagged:
            tid, pair = a["example"][k]
            out.append(f"| {k} | {a['alarms'][k]} | {tid} | `{short(pair[0])}` | `{short(pair[1])}` |")
        out.append("")

    det = json.loads(DETERMINISM.read_text(encoding="utf-8")) if DETERMINISM.exists() else None
    if det:
        out += posthoc_section(rows, data, a, det)

    model_rows = [r for t in data["targets"] if "results" in t for k, r in t["results"].items()
                  if not k.startswith("baseline/")]
    out += ["## 执行情况", "",
            f"- 打分用时 {data.get('seconds', 0)} 秒；查询池种子 {data['seed']}（与重新打分相同）。",
            f"- 批量执行看似抓到、单独重跑不成立而丢弃的（候选，考题）对：{sum('unconfirmed' in r for r in model_rows)} 个；"
            f"判为写死而不算的：{sum(bool(r.get('hardcoded')) for r in model_rows)} 个。", "",
            "## 局限（事先写明）", "",
            "- 模型的训练数据可能包含 2023–2026 年的 SQLite 修复。这对两组一样，但会让 k 偏高。",
            "- 漏洞是相对查询池定义的：查询池建在考题自己的库上，比真实的随机测试容易；基线用的是同一个池。",
            "- 只覆盖 SQL 模板能表达的 bug；分歧查询切不成槽位的不在考题里。",
            "- 留出集已经用掉，之后没有未见过的真实 bug 可以做确认。", ""]
    return "\n".join(out)


def posthoc_section(rows: list[dict], data: dict, a: dict, det: dict) -> list[str]:
    split = data.get("split", "heldout")
    drop = {i for i, r in det.get(split, {}).items() if not r["deterministic"]} & a["ids"]
    b = analyze(rows, without(data, drop))
    by_item: collections.Counter = collections.Counter()
    for t in data["targets"]:
        for key, r in t.get("results", {}).items():
            if r.get("latest_alarms") and not key.startswith("baseline/"):
                by_item[t["id"]] += 1
    out = ["## 事后分析（看到结果后加的，不改变上面的预定判定）", "",
           "打分器 `rescore.run_queries` 把查询每 400 条分一批，每批在一个新进程里重新执行建库语句；同一条查询文本跨候选只跑一次。"
           "建库语句里有随机成分时（`randomblob()`、rtree 在 rowid 到上限后随机分配 id 等），一对查询的两边可能落在不同批次、"
           "面对两份不同的数据。预定的「最新版零误报」假定两边看到的是同一个库，这些考题上这个假定不成立："
           "TLP、EET 这类严格成立的基线在这里也有「最新版误报」。单独复核（`oracle.holds`）在同一个进程里跑两边，不受影响。", "",
           f"建库是否确定由 `python phase2/gapfill.py determinism` 判定：同一段建库语句在两个独立进程里各跑一次，"
           f"比较全部表的内容（修复版和最新版各比一次），结果在 `phase2/results/gapfill/determinism.json`。", "",
           f"- 建库不确定的考题：{'、'.join(sorted(drop)) or '无'}。",
           "- 各考题上作废的模型候选数（最新版误报）：" + "，".join(f"{i} {n}" for i, n in by_item.most_common()) + "。", "",
           "去掉建库不确定的考题后重算（其余规则不变）：", "",
           "| 项 | 预定口径 | 去掉建库不确定的考题 |", "| --- | --- | --- |",
           f"| 考题 | {len(a['ids'])} | {len(b['ids'])} |",
           f"| 漏洞 M | {a['M']} | {b['M']} |",
           f"| 有效候选 T / N | {sum(k in a['valid'] for k in a['groups']['T'])} / {sum(k in a['valid'] for k in a['groups']['N'])} | "
           f"{sum(k in b['valid'] for k in b['groups']['T'])} / {sum(k in b['valid'] for k in b['groups']['N'])} |",
           f"| T 组抓到的漏洞 k | {a['k']} | {b['k']} |",
           f"| k / M | {a['k'] / max(1, a['M']):.1%} | {b['k'] / max(1, b['M']):.1%} |",
           f"| 按同一通过线 | {a['verdict']} | {b['verdict']} |",
           f"| T − N（p） | {a['diff']:+d}（{a['p']:.4f}） | {b['diff']:+d}（{b['p']:.4f}） |", ""]
    both = union_of(b["sets"][x] for x in b["groups"]["T"] + b["groups"]["N"]) & b["gap"]
    if both:
        out += ["去掉后抓到的漏洞：", "", "| 漏洞 | T | N | 抓到它的候选 |", "| --- | --- | --- | --- |"]
        for bug in sorted(both):
            who = [x for x in b["groups"]["T"] + b["groups"]["N"] if bug in b["sets"][x]]
            out.append(f"| {bug} | {sum(x in b['groups']['T'] for x in who)} | {sum(x in b['groups']['N'] for x in who)} | "
                       f"{', '.join(who[:6])}{' …' if len(who) > 6 else ''} |")
        out.append("")
    out += ["这一节是看到结果后才加的，用的是同一次打分的数据，没有重跑候选；是否采信由检查点决定。", ""]
    return out


def report(data_path: Path, out_path: Path) -> int:
    rows = json.loads(CANDIDATES.read_text(encoding="utf-8"))
    data = json.loads(data_path.read_text(encoding="utf-8"))
    mut = json.loads(MUTANTS.read_text(encoding="utf-8")) if MUTANTS.exists() else None
    labels = None
    if mut:
        from phase2 import card_mutant_score as csc
        labels = csc.current_labels()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(render(rows, data, mut, labels).encode("utf-8"))
    a = analyze(rows, data)
    print(f"k = {a['k']}，M = {a['M']}：{a['verdict']}；T − N = {a['diff']:+d}，p = {a['p']:.4f} → {out_path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("seeds", help="列出种子")
    p = sub.add_parser("generate", help="调用模型（需要 N1N_API_KEY）")
    p.add_argument("--max-cost", type=float, default=MAX_COST)
    p.add_argument("--jobs", type=int, default=8)
    p.add_argument("--smoke", action="store_true", help=f"只发前 {SMOKE} 个请求（T、N 各 2）")
    p = sub.add_parser("falsify", help="解析 + 证伪器（容器）")
    p.add_argument("--jobs", type=int, default=14)
    p = sub.add_parser("score", help="在考题上打分（容器）")
    p.add_argument("--split", choices=("dev", "heldout"), required=True)
    p.add_argument("--jobs", type=int, default=14)
    p.add_argument("--limit", type=int, help="只打前 N 个考题（只用于 dev 调试）")
    p.add_argument("--frozen-commit", help=f"标签 {FROZEN_TAG} 指向的提交号（heldout 必须给）")
    p = sub.add_parser("mutants", help="次要结果：变异体打分（容器）")
    p.add_argument("--jobs", type=int, default=14)
    p = sub.add_parser("determinism", help="事后检查：每个考题的建库语句跑两次是否得到同一个库（容器）")
    p.add_argument("--jobs", type=int, default=14)
    p = sub.add_parser("report", help="写报告")
    p.add_argument("--data", type=Path, default=HELDOUT, help="打分结果（默认留出集）")
    p.add_argument("--out", type=Path, default=REPORT)
    a = ap.parse_args(argv)
    if a.cmd == "seeds":
        for s in seeds():
            print(f"{s['id']}\t{s['source']}\t{short(s['query'], 100)}")
        return 0
    if a.cmd == "generate":
        return generate(a.max_cost, a.jobs, a.smoke)
    if a.cmd == "falsify":
        return falsify(a.jobs)
    if a.cmd == "score":
        return score(a.split, a.jobs, a.limit, a.frozen_commit)
    if a.cmd == "mutants":
        return mutants(a.jobs)
    if a.cmd == "determinism":
        return determinism(a.jobs)
    return report(a.data, a.out)


if __name__ == "__main__":
    sys.exit(main())
