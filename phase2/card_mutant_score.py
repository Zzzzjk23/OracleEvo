"""用变异体考题给 2.1 的候选 oracle 打分，并做「自己卡 vs 别的卡」的交叉对照。不调用模型。

考题：card_mutants.py 写出的可观察变异体（含没有对应到卡的）。
候选：2.1 里开启思考的四组（任务卡 + 要求推广、整张任务卡、只给触发查询、什么都不给）过了证伪器的候选。
抓到 = 在某个库的某条查询上，候选的两侧在基线上相等、在变异体上不同（两边都不报错）。
每个变异体只在「它能被查询观察到的那些库」上比较，所有候选用同一批库。

交叉对照：候选 A 对「用卡 A 的补丁生成的变异体」的抓到率，减去它对「别的卡的变异体」的抓到率。
差为正说明任务卡带来了针对这张卡的信息。检验方法：在同一组条件内随机重排候选所属的卡（1 万次，种子固定），
看真实的平均差排在哪里。不需要事先给机制分类。

    python phase2/card_mutant_score.py run      # 在容器里；写 phase2/results/card_mutants/scores.json
    python phase2/card_mutant_score.py report   # 写 reports/2.0_card_mutant_score.md
    python phase2/card_mutant_score.py compare OLD.json   # 一致性核对：共有的变异体和候选上，抓到的对是否和旧结果相同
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

import yaml  # noqa: E402

from phase2 import generalize, mutant_probe as mp  # noqa: E402
from phase2 import oracle as oracle_mod  # noqa: E402
from phase2.query_parts import split_query  # noqa: E402
from phase2.query_pool import build_pool  # noqa: E402
from phase2.rescore import MAIN_GROUPS, relations_of, run_queries  # noqa: E402

RESULT = REPO_ROOT / "phase2" / "results" / "card_mutants" / "scores.json"
REPORT = REPO_ROOT / "reports" / "2.0_card_mutant_score.md"
CARD_DIR = REPO_ROOT / "phase2" / "card_mutants"
ROUNDS = 10000
SEED = 20261212
GROUP_NAMES = {"card_general": "任务卡 + 要求推广", "card": "给整张任务卡", "trigger": "只给触发查询", "none": "什么都不给"}


def load_mutants() -> list[dict]:
    """可观察变异体：id、二进制、能观察到它的库、负责生成它的卡（空 = 没有对应到卡）、现有 oracle 抓到哪些。"""
    sets = {}
    for name in ("llm", "mech", "mech2"):
        d = mp.RESULT_ROOT / name
        pre = "mech2:" if name == "mech2" else ""      # mech2 的编号和 mech 重叠，card_mutants 里加了前缀
        sets[name] = {"builds": {pre + b["id"]: b for b in json.loads((d / "builds.json").read_text(encoding="utf-8"))},
                      "runs": {pre + r["id"]: r for r in json.loads((d / "runs.json").read_text(encoding="utf-8"))["results"]}}
    out: dict[str, dict] = {}
    for p in sorted(CARD_DIR.glob("*.yaml")):
        doc = yaml.safe_load(p.read_text(encoding="utf-8"))
        for m in doc["mutants"]:
            s = sets[m["source"] if m["source"] in ("mech", "mech2") else "llm"]
            e = out.setdefault(m["id"], {"id": m["id"], "source": m["source"], "function": m["function"],
                                         "binary": s["builds"][m["id"]]["binary"],
                                         "databases": sorted(s["runs"][m["id"]]["diverge"]),
                                         "cards": set(), "existing": m["caught_by_existing_oracles"]})
            e["cards"].update(m["generated_from_cards"])
    return [{**m, "cards": sorted(m["cards"])} for m in out.values()]


def current_labels() -> dict[str, list[str]]:
    """phase2/card_mutants/ 里现在的「被哪些现有 oracle 抓到」标签。

    2026-12-13 修正了 mutant_probe 的 gap 阶段（以前变异体在任一查询上崩溃就丢掉整个库，少算了现有 oracle 的抓到），
    卡片随之重新生成。抓到的（候选，变异体）对与这个标签无关，所以汇总时读现在的标签，不必重跑打分；
    scores.json 里随结果存下的是打分当时的旧标签。"""
    out: dict[str, list[str]] = {}
    for p in sorted(CARD_DIR.glob("*.yaml")):
        for m in yaml.safe_load(p.read_text(encoding="utf-8"))["mutants"]:
            out.setdefault(m["id"], m["caught_by_existing_oracles"])
    return out


def with_current_labels(mutants: list[dict], labels: dict[str, list[str]]) -> list[dict]:
    missing = [m["id"] for m in mutants if m["id"] not in labels]
    if missing:
        raise SystemExit(f"phase2/card_mutants/ 里没有这些变异体：{missing[:5]}")
    return [{**m, "existing": labels[m["id"]]} for m in mutants]


def load_candidates() -> list[dict]:
    keep = {f"{run}/{cond}" for run, cond in MAIN_GROUPS}
    return [c for c in generalize.candidates() if f"{c['run']}/{c.get('condition')}" in keep]


def score_database(args: tuple[str, list[dict], list[dict]]) -> list[tuple[str, str]]:
    tid, mutants, cands = args
    tgt = next(t for t in generalize.targets()[0] if t["id"] == tid)
    base = str(mp.WORK / "base_sqlite3")
    setup = tgt["setup"]
    pool = build_pool(split_query(tgt["query"]), setup, relations_of(base, setup), f"{mp.SEED}/{tid}")
    oracles = {c["key"]: oracle_mod.Oracle(c["name"], tuple(tuple(p) for p in c["pairs"])) for c in cands}
    pairs = {k: [pair for q in pool for pair in oracle_mod.instantiate(o, q.slots())] for k, o in oracles.items()}
    texts = list(dict.fromkeys(side for ps in pairs.values() for pair in ps for side in pair))
    on_base = run_queries(base, setup, texts)
    # 只留下在基线上成立的对，再去跑变异体
    sound = {k: [(a, b) for a, b in ps if on_base[a] is not None and on_base[b] is not None and on_base[a] == on_base[b]]
             for k, ps in pairs.items()}
    need = list(dict.fromkeys(side for ps in sound.values() for pair in ps for side in pair))
    hits = []
    for m in mutants:
        got = run_queries(m["binary"], setup, need)
        for k, ps in sound.items():
            if any(got[a] is not None and got[b] is not None and got[a] != got[b] for a, b in ps):
                hits.append((k, m["id"]))
    return hits


def run(jobs: int) -> None:
    mutants, cands = load_mutants(), load_candidates()
    by_db: dict[str, list[dict]] = collections.defaultdict(list)
    for m in mutants:
        for tid in m["databases"]:
            by_db[tid].append(m)
    print(f"变异体 {len(mutants)} 个（对应到卡的 {sum(bool(m['cards']) for m in mutants)}），候选 {len(cands)} 个，"
          f"库 {len(by_db)} 个", flush=True)
    caught: set[tuple[str, str]] = set()
    with ProcessPoolExecutor(jobs) as ex:
        for i, hits in enumerate(ex.map(score_database, [(t, ms, cands) for t, ms in sorted(by_db.items())]), 1):
            caught.update(hits)
            if i % 10 == 0:
                print(f"{i}/{len(by_db)} 库", flush=True)
    RESULT.parent.mkdir(parents=True, exist_ok=True)
    RESULT.write_text(json.dumps({"mutants": mutants, "candidates": cands,
                                  "caught": sorted(caught)}, ensure_ascii=False), encoding="utf-8")
    print(f"抓到的（候选，变异体）对 {len(caught)} 个 → {RESULT}")


# ---------------------------------------------------------------- 汇总

def rates(c: dict, hit: set[tuple[str, str]], own: list[str], other: list[str]) -> tuple[float, float] | None:
    if not own or not other:
        return None
    return (sum((c["key"], m) in hit for m in own) / len(own), sum((c["key"], m) in hit for m in other) / len(other))


def mean_diff(cands: list[dict], labels: list[str], hit: set, mutants: list[dict]) -> tuple[float, int]:
    ds = []
    for c, card in zip(cands, labels):
        own = [m["id"] for m in mutants if card in m["cards"]]
        other = [m["id"] for m in mutants if m["cards"] and card not in m["cards"]]
        r = rates(c, hit, own, other)
        if r:
            ds.append(r[0] - r[1])
    return (sum(ds) / len(ds) if ds else 0.0), len(ds)


def perm_p(cands: list[dict], hit: set, mutants: list[dict]) -> tuple[float, float, int]:
    labels = [c["card"] for c in cands]
    real, n = mean_diff(cands, labels, hit, mutants)
    rng = random.Random(SEED)
    ge = 0
    for _ in range(ROUNDS):
        shuffled = labels[:]
        rng.shuffle(shuffled)
        ge += mean_diff(cands, shuffled, hit, mutants)[0] >= real - 1e-12
    return real, (ge + 1) / (ROUNDS + 1), n


def masks(cands: list[dict], hit: set, ids: list[str]) -> list[int]:
    """每个候选抓到的变异体，按 ids 的顺序压成位掩码。"""
    return [sum(1 << i for i, m in enumerate(ids) if (c["key"], m) in hit) for c in cands]


def union_size(ms: list[int], sel: list[int], keep: int) -> int:
    u = 0
    for i in sel:
        u |= ms[i]
    return bin(u & keep).count("1")


def diversity_section(cands: list[dict], mutants: list[dict], hit: set, order: list[str]) -> list[str]:
    """多样性对照：任务卡组合起来覆盖更广，是不是只因为候选更多样？不调用模型。"""
    ids = [m["id"] for m in mutants]
    keep_all = (1 << len(ids)) - 1
    keep_missed = sum(1 << i for i, m in enumerate(mutants) if not m["existing"])
    ms = masks(cands, hit, ids)
    idx = {g: [i for i, c in enumerate(cands) if c["condition"] == g] for g in order}
    n = min(len(v) for v in idx.values())
    rng = random.Random(SEED)
    L = ["", "## 多样性对照（不调用模型）", "",
         "问题：任务卡组「合起来」覆盖更广，是因为候选更多样，还是因为带了这张卡的信息？下面三步都只用 2.1 缓存的候选。", "",
         f"**1. 候选的多样性。** 「不同模板」= 候选里互不相同的 oracle 模板数；「每个候选平均抓到」是单个候选的强度。", "",
         "| 条件 | 候选 | 不同模板 | 每个候选平均抓到 | 合起来抓到（全部 / 现有 oracle 抓不到） |", "| --- | --- | --- | --- | --- |"]
    for g in order:
        cs = [cands[i] for i in idx[g]]
        distinct = len({json.dumps(c["pairs"], sort_keys=True) for c in cs})
        mean = sum(bin(ms[i]).count("1") for i in idx[g]) / max(1, len(cs))
        L.append(f"| {GROUP_NAMES[g]} | {len(cs)} | {distinct} | {mean:.1f} | "
                 f"{union_size(ms, idx[g], keep_all)} / {union_size(ms, idx[g], keep_missed)} |")
    L += ["", f"**2. 等规模比较。** 每组随机抽 {n} 个候选（不放回，2000 次），算合起来抓到几个。表里是均值，括号里是 5% 到 95% 分位。", "",
          "| 条件 | 全部变异体 | 现有 oracle 抓不到的 |", "| --- | --- | --- |"]
    for g in order:
        a, b = [], []
        for _ in range(2000):
            sel = rng.sample(idx[g], n)
            a.append(union_size(ms, sel, keep_all))
            b.append(union_size(ms, sel, keep_missed))
        a.sort(), b.sort()
        L.append(f"| {GROUP_NAMES[g]} | {sum(a) / len(a):.1f}（{a[100]}–{a[1900]}） | {sum(b) / len(b):.1f}（{b[100]}–{b[1900]}） |")
    L += ["", "**3. 置换检验。** 把两组候选合在一起，在每张卡内随机重排组别标签（1 万次，保持每组每卡的数量），"
          "看真实的「合起来抓到的数」之差排在哪里；单侧。主要检验是「现有 oracle 抓不到的」一列，五项一起做 Holm 校正，"
          "校正后 p < 0.05 算显著；「全部」一列是次要的，不校正。这一项最早是在 86 个变异体上看到结果后加的探索性分析，"
          "扩充到 378 个之前在 `logs/decisions.md` 里定为主要检验。", "",
          "| 对比 | 真实之差（全部） | p | 真实之差（现有抓不到的） | p | Holm 校正后 p |",
          "| --- | --- | --- | --- | --- | --- |"]
    rows = []
    for a_g, b_g in [("card_general", "none"), ("card", "none"), ("trigger", "none"), ("card_general", "trigger"),
                     ("card", "trigger")]:
        ia, ib = idx[a_g], idx[b_g]
        by_card: dict[str, list[int]] = collections.defaultdict(list)
        for i in ia + ib:
            by_card[cands[i]["card"]].append(i)
        out = []
        for keep in (keep_all, keep_missed):
            real = union_size(ms, ia, keep) - union_size(ms, ib, keep)
            ge = 0
            for _ in range(ROUNDS):
                ga, gb = [], []
                for card, members in by_card.items():
                    na = sum(cands[i]["card"] == card for i in ia)
                    sh = members[:]
                    rng.shuffle(sh)
                    ga += sh[:na]
                    gb += sh[na:]
                ge += union_size(ms, ga, keep) - union_size(ms, gb, keep) >= real
            out += [real, (ge + 1) / (ROUNDS + 1)]
        rows.append((a_g, b_g, out))
    adj = holm([r[2][3] for r in rows])
    for (a_g, b_g, out), q in zip(rows, adj):
        L.append(f"| {GROUP_NAMES[a_g]} − {GROUP_NAMES[b_g]} | {out[0]:+d} | {out[1]:.3f} | {out[2]:+d} | {out[3]:.3f} | {q:.3f} |")
    return L


def holm(ps: list[float]) -> list[float]:
    """Holm 逐步校正：按 p 从小到大，第 j 个乘以 (m − j)，再取累计最大值，上限 1。返回与输入同序。"""
    m = len(ps)
    order = sorted(range(m), key=lambda i: ps[i])
    out = [0.0] * m
    running = 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (m - rank) * ps[i]))
        out[i] = running
    return out


def report() -> None:
    data = json.loads(RESULT.read_text(encoding="utf-8"))
    mutants, cands = with_current_labels(data["mutants"], current_labels()), data["candidates"]
    stale = sum(sorted(m["existing"]) != sorted(old["existing"]) for m, old in zip(mutants, data["mutants"]))
    hit = {tuple(x) for x in data["caught"]}
    assigned = [m for m in mutants if m["cards"]]
    missed = [m["id"] for m in mutants if not m["existing"]]
    L = ["# 变异体考题上的 2.1 候选打分与交叉对照", "",
         "重算：`mingw32-make card-mutant-score`（不调用模型，容器内约 2 小时）；只重做汇总：`python phase2/card_mutant_score.py report`。"
         "本文件由 `phase2/card_mutant_score.py` 生成。", "",
         "「现有 oracle 抓不到」的标签读自 `phase2/card_mutants/`。2026-12-13 修正了变异体探针的 gap 阶段"
         "（以前变异体在任一查询上崩溃就丢掉整个库，少算了现有 oracle 的抓到），卡片随之重新生成；"
         f"与打分时存下的旧标签相比，有 {stale} 个变异体的标签变了。候选抓到的（候选，变异体）对与标签无关，没有重跑。"
         "修正前的本报告见提交 7a30ad8。", "",
         f"变异体 {len(mutants)} 个：对应到卡的 {len(assigned)} 个，没有对应到卡的 {len(mutants) - len(assigned)} 个；"
         f"其中现有 oracle（TLP、NoREC、EET、SubqueryBarrier、DistinctUnion、CountWrap）一个都抓不到的 {len(missed)} 个。"
         "每个变异体只在能观察到它的开发集库上比较，所有候选用同一批库。", "",
         "## 总体：各条件抓到多少变异体", "",
         "| 条件 | 候选 | 每个候选平均抓到 | 合起来抓到 | 合起来抓到（现有 oracle 抓不到的） |", "| --- | --- | --- | --- | --- |"]
    groups = collections.defaultdict(list)
    for c in cands:
        groups[c["condition"]].append(c)
    order = ["card_general", "card", "trigger", "none"]
    for g in order:
        cs = groups[g]
        per = [sum((c["key"], m["id"]) in hit for m in mutants) for c in cs]
        union = {m["id"] for m in mutants if any((c["key"], m["id"]) in hit for c in cs)}
        L.append(f"| {GROUP_NAMES[g]} | {len(cs)} | {sum(per) / max(1, len(cs)):.1f} | {len(union)}/{len(mutants)} | "
                 f"{len(union & set(missed))}/{len(missed)} |")
    L += ["", "## 交叉对照：自己卡的变异体 vs 别的卡的变异体", "",
          "每个候选的差 = 抓到「用自己卡的补丁生成的变异体」的比例 − 抓到「别的卡生成的变异体」的比例，取平均。"
          "p 值：在同一条件内随机重排候选所属的卡（1 万次），单侧。", "",
          "| 条件 | 有可比数据的候选 | 平均差 | p | 去掉写死的候选后：平均差 | p |", "| --- | --- | --- | --- | --- | --- |"]
    for g in order:
        cs = groups[g]
        real, p, n = perm_p(cs, hit, mutants)
        cs2 = [c for c in cs if not c.get("hardcoded_own")]
        real2, p2, n2 = perm_p(cs2, hit, mutants)
        L.append(f"| {GROUP_NAMES[g]} | {n} | {real:+.3f} | {p:.3f} | {real2:+.3f}（{n2} 个） | {p2:.3f} |")
    L += diversity_section(cands, mutants, hit, order)
    L += ["", "## 各卡：自己的变异体被自己卡的候选抓到几个", "",
          "| 卡 | 它的变异体 | 任务卡 + 要求推广 | 给整张任务卡 | 只给触发查询 | 什么都不给 |", "| --- | --- | --- | --- | --- | --- |"]
    for card in sorted({m for mm in assigned for m in mm["cards"]}):
        own = [m["id"] for m in assigned if card in m["cards"]]
        row = [f"{sum(any((c['key'], mid) in hit for c in groups[g] if c['card'] == card) for mid in own)}/{len(own)}"
               for g in order]
        L.append(f"| {card} | {len(own)} | " + " | ".join(row) + " |")
    L += ["", "格子里是：这张卡自己组的候选，合起来抓到了它的几个变异体。", "",
          "## 局限", "",
          "- 对应到卡的变异体不多（见上），按卡分层的结果只能看总体趋势。",
          "- 「自己卡的变异体」由该卡的补丁生成，但机制是否真的相同没有核实；差为正只能说明候选与这张卡有关联，不等于机制相同。",
          "- 一个变异体可能被几张卡各生成一次，此时它对这几张卡都算「自己的」。",
          "- 候选来自 2.1 的 150 个请求，没有为变异体重新生成。只在能观察到变异体的库上比较，且查询池没有聚合、窗口函数、复合查询。",
          "- 「什么都不给」组的卡标签只是请求编号，它的差应该接近 0，可当作检验的阴性对照。"]
    by_src = collections.Counter("模型" if m["source"].startswith("llm") else m["source"] for m in mutants)
    missed_src = collections.Counter("模型" if m["source"].startswith("llm") else m["source"]
                                     for m in mutants if not m["existing"])
    L += [f"- 变异体按来源：" + "、".join(f"{s} {by_src[s]} 个（现有 oracle 抓不到的 {missed_src[s]}）" for s in sorted(by_src))
          + "。mech、mech2 是在 C 源码上机械替换比较符、常量等，不代表真实 bug 的分布；多样性对照的结论主要来自机械变异体。",
          "- 一致性核对：共有的 86 个变异体上，抓到的（候选，变异体）对与扩充前逐个相同。重算："
          "`git show c3b3482:phase2/results/card_mutants/scores.json > old.json`，再 `python phase2/card_mutant_score.py compare old.json`。", ""]
    REPORT.write_text("\n".join(L), encoding="utf-8")
    print(f"报告 → {REPORT}")


def compare(old_path: Path) -> int:
    """一致性核对：把当前结果限定在旧结果也有的变异体和候选上，看抓到的（候选，变异体）对是否逐个相同。"""
    old = json.loads(old_path.read_text(encoding="utf-8"))
    new = json.loads(RESULT.read_text(encoding="utf-8"))
    om, nm = {m["id"] for m in old["mutants"]}, {m["id"] for m in new["mutants"]}
    oc, nc = {c["key"] for c in old["candidates"]}, {c["key"] for c in new["candidates"]}
    common_m, common_c = om & nm, oc & nc
    def restrict(caught):
        return {(k, m) for k, m in map(tuple, caught) if k in common_c and m in common_m}
    a, b = restrict(old["caught"]), restrict(new["caught"])
    print(f"变异体：旧 {len(om)}，新 {len(nm)}，共有 {len(common_m)}；候选：旧 {len(oc)}，新 {len(nc)}，共有 {len(common_c)}")
    print(f"共有部分抓到的对：旧 {len(a)}，新 {len(b)}，只在旧里 {len(a - b)}，只在新里 {len(b - a)}")
    return 0 if a == b else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="stage", required=True)
    r = sub.add_parser("run", help="给候选打分")
    r.add_argument("--jobs", type=int, default=16)
    sub.add_parser("report", help="写报告")
    c = sub.add_parser("compare", help="一致性核对：与旧的 scores.json 比较共有部分")
    c.add_argument("old", type=Path, help="旧的 scores.json，例如 git show <提交>:phase2/results/card_mutants/scores.json 存下的文件")
    a = ap.parse_args(argv)
    if a.stage == "run":
        run(a.jobs)
    elif a.stage == "compare":
        return compare(a.old)
    else:
        report()
    return 0


if __name__ == "__main__":
    sys.exit(main())
