"""从 refsem/results/ 生成 reports/0.2_refsem.md。不重跑任何求值器。

    python refsem/report.py
"""
from __future__ import annotations

import argparse
import collections
import csv
import json
import re
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
EVALUATORS = ("R0", "R1", "R2", "R3")
NAMES = {"R0": "R0 降优化 SQLite（对照，不计入通过线）", "R1": "R1 sqlglot 执行器",
         "R2": "R2 自研 refsem", "R3": "R3 转 DuckDB（回退方案现状）"}
SPLITS = ("dev", "heldout")
PASS_LINE = 0.5

# 不支持原因 → 功能类别，按顺序匹配第一个
FEATURES = [
    ("虚拟表（FTS、R-Tree 等）", r"virtual table"),
    ("表值函数", r"table-valued function|generate_series"),
    ("JSON 函数", r"JSON|json"),
    ("行值（IN、非常规比较）", r"row value"),
    ("触发器", r"trigger"),
    ("窗口函数", r"window"),
    ("其他内置函数", r"function \w+\(\)|expression (Concat|Ceil|Format|RegexpLike|\w+)"),
    ("PRAGMA", r"PRAGMA"),
    ("系统表", r"system table|sqlite_stat"),
    ("外键、命名约束等表约束", r"constraint"),
    ("RETURNING / upsert", r"returning|upsert|Insert with"),
    ("sqlglot 解析失败", r"cannot parse"),
    ("递归或结果过大、超时", r"too large|recursion|timeout"),
]


def feature_of(reason: str) -> str:
    text = re.sub(r"^statement \d+: ", "", reason)
    return next((name for name, pattern in FEATURES if re.search(pattern, text)), "其他")


def read_csv(path: Path) -> list[dict]:
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def load(results: Path) -> dict:
    names = [*EVALUATORS, "R0-buggy"]
    return {(e, s): read_csv(results / f"{e}_{s}.csv") for e in names for s in SPLITS}


def rate(rows: list[dict]) -> str:
    if not rows:
        return "—"
    covered = sum(r["status"] == "covered" for r in rows)
    return f"{covered}/{len(rows)}（{covered / len(rows):.1%}）"


def passed(data: dict) -> bool:
    """R1 或 R2 在留出集上的覆盖率 ≥ 50%。"""
    for e in ("R1", "R2"):
        rows = data[(e, "heldout")]
        if sum(r["status"] == "covered" for r in rows) / len(rows) >= PASS_LINE:
            return True
    return False


def render(data: dict, bugs: dict, triage: list[dict], curve: list[dict], diff: dict) -> str:
    out = ["# 0.2 参考语义覆盖面", "",
           "重算本报告：`mingw32-make report-refsem`（读 `refsem/results/`）。"
           "开发集结果重跑：`mingw32-make coverage-dev`。"
           "留出集只跑过一次（T7），代码冻结在 Git 标签 `refsem-frozen`。本文件由 `refsem/report.py` 生成。", ""]
    verdict = "通过" if passed(data) else "**未通过**"
    out += [f"## 结论：{verdict}", "",
            f"通过线：R1 或 R2 在留出集上覆盖率 ≥ 50%。实测 R2 {rate(data[('R2', 'heldout')])}，"
            f"R1 {rate(data[('R1', 'heldout')])}。", ""]

    out += ["## 覆盖率", "", "| 求值器 | 开发集覆盖 | 不支持 | 算错 | 留出集覆盖 | 不支持 | 算错 |",
            "| --- | --- | --- | --- | --- | --- | --- |"]
    for e in EVALUATORS:
        cells = [NAMES[e]]
        for s in SPLITS:
            c = collections.Counter(r["status"] for r in data[(e, s)])
            cells += [rate(data[(e, s)]), str(c["unsupported"]), str(c["wrong"])]
        out.append("| " + " | ".join(cells) + " |")

    out += ["", "## 附带测量：出错版关闭全部优化后能否算对", "",
            "即「优化开/关对比」这个廉价基线能覆盖多少真实 bug。", "",
            "| 集合 | 算对 |", "| --- | --- |"]
    both = data[("R0-buggy", "dev")] + data[("R0-buggy", "heldout")]
    out += [f"| 开发集 | {rate(data[('R0-buggy', 'dev')])} |",
            f"| 留出集 | {rate(data[('R0-buggy', 'heldout')])} |", f"| 全部 | {rate(both)} |"]

    out += ["", "## R2 在两个集合上的差距", "",
            "按语料属性拆开（事后分析，不改变通过判定）。", "",
            "| 子集 | 开发集 | 留出集 |", "| --- | --- | --- |"]
    groups = [
        ("全部", lambda b: True),
        ("修复只改 `ext/`（扩展模块）", lambda b: b["extension_only"]),
        ("修复改了引擎", lambda b: not b["extension_only"]),
        ("来源含 sqlancer/bugs", lambda b: "sqlancer-bugs" in b["sources"]),
        ("其他来源", lambda b: "sqlancer-bugs" not in b["sources"]),
    ]
    for label, keep in groups:
        cells = [rate([r for r in data[("R2", s)] if keep(bugs[r["bug_id"]])]) for s in SPLITS]
        out.append(f"| {label} | {cells[0]} | {cells[1]} |")

    out += ["", "## R2 不支持最多的功能", "",
            "每个 bug 只记第一条不支持的语句，所以补齐一项不保证该 bug 就能覆盖。", "",
            "| 功能 | 开发集 bug 数 | 留出集 bug 数 |", "| --- | --- | --- |"]
    counts = {s: collections.Counter(feature_of(r["evaluator_output"])
                                     for r in data[("R2", s)] if r["status"] == "unsupported") for s in SPLITS}
    total = counts["dev"] + counts["heldout"]
    for name, _ in sorted(total.items(), key=lambda p: (-counts["heldout"][p[0]], -p[1]))[:10]:
        out.append(f"| {name} | {counts['dev'][name]} | {counts['heldout'][name]} |")

    out += ["", "## 算错个例的分诊", "",
            "R2 的算错个例逐条分诊（人工判断，记录在 `refsem/triage.csv`）："
            "`evaluator-bug` 求值器自身的错；`sqlite-semantics-not-implemented` SQLite 的特殊语义没实现；"
            "`fixed-version-questionable` 修复版本身可能仍不对。", "",
            "| bug | 集合 | 分类 | 说明 |", "| --- | --- | --- | --- |"]
    by_id = {(t["bug_id"], t["evaluator"]): t for t in triage}
    for s in SPLITS:
        for r in data[("R2", s)]:
            if r["status"] == "wrong":
                t = by_id.get((r["bug_id"], "R2"), {"category": "未分诊", "note": ""})
                out.append(f"| {r['bug_id']} | {s} | {t['category']} | {t['note']} |")
    out += ["", "其他求值器的算错个例只做脚本复核（最新版 SQLite 是否与修复版一致），不逐条分诊：", "",
            "| 求值器 | 算错 | 其中最新版 SQLite 与修复版不一致 |", "| --- | --- | --- |"]
    for e in ("R0", "R1", "R3"):
        wrong = [r for s in SPLITS for r in data[(e, s)] if r["status"] == "wrong"]
        out.append(f"| {e} | {len(wrong)} | {sum(bool(r['diagnosis']) for r in wrong)} |")

    out += ["", "## R2 开发过程", "", "| 步骤 | 改动 | 覆盖 | 不支持 | 算错 |", "| --- | --- | --- | --- | --- |"]
    out += [f"| {c['step']} | {c['change']} | {c['covered']}/{c['total']} | {c['unsupported']} | {c['wrong']} |"
            for c in curve]
    out += ["", f"差分自检（`mingw32-make difftest`，对比最新版 SQLite 关闭全部优化）：{diff['cases']} 个随机用例，"
            f"一致 {diff['agree']}，两边都报错 {diff['both_error']}，R2 不支持 {diff['unsupported']}，"
            f"分歧 {diff['differ']}。随机生成器覆盖的语法远少于真实用例，这个数字只说明常见表达式和查询形式可靠。", ""]
    return "\n".join(out)


def bug_attributes(corpus: Path, ids: list[str]) -> dict:
    out = {}
    for i in ids:
        meta = yaml.safe_load((corpus / "bugs" / i / "bug.yaml").read_text(encoding="utf-8"))
        files = meta["patch"]["files"]
        out[i] = {"extension_only": bool(files) and all(f.startswith("ext/") for f in files),
                  "sources": {s["kind"] for s in meta["source"]}}
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--results", type=Path, default=REPO_ROOT / "refsem" / "results")
    ap.add_argument("--out", type=Path, default=REPO_ROOT / "reports" / "0.2_refsem.md")
    a = ap.parse_args(argv)
    data = load(a.results)
    ids = [r["bug_id"] for s in SPLITS for r in data[("R2", s)]]
    text = render(data, bug_attributes(REPO_ROOT / "corpus", ids),
                  read_csv(REPO_ROOT / "refsem" / "triage.csv"), read_csv(a.results / "R2_curve.csv"),
                  json.loads((a.results / "difftest.json").read_text(encoding="utf-8")))
    a.out.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
