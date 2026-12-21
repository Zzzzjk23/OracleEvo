"""汇总证明器结果（T9.3）：写 prover/results/results.csv、reports/0.3_prover.md 和 reports/0.3_prover.json。

输入：prover/instances/instances.jsonl、prover/results/raw/<prover>.jsonl（run_provers.py）、
prover/results/sqlite_check.jsonl（sqlite_check.py）、prover/results/smoke.csv（smoke.py）、
prover/templates/inexpressible.yaml、prover/third_party.lock.json。报告里的每个数字都由本脚本计算。

    python prover/report.py
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from prover.instantiate import DEFAULT_OUT, Instance, load_instances  # noqa: E402
from prover.run_provers import RAW_DIR, load_raw  # noqa: E402

HERE = Path(__file__).resolve().parent
PROVERS = ("sqlsolver", "qed", "verieql")
COMPLETE = ("sqlsolver", "qed")       # 完全证明器：EQ 是证明
BOUNDED = ("verieql",)                # 有界验证：EQ 只表示边界内没有反例
PASS_RATE = 0.60
FAMILY_ORDER = ["TLP-WHERE", "TLP-DISTINCT", "TLP-AGG", "NoREC", "EET", "CONSTPROP", "TRAP"]
TIER_ORDER = ["simple", "compound", "expression", "subquery", "-"]
CSV_COLS = ["instance_id", "family", "template_id", "predicate_id", "schema_variant", "polarity",
            "prover", "verdict", "seconds", "sqlite_check", "note"]

# 非 EQ 判定的原因类别 → 报告里的分类（计划：不支持的特征、超时、语法）
REASON_CLASS = {
    "syntax": "语法（解析失败）",
    "parser": "语法（解析失败）",
    "frontend": "不支持的特征（能解析，前端转换失败）",
    "unsupported": "不支持的特征",
    "timeout": "超时",
    "incomplete": "证明器跑完但未得出结论",
    "exception": "证明器内部异常",
    "crash": "证明器内部异常",
    "adapter": "适配器错误",
    "": "（无）",
}


# ------------------------------------------------------------------ 载入与合并

def load_check(path: Path) -> tuple[dict, dict[tuple[str, str], dict]]:
    if not path.exists():
        return {}, {}
    from prover.sqlite_check import load_results
    return load_results(path)


def build_rows(instances: list[Instance], raw: dict[str, dict[str, dict]],
               check: dict[tuple[str, str], dict]) -> list[dict]:
    rows = []
    for inst in instances:
        for prover in PROVERS:
            rec = raw.get(prover, {}).get(inst.instance_id)
            if rec is None:
                continue
            sc = ""
            if rec["verdict"] == "EQ":
                c = check.get((inst.instance_id, "sqlite"))
                sc = c["verdict"] if c else "missing"
            note = rec.get("note", "")
            if rec.get("reason"):
                note = f"[{rec['reason']}] {note}".strip()
            rows.append({"instance_id": inst.instance_id, "family": inst.family,
                         "template_id": inst.template_id, "predicate_id": inst.predicate_id,
                         "schema_variant": inst.schema_variant, "polarity": inst.polarity,
                         "prover": prover, "verdict": rec["verdict"], "seconds": rec["seconds"],
                         "sqlite_check": sc, "note": note.replace("\n", " ")})
    return rows


def write_csv(rows: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=CSV_COLS)
        w.writeheader()
        w.writerows(rows)


# ------------------------------------------------------------------ 计算

def pct(a: int, b: int) -> str:
    return f"{a}/{b} ({100.0 * a / b:.1f}%)" if b else f"{a}/0"


def verdicts_by_instance(rows: list[dict]) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = defaultdict(dict)
    for r in rows:
        out[r["instance_id"]][r["prover"]] = r["verdict"]
    return out


def compute(instances: list[Instance], rows: list[dict], check: dict, available: list[str]) -> dict:
    vb = verdicts_by_instance(rows)
    sq = {iid: c["verdict"] for (iid, eng), c in check.items() if eng == "sqlite"}
    dk = {iid: c["verdict"] for (iid, eng), c in check.items() if eng == "duckdb"}
    complete = [p for p in COMPLETE if p in available]
    allp = [p for p in PROVERS if p in available]

    def eq_any(iid: str, provers) -> bool:
        return any(vb[iid].get(p) == "EQ" for p in provers)

    pos = [i for i in instances if i.polarity == "positive"]
    neg = [i for i in instances if i.polarity == "negative"]
    m: dict = {"n_instances": len(instances), "n_pos": len(pos), "n_neg": len(neg),
               "available": available, "complete": complete}

    def block(group: list[Instance]) -> dict:
        d = {"n": len(group)}
        for p in allp:
            d[p] = sum(vb[i.instance_id].get(p) == "EQ" for i in group)
        d["any_complete"] = sum(eq_any(i.instance_id, complete) for i in group)
        d["any_complete_excl_differs"] = sum(eq_any(i.instance_id, complete) and sq.get(i.instance_id) != "differs"
                                             for i in group)
        d["any_all"] = sum(eq_any(i.instance_id, allp) for i in group)
        d["any_all_excl_differs"] = sum(eq_any(i.instance_id, allp) and sq.get(i.instance_id) != "differs"
                                        for i in group)
        return d

    m["pos"] = block(pos)
    m["pos_by_family"] = {f: block([i for i in pos if i.family == f]) for f in FAMILY_ORDER
                          if any(i.family == f for i in pos)}
    m["pos_by_tier"] = {t: block([i for i in pos if i.tier == t]) for t in TIER_ORDER
                        if any(i.tier == t for i in pos)}
    m["pos_by_schema"] = {s: block([i for i in pos if i.schema_variant == s])
                          for s in sorted({i.schema_variant for i in pos})}
    m["pos_by_template"] = {t: block([i for i in pos if i.template_id == t])
                            for t in dict.fromkeys(i.template_id for i in pos)}
    m["pos_by_predicate"] = {p: block([i for i in pos if i.predicate_id == p])
                             for p in sorted({i.predicate_id for i in pos})}

    # 负对照：SQLite 随机库上找到反例的记为「有反例」（确实不等价）；没找到的可能在该表结构下其实等价
    m["neg_witnessed"] = sum(sq.get(i.instance_id) == "differs" for i in neg)
    m["neg_witness_agree_duckdb"] = sum((sq.get(i.instance_id) == "differs") == (dk.get(i.instance_id) == "differs")
                                        for i in neg)
    m["neg"] = block(neg)
    wit = [i for i in neg if sq.get(i.instance_id) == "differs"]
    m["neg_witnessed_block"] = block(wit)
    m["neg_by_family"] = {f: {**block([i for i in neg if i.family == f]),
                              "witnessed": sum(sq.get(i.instance_id) == "differs" for i in neg if i.family == f)}
                          for f in FAMILY_ORDER if any(i.family == f for i in neg)}
    m["neg_eq_list"] = [
        {"instance_id": i.instance_id, "template_id": i.template_id, "predicate_id": i.predicate_id,
         "schema_variant": i.schema_variant, "provers": [p for p in allp if vb[i.instance_id].get(p) == "EQ"],
         "sqlite": sq.get(i.instance_id, "missing"), "duckdb": dk.get(i.instance_id, "missing"),
         "witness": (check.get((i.instance_id, "sqlite")) or {}).get("witness")}
        for i in neg if eq_any(i.instance_id, allp)]
    m["neg_unwitnessed_list"] = [i.instance_id for i in neg if sq.get(i.instance_id) != "differs"]

    # 正例被判 NEQ（证明器认为不等价，但模板按构造等价）
    m["pos_neq_list"] = [{"instance_id": i.instance_id, "provers": [p for p in allp if vb[i.instance_id].get(p) == "NEQ"],
                          "sqlite": sq.get(i.instance_id, "missing")}
                         for i in pos if any(vb[i.instance_id].get(p) == "NEQ" for p in allp)]
    m["pos_sqlite"] = Counter(sq.get(i.instance_id, "missing") for i in pos)
    m["pos_duckdb"] = Counter(dk.get(i.instance_id, "missing") for i in pos)
    m["pos_duckdb_differs"] = [i.instance_id for i in pos if dk.get(i.instance_id) == "differs"]

    # SQLite 实测：被任一证明器判 EQ 的对
    eq_pairs = [i for i in instances if eq_any(i.instance_id, allp)]
    m["sqlite_eq_pairs"] = {
        "n": len(eq_pairs),
        "by_verdict": Counter(sq.get(i.instance_id, "missing") for i in eq_pairs),
        "complete_n": sum(eq_any(i.instance_id, complete) for i in eq_pairs),
        "complete_differs": [i.instance_id for i in eq_pairs
                             if eq_any(i.instance_id, complete) and sq.get(i.instance_id) == "differs"],
        # 按极性拆开：正例 differs 才是「标准 SQL 下等价、SQLite 下不等价」；负对照 differs 是证明器判错
        "pos_differs": [i.instance_id for i in eq_pairs
                        if i.polarity == "positive" and sq.get(i.instance_id) == "differs"],
        "pos_differs_duckdb_agree": [i.instance_id for i in eq_pairs if i.polarity == "positive"
                                     and sq.get(i.instance_id) == "differs" and dk.get(i.instance_id) == "agree"],
        "pos_n": sum(i.polarity == "positive" for i in eq_pairs),
        "neg_n": sum(i.polarity == "negative" for i in eq_pairs),
        "neg_differs": [i.instance_id for i in eq_pairs
                        if i.polarity == "negative" and sq.get(i.instance_id) == "differs"],
        "neg_differs_duckdb_too": sum(i.polarity == "negative" and sq.get(i.instance_id) == "differs"
                                      and dk.get(i.instance_id) == "differs" for i in eq_pairs),
        "all_differs": [i.instance_id for i in eq_pairs if sq.get(i.instance_id) == "differs"],
        "dialect_sensitive_n": sum(i.dialect_sensitive for i in eq_pairs),
        "dialect_sensitive_differs": sum(i.dialect_sensitive and sq.get(i.instance_id) == "differs"
                                         for i in eq_pairs),
        "errors": [i.instance_id for i in eq_pairs if sq.get(i.instance_id) == "error"],
    }

    # 非 EQ 判定的原因
    reasons: dict = {}
    for p in allp:
        mine = [r for r in rows if r["prover"] == p]
        verdicts = Counter(r["verdict"] for r in mine)
        rc = Counter()
        rc_pos = Counter()
        for r in mine:
            if r["verdict"] in ("UNKNOWN", "UNSUPPORTED", "ERROR", "TIMEOUT"):
                code = r["note"][1:r["note"].index("]")] if r["note"].startswith("[") else ""
                rc[(r["verdict"], code)] += 1
                if r["polarity"] == "positive":
                    rc_pos[(r["verdict"], code)] += 1
        notes = Counter(r["note"][:160] for r in mine if r["verdict"] in ("UNKNOWN", "UNSUPPORTED", "ERROR"))
        reasons[p] = {"verdicts": verdicts, "reason_counts": rc, "reason_counts_pos": rc_pos,
                      "top_notes": notes.most_common(8)}
    m["reasons"] = reasons

    # 耗时
    timing = {}
    for p in allp:
        secs = [float(r["seconds"]) for r in rows if r["prover"] == p]
        eqs = [float(r["seconds"]) for r in rows if r["prover"] == p and r["verdict"] == "EQ"]
        if secs:
            timing[p] = {"n": len(secs), "mean": statistics.mean(secs), "median": statistics.median(secs),
                         "max": max(secs), "mean_eq": statistics.mean(eqs) if eqs else None,
                         "total": sum(secs)}
    m["timing"] = timing

    # 通过判定
    rate = m["pos"]["any_complete"] / m["n_pos"] if m["n_pos"] else 0.0
    rate_ex = m["pos"]["any_complete_excl_differs"] / m["n_pos"] if m["n_pos"] else 0.0
    neg_eq = m["neg"]["any_complete"]
    m["pass"] = {
        "rate": rate, "rate_excl_differs": rate_ex, "neg_eq_complete": neg_eq,
        "neg_eq_complete_witnessed": m["neg_witnessed_block"]["any_complete"],
        "pass_literal": rate >= PASS_RATE and neg_eq == 0,
        "pass_excl_differs": rate_ex >= PASS_RATE and neg_eq == 0,
        "pass_witnessed_neg": rate >= PASS_RATE and m["neg_witnessed_block"]["any_complete"] == 0,
        "rate_incl_bounded": m["pos"]["any_all"] / m["n_pos"] if m["n_pos"] else 0.0,
        "neg_eq_incl_bounded": m["neg"]["any_all"],
    }
    return m


# ------------------------------------------------------------------ 渲染

def table(header: list[str], body: list[list]) -> str:
    out = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
    out += ["| " + " | ".join(str(c) for c in row) + " |" for row in body]
    return "\n".join(out)


def eq_table(blocks: dict, available: list[str], label: str) -> str:
    head = [label, "对数"] + [p for p in available] + ["任一完全证明器", "任一完全证明器（扣除 differs）",
                                                       "含 VeriEQL"]
    body = []
    for k, b in blocks.items():
        n = b["n"]
        body.append([k, n] + [pct(b[p], n) for p in available] +
                    [pct(b["any_complete"], n), pct(b["any_complete_excl_differs"], n), pct(b["any_all"], n)])
    return table(head, body)


def render(m: dict, meta: dict, lock: dict, smoke: list[dict], inexpressible: list[dict],
           tp_status: dict) -> str:
    av = m["available"]
    P = m["pass"]
    L: list[str] = []
    a = L.append
    a("# 0.3 证明器覆盖面报告")
    a("")
    a("> 本报告由 `prover/report.py` 生成，所有数字由脚本从结果文件计算，不要手改。")
    a("")
    a("## 重算命令")
    a("")
    a("在仓库根目录（Windows 宿主机用 Git Bash，先 `export MSYS_NO_PATHCONV=1`）。`$SQLITE_REPO` 是 SQLite Git 镜像在宿主机上的路径。")
    a("")
    a("```sh")
    a("python prover/fetch_third_party.py                         # 拉取并核对三个证明器的固定版本")
    a("docker build -t coevodb-prover -f prover/Dockerfile .      # 证明器镜像（FROM coevodb-phase0）")
    a("P='docker run --rm -v \"$PWD:/work\" -v \"$SQLITE_REPO:/work/third_party/sqlite\" -v coevodb-ccache:/ccache -v coevodb-wt:/wt -w /work coevodb-prover'")
    binary = meta.get("sqlite_binary", "builds/<sha>/sqlite3")
    sha = binary.split("/")[-2] if binary.count("/") >= 2 else "<sha>"
    a("$P python prover/instantiate.py                            # 模板 → prover/instances/")
    a(f"$P python tools/build_sqlite.py {sha}   # 最新版 SQLite（本次所用镜像 HEAD）")
    a(f"$P python prover/smoke.py --binary {binary}   # T8.3 冒烟测试")
    a("for p in sqlsolver qed verieql; do $P python prover/run_provers.py --provers $p --jobs 6; done   # T9.1，逐个证明器单独跑")
    a(f"$P python prover/sqlite_check.py --binary {binary}   # T9.2 SQLite 实测")
    a("$P python prover/report.py                                 # 本报告、results.csv、0.3_prover.json")
    a("```")
    a("")
    a("`run_provers.py` 会跳过 `prover/results/raw/` 里已有的结果，只重算报告时直接跑最后一步即可；完全重跑证明器加 `--rerun`。")
    a("")
    a(f"本次 SQLite：`{meta.get('sqlite_version', '?')}`（`{meta.get('sqlite_binary', '?')}`）；DuckDB {meta.get('duckdb_version', '?')}。")
    a("")

    # 结论
    a("## 结论")
    a("")
    a(f"- 实例：正例 {m['n_pos']} 对，负对照 {m['n_neg']} 对（共 {m['n_instances']} 对）。可用的证明器：{', '.join(av) or '无'}。")
    a(f"- **主口径**（计划原文：正例中被至少一个证明器判 EQ ≥ 60%，负对照被判 EQ 的个数为 0；证明器取完全证明器 {', '.join(m['complete'])}）：")
    a(f"  - 正例 EQ 率：含 SQLite 实测 differs {pct(m['pos']['any_complete'], m['n_pos'])}；扣除 differs {pct(m['pos']['any_complete_excl_differs'], m['n_pos'])}。")
    a(f"  - 负对照被判 EQ：{m['neg']['any_complete']} 对。")
    a(f"  - **判定：{'通过' if P['pass_literal'] else '不通过'}**（扣除 differs 口径：{'通过' if P['pass_excl_differs'] else '不通过'}）。")
    a(f"- 负对照里有 {m['neg_witnessed']}/{m['n_neg']} 对在 SQLite 随机库上找到了反例（确实不等价）；"
      f"其余 {m['n_neg'] - m['neg_witnessed']} 对在 200 个随机库上两条查询结果全部相同，"
      "多数是表结构约束（NOT NULL、主键）或谓词本身让陷阱失效，在该表结构下很可能确实等价（见「负对照」一节）。"
      f"只看有反例的负对照：完全证明器判 EQ {m['neg_witnessed_block']['any_complete']} 对，"
      f"按这个口径{'通过' if P['pass_witnessed_neg'] else '不通过'}。")
    a(f"- 附加口径（把 VeriEQL 的有界结论也算作 EQ）：正例 {pct(m['pos']['any_all'], m['n_pos'])}，负对照判 EQ {m['neg']['any_all']} 对。"
      "VeriEQL 的 EQ 只表示每表 ≤ 5 行内没有反例，不是证明，不计入主口径。")
    a("")

    # 安装
    a("## 证明器安装")
    a("")
    body = []
    for name, spec in lock.items():
        if name == "toolchain":
            continue
        ver = spec.get("commit") or f"md5 {spec.get('md5')}"
        body.append([name, spec.get("url") or spec.get("record"), f"`{ver}`", tp_status.get(name, "")])
    a(table(["组件", "来源", "版本", "状态"], body))
    a("")
    a("工具链：" + "；".join(f"{k} {v}" for k, v in lock.get("toolchain", {}).items()) + "。")
    a("")

    # 冒烟
    a("## 冒烟测试（T8.3）")
    a("")
    if smoke:
        provs = list(dict.fromkeys(r["prover"] for r in smoke))
        ids = list(dict.fromkeys(r["pair_id"] for r in smoke))
        by = {(r["prover"], r["pair_id"]): r for r in smoke}
        body = []
        for pid in ids:
            any_r = next(by[(p, pid)] for p in provs if (p, pid) in by)
            body.append([pid, any_r["expected"], any_r["sqlite_random_db"]] +
                        [by[(p, pid)]["verdict"] if (p, pid) in by else "" for p in provs])
        a(table(["对", "手写预期", "SQLite 随机库"] + provs, body))
        a("")
        a("手写对见 `prover/smoke/pairs.yaml`。「SQLite 随机库」列：differs 表示找到了反例，agree 表示 200 个随机库上结果都相同。")
    else:
        a("（没有 smoke.csv）")
    a("")

    # 正例
    a("## 正例 EQ 率")
    a("")
    a("「任一完全证明器」是主口径；「扣除 differs」把 SQLite 实测出现差异的对从分子中去掉（分母不变）；「含 VeriEQL」把有界结论也算进去。")
    a("")
    a("### 总体")
    a("")
    a(eq_table({"全部正例": m["pos"]}, av, "范围"))
    a("")
    a("### 按家族")
    a("")
    a(eq_table(m["pos_by_family"], av, "家族"))
    a("")
    a("### 按谓词复杂度")
    a("")
    a("simple：单个比较或 IS NULL（p01–p03）；compound：布尔连接词、IN 列表、BETWEEN（p04–p07）；expression：算术、函数、LIKE、CASE（p08–p12）；subquery：子查询（p13–p15）。")
    a("")
    a(eq_table(m["pos_by_tier"], av, "复杂度"))
    a("")
    a("### 按模板")
    a("")
    a(eq_table(m["pos_by_template"], av, "模板"))
    a("")
    a("### 按谓词")
    a("")
    a(eq_table(m["pos_by_predicate"], av, "谓词"))
    a("")
    a("### 按表结构")
    a("")
    a(eq_table(m["pos_by_schema"], av, "表结构"))
    a("")
    pn = m["pos_neq_list"]
    a(f"### 正例被判 NEQ：{len(pn)} 对")
    a("")
    a("模板按构造是等价的（SQLite 实测列给出随机库上的结果），证明器给出 NEQ 说明它的语义模型与标准 SQL 不一致，或它对这类构造不完备而误报。")
    a("")
    if pn:
        cnt = Counter(p for d in pn for p in d["provers"])
        a("按证明器：" + "，".join(f"{p} {n}" for p, n in cnt.items()) + "。")
        a("")
        a("按模板 × 表结构 × 证明器汇总：")
        a("")
        agg = Counter()
        for d in pn:
            tid, _, schema = d["instance_id"].split("__")
            for p in d["provers"]:
                agg[(tid, schema, p)] += 1
        a(table(["模板", "表结构", "证明器", "判 NEQ 的对数"], [[t, s, p, n] for (t, s, p), n in sorted(agg.items())]))
        a("")
        a("<details><summary>逐条列表</summary>")
        a("")
        a(table(["实例", "判 NEQ 的证明器", "SQLite 实测"],
                [[d["instance_id"], ", ".join(d["provers"]), d["sqlite"]] for d in pn]))
        a("")
        a("</details>")
        a("")

    # 负对照
    a("## 负对照")
    a("")
    body = []
    for f, b in m["neg_by_family"].items():
        body.append([f, b["n"], b["witnessed"]] + [b[p] for p in av] + [b["any_complete"], b["any_all"]])
    tot = m["neg"]
    body.append(["合计", tot["n"], m["neg_witnessed"]] + [tot[p] for p in av] + [tot["any_complete"], tot["any_all"]])
    a(table(["家族", "对数", "SQLite 随机库找到反例"] + [f"{p} 判 EQ" for p in av] + ["任一完全证明器判 EQ", "含 VeriEQL"], body))
    a("")
    a(f"SQLite 与 DuckDB 对「是否找到反例」的结论一致的负对照：{m['neg_witness_agree_duckdb']}/{m['n_neg']}。")
    a("")
    nl = m["neg_eq_list"]
    a(f"### 被判 EQ 的负对照逐条（{len(nl)} 对）")
    a("")
    a("「SQLite」列：differs = 随机库上找到反例，证明器的 EQ 是错的（对标准 SQL 也错，见 DuckDB 列）；"
      "agree = 200 个随机库都没找到反例，在这个表结构下这对查询很可能确实等价，EQ 不算证明器的错，而是模板在该表结构/谓词下失去了陷阱。")
    a("")
    if nl:
        a(table(["实例", "判 EQ 的证明器", "SQLite", "DuckDB", "分析"],
                [[d["instance_id"], ", ".join(d["provers"]), d["sqlite"], d["duckdb"], neg_analysis(d)] for d in nl]))
        a("")
        wrong = [d for d in nl if d["sqlite"] == "differs"]
        if wrong:
            a("有反例却被判 EQ 的，第一个反例数据库和 SQLite 输出（最多列 20 条，全部见 `prover/results/sqlite_check.jsonl`）：")
            a("")
            for d in wrong[:20]:
                w = d["witness"] or {}
                data = "; ".join(w.get("inserts", [])) or "两张表都为空"
                a(f"- `{d['instance_id']}`（{', '.join(d['provers'])}）：数据 `{data}`；"
                  f"q1 输出 `{w.get('q1_out', '')!s}`，q2 输出 `{w.get('q2_out', '')!s}`")
            a("")
    a(f"没有找到反例的负对照（{len(m['neg_unwitnessed_list'])} 对）：" + ", ".join(f"`{x}`" for x in m["neg_unwitnessed_list"]) + "。")
    a("")

    # 原因
    a("## 非 EQ 判定的原因分类")
    a("")
    a("原因类别由适配器从证明器输出中按固定规则提取（规则见各 `prover/adapters/*.py` 的说明）：")
    a("")
    a(table(["原因代码", "分类"], [[k or "（空）", v] for k, v in REASON_CLASS.items()]))
    a("")
    for p, r in m["reasons"].items():
        a(f"### {p}")
        a("")
        a("判定分布（全部实例）：" + "，".join(f"{v} {n}" for v, n in sorted(r["verdicts"].items())) + "。")
        a("")
        if r["reason_counts"]:
            a(table(["判定", "原因", "分类", "全部实例", "其中正例"],
                    [[v, c or "（空）", REASON_CLASS.get(c, c), n, r["reason_counts_pos"].get((v, c), 0)]
                     for (v, c), n in sorted(r["reason_counts"].items(), key=lambda x: -x[1])]))
            a("")
        if r["top_notes"]:
            a("最常见的说明（截断）：")
            a("")
            for note, n in r["top_notes"]:
                a(f"- {n} × `{note.replace('`', chr(39))}`")
            a("")

    # SQLite 实测
    s = m["sqlite_eq_pairs"]
    a("## SQLite 实测")
    a("")
    a(f"随机库：每套表结构 {meta.get('n_per_schema')} 个，固定种子 {meta.get('seed')}（第 k 套表结构用 seed+k），每表 0–{meta.get('max_rows')} 行，"
      f"可空列以 {meta.get('null_prob')} 的概率取 NULL，INT 列取自 {meta.get('int_pool')}，"
      f"TEXT 列取自 {meta.get('text_pool')}（混入数字串），主键不重复、NOT NULL 列不取 NULL。")
    a("")
    a(f"- 被任一证明器判 EQ 的对：{s['n']} 对（正例 {s['pos_n']}，负对照 {s['neg_n']}），SQLite 实测结果：" +
      "，".join(f"{k} {v}" for k, v in sorted(s["by_verdict"].items())) + "。")
    a(f"- 正例中被判 EQ 且 SQLite 实测 differs，即「标准 SQL 下等价、SQLite 下不等价」：{len(s['pos_differs'])} 对" +
      (("：" + ", ".join(f"`{x}`" for x in s["pos_differs"])) if s["pos_differs"] else "") +
      f"（其中 DuckDB 上结果一致的 {len(s['pos_differs_duckdb_agree'])} 对）。")
    a(f"- 负对照中被判 EQ 且 SQLite 实测 differs：{len(s['neg_differs'])} 对，其中 {s['neg_differs_duckdb_too']} 对在 DuckDB 上同样有反例，"
      "即按标准 SQL 也不等价，是证明器（或有界验证）判错，不是 SQLite 方言问题；逐条见「负对照」一节。")
    a(f"- 被完全证明器判 EQ 的 {s['complete_n']} 对中 SQLite 实测 differs 的：{len(s['complete_differs'])} 对。")
    a(f"- 方言敏感（CONSTPROP）且被判 EQ 的对：{s['dialect_sensitive_n']} 对，其中 differs {s['dialect_sensitive_differs']} 对。")
    if s["errors"]:
        a(f"- SQLite 执行报错的对：{', '.join(s['errors'])}")
    a(f"- 全部正例（不论证明器结论）的 SQLite 实测：" + "，".join(f"{k} {v}" for k, v in sorted(m["pos_sqlite"].items())) +
      f"；DuckDB：" + "，".join(f"{k} {v}" for k, v in sorted(m["pos_duckdb"].items())) + "。")
    if m["pos_duckdb_differs"]:
        a(f"- DuckDB 在正例上出现差异的对：{', '.join('`' + x + '`' for x in m['pos_duckdb_differs'])}（DuckDB 只作标准 SQL 的参照，不进结论）。")
    a("")

    # 耗时
    a("## 各证明器耗时")
    a("")
    a("单对超时 60 秒，墙钟时间（含 JVM/进程启动；QED 含解析器）。三个证明器依次单独运行，每个证明器 6 个实例并行"
      "（16 核宿主机上的 Docker 容器），耗时受并行负载影响，接近 60 秒的个例在别的负载下可能变成 TIMEOUT 或反之。")
    a("")
    a(table(["证明器", "实例数", "平均（秒）", "中位数", "最大", "EQ 对的平均", "合计"],
            [[p, t["n"], f"{t['mean']:.2f}", f"{t['median']:.2f}", f"{t['max']:.2f}",
              f"{t['mean_eq']:.2f}" if t["mean_eq"] is not None else "-", f"{t['total']:.0f}"]
             for p, t in m["timing"].items()]))
    a("")

    # 不可表达
    a("## 不可表达的 oracle（不进分母）")
    a("")
    a(table(["oracle", "来源", "原因"], [[d["oracle"], d["source"], " ".join(d["reason"].split())] for d in inexpressible]))
    a("")

    # 改写规则与口径
    a("## 输入改写与口径说明")
    a("")
    a("- 送证明器的 SQL 与 `prover/instances/*.sql` 完全相同，没有针对任何证明器做语法改写；适配器只做格式处理"
      "（SQLSolver 要求一行一条、不带分号；QED 解析器要求分号结尾；VeriEQL 的表名、列名在表结构里写成大写，查询原样传入）。")
    a("- 方言敏感：CONSTPROP 家族标为方言敏感，主口径照常计入；SQLite 实测给出它在 SQLite 下是否成立。")
    a("- 判定映射：SQLSolver 原生输出 EQ/NEQ/UNKNOWN/TIMEOUT，照搬；QED 只有 provable / not provable，分别记 EQ / UNKNOWN，"
      "解析器拒绝记 UNSUPPORTED；VeriEQL 找到反例记 NEQ，k=1..5 都没有反例记 EQ（有界），语法/不支持记 UNSUPPORTED。")
    a("- 负对照的「有反例」由 SQLite 随机库决定；没有反例不等于证明了等价，只是在 200 个随机库上没有找到。")
    a("")
    return "\n".join(L) + "\n"


def neg_analysis(d: dict) -> str:
    if d["sqlite"] == "differs":
        return "随机库上有反例：证明器判 EQ 错误" + ("；DuckDB 同样有反例" if d["duckdb"] == "differs" else "；DuckDB 未找到反例")
    t, p, s = d["template_id"], d["predicate_id"], d["schema_variant"]
    if s == "pk_notnull":
        return "pk_notnull 表结构下列都不为 NULL，依赖 NULL 的陷阱失效，很可能确实等价"
    return f"随机库上没有反例：谓词 {p} 在 nullable 表结构下让 {t} 的陷阱失效，很可能确实等价"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--instances", type=Path, default=DEFAULT_OUT / "instances.jsonl")
    ap.add_argument("--raw-dir", type=Path, default=RAW_DIR)
    ap.add_argument("--check", type=Path, default=HERE / "results" / "sqlite_check.jsonl")
    ap.add_argument("--smoke", type=Path, default=HERE / "results" / "smoke.csv")
    ap.add_argument("--status", type=Path, default=HERE / "results" / "install_status.json",
                    help="各证明器的安装状态（smoke.py 生成）")
    ap.add_argument("--csv", type=Path, default=HERE / "results" / "results.csv")
    ap.add_argument("--md", type=Path, default=ROOT / "reports" / "0.3_prover.md")
    ap.add_argument("--json", type=Path, default=ROOT / "reports" / "0.3_prover.json")
    a = ap.parse_args(argv)
    instances = load_instances(a.instances)
    raw = {p: load_raw(a.raw_dir / f"{p}.jsonl") for p in PROVERS}
    available = [p for p in PROVERS if raw[p]]
    meta, check = load_check(a.check)
    rows = build_rows(instances, raw, check)
    write_csv(rows, a.csv)
    m = compute(instances, rows, check, available)
    lock = json.loads((HERE / "third_party.lock.json").read_text(encoding="utf-8"))
    smoke = list(csv.DictReader(open(a.smoke, encoding="utf-8"))) if a.smoke.exists() else []
    inex = yaml.safe_load((HERE / "templates" / "inexpressible.yaml").read_text(encoding="utf-8"))["inexpressible"]
    status = json.loads(a.status.read_text(encoding="utf-8")) if a.status.exists() else {}
    a.md.parent.mkdir(parents=True, exist_ok=True)
    a.md.write_text(render(m, meta, lock, smoke, inex, status), encoding="utf-8", newline="\n")

    def jsonable(x):
        if isinstance(x, Counter) or isinstance(x, dict):
            return {(" / ".join(k) if isinstance(k, tuple) else k): jsonable(v) for k, v in x.items()}
        if isinstance(x, list):
            return [jsonable(v) for v in x]
        return x
    a.json.write_text(json.dumps(jsonable(m), ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    print(json.dumps({"rows": len(rows), "available": available, **{k: m["pass"][k] for k in m["pass"]}},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
