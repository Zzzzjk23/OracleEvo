"""实验 2.1 的任务卡：对候选 bug 跑现有 oracle、派生考题，按固定规则挑 10 张。

候选池：开发集（留出集继续留作外部检验）、R2 能算对、补丁映射到引擎函数、分歧查询能切成模板槽位。
入选条件：TLP、NoREC、EET 在原始考题上都没抓到，且派生出至少 MIN_VARIANTS 道考题。
排序：优化开关对比也没抓到的优先，其次按出错函数在开发集里的 bug 密度；同一函数最多 1 张，同一文件最多 3 张。

产出 phase2/cards/<bug-id>.yaml、phase2/results/pool.json、reports/2.0_cards.md。

    python phase2/cards.py
"""
from __future__ import annotations

import argparse
import collections
import csv
import json
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from phase1.clustering import weights  # noqa: E402
from phase2 import oracle, variants  # noqa: E402
from phase2.query_parts import split_query  # noqa: E402
from refsem import evaluators  # noqa: E402
from refsem.common import Unsupported, canon_rows, parse_cli_rows  # noqa: E402
from refsem.run_coverage import binary_for, load_bug  # noqa: E402

CARDS = 10
MIN_VARIANTS = 2
MAX_PER_FILE = 3
TEMPLATE_ORACLES = ("TLP", "NoREC", "EET")
OPT_OFF = "OptOff"
SHAPES = {"extra": "多返回了行", "missing": "少返回了行", "values": "行数对但值错", "mixed": "行数和内容都错"}


def shape(good: list[str], bad: list[str]) -> str:
    g, b = collections.Counter(good), collections.Counter(bad)
    if len(bad) > len(good) and not g - b:
        return "extra"
    if len(bad) < len(good) and not b - g:
        return "missing"
    return "values" if len(bad) == len(good) else "mixed"


def opt_off(buggy: str, fixed: str, setup: list[str], query: str) -> str:
    """同一版本上「正常执行」对比「关闭全部优化并去掉索引」。"""
    def agrees(binary: str) -> bool | None:
        normal = variants.outputs(binary, setup, query)
        try:
            off = evaluators.run_r0(binary, [*setup, query])[-1]
        except Unsupported:
            return None
        rows = parse_cli_rows("\n".join(normal)) if normal is not None else None
        if rows is None or off.error:
            return None
        return sorted(map(repr, canon_rows(query, rows))) == sorted(map(repr, off.rows))

    good, bad = agrees(fixed), agrees(buggy)
    if good is None or bad is None:
        return oracle.NOT_APPLICABLE
    if not good:
        return oracle.FALSE_ALARM
    return oracle.NO_DIVERGENCE if bad else oracle.CAUGHT


def examine(bug_id: str) -> dict:
    bug = load_bug(REPO_ROOT / "corpus", bug_id)
    d = bug["repro"]["diverging_query"] - 1
    setup, query = bug["statements"][:d], bug["statements"][d]
    buggy = binary_for(bug["fix"]["git_buggy"], bug["build"]["flags"])
    fixed = binary_for(bug["fix"]["git_fixed"], bug["build"]["flags"])
    good, bad = variants.outputs(fixed, setup, query), variants.outputs(buggy, setup, query)
    if good is None or bad is None or good == bad:
        return {"id": bug_id, "usable": False}
    setup = variants.minimize(buggy, fixed, setup, query)
    runs = {o.name: oracle.judge(o, setup, query, buggy, fixed) for o in oracle.load_oracles()}
    runs[OPT_OFF] = opt_off(buggy, fixed, setup, query)
    return {"id": bug_id, "usable": True, "setup": setup, "query": query, "shape": shape(good, bad),
            "good": good, "bad": bad, "oracles": runs,
            "variants": variants.derive(buggy, fixed, setup, query)}


def pool_ids(root: Path) -> tuple[list[str], dict[str, list[str]], dict[str, int]]:
    """返回 (候选池, bug → 引擎函数, 漏斗计数)。"""
    funcs: dict[str, list[str]] = collections.defaultdict(list)
    with open(root / "phase1" / "results" / "bug_functions.csv", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            if r["function"].startswith("src/"):
                funcs[r["bug_id"]].append(r["function"])
    with open(root / "refsem" / "results" / "R2_dev.csv", encoding="utf-8", newline="") as f:
        dev = list(csv.DictReader(f))
    covered = [r["bug_id"] for r in dev if r["status"] == "covered"]
    located = [i for i in covered if funcs.get(i)]
    sliceable = []
    for i in located:
        bug = load_bug(root / "corpus", i)
        if split_query(bug["statements"][bug["repro"]["diverging_query"] - 1]):
            sliceable.append(i)
    counts = {"开发集": len(dev), "R2 能算对": len(covered), "且补丁映射到引擎函数": len(located),
              "且分歧查询能切成模板槽位": len(sliceable)}
    return sliceable, dict(funcs), counts


def eligible(e: dict) -> bool:
    return (e["usable"] and len(e["variants"]) >= MIN_VARIANTS
            and all(e["oracles"][n] != oracle.CAUGHT for n in TEMPLATE_ORACLES))


def select(examined: list[dict], funcs: dict[str, list[str]], density: dict[str, float],
           count: int = CARDS) -> list[dict]:
    def hottest(e: dict) -> str:
        return max(funcs[e["id"]], key=lambda f: (density.get(f, 0), f))

    ranked = sorted((e for e in examined if eligible(e)),
                    key=lambda e: (e["oracles"][OPT_OFF] == oracle.CAUGHT, -density.get(hottest(e), 0), e["id"]))
    chosen, used_functions, used_files = [], set(), collections.Counter()
    for e in ranked:
        f = hottest(e)
        path = f.split(":")[0]
        if f in used_functions or used_files[path] >= MAX_PER_FILE:
            continue
        chosen.append({**e, "hottest_function": f})
        used_functions.add(f)
        used_files[path] += 1
        if len(chosen) == count:
            break
    return chosen


def commit_message(repo: Path, sha: str) -> str:
    text = subprocess.run(["git", "-C", str(repo), "log", "-1", "--format=%B", sha],
                          capture_output=True, check=True).stdout.decode("utf-8", "replace")
    return text.split("\nFossilOrigin-Name:")[0].strip()


def card(e: dict, funcs: list[str], repo: Path) -> dict:
    bug = load_bug(REPO_ROOT / "corpus", e["id"])
    return {
        "id": e["id"],
        "title": bug["title"],
        "location": {"functions": funcs, "hottest_function": e["hottest_function"],
                     "patch": f"corpus/bugs/{e['id']}/fix.patch"},
        "mechanism": {"from": f"修复提交信息原文，{bug['fix']['git_fixed']}",
                      "text": commit_message(repo, bug["fix"]["git_fixed"])},
        "error_shape": {"kind": e["shape"], "meaning": SHAPES[e["shape"]],
                        "correct": e["good"][:20], "buggy": e["bad"][:20]},
        "missed_by": e["oracles"],
        "build": {"git_buggy": bug["fix"]["git_buggy"], "git_fixed": bug["fix"]["git_fixed"],
                  "flags": bug["build"]["flags"]},
        # 合成器只看 visible；得分按 heldout 算
        "visible": [{"setup": e["setup"], "query": e["query"]}],
        "heldout": e["variants"],
    }


def render(counts: dict, examined: list[dict], chosen: list[dict]) -> str:
    usable = [e for e in examined if e["usable"]]
    names = [*TEMPLATE_ORACLES, OPT_OFF]
    out = ["# 实验 2.1 任务卡", "", "重算：`mingw32-make cards`。本文件由 `phase2/cards.py` 生成。", "",
           "## 候选池", "", "| 步骤 | bug 数 |", "| --- | --- |"]
    out += [f"| {k} | {v} |" for k, v in counts.items()]
    out += [f"| 且能在两版上稳定执行 | {len(usable)} |",
            f"| 且 TLP、NoREC、EET 都没抓到、派生出 ≥ {MIN_VARIANTS} 道考题 | {sum(map(eligible, examined))} |",
            f"| 入选 | {len(chosen)} |", "",
            "## 现有 oracle 在原始考题上的表现", "",
            "每个 oracle 只套在触发 bug 的那一条查询上。真实测试时 oracle 会在同一数据库上生成大量别的查询，"
            "所以这里的「没抓到」只说明这条考题上看不出来。OptOff 是同一版本关闭全部优化并去掉索引后对比。", "",
            "| oracle | 抓到 | 没有分歧 | 修复版上就不成立 | 不适用 |", "| --- | --- | --- | --- | --- |"]
    for n in names:
        c = collections.Counter(e["oracles"][n] for e in usable)
        out.append(f"| {n} | {c[oracle.CAUGHT]} | {c[oracle.NO_DIVERGENCE]} | {c[oracle.FALSE_ALARM]} | "
                   f"{c[oracle.NOT_APPLICABLE]} |")
    missed = sum(all(e["oracles"][n] != oracle.CAUGHT for n in names) for e in usable)
    out += ["", f"四个都没抓到的：{missed}/{len(usable)}。", "", "## 入选的任务卡", "",
            "| bug | 出错最密的函数 | 错误形态 | OptOff | 考题（可见 + 留出） |", "| --- | --- | --- | --- | --- |"]
    for e in chosen:
        out.append(f"| {e['id']} | `{e['hottest_function']}` | {SHAPES[e['shape']]} | "
                   f"{'抓到' if e['oracles'][OPT_OFF] == oracle.CAUGHT else '没抓到'} | 1 + {len(e['variants'])} |")
    out += ["", "每张卡在 `phase2/cards/<bug>.yaml`。", "", "## 局限", "",
            "- 留出考题是原始考题的小改动（换运算符、常量、投影或数据），和原题很接近，"
            "抓到它们不等于能抓到同类的其他 bug。框架文档设想的变异体家族（改源码造新 bug）还没做。",
            "- 每道派生题和原题在查询或结果上不同，但没有保证它们触发的是不同的代码路径。",
            "- 只选了分歧查询形状简单的 bug（无聚合、分组、复合查询），因为模板需要能套上去。",
            "- 「机制」是修复提交信息的原文，没有另外提炼。", ""]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--repo", type=Path, default=REPO_ROOT / "third_party" / "sqlite")
    a = ap.parse_args(argv)
    ids, funcs, counts = pool_ids(REPO_ROOT)
    with ProcessPoolExecutor(max_workers=a.jobs) as pool:
        examined = list(pool.map(examine, ids))
    with open(REPO_ROOT / "phase1" / "results" / "bug_functions.csv", encoding="utf-8", newline="") as f:
        per_bug: dict[str, list[str]] = collections.defaultdict(list)
        for r in csv.DictReader(f):
            if r["split"] == "dev" and r["function"].startswith("src/"):
                per_bug[r["bug_id"]].append(r["function"])
    chosen = select(examined, funcs, weights(list(per_bug.values())))
    cards_dir = REPO_ROOT / "phase2" / "cards"
    cards_dir.mkdir(parents=True, exist_ok=True)
    for old in cards_dir.glob("*.yaml"):
        old.unlink()
    for e in chosen:
        (cards_dir / f"{e['id']}.yaml").write_text(
            yaml.safe_dump(card(e, funcs[e["id"]], a.repo), allow_unicode=True, sort_keys=False, width=100),
            encoding="utf-8", newline="\n")
    results = REPO_ROOT / "phase2" / "results"
    results.mkdir(parents=True, exist_ok=True)
    (results / "pool.json").write_text(json.dumps(
        [{"id": e["id"], "usable": e["usable"], "oracles": e.get("oracles"), "shape": e.get("shape"),
          "variants": len(e.get("variants", []))} for e in examined],
        ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    (REPO_ROOT / "reports" / "2.0_cards.md").write_text(
        render(counts, examined, chosen), encoding="utf-8", newline="\n")
    print(f"pool {len(ids)}, eligible {sum(map(eligible, examined))}, cards {len(chosen)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
