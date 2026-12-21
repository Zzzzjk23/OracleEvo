"""让候选 oracle 在「随机查询 + 变异体」的环境里迭代改进，并在没见过的变异体上检验。

环境（全部由脚本判定，模型只写 oracle 模板）：
    训练变异体  在 whereLoopAddAll、generateSortTail、disableUnusedSubqueryResultColumns 里的可观察变异体
    留出变异体  在 sqlite3ExprCodeTarget、sqlite3ExprAnd、resolveExprStep、sqlite3ExprCompare、
                sqlite3GenerateIndexKey 里的可观察变异体。整个迭代过程从不展示，也不用于选择。
    反馈        对基线（正确版本）有没有误报；抓到几个训练变异体；没抓到的几个（改动、说明、一个区分例子）
起点是 2.1 里「什么都不给」的 8 个缓存候选。每轮让模型改写当前最好的那个，最多 5 轮。
适应度 = (对基线零误报, 抓到的训练变异体数)；新候选严格更好才替换。

三组对照，都在留出变异体上比较：
    seed      起点（一次性生成，没有反馈）
    iterated  迭代后的最好候选
    best-of-N 从 2.1 缓存的候选里随机抽 48 个（和迭代的调用数相同），按训练适应度选前 8（只选择，没有反馈）

    python phase2/iterate.py run --max-cost 2     # 需要 N1N_API_KEY；回复缓存，已有的不重发
    python phase2/iterate.py report
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import random
import re
import sys
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import yaml  # noqa: E402

from phase2 import card_mutant_score as csc  # noqa: E402
from phase2 import experiment21 as exp  # noqa: E402
from phase2 import generalize, mutant_llm as ml, mutant_probe as mp  # noqa: E402
from phase2 import oracle as oracle_mod  # noqa: E402
from phase2.query_parts import split_query  # noqa: E402
from phase2.query_pool import build_pool  # noqa: E402
from phase2.rescore import relations_of, run_queries  # noqa: E402

HELDOUT_FUNCTIONS = {"sqlite3ExprCodeTarget", "sqlite3ExprAnd", "resolveExprStep", "sqlite3ExprCompare",
                     "sqlite3GenerateIndexKey"}
RESULTS = REPO_ROOT / "phase2" / "results" / "iterate"
REPORT = REPO_ROOT / "reports" / "2.2_iterate.md"
SEED = 20261213
LINEAGES, ROUNDS, CONTROL_POOL, ROUNDS_PERM = 8, 5, 48, 10000
# 第一次运行（开启思考，max_tokens 16000）里 39/40 个回复被思考占满、没有答案，已归档到 raw_failed_run1；
# 现在关闭思考，输出上限 4000
CALL_EXTRA = {"thinking": {"type": "disabled"}}
CALL_MAX_TOKENS = 4000
ABORT_IF_INVALID_FRACTION = 0.5
SHOWN_MISSED = 6
MAX_FA_SHOWN = 2


# ---------------------------------------------------------------- 环境

def load_env() -> list[dict]:
    muts = csc.load_mutants()
    detail = {}
    for p in sorted(csc.CARD_DIR.glob("*.yaml")):
        for m in yaml.safe_load(p.read_text(encoding="utf-8"))["mutants"]:
            detail.setdefault(m["id"], m)
    for m in muts:
        m["detail"] = detail[m["id"]]
        m["split"] = "heldout" if m["function"] in HELDOUT_FUNCTIONS else "train"
    return muts


def short(rows, n=160) -> str:
    t = " | ".join(rows) if isinstance(rows, (list, tuple)) else str(rows)
    return t if len(t) <= n else t[:n] + "…"


def eval_db(args: tuple[str, list[dict], list[dict]]) -> dict:
    """一个库：每个候选的误报、以及它抓到这个库上哪些变异体。"""
    tid, mutants, cands = args
    tgt = next(t for t in generalize.targets()[0] if t["id"] == tid)
    base = str(mp.WORK / "base_sqlite3")
    setup = tgt["setup"]
    rel = relations_of(base, setup)
    if not rel:
        return {"hits": [], "fa": {}, "applicable": {}, "examples": {}}
    pool = build_pool(split_query(tgt["query"]), setup, rel, f"{mp.SEED}/{tid}")
    oracles = {c["key"]: oracle_mod.Oracle(c["name"], tuple(tuple(p) for p in c["pairs"])) for c in cands}
    pairs = {k: [pr for q in pool for pr in oracle_mod.instantiate(o, q.slots())] for k, o in oracles.items()}
    texts = list(dict.fromkeys(s for ps in pairs.values() for pr in ps for s in pr))
    on_base = run_queries(base, setup, texts)
    fa, applicable, examples, sound = {}, {}, {}, {}
    for k, ps in pairs.items():
        ok = [(a, b) for a, b in ps if on_base[a] is not None and on_base[b] is not None]
        bad = [(a, b) for a, b in ok if on_base[a] != on_base[b]]
        applicable[k], fa[k] = len(ok), len(bad)
        examples[k] = [{"database": tid, "lhs": a, "rhs": b, "lhs_result": short(on_base[a]),
                        "rhs_result": short(on_base[b])} for a, b in bad[:MAX_FA_SHOWN]]
        sound[k] = [(a, b) for a, b in ok if on_base[a] == on_base[b]]
    need = list(dict.fromkeys(s for ps in sound.values() for pr in ps for s in pr))
    hits = []
    for m in mutants:
        got = run_queries(m["binary"], setup, need)
        for k, ps in sound.items():
            if any(got[a] is not None and got[b] is not None and got[a] != got[b] for a, b in ps):
                hits.append((k, m["id"]))
    return {"hits": hits, "fa": fa, "applicable": applicable, "examples": examples}


def evaluate(ex: ProcessPoolExecutor, cands: list[dict], mutants: list[dict], all_dbs: list[str]) -> dict[str, dict]:
    by_db: dict[str, list[dict]] = collections.defaultdict(list)
    for m in mutants:
        for t in m["databases"]:
            by_db[t].append({"id": m["id"], "binary": m["binary"]})
    out = {c["key"]: {"caught": set(), "fa": 0, "applicable": 0, "fa_examples": []} for c in cands}
    for r in ex.map(eval_db, [(t, by_db.get(t, []), cands) for t in all_dbs]):
        for k, mid in r["hits"]:
            out[k]["caught"].add(mid)
        for k in out:
            out[k]["fa"] += r["fa"].get(k, 0)
            out[k]["applicable"] += r["applicable"].get(k, 0)
            out[k]["fa_examples"] += r["examples"].get(k, [])
    return out


def fitness(ev: dict, train_ids: set[str]) -> tuple[int, int]:
    return (int(ev["fa"] == 0), len(ev["caught"] & train_ids))


# ---------------------------------------------------------------- 提示词

def render_oracle(c: dict) -> str:
    return "```yaml\n" + yaml.safe_dump({"name": c["name"], "pairs": [{"lhs": a, "rhs": b} for a, b in c["pairs"]]},
                                        sort_keys=False, allow_unicode=True, width=120) + "```"


def feedback_prompt(best: dict, ev: dict, train: list[dict], rng: random.Random, note: str) -> str:
    caught = ev["caught"] & {m["id"] for m in train}
    missed = [m for m in train if m["id"] not in caught]
    shown = rng.sample(missed, min(SHOWN_MISSED, len(missed)))
    parts = ["You are improving a test oracle. Below is your current oracle and the result of running it in a "
             "test environment. Revise it so that it catches more of the seeded bugs while staying correct.", "",
             "## Current oracle", render_oracle(best), "", "## Result on the CORRECT build"]
    if ev["fa"]:
        parts.append(f"FALSE ALARMS: on {ev['fa']} of {ev['applicable']} instantiated query pairs the two sides "
                     "returned different results although the build is correct. This oracle is wrong as stated "
                     "and must be fixed first. Examples:")
        for e in ev["fa_examples"][:MAX_FA_SHOWN]:
            parts.append(f"- lhs: {e['lhs'][:500]}\n  rhs: {e['rhs'][:500]}\n  lhs result: {e['lhs_result']}\n"
                         f"  rhs result: {e['rhs_result']}")
    else:
        parts.append(f"No false alarms on {ev['applicable']} instantiated query pairs.")
    parts += ["", "## Seeded bugs (mutants of SQLite's source code; the oracle is run against each)",
              f"Your oracle catches {len(caught)} of {len(train)} training mutants. Some that it does NOT catch "
              f"({len(shown)} of {len(missed)} shown):"]
    for m in shown:
        d, ex_ = m["detail"], m["detail"]["examples"][0]
        setup = " ".join(s[:160] for s in ex_["setup"][:5])
        parts.append(f"- function `{m['function']}`: `{short([d['edit']['old']], 140)}` -> `{short([d['edit']['new']], 140)}`"
                     f"{'. ' + d['explanation'][:200] if d.get('explanation') else ''}\n"
                     f"  example: setup `{setup}` query `{ex_['query'][:300]}` -> correct: {short(ex_['baseline'], 100)}; "
                     f"mutant: {short(ex_['mutant'], 100)}")
    parts += ["", note,
              "Your oracle will finally be judged on OTHER seeded bugs that you cannot see, so write a general "
              "rewrite rule that works for any table and predicate. Do not hard-code these examples.",
              "Answer with exactly one YAML code block."]
    return "\n".join(parts)


# ---------------------------------------------------------------- 迭代

def load_seeds() -> list[dict]:
    pool = [c for c in generalize.candidates() if c["run"] == "full-think" and c.get("condition") == "none"]
    return sorted(pool, key=lambda c: c["key"])[:LINEAGES]


def call(item: dict, key: str, budget: ml.Budget, failed: list[str]) -> dict | None:
    path = RESULTS / "raw" / f"{item['stem']}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    messages = [{"role": "system", "content": exp.SYSTEM}, {"role": "user", "content": item["prompt"]}]
    amount = ml.worst_case(sum(len(m["content"]) for m in messages), CALL_MAX_TOKENS)
    if not budget.reserve(amount):
        failed.append(f"{item['stem']}: 费用上限，跳过")
        return None
    actual = 0.0
    try:
        resp = ml.call_model(messages, key, max_tokens=CALL_MAX_TOKENS, extra=CALL_EXTRA)
        actual = ml.cost(resp["usage"])
        rec = {"stem": item["stem"], "messages": messages, "response": resp}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rec, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
        return rec
    except RuntimeError as e:
        failed.append(f"{item['stem']}: {e}")
        return None
    finally:
        budget.settle(amount, actual)


def run(max_cost: float, jobs: int) -> int:
    key = os.environ.get(ml.KEY_ENV)
    if not key:
        print(f"环境变量 {ml.KEY_ENV} 没有设置", file=sys.stderr)
        return 2
    env = load_env()
    train = [m for m in env if m["split"] == "train"]
    train_ids = {m["id"] for m in train}
    all_dbs = [t["id"] for t in generalize.targets()[0]]
    print(f"训练变异体 {len(train)}（其中现有 oracle 抓不到 {sum(not m['existing'] for m in train)}），"
          f"留出变异体 {len(env) - len(train)}", flush=True)
    raw = RESULTS / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    spent = sum(ml.cost(json.loads(p.read_text(encoding='utf-8'))["response"]["usage"])
                for p in RESULTS.glob("raw*/*.json"))        # 含归档的失败那次，总额仍受同一个上限约束
    budget = ml.Budget(max_cost, spent)
    failed: list[str] = []
    seeds = load_seeds()
    state = [{"seed": s, "best": s, "history": []} for s in seeds]
    with ProcessPoolExecutor(jobs) as ex:
        evs = evaluate(ex, seeds, train, all_dbs)
        for st in state:
            st["best_ev"] = evs[st["seed"]["key"]]
            st["history"].append({"round": 0, "fitness": fitness(st["best_ev"], train_ids), "status": "seed"})
        print("起点适应度：", [fitness(st["best_ev"], train_ids) for st in state], flush=True)
        for r in range(1, ROUNDS + 1):
            items = []
            for i, st in enumerate(state):
                rng = random.Random(f"{SEED}/{i}/{r}")
                note = st.pop("note", "")
                items.append({"stem": f"L{i}_r{r}", "lineage": i,
                              "prompt": feedback_prompt(st["best"], st["best_ev"], train, rng, note)})
            with ThreadPoolExecutor(jobs) as pool:
                recs = list(pool.map(lambda it: call(it, key, budget, failed), items))
            new = []
            for it, rec in zip(items, recs):
                st = state[it["lineage"]]
                if rec is None:
                    st["history"].append({"round": r, "status": "no-reply"})
                    continue
                try:
                    o = exp.extract_oracle(rec["response"]["choices"][0]["message"].get("content") or "")
                except oracle_mod.InvalidOracle as e:
                    st["history"].append({"round": r, "status": f"invalid: {e}"})
                    st["note"] = f"Your previous attempt was rejected as invalid ({e}). Follow the format rules."
                    continue
                c = {"key": f"L{it['lineage']}_r{r}", "name": o.name, "pairs": [list(p) for p in o.pairs]}
                new.append((it["lineage"], c))
            if new:
                evs = evaluate(ex, [c for _, c in new], train, all_dbs)
                for i, c in new:
                    st, ev = state[i], evs[c["key"]]
                    f_new, f_old = fitness(ev, train_ids), fitness(st["best_ev"], train_ids)
                    better = f_new > f_old
                    st["history"].append({"round": r, "fitness": f_new, "status": "improved" if better else "kept"})
                    if better:
                        st["best"], st["best_ev"] = c, ev
                    else:
                        st["note"] = "Your last revision did not improve on the oracle above; try a different idea."
            bad = sum(1 for st in state if st["history"][-1]["status"].startswith(("invalid", "no-reply")))
            if bad / len(state) > ABORT_IF_INVALID_FRACTION:
                print(f"第 {r} 轮有 {bad}/{len(state)} 条线没有得到有效回复，停止（检查输出上限和思考设置）", file=sys.stderr)
                return 1
            print(f"第 {r} 轮：当前最好适应度 {[fitness(s['best_ev'], train_ids) for s in state]}，"
                  f"累计费用上界 ${budget.spent:.3f}", flush=True)
        # 对照：从缓存候选里抽 CONTROL_POOL 个，按训练适应度选前 LINEAGES 个
        seed_keys = {s["key"] for s in seeds}
        cached = [c for c in generalize.candidates() if c["run"] == "full-think" and c.get("condition") in ("none", "trigger")
                  and c["key"] not in seed_keys]
        picked = random.Random(SEED).sample(cached, min(CONTROL_POOL, len(cached)))
        pev = evaluate(ex, picked, train, all_dbs)
        control = sorted(picked, key=lambda c: fitness(pev[c["key"]], train_ids), reverse=True)[:LINEAGES]
        arms = {"seed": [s["seed"] for s in state], "iterated": [s["best"] for s in state], "best_of_n": control}
        final = {}
        for arm, cs in arms.items():
            e = evaluate(ex, cs, env, all_dbs)
            final[arm] = [{"key": c["key"], "name": c["name"], "pairs": c["pairs"], "fa": e[c["key"]]["fa"],
                           "applicable": e[c["key"]]["applicable"], "caught": sorted(e[c["key"]]["caught"])} for c in cs]
    out = {"mutants": [{"id": m["id"], "split": m["split"], "function": m["function"], "existing": m["existing"]}
                       for m in env],
           "history": [s["history"] for s in state], "arms": final, "spent_upper_bound": budget.spent,
           "failed": failed}
    (RESULTS / "results.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"完成，累计费用上界 ${budget.spent:.3f}；失败 {len(failed)}")
    for f in failed:
        print(f, file=sys.stderr)
    return 0


# ---------------------------------------------------------------- 报告

def perm_p(a: list[float], b: list[float], paired: bool) -> float:
    rng = random.Random(SEED)
    real = sum(a) / len(a) - sum(b) / len(b)
    ge = 0
    for _ in range(ROUNDS_PERM):
        if paired:
            d = [(x - y) * rng.choice((-1, 1)) for x, y in zip(a, b)]
            ge += sum(d) / len(d) >= real - 1e-12
        else:
            pool = a + b
            rng.shuffle(pool)
            ge += sum(pool[:len(a)]) / len(a) - sum(pool[len(a):]) / len(b) >= real - 1e-12
    return (ge + 1) / (ROUNDS_PERM + 1)


def report() -> None:
    d = json.loads((RESULTS / "results.json").read_text(encoding="utf-8"))
    # 「现有 oracle 抓不到」读现在的卡片标签（2026-12-13 修正 gap 阶段后重新生成）；迭代的适应度不用这个标签，所以不必重跑
    labels = csc.current_labels()
    stale = sum(sorted(labels[m["id"]]) != sorted(m["existing"]) for m in d["mutants"])
    ms = {m["id"]: m for m in csc.with_current_labels(d["mutants"], labels)}
    split = {s: {i for i, m in ms.items() if m["split"] == s} for s in ("train", "heldout")}
    missed = {i for i, m in ms.items() if not m["existing"]}
    names = {"seed": "起点（一次性，无反馈）", "iterated": "迭代后", "best_of_n": "从 48 个里按训练适应度选"}
    L = ["# 实验 2.2：在变异体环境里迭代改进", "",
         "重算：`mingw32-make iterate`（调用模型，需 N1N_API_KEY）；只重做汇总：`python phase2/iterate.py report`。"
         "本文件由 `phase2/iterate.py` 生成。", "",
         f"训练变异体 {len(split['train'])} 个，留出变异体 {len(split['heldout'])} 个（留出的从未展示给模型，也没用于选择）；"
         f"其中现有 oracle 抓不到的：训练 {len(split['train'] & missed)}、留出 {len(split['heldout'] & missed)}。"
         "「无误报」= 在正确版本上对全部开发集库的所有查询对都两边相等。", "",
         "「现有 oracle 抓不到」的标签读自 `phase2/card_mutants/`：2026-12-13 修正了变异体探针的 gap 阶段"
         "（以前变异体在任一查询上崩溃就丢掉整个库，少算了现有 oracle 的抓到），卡片随之重新生成，"
         f"与运行时存下的旧标签相比有 {stale} 个变异体变了。迭代用的适应度不含这个标签，模型调用和打分都没有重做。"
         "修正前的本报告见提交 7a30ad8。", "",
         f"累计费用上界 ${d['spent_upper_bound']:.3f}（价格为假定值）。", "",
         "## 留出变异体上的结果", "",
         "| 组 | 候选 | 无误报 | 每个候选平均抓到（留出） | 合起来抓到（留出） | 其中现有 oracle 抓不到的 | 每个候选平均抓到（训练） |",
         "| --- | --- | --- | --- | --- | --- | --- |"]
    per = {}
    for arm, cs in d["arms"].items():
        held = [len(set(c["caught"]) & split["heldout"]) for c in cs]
        tr = [len(set(c["caught"]) & split["train"]) for c in cs]
        per[arm] = held
        u = set().union(*(set(c["caught"]) for c in cs)) & split["heldout"]
        L.append(f"| {names[arm]} | {len(cs)} | {sum(c['fa'] == 0 for c in cs)} | {sum(held) / len(cs):.1f} | "
                 f"{len(u)}/{len(split['heldout'])} | {len(u & missed)}/{len(split['heldout'] & missed)} | "
                 f"{sum(tr) / len(cs):.1f} |")
    L += ["", "检验（每个候选在留出变异体上抓到的个数，单侧，1 万次置换，种子固定）：", "",
          "| 对比 | 均值之差 | p |", "| --- | --- | --- |"]
    a, b, c = per["iterated"], per["seed"], per["best_of_n"]
    L.append(f"| 迭代后 − 起点（同一条线配对，符号翻转） | {sum(a) / len(a) - sum(b) / len(b):+.2f} | {perm_p(a, b, True):.3f} |")
    L.append(f"| 迭代后 − 按训练适应度选的（不配对） | {sum(a) / len(a) - sum(c) / len(c):+.2f} | {perm_p(a, c, False):.3f} |")
    L += ["", "## 训练过程", "", "| 轮次 | " + " | ".join(f"线{i}" for i in range(len(d["history"]))) + " |",
          "| --- | " + " | ".join("---" for _ in d["history"]) + " |"]
    for r in range(ROUNDS + 1):
        row = []
        for h in d["history"]:
            e = next((x for x in h if x["round"] == r), None)
            row.append("-" if e is None else (f"{e['fitness'][1]}{'' if e['fitness'][0] else '✗'} {e['status'][:3]}"
                                              if "fitness" in e else e["status"][:10]))
        L.append(f"| {r} | " + " | ".join(row) + " |")
    L += ["", "格子里：训练变异体抓到的个数（✗ = 有误报）与该轮状态（imp 改进、kep 保持、see 起点、inv 无效）。", "",
          "## 局限", "",
          "- 8 条线，样本很小；留出变异体只有几十个，现有 oracle 抓不到的更少，只能看趋势。",
          "- 留出变异体来自不同的函数，但模型改写时仍可能学到变异体的共性（比较符、常量改动等），这是否算「泛化」要谨慎。",
          "- 反馈里展示的是训练变异体的改动和例子，等于给了模型具体 bug；和 2.1「给触发查询」的信息量不同，不可直接比较。",
          "- 起点候选来自 deepseek-flash，迭代用 n1n 网关的 deepseek-v4.1-flash，两者不是同一个模型。",
          "- 查询池没有聚合、窗口函数和复合查询；编译为 -O0。", ""]
    REPORT.write_text("\n".join(L), encoding="utf-8")
    print(f"报告 → {REPORT}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="stage", required=True)
    r = sub.add_parser("run", help="迭代并评测（调用模型）")
    r.add_argument("--max-cost", type=float, default=2.0, help="费用上限（美元，按假定价格）")
    r.add_argument("--jobs", type=int, default=8)
    sub.add_parser("report", help="写报告")
    a = ap.parse_args(argv)
    mp.use_set("llm")
    return run(a.max_cost, a.jobs) if a.stage == "run" else (report() or 0)


if __name__ == "__main__":
    sys.exit(main())
