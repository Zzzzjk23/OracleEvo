"""实验 2.1 重新打分：每个候选在每个目标 bug 上跑一批查询，按抓到多少个不同的 bug 计数。

和 generalize.py 的区别：
- 每个目标 bug 不只跑它的分歧查询，还跑同一数据库上的一批查询（phase2/query_pool.py）。
- 基线在 TLP、NoREC、EET 之外加三个不需要 WHERE 的手写 oracle（phase2/oracles_nowhere.yaml）。
- 主指标是一组请求合起来抓到几个「全部基线都漏掉」的 bug。

「抓到」：某条查询上，修复版两边相同、出错版两边不同，单独重跑两次结果一致，
且套在无关查询上抓不到（否则算写死）。只用开发集。不调用模型。只在容器里运行。

    python phase2/rescore.py            # 打分并写报告
    python phase2/rescore.py --report   # 只用已有打分结果重写报告
    python phase2/rescore.py --limit 4  # 只打前 4 个目标（调试用，不写结果）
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
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from phase2 import experiment21 as exp  # noqa: E402
from phase2 import falsifier  # noqa: E402
from phase2 import generalize  # noqa: E402
from phase2 import oracle as oracle_mod  # noqa: E402
from phase2.query_parts import split_query  # noqa: E402
from phase2.query_pool import N_RANDOM, N_VARIANT, build_pool  # noqa: E402
from refsem.run_coverage import binary_for  # noqa: E402
from tools import canon  # noqa: E402
from tools.run_sql import run_sql  # noqa: E402

RESULT = REPO_ROOT / "phase2" / "results" / "rescore" / "scores.json"
REPORT = REPO_ROOT / "reports" / "2.1_rescore.md"
NOWHERE = REPO_ROOT / "phase2" / "oracles_nowhere.yaml"
SEED = 20261210
CHUNK = 400
CHUNK_TIMEOUT = 20.0
CONFIRM_TRIES = 5       # 每个 (候选, bug) 最多复核几个抓到的实例
PERMUTATIONS = 10000
# (运行, 条件)：前四组每组 50 个请求，是主要比较
MAIN_GROUPS = [("card-general", "card_general"), ("full-think", "card"), ("full-think", "trigger"),
               ("full-think", "none")]
NOTHINK_GROUPS = [("full-nothink", c) for c in exp.CONDITIONS]
COMPARISONS = [("card_general", "none"), ("card", "none"), ("card_general", "card"), ("card_general", "trigger")]


def all_candidates() -> list[dict]:
    out = generalize.candidates()
    for o in oracle_mod.load_oracles(NOWHERE):
        out.append({"key": f"baseline/{o.name}", "run": "baseline", "name": o.name,
                    "pairs": [list(p) for p in o.pairs]})
    return out


def relations_of(binary: str, setup: list[str]) -> dict[str, list[str]]:
    """跑完建库语句后有哪些表和视图、各有哪些列。"""
    names_sql = ("SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' "
                 "UNION SELECT name FROM sqlite_temp_master WHERE type IN ('table','view') ORDER BY 1")
    r = run_sql(binary, [*setup, names_sql])
    names = [row.strip()[1:-1].replace("''", "'") for row in r.per_statement[-1].split("\n") if row.strip()]
    if not names:
        return {}
    r = run_sql(binary, [*setup, *(f"PRAGMA table_info({_literal(n)})" for n in names)])
    out = {}
    for name, text in zip(names, r.per_statement[len(setup):]):
        cols = []
        for line in text.split("\n"):
            fields = line.split(",")
            if len(fields) > 1 and fields[1].startswith("'"):
                cols.append(fields[1][1:-1].replace("''", "'"))
        out[name] = cols
    return out


def _literal(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def run_queries(binary: str, setup: list[str], queries: list[str]) -> dict[str, tuple | None]:
    """一批只读查询 → 每条的结果多重集；报错、超时或崩溃为 None。

    一次 CLI 调用跑一块；整块超时或崩溃时对半拆开，直到定位到出问题的那一条。
    """
    out: dict[str, tuple | None] = {}

    def go(block: list[str], timeout: float) -> None:
        r = run_sql(binary, [*setup, *block], timeout=timeout)
        if r.timed_out or r.returncode is None or r.returncode < 0:
            if len(block) == 1:
                out[block[0]] = None
                return
            half = len(block) // 2
            go(block[:half], timeout / 2 if timeout > 4 else timeout)
            go(block[half:], timeout / 2 if timeout > 4 else timeout)
            return
        for i, q in enumerate(block, len(setup)):
            out[q] = None if r.errors[i] else tuple(sorted(canon.rows(r.per_statement[i])))

    for start in range(0, len(queries), CHUNK):
        go(queries[start:start + CHUNK], CHUNK_TIMEOUT)
    return out


def confirm(buggy: str, fixed: str, setup: list[str], pair: tuple[str, str]) -> bool:
    """单独重跑两次，排除不确定的查询和批量执行带来的偶然结果。"""
    return all(oracle_mod.holds(fixed, setup, pair) is True and oracle_mod.holds(buggy, setup, pair) is False
               for _ in range(2))


def count_differing(binary: str, setup: list[str], pairs: list[tuple[str, str]]) -> int:
    """这些查询对里有几对在 binary 上两边结果不同。"""
    if not pairs:
        return 0
    got = run_queries(binary, setup, list(dict.fromkeys(side for pair in pairs for side in pair)))
    return sum(got[a] is not None and got[b] is not None and got[a] != got[b] for a, b in pairs)


def latest_alarms(items: list[tuple[int, tuple[str, str]]], on_latest: dict) -> tuple[int, list[str] | None]:
    """最新版上两边都成功执行、结果不同的查询对有几个，以及第一个这样的对。任一边报错不算。"""
    bad = [pair for _, pair in items
           if on_latest[pair[0]] is not None and on_latest[pair[1]] is not None and on_latest[pair[0]] != on_latest[pair[1]]]
    return len(bad), (list(bad[0]) if bad else None)


def score_target(args: tuple) -> dict:
    """args = (目标, 候选) 或 (目标, 候选, 是否在最新版上查误报)。最后一项默认否，和以前的打分完全相同。"""
    target, cands, *rest = args
    check_latest = bool(rest and rest[0])
    try:
        buggy = binary_for(target["git_buggy"], target["flags"])
        fixed = binary_for(target["git_fixed"], target["flags"])
    except RuntimeError as e:
        return {"id": target["id"], "error": str(e)[:300]}
    setup = target["setup"]
    pool = build_pool(split_query(target["query"]), setup, relations_of(fixed, setup), f"{SEED}/{target['id']}")
    oracles = {c["key"]: oracle_mod.Oracle(c["name"], tuple(tuple(p) for p in c["pairs"])) for c in cands}
    instances = {key: [(qi, pair) for qi, q in enumerate(pool) for pair in oracle_mod.instantiate(o, q.slots())]
                 for key, o in oracles.items()}
    texts = list(dict.fromkeys(side for items in instances.values() for _, pair in items for side in pair))
    on_fixed = run_queries(fixed, setup, texts)
    on_buggy = run_queries(buggy, setup, texts)

    latest = binary_for(falsifier.LATEST, [])
    on_latest = run_queries(latest, setup, texts) if check_latest else None
    results = {}
    for key, items in instances.items():
        applicable, false_alarms, hits, alarm_pairs = set(), set(), [], []
        for qi, (lhs, rhs) in items:
            a, b = on_fixed[lhs], on_fixed[rhs]
            if a is None or b is None:
                continue
            applicable.add(qi)
            if a != b:
                false_alarms.add(qi)
                alarm_pairs.append((lhs, rhs))
                continue
            c, d = on_buggy[lhs], on_buggy[rhs]
            if c is not None and d is not None and c != d:
                hits.append((qi, (lhs, rhs)))
        row = {"applicable": len(applicable), "false_alarms": len(false_alarms)}
        if on_latest is not None:
            row["latest_alarms"], row["latest_alarm_example"] = latest_alarms(items, on_latest)
        if hits:
            # 复核时每种来源都先试一个，这样能分别说出原查询是否抓得到
            first_by_source: dict[str, tuple] = {}
            for qi, pair in hits:
                first_by_source.setdefault(pool[qi].source, (qi, pair))
            confirmed = [s for s, (_, pair) in first_by_source.items() if confirm(buggy, fixed, setup, pair)]
            if not confirmed:
                tried = {pair for _, pair in first_by_source.values()}
                for qi, pair in [h for h in hits if h[1] not in tried][:CONFIRM_TRIES]:
                    if confirm(buggy, fixed, setup, pair):
                        confirmed = [pool[qi].source]
                        break
            if confirmed:
                row["caught"] = sorted(confirmed)
                row["hit_queries"] = len({qi for qi, _ in hits})
                row["hardcoded"] = falsifier.catches_neutral(oracles[key], buggy, fixed)
                row["alarms_on_latest"] = count_differing(latest, setup, alarm_pairs)
            else:
                row["unconfirmed"] = True
        results[key] = row
    return {"id": target["id"], "pool": dict(collections.Counter(q.source for q in pool)),
            "results": results}


def score(jobs: int, limit: int | None = None) -> dict:
    targets, funnel = generalize.targets()
    targets = targets[:limit]
    cands = all_candidates()
    print(f"{len(targets)} target bugs, {len(cands)} candidates", flush=True)
    results = []
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        for r in pool.map(score_target, [(t, cands) for t in targets]):
            results.append(r)
            n = sum("caught" in v for v in r.get("results", {}).values())
            print(f"{len(results)}/{len(targets)} {r['id']}: {n} candidates caught it", flush=True)
    return {"funnel": funnel, "seed": SEED, "candidates": cands, "targets": results}


# ------------------------------------------------------------------ 汇总

def catches(data: dict, original_only: bool = False, strict: bool = False,
            sound: bool = False) -> dict[str, set[str]]:
    """候选 key → 抓到的 bug（不算写死）。

    original_only：只认原分歧查询上抓到的。strict：候选在该 bug 的任何查询上冤枉过修复版就不算。
    sound：只去掉那些冤枉修复版的查询对在最新版上仍然两边不同的（说明 oracle 本身写错了）。
    """
    out: dict[str, set[str]] = collections.defaultdict(set)
    for t in data["targets"]:
        for key, r in t.get("results", {}).items():
            if "caught" not in r or r["hardcoded"]:
                continue
            if original_only and "original" not in r["caught"]:
                continue
            if strict and r["false_alarms"]:
                continue
            if sound and r.get("alarms_on_latest"):
                continue
            out[key].add(t["id"])
    return out


def union(keys, hit: dict[str, set[str]]) -> set[str]:
    return set().union(*(hit.get(k, set()) for k in keys))


def requests_of(run: str, condition: str) -> list[dict]:
    """某组的全部请求（含没过证伪器的，它们什么也抓不到）。"""
    rows = json.loads((exp.RESULTS / run / "evaluation.json").read_text(encoding="utf-8"))
    return [{"card": r["card"], "key": f"{run}/{r['card']}/{r['condition']}/{r['k']}",
             "passed": r["verdict"] == "passed"} for r in rows if r["condition"] == condition]


def union_permutation_p(a: list[tuple[str, set]], b: list[tuple[str, set]], rounds: int = PERMUTATIONS,
                        seed: int = SEED) -> float:
    """单侧置换检验：a 组合起来抓到的 bug 数是否高于 b 组。

    输入是每个请求的 (任务卡, 抓到的 bug)。零假设：同一张卡内，请求属于哪组无关。每轮在卡内打乱组别。
    """
    observed = len(set().union(*(s for _, s in a))) - len(set().union(*(s for _, s in b)))
    strata: dict[str, list] = collections.defaultdict(lambda: [0, []])
    for card, s in a:
        strata[card][0] += 1
        strata[card][1].append(s)
    for card, s in b:
        strata[card][1].append(s)
    rng = random.Random(seed)
    above = 0
    for _ in range(rounds):
        ua, ub = set(), set()
        for size, sets in strata.values():
            order = rng.sample(range(len(sets)), len(sets))
            for i in order[:size]:
                ua |= sets[i]
            for i in order[size:]:
                ub |= sets[i]
        above += len(ua) - len(ub) >= observed
    return (1 + above) / (1 + rounds)


def group_stats(run: str, condition: str, hit: dict[str, set[str]], missed: set[str]) -> dict:
    reqs = requests_of(run, condition)
    keys = [r["key"] for r in reqs]
    total, new = union(keys, hit), union(keys, hit) & missed
    return {"requests": len(reqs), "passed": sum(r["passed"] for r in reqs), "union": len(total),
            "union_new": len(new), "new_bugs": sorted(new),
            "mean": sum(len(hit.get(k, set())) for k in keys) / max(1, len(keys)),
            "finds_new": sum(bool(hit.get(k, set()) & missed) for k in keys)}


def leave_one_out(hit: dict[str, set[str]], missed: set[str]) -> list[str]:
    """逐个去掉一个 bug，看「抓到至少一个新 bug 的请求数」的第一名会不会换。返回会让它换的 bug。"""
    def leader(m: set[str]) -> str:
        counts = {c: group_stats(r, c, hit, m)["finds_new"] for r, c in MAIN_GROUPS}
        return max(counts, key=counts.get)

    top = leader(missed)
    return [b for b in sorted(missed) if leader(missed - {b}) != top]


def render(data: dict) -> str:
    scored = [t for t in data["targets"] if "results" in t]
    ids = {t["id"] for t in scored}
    cands = data["candidates"]
    old_base = [f"baseline/{o.name}" for o in oracle_mod.load_oracles()]
    new_base = [f"baseline/{o.name}" for o in oracle_mod.load_oracles(NOWHERE)]
    hit, hit_orig, hit_strict = catches(data), catches(data, original_only=True), catches(data, strict=True)
    missed = ids - union(old_base + new_base, hit)
    pool_total = collections.Counter()
    for t in scored:
        pool_total.update(t["pool"])
    n_queries = sum(pool_total.values())

    out = ["# 实验 2.1 重新打分：多查询、按 bug 计数", "",
           "重算：`mingw32-make rescore`（不调用模型）。本文件由 `phase2/rescore.py` 生成。", "",
           f"目标 bug {len(ids)} 个（开发集，不含任务卡用过的）。每个目标平均 {n_queries / max(1, len(ids)):.1f} 条查询"
           f"（原分歧查询 1 条，同一 FROM 的变体最多 {N_VARIANT} 条，同一数据库上的随机查询最多 {N_RANDOM} 条；"
           f"种子 {data['seed']}）。「抓到」不算写死的情况。", "",
           "## 基线", "",
           "| oracle | 需要 WHERE | 只用原查询 | 用全部查询 |", "| --- | --- | --- | --- |"]
    for keys, needs in ((old_base, "是"), (new_base, "否")):
        out += [f"| {k.split('/')[1]} | {needs} | {len(hit_orig.get(k, set()))} | {len(hit.get(k, set()))} |"
                for k in keys]
    out += [f"| TLP、NoREC、EET 合起来 | | {len(union(old_base, hit_orig))} | {len(union(old_base, hit))} |",
            f"| 六个合起来 | | {len(union(old_base + new_base, hit_orig))} | {len(union(old_base + new_base, hit))} |",
            "", f"六个基线用全部查询仍漏掉 {len(missed)} 个。下面的「新 bug」指这些。"]

    def table(groups) -> list[str]:
        rows = ["| 条件 | 请求 | 过证伪器 | **合起来抓到的新 bug** | 合起来抓到 | 每个请求平均抓到 | 抓到至少一个新 bug 的请求 |",
                "| --- | --- | --- | --- | --- | --- | --- |"]
        for run, cond in groups:
            s = group_stats(run, cond, hit, missed)
            rows.append(f"| {exp.CONDITION_NAMES[cond]} | {s['requests']} | {s['passed']} | **{s['union_new']}** | "
                        f"{s['union']} | {s['mean']:.1f} | {s['finds_new']} |")
        return rows

    out += ["", "## 主要结果：开启思考，每组 50 个请求", "", *table(MAIN_GROUPS), "",
            "主指标是「合起来抓到的新 bug」。按任务卡分层的单侧置换检验（运行前定下）：", "",
            "| 对比 | p 值 |", "| --- | --- |"]
    sets = {cond: [(r["card"], hit.get(r["key"], set()) & missed) for r in requests_of(run, cond)]
            for run, cond in MAIN_GROUPS}
    out += [f"| {exp.CONDITION_NAMES[a]} > {exp.CONDITION_NAMES[b]} | "
            f"{union_permutation_p(sets[a], sets[b]):.4f} |" for a, b in COMPARISONS]
    model_keys = [c["key"] for c in cands if c["run"] != "baseline"]
    everything = union(model_keys, hit) & missed
    out += ["", f"全部模型候选（含关闭思考的）合起来抓到 {len(everything)}/{len(missed)} 个新 bug。"]
    swing = leave_one_out(hit, missed)
    out += ["", "稳健性：逐个去掉一个新 bug，「抓到至少一个新 bug 的请求数」排第一的组" +
            (f"在去掉这些时会换：{'、'.join(swing)}。" if swing else "始终不变。")]

    out += ["", "## 各组抓到的新 bug", "", "| bug | " + " | ".join(exp.CONDITION_NAMES[c] for _, c in MAIN_GROUPS) +
            " |", "| --- |" + " --- |" * len(MAIN_GROUPS)]
    per_group = {c: requests_of(r, c) for r, c in MAIN_GROUPS}
    for bug in sorted(union([q["key"] for g in per_group.values() for q in g], hit) & missed):
        out.append(f"| {bug} | " + " | ".join(
            str(sum(bug in hit.get(q["key"], set()) for q in per_group[c])) for _, c in MAIN_GROUPS) + " |")
    out += ["", "格子里是该组有几个请求抓到它。"]

    out += ["", "## 关闭思考，每组 100 个请求", "", *table(NOTHINK_GROUPS)]

    out += ["", "## 敏感性", "",
            "| 条件 | 合起来抓到的新 bug | 只用原查询 | 严格口径（冤枉过修复版就不算） |", "| --- | --- | --- | --- |"]
    for run, cond in MAIN_GROUPS:
        keys = [r["key"] for r in requests_of(run, cond)]
        out.append(f"| {exp.CONDITION_NAMES[cond]} | {len(union(keys, hit) & missed)} | "
                   f"{len(union(keys, hit_orig) & missed)} | {len(union(keys, hit_strict) & missed)} |")
    out += ["", "三列的「新 bug」都是上面同一个集合。"]

    hit_sound = catches(data, sound=True)
    embedded = {c["key"] for c in cands if c.get("hardcoded_own")}
    out += ["", "## 事后核对（看到结果后加的，不改变上面的预定指标）", "",
            "- 去掉写错的：冤枉修复版的查询对在最新版上仍两边不同，说明 oracle 的等价关系本身不成立。"
            "只在修复版上不同、最新版上相同的，多半是那个历史版本上还有别的 bug。",
            "- 去掉嵌入原题的：在自己那张任务卡上被判为「写死」的候选，模板里带着触发原 bug 的 SQL。", "",
            "| 条件 | 合起来抓到的新 bug | 去掉写错的 | 去掉嵌入原题的 | 两者都去掉 |",
            "| --- | --- | --- | --- | --- |"]
    for run, cond in MAIN_GROUPS:
        keys = [r["key"] for r in requests_of(run, cond)]
        plain = [k for k in keys if k not in embedded]
        out.append(f"| {exp.CONDITION_NAMES[cond]} | {len(union(keys, hit) & missed)} | "
                   f"{len(union(keys, hit_sound) & missed)} | {len(union(plain, hit) & missed)} | "
                   f"{len(union(plain, hit_sound) & missed)} |")

    rows = [r for t in scored for k, r in t["results"].items() if not k.startswith("baseline/")]
    applicable = sum(r["applicable"] for r in rows)
    alarms = sum(r["false_alarms"] for r in rows)
    out += ["", "## 执行情况", "",
            f"- 模型候选套得上的（候选，bug，查询）组合 {applicable} 个，其中在修复版上两边不同的 "
            f"{alarms} 个（{alarms / max(1, applicable):.2%}）。",
            f"- 批量执行看似抓到、单独重跑不成立而丢弃的（候选，bug）对：{sum('unconfirmed' in r for r in rows)} 个。",
            "", "## 局限", "",
            "- 随机查询是简单的单表和两表查询，没有聚合、分组、复合查询和窗口函数。",
            "- 查询仍建在目标 bug 自己的数据库上，这个数据库是能触发该 bug 的，比真实随机测试容易。",
            "- 修复版是历史版本，上面可能还有别的 bug。", ""]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", type=int, default=12)
    ap.add_argument("--limit", type=int, help="只打前 N 个目标（调试用，不写结果和报告）")
    ap.add_argument("--report", action="store_true", help="只用已有打分结果重写报告")
    a = ap.parse_args(argv)
    if a.limit:
        data = score(a.jobs, a.limit)
        for t in data["targets"]:
            print(t["id"], t.get("pool"), t.get("error", ""))
        return 0
    if not a.report:
        data = score(a.jobs)
        RESULT.parent.mkdir(parents=True, exist_ok=True)
        RESULT.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    data = json.loads(RESULT.read_text(encoding="utf-8"))
    for t in data["targets"]:
        if "error" in t:
            print(f"{t['id']}: {t['error']}", file=sys.stderr)
    REPORT.write_text(render(data), encoding="utf-8", newline="\n")
    print(f"wrote {REPORT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
