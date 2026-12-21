"""T10：从各实验的结果文件生成 reports/phase0_summary.md。不重跑任何实验。

    python tools/summary_report.py
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from refsem import report as refsem_report  # noqa: E402

CORPUS_PASS = 50
CARDS_NEEDED = 10  # 框架文档实验「任务卡有没有用」要取的任务卡数
FOUND_BY = ("PQS", "NoREC", "TLP", "EET", "CODDTest", "unknown")
SOURCES = ("sqlancer-bugs", "paper", "git-log")
FAMILIES = ("TLP-WHERE", "TLP-DISTINCT", "TLP-AGG", "NoREC", "EET", "CONSTPROP")
FRAMEWORK_URL = "<../记忆引导的 DBMS Oracle 发现：方法论框架.md>"  # relative to reports/


def pct(n: int, d: int) -> str:
    return f"{n}/{d}（{n / d:.1%}）" if d else "—"


def table(header: list[str], rows: list[list]) -> list[str]:
    out = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
    return out + ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]


def covered(rows: list[dict]) -> int:
    return sum(r["status"] == "covered" for r in rows)


def card_readiness(bugs: dict[str, dict], r2_covered: set[str], has_output: set[str]) -> dict:
    """语料里有多少 bug 能填出任务卡的各个字段。bugs 是 id → bug.yaml 内容。"""
    located = {i for i, b in bugs.items() if b["patch"]["functions"]}
    usable = located & r2_covered & has_output
    return {
        "bugs": len(bugs),
        "located": len(located),
        "has_output": len(has_output & set(bugs)),
        "r2_covered": len(r2_covered & set(bugs)),
        "usable": len(usable),
        "usable_non_sqlancer": sum(
            all(s["kind"] != "sqlancer-bugs" for s in bugs[i]["source"]) for i in usable),
    }


def pending_questions(markdown: str) -> list[tuple[str, str, str]]:
    """open_questions.md 表格里状态以「待」或「未」开头的行：(任务, 问题, 状态)。"""
    out = []
    for line in markdown.splitlines():
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", line)[1:-1]]
        if len(cells) == 4 and cells[3].startswith(("待", "未")):
            out.append((cells[1], cells[2], cells[3]))
    return out


def load(root: Path) -> dict:
    def read_json(rel: str):
        return json.loads((root / rel).read_text(encoding="utf-8"))

    refsem = refsem_report.load(root / "refsem" / "results")
    bugs = {p.parent.name: yaml.safe_load(p.read_text(encoding="utf-8"))
            for p in sorted((root / "corpus" / "bugs").glob("*/bug.yaml"))}
    has_output = {i for i in bugs
                  if all((root / "corpus" / "bugs" / i / f).exists()
                         for f in ("test.sql", "buggy.txt", "expected.txt"))}
    return {
        "corpus": read_json("reports/0.1_corpus.json"),
        "builds": read_json("reports/t2_builds.json"),
        "repro": read_json("reports/t3_repro.json"),
        "prover": read_json("reports/0.3_prover.json"),
        "refsem": refsem,
        "triage": refsem_report.read_csv(root / "refsem" / "triage.csv"),
        "bugs": bugs,
        "has_output": has_output,
        "inexpressible": yaml.safe_load(
            (root / "prover" / "templates" / "inexpressible.yaml").read_text(encoding="utf-8"))["inexpressible"],
        "questions": (root / "logs" / "open_questions.md").read_text(encoding="utf-8"),
    }


def verdicts(d: dict) -> dict:
    return {"0.1": d["corpus"]["bugs"] >= CORPUS_PASS,
            "0.2": refsem_report.passed(d["refsem"]),
            "0.3": bool(d["prover"]["pass"]["pass_literal"])}


def mark(ok: bool) -> str:
    return "通过" if ok else "**未通过**"


def section_overview(d: dict) -> list[str]:
    v, p, rs = verdicts(d), d["prover"], d["refsem"]
    r1, r2 = rs[("R1", "heldout")], rs[("R2", "heldout")]
    rows = [
        ["0.1 真实 bug 语料", f"≥ {CORPUS_PASS} 个可复现", f"{d['corpus']['bugs']} 个", mark(v["0.1"]), "`make corpus`"],
        ["0.2 参考语义", "留出集覆盖率 ≥ 50%",
         f"R2 {pct(covered(r2), len(r2))}；R1 {pct(covered(r1), len(r1))}", mark(v["0.2"]), "`make report-refsem`"],
        ["0.3 证明器", "正例 EQ ≥ 60%，负对照 EQ = 0",
         f"正例 {pct(p['pos']['any_complete'], p['pos']['n'])}；负对照 EQ {p['neg']['any_complete']} 对",
         mark(v["0.3"]), "`make prover-report`"],
    ]
    return ["## 结论一览", ""] + table(["实验", "通过线", "实测", "是否通过", "重算命令"], rows)


def section_corpus(d: dict) -> list[str]:
    c, b, r = d["corpus"], d["builds"], d["repro"]
    st = r["status"]
    out = ["## 0.1 语料", "", "详见 [0.1_corpus.md](0.1_corpus.md)。", "", "### 漏斗", ""]
    out += table(["步骤", "数量"], [
        ["候选", r["candidates"]],
        ["两个版本构建成功", b["candidates_ok"]],
        ["复现成功", r["reproduced"]],
        ["待人工确认（未计入）", st.get("needs_human", 0)],
        ["排除（只是报错、崩溃或超时）", st.get("excluded", 0)],
        ["未复现", st.get("not_reproduced", 0)],
    ])
    out += ["", "### 来源 × 发现 oracle", ""]
    rows = []
    for s in SOURCES:
        counts = c["source_x_found_by"].get(s, {})
        rows.append([s] + [counts.get(f, 0) for f in FOUND_BY] + [sum(counts.values())])
    rows.append(["合计"] + [c["by_found_by"].get(f, 0) for f in FOUND_BY] + [c["bugs"]])
    out += table(["来源", *FOUND_BY, "合计"], rows)
    years = sorted(c["by_year"])
    out += ["", "### 修复年份", ""] + table(["年份", *years], [["bug 数", *(c["by_year"][y] for y in years)]])
    buggy = d["refsem"][("R0-buggy", "dev")] + d["refsem"][("R0-buggy", "heldout")]
    out += ["", f"- 非 SQLancer 来源（不在 sqlancer/bugs 里）的 bug：{c['non_sqlancer']} 个。",
            f"- 附带测量：出错版关闭全部优化后即可算对的 bug {pct(covered(buggy), len(buggy))}。"
            "这是「优化开/关对比」这个廉价基线的覆盖面。"]
    return out


def section_refsem(d: dict) -> list[str]:
    rs = d["refsem"]
    out = ["## 0.2 参考语义", "", "详见 [0.2_refsem.md](0.2_refsem.md)。", "", "### 覆盖率", ""]
    out += table(["求值器", "开发集", "留出集"], [
        [refsem_report.NAMES[e], pct(covered(rs[(e, "dev")]), len(rs[(e, "dev")])),
         pct(covered(rs[(e, "heldout")]), len(rs[(e, "heldout")]))]
        for e in refsem_report.EVALUATORS])
    counts = {s: collections.Counter(refsem_report.feature_of(r["evaluator_output"])
                                     for r in rs[("R2", s)] if r["status"] == "unsupported")
              for s in refsem_report.SPLITS}
    total = counts["dev"] + counts["heldout"]
    top = sorted(total, key=lambda n: (-total[n], n))[:10]
    out += ["", "### R2 不支持最多的 10 个特征", "",
            "按两个集合合计排序。每个 bug 只记第一条不支持的语句。", ""]
    out += table(["特征", "开发集", "留出集", "合计"],
                 [[n, counts["dev"][n], counts["heldout"][n], total[n]] for n in top])
    out += ["", "### 算错个例的分诊（R2，人工判断）", ""]
    out += table(["bug", "分类", "说明"],
                 [[t["bug_id"], t["category"], t["note"]] for t in d["triage"] if t["evaluator"] == "R2"])
    return out


def section_prover(d: dict) -> list[str]:
    p = d["prover"]
    cols = ("sqlsolver", "qed", "any_complete", "verieql")
    out = ["## 0.3 证明器", "", "详见 [0.3_prover.md](0.3_prover.md)。"
           "主口径只算完全证明器（SQLSolver、QED）；VeriEQL 是有界验证，单列参考。", "",
           "### 家族 × 证明器的 EQ 率（正例）", ""]
    rows = [[f] + [pct(p["pos_by_family"][f][k], p["pos_by_family"][f]["n"]) for k in cols] for f in FAMILIES]
    rows.append(["全部"] + [pct(p["pos"][k], p["pos"]["n"]) for k in cols])
    out += table(["家族", "SQLSolver", "QED", "任一完全证明器", "VeriEQL（有界）"], rows)

    w = p["neg_witnessed_block"]
    out += ["", "### 负对照", ""]
    out += table(["范围", "对数", "SQLSolver 判 EQ", "QED 判 EQ", "任一完全证明器判 EQ"], [
        ["全部负对照", p["neg"]["n"], p["neg"]["sqlsolver"], p["neg"]["qed"], p["neg"]["any_complete"]],
        ["其中 SQLite 上找到反例的", w["n"], w["sqlsolver"], w["qed"], w["any_complete"]],
    ])
    out += ["", f"{p['neg']['n'] - w['n']} 对负对照在随机库上找不到反例（多数是表结构约束让陷阱失效）。"
            f"即使只看有反例的 {w['n']} 对，完全证明器仍把 {w['any_complete']} 对判为 EQ，这些是确定的误判。"]

    out += ["", "### UNKNOWN 等非结论判定的原因（全部实例）", ""]
    rows = [[prover, key, n] for prover, info in p["reasons"].items()
            for key, n in sorted(info["reason_counts"].items(), key=lambda kv: -kv[1])]
    out += table(["证明器", "判定 / 原因", "对数"], rows)

    e = p["sqlite_eq_pairs"]
    pos_differs = p["pos"]["any_all"] - p["pos"]["any_all_excl_differs"]
    out += ["", "### SQLite 实测", "",
            f"- 被任一证明器判 EQ 的 {e['n']} 对里，SQLite 上结果不同的 {e['by_verdict'].get('differs', 0)} 对。",
            f"- 其中正例 {pos_differs} 对：没有发现「标准 SQL 下等价、SQLite 下不等价」的情况。"
            if not pos_differs else f"- 其中正例 {pos_differs} 对：标准 SQL 下等价、SQLite 下不等价。",
            f"- 被完全证明器判 EQ 的 {e['complete_n']} 对里，SQLite 上结果不同的 {len(e['complete_differs'])} 对。"]

    out += ["", "### 「不可表达」的 oracle（不进分母）", ""]
    out += table(["oracle", "原因"], [[x["oracle"], x["reason"].strip()] for x in d["inexpressible"]])
    return out


def section_impact(d: dict) -> list[str]:
    rs, p, v = d["refsem"], d["prover"], verdicts(d)
    r2 = rs[("R2", "dev")] + rs[("R2", "heldout")]
    r2_ids = {r["bug_id"] for r in r2 if r["status"] == "covered"}
    k = card_readiness(d["bugs"], r2_ids, d["has_output"])
    r3 = rs[("R3", "heldout")]
    families = p["pos_by_family"]
    w = p["neg_witnessed_block"]

    out = ["## 对后续阶段的影响", "",
           "本节是依据上面数字的解读和建议，由人在 C4 决定。", "",
           "### 按各实验「未通过时」规则需要调整的地方", ""]
    if not v["0.2"]:
        out += [f"- **0.2 未通过。**计划规定：证伪器的结论只能标为「疑似」，退回多 DBMS 投票。"
                f"但投票方案的现状估计（R3，转 DuckDB）在留出集上只覆盖 {pct(covered(r3), len(r3))}，"
                f"比 R2 更低，单靠回退并不能补上缺口。R2 能算对的 bug 上仍可给出独立判定。"]
    if not v["0.3"]:
        out += [f"- **0.3 未通过。**计划规定：候选 oracle 主要靠推断 Pre 和影子运行，慢回路变贵。"
                f"正例 EQ 率过了 60%，没过的是负对照：有反例的 {w['n']} 对里 {w['any_complete']} 对被判 EQ。"
                "所以证明器的 EQ 不能单独作为晋升依据，至少要再过一遍随机小数据库的反例搜索。",
                f"- 证明器的可用范围按家族差别很大：EET 类 {pct(families['EET']['any_complete'], families['EET']['n'])}，"
                f"TLP 聚合 {pct(families['TLP-AGG']['any_complete'], families['TLP-AGG']['n'])}。"
                "总体 EQ 率取决于模板配比，不宜当作一般结论引用。"]

    out += ["", "### 实验 2.1（任务卡有没有用）所需的数据是否齐备", "",
            f"实验定义见[框架文档]({FRAMEWORK_URL})「验证计划」阶段 2：取 {CARDS_NEEDED} 张任务卡，"
            "让 LLM 在「给整张卡、只给触发查询、什么都不给」三种条件下提候选 oracle，"
            "比较能过证伪器且抓到留出考题的比例。任务卡的四个字段现状如下。", ""]
    out += table(["任务卡字段 / 前提", "现状", "齐备"], [
        ["出错位置与机制（来自修复补丁）", f"{k['located']}/{k['bugs']} 个 bug 提取到改动函数；机制描述未写", "位置齐，机制缺"],
        ["证据考题（最小复现、变异体家族）",
         f"{k['has_output']}/{k['bugs']} 个有最小复现；语料里每个 bug 只存一个复现用例，没有变异体", "部分"],
        ["错误形态（出错版对比正确结果）", f"{k['has_output']}/{k['bugs']} 个存有两版输出；尚未归类为多行、少行、值错", "可推导"],
        ["现有 oracle 为何漏掉", "没有在出错版上跑过现有 oracle", "缺"],
        ["证伪器的参考语义", f"R2 能算对 {pct(k['r2_covered'], k['bugs'])}", "部分"],
        ["留出考题（每张卡的考题分两份）", "需要每张卡至少两道题，语料里每个 bug 只有一道", "缺"],
    ])
    out += ["", f"能同时提供出错位置、两版输出、且 R2 能算对的 bug 有 {k['usable']} 个，"
            f"其中非 SQLancer 来源 {k['usable_non_sqlancer']} 个。选 {CARDS_NEEDED} 张卡的数量足够。",
            "", "开始 2.1 之前还缺三样：", "",
            f"1. 给选中的 {CARDS_NEEDED} 个 bug 补「机制」和「现有 oracle 为何漏掉」两个字段。",
            "2. 给每张卡造出至少第二道考题（变异体或同类用例），否则没有留出考题。",
            "3. 一个最小版证伪器（框架文档的说法：证明器 + 已知陷阱快检 + 影子运行）。阶段 0 只做了它的部件。",
            "", "### 建议", ""]
    if v["0.1"] and not v["0.2"]:
        out += ["计划的 C4 条件是「0.1、0.2 通过后即可开始 2.1」，按这个条件现在**不满足**。"
                "建议仍进入 2.1 的准备，但加两条限制：任务卡只从 R2 能算对的 bug 里选；"
                "R2 覆盖不到的判定一律标为「疑似」。理由是 2.1 只需要少量任务卡，可选的 bug 够多。"
                "风险：R2 能算对某个 bug 的复现用例，不代表能算对 LLM 为它提出的候选查询，"
                "这个比例没有测过，应在 2.1 开头先测。", "",
                "另一个选择是先扩 R2（虚拟表、内置函数、行值、JSON）再评估。"
                "现在的留出集结果已经看过，重新评估需要换一批新的留出 bug。"]
    elif v["0.1"] and v["0.2"]:
        out += ["0.1、0.2 均通过，按计划可以开始 2.1。"]
    else:
        out += ["0.1 未通过，按计划应先扩大语料来源。"]
    return out


def section_questions(d: dict) -> list[str]:
    n = d["repro"]["status"].get("needs_human", 0)
    manual = sum(t["evaluator"] == "R2" for t in d["triage"])
    out = ["## 未解决的问题", "",
           "取自 `logs/open_questions.md` 中状态以「待」或「未」开头的条目。", ""]
    out += table(["任务", "问题", "状态"], [list(q) for q in pending_questions(d["questions"])])
    out += ["", f"另外：{n} 条 `needs_human` 候选没有经人确认，未计入语料（见 [needs_human.md](needs_human.md)）。"
            f"计入语料的人工判断个例为 0；0.2 的人工分诊 {manual} 条，远低于语料 10% 的上限。"]
    return out


def render(d: dict) -> str:
    parts = [
        ["# 阶段 0 总结", "",
         "重算本报告：`mingw32-make summary`（只读各实验的结果文件，不重跑实验）。"
         "本文件由 `tools/summary_report.py` 生成，不要手改。"],
        section_overview(d), section_corpus(d), section_refsem(d), section_prover(d),
        section_impact(d), section_questions(d),
    ]
    return "\n\n".join("\n".join(p) for p in parts) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=REPO_ROOT, help="仓库根目录")
    ap.add_argument("--out", type=Path, default=REPO_ROOT / "reports" / "phase0_summary.md")
    a = ap.parse_args(argv)
    a.out.write_text(render(load(a.root)), encoding="utf-8", newline="\n")
    print(f"wrote {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
