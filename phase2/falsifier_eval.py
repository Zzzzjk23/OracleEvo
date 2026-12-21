"""给最小版证伪器打分，并给实验 2.1 测一条基线。

1. 把 0.3 的实例（真假已知）逐对交给证伪器：正例不该打回；0.3 里找到过反例的负对照应当打回。
2. 统计 R2 能算其中多少对。
3. 现有 oracle（TLP、NoREC、EET）过一遍完整证伪器，并在 10 张任务卡的留出考题上计分。

写 reports/2.0_falsifier.{md,json}。

    python phase2/falsifier_eval.py
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from phase2 import falsifier, oracle  # noqa: E402
from prover.instantiate import DEFAULT_TEMPLATES, load_catalog, load_instances, schema_ddl  # noqa: E402
from refsem.run_coverage import binary_for  # noqa: E402

VERDICTS = ("passed", "rejected", "rejected_suspected", "sqlite_bug_suspected", "invalid")


def eval_instances(binary: str) -> list[dict]:
    _, _, schemas = load_catalog(DEFAULT_TEMPLATES)
    instances = load_instances()
    prover = json.loads((REPO_ROOT / "reports" / "0.3_prover.json").read_text(encoding="utf-8"))
    unwitnessed = set(prover["neg_unwitnessed_list"])
    cases = [falsifier.Case(i.schema_variant, i.q1, i.q2) for i in instances]
    found, ran = falsifier.search(cases, schemas, binary)
    sample = {name: falsifier.trap_databases(s)[-1] for name, s in schemas.items()}
    rows = []
    for k, inst in enumerate(instances):
        ddl = schema_ddl(schemas[inst.schema_variant])
        adjudications = []
        if k in found:
            adjudications = [falsifier.differs_on_r2(ddl, found[k][1], cases[k])]
        truth = ("equivalent" if inst.polarity == "positive"
                 else "no_known_counterexample" if inst.instance_id in unwitnessed else "different")
        rows.append({
            "instance_id": inst.instance_id, "truth": truth,
            "verdict": falsifier.decide(adjudications) if k in ran else "invalid",
            "r2_evaluates": falsifier.differs_on_r2(ddl, sample[inst.schema_variant], cases[k]) is not None,
        })
    return rows


def eval_oracles(binary: str, cards: list[dict]) -> list[dict]:
    out = []
    for o in oracle.load_oracles():
        report = falsifier.falsify(o, binary)
        per_card = {c["id"]: falsifier.catch(o, c) for c in cards}
        out.append({
            "name": o.name, "verdict": report.verdict, "cases": report.cases, "cases_run": report.cases_run,
            "counterexamples": report.counterexamples,
            "heldout_total": sum(map(len, per_card.values())),
            "heldout_caught": sum(v.count(oracle.CAUGHT) for v in per_card.values()),
            "cards_with_a_catch": sorted(i for i, v in per_card.items() if oracle.CAUGHT in v),
        })
    return out


def summarize(rows: list[dict], oracles: list[dict], cards: int) -> dict:
    table: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for r in rows:
        table[r["truth"]][r["verdict"]] += 1
    rejected = ("rejected", "rejected_suspected")
    different, equivalent = table["different"], table["equivalent"]
    return {
        "instances": len(rows),
        "table": {k: dict(v) for k, v in table.items()},
        "different_total": sum(different.values()),
        "different_rejected": sum(different[v] for v in rejected),
        "equivalent_total": sum(equivalent.values()),
        "equivalent_rejected": sum(equivalent[v] for v in rejected),
        "r2_evaluates": sum(r["r2_evaluates"] for r in rows),
        "cards": cards,
        "oracles": oracles,
        "missed_different": sorted(r["instance_id"] for r in rows
                                   if r["truth"] == "different" and r["verdict"] not in rejected),
    }


def render(s: dict) -> str:
    out = ["# 最小版证伪器", "", "重算：`mingw32-make falsifier-eval`。本文件由 `phase2/falsifier_eval.py` 生成。", "",
           "## 在真假已知的查询对上", "",
           f"- 确实不等价的 {s['different_total']} 对（0.3 里找到过反例的负对照）：打回 {s['different_rejected']} 对。",
           f"- 等价的 {s['equivalent_total']} 对（0.3 的正例）：错误打回 {s['equivalent_rejected']} 对。",
           f"- R2 能算 {s['r2_evaluates']}/{s['instances']} 对"
           f"（{s['r2_evaluates'] / s['instances']:.1%}）。算不了的对上，打回结论只能标为「疑似」。", "",
           "| 真实情况 | " + " | ".join(VERDICTS) + " |", "| --- |" + " --- |" * len(VERDICTS)]
    names = {"equivalent": "等价（正例）", "different": "不等价（有反例的负对照）",
             "no_known_counterexample": "0.3 没找到反例的负对照"}
    for key, label in names.items():
        row = s["table"].get(key, {})
        out.append(f"| {label} | " + " | ".join(str(row.get(v, 0)) for v in VERDICTS) + " |")
    out += ["", "对照：0.3 里完全证明器单独使用时，把有反例的 134 对中的 25 对判为等价。"]
    if s["missed_different"]:
        out += ["", "漏掉的不等价对：" + "、".join(f"`{i}`" for i in s["missed_different"]) + "。"]
    out += ["", f"## 基线：现有 oracle 在 {s['cards']} 张任务卡的留出考题上", "",
            "实验 2.1 里 LLM 提的候选要和这条基线比。任务卡本来就是按「现有 oracle 在原题上抓不到」选的。", "",
            "| oracle | 证伪器结论 | 抓到的留出考题 | 至少抓到一题的卡 |", "| --- | --- | --- | --- |"]
    for o in s["oracles"]:
        out.append(f"| {o['name']} | {o['verdict']} | {o['heldout_caught']}/{o['heldout_total']} | "
                   f"{len(o['cards_with_a_catch'])}/{s['cards']} |")
    out += ["", "## 局限", "",
            "- 「不等价对全部打回」要打折看：这些反例当初就是用同一类随机库找到的（种子不同）。"
            "它说明结果可复现，不说明对更隐蔽的错误候选也有同样的检出率。",
            "- 复核用的 R2 有两个已知错误没修（BETWEEN 优先级、IN 子查询的排序规则）。撞上时会把错误候选"
            "记成 sqlite_bug_suspected，需要人看。",
            "- 影子运行只用两套简单表结构和 15 个谓词，不含索引、排序规则、视图。靠这些特征才出错的候选会漏过。",
            "- 没有推断 Pre：候选要么整个通过，要么整个打回。",
            "- 没有做冗余检查。", ""]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.parse_args(argv)
    binary = binary_for(falsifier.LATEST, [])
    cards = [yaml.safe_load(p.read_text(encoding="utf-8"))
             for p in sorted((REPO_ROOT / "phase2" / "cards").glob("*.yaml"))]
    s = summarize(eval_instances(binary), eval_oracles(binary, cards), len(cards))
    (REPO_ROOT / "reports" / "2.0_falsifier.json").write_text(
        json.dumps(s, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    (REPO_ROOT / "reports" / "2.0_falsifier.md").write_text(render(s), encoding="utf-8", newline="\n")
    print(json.dumps({k: s[k] for k in ("different_rejected", "different_total", "equivalent_rejected",
                                         "equivalent_total", "r2_evaluates")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
