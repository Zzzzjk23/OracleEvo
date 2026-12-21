"""实验 2.1 的推广性检验：候选 oracle 能不能抓到语料里别的 bug。

目标：开发集里除 10 张任务卡以外、分歧查询能切成模板槽位的 bug（留出集不碰）。
把每个过了证伪器的候选套到目标 bug 的分歧查询上，修复版上成立、出错版上不成立才算抓到。
抓到时再套到无关查询上，仍然抓到的记为「写死」。TLP、NoREC、EET 在同一批目标上跑一遍作参照。
「相关 bug」指补丁和候选的来源任务卡改了同一个引擎函数。

不调用模型。只在容器里运行。

    python phase2/generalize.py            # 打分并写报告
    python phase2/generalize.py --report   # 只用已有打分结果重写报告
"""
from __future__ import annotations

import argparse
import collections
import csv
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from phase2 import experiment21 as exp  # noqa: E402
from phase2 import falsifier  # noqa: E402
from phase2 import oracle as oracle_mod  # noqa: E402
from phase2.query_parts import split_query  # noqa: E402
from refsem.run_coverage import binary_for, bug_ids, load_bug  # noqa: E402

RUNS = {"full-think": "开启思考", "full-nothink": "关闭思考"}
REVISED_RUN = "card-general"  # 修订提示词后只重跑任务卡组（开启思考）
RESULT = REPO_ROOT / "phase2" / "results" / "generalize" / "scores.json"
REPORT = REPO_ROOT / "reports" / "2.1_generalize.md"


def card_ids() -> set[str]:
    return {p.stem for p in (REPO_ROOT / "phase2" / "cards").glob("*.yaml")}


def engine_functions() -> dict[str, set[str]]:
    out: dict[str, set[str]] = collections.defaultdict(set)
    with open(REPO_ROOT / "phase1" / "results" / "bug_functions.csv", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            if r["function"].startswith("src/"):
                out[r["bug_id"]].add(r["function"])
    return dict(out)


def targets() -> tuple[list[dict], dict[str, int]]:
    corpus = REPO_ROOT / "corpus"
    dev = bug_ids(corpus, "dev")
    others = [i for i in dev if i not in card_ids()]
    out = []
    for bug_id in others:
        bug = load_bug(corpus, bug_id)
        d = bug["repro"]["diverging_query"] - 1
        if split_query(bug["statements"][d]):
            out.append({"id": bug_id, "setup": bug["statements"][:d], "query": bug["statements"][d],
                        "git_buggy": bug["fix"]["git_buggy"], "git_fixed": bug["fix"]["git_fixed"],
                        "flags": bug["build"]["flags"]})
    return out, {"开发集": len(dev), "去掉任务卡用过的": len(others), "且分歧查询能切成模板槽位": len(out)}


def candidates() -> list[dict]:
    """两次全量实验里过了证伪器的候选，加上三个现有 oracle。"""
    out = []
    for run in [*RUNS, REVISED_RUN]:
        path = exp.RESULTS / run / "evaluation.json"
        if not path.exists():
            continue
        for r in json.loads(path.read_text(encoding="utf-8")):
            if r["verdict"] == "passed":
                out.append({"key": f"{run}/{r['card']}/{r['condition']}/{r['k']}", "run": run, "card": r["card"],
                            "condition": r["condition"], "name": r["name"], "pairs": r["pairs"],
                            "own_success": exp.success(r), "hardcoded_own": bool(r.get("caught_neutral"))})
    for o in oracle_mod.load_oracles():
        out.append({"key": f"baseline/{o.name}", "run": "baseline", "name": o.name,
                    "pairs": [list(p) for p in o.pairs]})
    return out


def score_target(args: tuple[dict, list[dict]]) -> dict:
    target, cands = args
    try:
        buggy = binary_for(target["git_buggy"], target["flags"])
        fixed = binary_for(target["git_fixed"], target["flags"])
    except RuntimeError as e:
        return {"id": target["id"], "error": str(e)[:300]}
    outcomes: collections.Counter = collections.Counter()
    caught = {}
    for c in cands:
        o = oracle_mod.Oracle(c["name"], tuple(tuple(p) for p in c["pairs"]))
        verdict = oracle_mod.judge(o, target["setup"], target["query"], buggy, fixed)
        outcomes[verdict] += 1
        if verdict == oracle_mod.CAUGHT:
            caught[c["key"]] = {"hardcoded": falsifier.catches_neutral(o, buggy, fixed)}
    return {"id": target["id"], "caught": caught, "outcomes": dict(outcomes)}


def score(jobs: int) -> dict:
    tgts, funnel = targets()
    cands = candidates()
    print(f"{len(tgts)} target bugs, {len(cands)} candidates", flush=True)
    results = []
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        for r in pool.map(score_target, [(t, cands) for t in tgts]):
            results.append(r)
            print(f"{len(results)}/{len(tgts)} {r['id']}: {len(r.get('caught', {}))} caught", flush=True)
    return {"funnel": funnel, "candidates": cands, "targets": results}


def catches(data: dict, include_hardcoded: bool = False) -> dict[str, set[str]]:
    """候选 key → 它抓到的目标 bug。默认不算写死的抓到。"""
    out: dict[str, set[str]] = collections.defaultdict(set)
    for t in data["targets"]:
        for key, info in t.get("caught", {}).items():
            if include_hardcoded or not info["hardcoded"]:
                out[key].add(t["id"])
    return out


def related_rate(cands: list[dict], hit: dict[str, set[str]], target_ids: list[str],
                 funcs: dict[str, set[str]]) -> dict[str, tuple[int, int]]:
    """按「目标和来源任务卡是否改了同一个函数」分开数 (抓到, 总对数)。"""
    out = {"related": [0, 0], "unrelated": [0, 0]}
    for c in cands:
        for t in target_ids:
            group = "related" if funcs.get(c["card"], set()) & funcs.get(t, set()) else "unrelated"
            out[group][1] += 1
            out[group][0] += t in hit.get(c["key"], set())
    return {k: (a, b) for k, (a, b) in out.items()}


def percent(pair: tuple[int, int]) -> str:
    a, b = pair
    return f"{a}/{b}（{a / b:.1%}）" if b else "0/0"


def revision_rows() -> list[dict]:
    """修订实验要比较的全部请求（含没过证伪器的），每组分母相同。"""
    rows = []
    for run in ("full-think", REVISED_RUN):
        path = exp.RESULTS / run / "evaluation.json"
        if not path.exists():
            return []
        for r in json.loads(path.read_text(encoding="utf-8")):
            rows.append({**r, "key": f"{run}/{r['card']}/{r['condition']}/{r['k']}"})
    return rows


def render_revision(data: dict, rows: list[dict]) -> list[str]:
    ids = {t["id"] for t in data["targets"] if "caught" in t}
    hit = catches(data)
    base = set().union(*(hit.get(c["key"], set()) for c in data["candidates"] if c["run"] == "baseline"))
    missed = ids - base

    def finds_new(r: dict) -> bool:
        return bool(hit.get(r["key"], set()) & missed)

    out = ["", "## 修订任务卡提示词之后", "",
           "「任务卡 + 要求推广」给模型的信息和原任务卡组相同，只把结尾换成要求针对一类机制、不许照抄触发语句。"
           "其余三行是开启思考那次实验。主指标（跑之前定下）：过证伪器且抓到至少一个现有三个 oracle 漏掉的别的 bug "
           "的请求比例。", "",
           "| 条件 | 请求 | 过证伪器 | 抓到别的 bug | **抓到现有方法漏掉的** | 合起来抓到 | 其中漏掉的 | 在原卡上成功（写死） |",
           "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    order = ["card_general", "card", "trigger", "none"]
    for cond in order:
        g = [r for r in rows if r["condition"] == cond]
        u = set().union(*(hit.get(r["key"], set()) for r in g))
        own = [r for r in g if exp.success(r)]
        out.append(f"| {exp.CONDITION_NAMES[cond]} | {len(g)} | {sum(r['verdict'] == 'passed' for r in g)} | "
                   f"{sum(bool(hit.get(r['key'])) for r in g)} | **{sum(map(finds_new, g))}** | {len(u)} | "
                   f"{len(u & missed)} | {len(own)}（{sum(r.get('caught_neutral', False) for r in own)}） |")
    out += ["", "按任务卡分层的单侧置换检验（主指标），「任务卡 + 要求推广」高于：", ""]
    out += [f"- {exp.CONDITION_NAMES[b]}：p = {exp.permutation_p(rows, 'card_general', b, metric=finds_new):.4f}"
            for b in order[1:]]
    return out


def render(data: dict, funcs: dict[str, set[str]], revision: list[dict] | None = None) -> str:
    scored = [t for t in data["targets"] if "caught" in t]
    ids = [t["id"] for t in scored]
    cands = data["candidates"]
    hit = catches(data)
    hit_all = catches(data, include_hardcoded=True)

    def union(group: list[dict], table: dict[str, set[str]]) -> set[str]:
        return set().union(*(table.get(c["key"], set()) for c in group))

    baselines = [c for c in cands if c["run"] == "baseline"]
    base_union = union(baselines, hit)
    out = ["# 实验 2.1 推广性检验：能不能抓到别的 bug", "",
           "重算：`mingw32-make generalize`。本文件由 `phase2/generalize.py` 生成。", "",
           "## 目标 bug", "", "| 步骤 | bug 数 |", "| --- | --- |"]
    out += [f"| {k} | {v} |" for k, v in data["funnel"].items()]
    out += [f"| 且两版都能构建 | {len(ids)} |", "",
            "每个候选只套在目标 bug 的那一条触发查询上。除非另外说明，「抓到」都不算写死的情况。", "",
            "## 现有 oracle（参照）", "", "| oracle | 抓到的 bug 数 |", "| --- | --- |"]
    out += [f"| {c['name']} | {len(hit.get(c['key'], set()))} |" for c in baselines]
    out += [f"| 三个合起来 | {len(base_union)} |"]
    for run, label in RUNS.items():
        out += ["", f"## 模型提的候选：{label}（{run}）", "",
                "| 条件 | 过证伪器的候选 | 至少抓到 1 个别的 bug 的候选 | 合起来抓到的 bug | "
                "其中现有三个 oracle 没抓到的 | 算上写死的合计 |",
                "| --- | --- | --- | --- | --- | --- |"]
        for cond in exp.CONDITIONS:
            g = [c for c in cands if c["run"] == run and c["condition"] == cond]
            u = union(g, hit)
            out.append(f"| {exp.CONDITION_NAMES[cond]} | {len(g)} | {sum(bool(hit.get(c['key'])) for c in g)} | "
                       f"{len(u)} | {len(u - base_union)} | {len(union(g, hit_all))} |")

    model_union = union([c for c in cands if c["run"] in RUNS], hit)
    out += ["", f"现有三个 oracle 漏掉的目标 bug 有 {len(set(ids) - base_union)} 个；两次实验的全部模型候选合起来"
            f"抓到其中 {len(model_union - base_union)} 个。"]
    winners = [c for c in cands if c["run"] in RUNS and c["own_success"] and not c["hardcoded_own"]]
    out += ["", "## 在自己那张卡上成功的候选（不含写死的），能抓到几个别的 bug", "",
            "| 运行 | 来源任务卡 | 条件 | 候选 | 抓到别的 bug | 其中相关 bug |", "| --- | --- | --- | --- | --- | --- |"]
    for c in winners:
        got = hit.get(c["key"], set())
        related = sum(bool(funcs.get(c["card"], set()) & funcs.get(t, set())) for t in got)
        out.append(f"| {RUNS[c['run']]} | {c['card']} | {exp.CONDITION_NAMES[c['condition']]} | `{c['name']}` | "
                   f"{len(got)} | {related} |")
    rates = related_rate(winners, hit, ids, funcs)
    n_related = {card: sum(bool(funcs.get(card, set()) & funcs.get(t, set())) for t in ids)
                 for card in sorted({c["card"] for c in winners})}
    out += ["", f"{sum(bool(hit.get(c['key'])) for c in winners)}/{len(winners)} 个至少抓到 1 个别的 bug。", "",
            "按（候选，目标 bug）对计算命中率：", "",
            f"- 目标和来源任务卡改了同一个函数：{percent(rates['related'])}",
            f"- 没有共同函数：{percent(rates['unrelated'])}", "",
            "各来源任务卡在目标里的相关 bug 数：" +
            "，".join(f"{k} {v}" for k, v in n_related.items()) + "。", "",
            *(render_revision(data, revision) if revision else []), "",
            "## 局限", "",
            "- 每个目标 bug 只试了一条查询（它自己的触发查询）。实际测试会在很多查询上跑同一个 oracle，"
            "这里的数字偏保守。",
            "- 「相关」只按改动的函数名判断，同一函数里的两个 bug 机制可能完全不同。",
            "- 目标只包括分歧查询形状简单的 bug（无聚合、分组、复合查询）。", ""]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", type=int, default=12)
    ap.add_argument("--report", action="store_true", help="只用已有打分结果重写报告")
    a = ap.parse_args(argv)
    if not a.report:
        data = score(a.jobs)
        RESULT.parent.mkdir(parents=True, exist_ok=True)
        RESULT.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    data = json.loads(RESULT.read_text(encoding="utf-8"))
    errors = [t for t in data["targets"] if "error" in t]
    for t in errors:
        print(f"{t['id']}: {t['error']}", file=sys.stderr)
    REPORT.write_text(render(data, engine_functions(), revision_rows()), encoding="utf-8", newline="\n")
    print(f"wrote {REPORT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
