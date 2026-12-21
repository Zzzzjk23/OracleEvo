"""用变异体扩充任务卡：给每张卡加一组「按它的补丁造出的、可观察的变异体」作留出考题。

输入是变异体探针的结果（phase2/results/mutant_probe/{llm,mech}/）。输出写到 phase2/card_mutants/<卡>.yaml，
不改 phase2/cards/*.yaml（`make cards` 会重新生成它们），也不进任何提示词（提示词只读卡片的 visible 部分）。

每个变异体记录：改了什么（函数、原文、新文）、在哪个基线上、被哪些现有 oracle 抓到、
最多 3 个能区分变异体和基线的例子（开发集 bug 的建库语句 + 一条查询 + 两边的结果）。
「是否与补丁同机制」没有办法自动判定，一律标 unverified。
未对应到任何卡的（只给函数生成的、机械替换的）进 _unassigned.yaml，可作通用考题。

    python phase2/card_mutants.py            # 在容器里跑（需要探针已经跑过 build、run、gap）
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import yaml  # noqa: E402

from phase2 import mutant_llm as ml  # noqa: E402
from phase2 import mutant_probe as mp  # noqa: E402
from tools import canon  # noqa: E402
from tools.run_sql import run_sql  # noqa: E402

OUT = REPO_ROOT / "phase2" / "card_mutants"
REPORT = REPO_ROOT / "reports" / "2.0_card_mutants.md"
MAX_EXAMPLES = 3


def load_set(name: str) -> dict:
    """mech2 的编号和 mech 重叠（都是 函数#序号），读入时加前缀 mech2: 区分。"""
    d = mp.RESULT_ROOT / name
    j = lambda f: json.loads((d / f).read_text(encoding="utf-8"))  # noqa: E731
    pre = "mech2:" if name == "mech2" else ""
    return {"mutants": {pre + m["id"]: {**m, "id": pre + m["id"]} for m in j("mutants.json")["mutants"]},
            "builds": {pre + b["id"]: {**b, "id": pre + b["id"]} for b in j("builds.json")},
            "runs": {pre + r["id"]: {**r, "id": pre + r["id"]} for r in j("runs.json")["results"]},
            "gap": {pre + k: v for k, v in j("gap.json").items()}}


def cards_per_mutant() -> dict[tuple, list[str]]:
    """同一个改动可能被几张卡的请求各生成一次（探针里只留了第一个）。这里从缓存的回复重新统计：
    (起, 止, 新文) → 生成过它的卡。"""
    src = (mp.WORK / "sqlite3.c").read_text(encoding="utf-8", errors="surrogateescape")
    masked = mp.mask(src)
    out: dict[tuple, set[str]] = defaultdict(set)
    for path in sorted(ml.RAW.glob("*.json")):
        rec = json.loads(path.read_text(encoding="utf-8"))
        if rec["condition"] != "patch":
            continue
        edit = ml.parse_edit(rec["response"]["choices"][0]["message"].get("content"))
        if edit is None:
            continue
        lo, hi = mp.function_span(src, masked, rec["fn"])
        loc = ml.locate(src, lo, hi, edit["old"], edit["new"])
        if not isinstance(loc, str):
            out[(loc, edit["new"])].add(rec["card"])
    return {k: sorted(v) for k, v in out.items()}


def rows_of(binary: str, setup: list[str], query: str) -> list[str] | None:
    r = run_sql(binary, [*setup, query], timeout=20.0)
    i = len(setup)
    if r.timed_out or r.returncode is None or r.returncode < 0 or r.errors[i]:
        return None
    return sorted(canon.rows(r.per_statement[i]))


def examples(m: dict, run: dict, targets: dict[str, dict], binary: str, base: str) -> list[dict]:
    """最短的几个能区分变异体和基线的例子；每个都重跑确认。"""
    cands = []
    for tid, idx in run["diverge"].items():
        t = targets[tid]
        for i in idx:
            cands.append((sum(map(len, t["setup"])) + len(t["queries"][i]), tid, i))
    out = []
    for _, tid, i in sorted(cands):
        t = targets[tid]
        q = t["queries"][i]
        want, got = rows_of(base, t["setup"], q), rows_of(binary, t["setup"], q)
        if want is None or got is None or want == got:
            continue
        out.append({"database_of": tid, "setup": t["setup"], "query": q, "baseline": want, "mutant": got})
        if len(out) >= MAX_EXAMPLES:
            break
    return out


def entry(m: dict, source: str, cards: list[str], data: dict, targets: dict, base_sha: str) -> dict | None:
    run, build = data["runs"].get(m["id"]), data["builds"][m["id"]]
    if build["build"] != "ok" or not run or not run["diverge"]:
        return None
    ex = examples(m, run, targets, build["binary"], str(mp.WORK / "base_sqlite3"))
    if not ex:
        return None
    return {"id": m["id"], "source": source, "generated_from_cards": cards, "function": m["function"],
            "line_in_amalgamation": m["line"], "base": f"sqlite {base_sha}",
            "edit": {"old": m["old"], "new": m["new"]}, "explanation": m.get("context", "") if not source.startswith("mech") else "",
            "observable_in": {"databases": len(run["diverge"]), "queries": sum(len(v) for v in run["diverge"].values())},
            "caught_by_existing_oracles": data["gap"].get(m["id"], []),
            "mechanism_match": "unverified", "examples": ex}


def build_all() -> dict:
    base_sha = (mp.WORK / "REV").read_text().strip()
    targets = {t["id"]: t for t in mp.prepare_targets(104)}
    by_card: dict[str, list[dict]] = defaultdict(list)
    unassigned: list[dict] = []
    assoc = cards_per_mutant()
    llm = load_set("llm")
    for m in llm["mutants"].values():
        cards = assoc.get(((m["start"], m["end"]), m["new"]), []) if m["op"] == "patch" else []
        e = entry(m, "llm-patch" if m["op"] == "patch" else "llm-free", cards, llm, targets, base_sha)
        if e is None:
            continue
        for c in cards:
            by_card[c].append(e)
        if not cards:
            unassigned.append(e)
    for name in ("mech", "mech2"):
        data_m = load_set(name)
        for m in data_m["mutants"].values():
            e = entry(m, name, [], data_m, targets, base_sha)
            if e:
                unassigned.append(e)
    return {"by_card": by_card, "unassigned": unassigned}


def write(data: dict) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    cards = sorted(p.stem for p in (REPO_ROOT / "phase2" / "cards").glob("*.yaml"))
    for c in cards:
        doc = {"card": c, "note": "按该卡补丁生成的、在开发集建库语句上可观察的变异体。机制是否相同未核实；"
               "只作留出考题，不进提示词。", "mutants": data["by_card"].get(c, [])}
        (OUT / f"{c}.yaml").write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, width=100),
                                       encoding="utf-8", newline="\n")
    doc = {"note": "没有对应到任何卡的可观察变异体（只给函数生成的、机械替换的），可作通用考题。",
           "mutants": data["unassigned"]}
    (OUT / "_unassigned.yaml").write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, width=100),
                                          encoding="utf-8", newline="\n")

    lines = ["# 任务卡的变异体考题", "",
             "重算：`mingw32-make card-mutants`（不调用模型，读探针结果）。本文件由 `phase2/card_mutants.py` 生成。", "",
             "每张卡新增一组由它的补丁生成、并且在开发集建库语句上可观察的变异体，写在 `phase2/card_mutants/<卡>.yaml`。"
             "它们不进提示词，只作留出考题。同一个变异体可能被几张卡各生成一次，所以各卡的数不能直接相加。", "",
             "| 卡 | 变异体 | 其中现有 oracle 一个都抓不到 | 涉及函数 |", "| --- | --- | --- | --- |"]
    for c in cards:
        ms = data["by_card"].get(c, [])
        lines.append(f"| {c} | {len(ms)} | {sum(not m['caught_by_existing_oracles'] for m in ms)} | "
                     f"{', '.join(sorted({m['function'] for m in ms})) or '-'} |")
    un = data["unassigned"]
    lines += ["", f"未对应到卡的：{len(un)} 个（其中现有 oracle 抓不到 {sum(not m['caught_by_existing_oracles'] for m in un)}），"
              "写在 `_unassigned.yaml`。", "",
              "## 局限", "",
              "- 「与补丁同机制」没有核实，所有变异体标 `mechanism_match: unverified`。探针里发现不同补丁常生成同一个改动，"
              "说明补丁对生成位置的影响有限。",
              "- 例子取自开发集 bug 的建库语句和简单查询池（没有聚合、窗口函数、复合查询）。",
              "- 变异体只在合并源码 `sqlite3.c`（基线 SQLite 最新版）上，用 -O0 编译；要重新编出来用 "
              "`python phase2/mutant_probe.py --set llm build`。", ""]
    REPORT.write_text("\n".join(lines), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args(argv)
    mp.use_set("llm")
    data = build_all()
    write(data)
    print(f"写到 {OUT}；报告 {REPORT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
