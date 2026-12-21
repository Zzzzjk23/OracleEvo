"""实验 1.1 聚集性：bug 的修复改动是否集中在少数函数上。

把每个语料 bug 的补丁按出错版源码映射到函数，和「按代码行数随机落点」的零假设比较。
通过线在运行前定下（logs/decisions.md）。写 reports/1.1_clustering.{md,json} 和
phase1/results/bug_functions.csv。

    python phase1/clustering.py
"""
from __future__ import annotations

import argparse
import collections
import csv
import json
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from phase1.cfunctions import functions  # noqa: E402
from tools.patches import is_fix_file  # noqa: E402

REFERENCE = "693d3460f96ac790bca11e4923a52f4835d342c3"  # 阶段 0 用的镜像 HEAD
TOP_FUNCTIONS = 20
TOP_FILES = 10
HOT_SIZES = (20, 50, 100)
SIMULATIONS = 10000
SEED = 20261210
PERCENTILE = 99
MIN_RATIO = 1.5
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@")


def is_source(path: str, engine_only: bool) -> bool:
    if not path.endswith(".c") or not is_fix_file(path) or "test" in path.rsplit("/", 1)[-1]:
        return False
    return path.startswith("src/") or not engine_only


def old_ranges(diff: str) -> list[tuple[int, int]]:
    """-U0 diff 里每个 hunk 在旧文件中的行区间。纯插入记为插入点前后两行之间 (a, a)。"""
    out = []
    for line in diff.split("\n"):
        m = _HUNK.match(line)
        if m:
            start, count = int(m[1]), 1 if m[2] is None else int(m[2])
            out.append((start, start + count - 1) if count else (start, start))
    return out


def touched(funcs: list[tuple[str, int, int]], ranges: list[tuple[int, int]]) -> list[str]:
    """和任一区间重叠的函数名。插在函数结束行之后的纯插入不算（那是新代码）。"""
    out = []
    for name, start, end in funcs:
        if any(a < end and b >= start if a == b else a <= end and b >= start for a, b in ranges):
            if name not in out:
                out.append(name)
    return out


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                          check=True).stdout.decode("utf-8", "replace")


def inventory(repo: Path, rev: str) -> dict[str, int]:
    """rev 上全部函数：'file:function' → 行数。"""
    out: dict[str, int] = {}
    for path in _git(repo, "ls-tree", "-r", "--name-only", rev, "src", "ext").split("\n"):
        if is_source(path, engine_only=False):
            for name, start, end in functions(_git(repo, "show", f"{rev}:{path}")):
                key = f"{path}:{name}"
                out[key] = out.get(key, 0) + end - start + 1
    return out


def map_bug(repo: Path, meta: dict) -> tuple[dict[str, int], int, int]:
    """返回 (改到的函数 → 出错版里的行数, 映射到函数的 hunk 数, hunk 总数)。"""
    buggy, fixed = meta["fix"]["git_buggy"], meta["fix"]["git_fixed"]
    found: dict[str, int] = {}
    mapped = total = 0
    for path in meta["patch"]["files"]:
        if not is_source(path, engine_only=False):
            continue
        ranges = old_ranges(_git(repo, "diff", "--no-renames", "-U0", buggy, fixed, "--", path))
        try:
            funcs = functions(_git(repo, "show", f"{buggy}:{path}"))
        except subprocess.CalledProcessError:  # 修复时新增的文件
            continue
        total += len(ranges)
        mapped += sum(bool(touched(funcs, [r])) for r in ranges)
        sizes = collections.Counter()
        for name, start, end in funcs:
            sizes[name] += end - start + 1
        for name in touched(funcs, ranges):
            found[f"{path}:{name}"] = sizes[name]
    return found, mapped, total


def weights(bug_keys: list[list[str]]) -> collections.Counter:
    """每个 bug 权重 1，平分给它改到的各个单位。"""
    out: collections.Counter = collections.Counter()
    for keys in bug_keys:
        for k in keys:
            out[k] += 1 / len(keys)
    return out


def top_share(w, k: int) -> float:
    values = np.sort(np.asarray(list(w.values()) if hasattr(w, "values") else w))[::-1]
    return float(values[:k].sum() / values.sum())


def simulate(counts: list[int], p: np.ndarray, k: int, rounds: int, rng) -> tuple[np.ndarray, np.ndarray]:
    """零假设：第 i 个 bug 按概率 p 不放回抽 counts[i] 个单位。返回每轮的 (top-k 占比, 命中单位数)。

    不放回抽样用 Gumbel top-k 技巧的等价做法：有放回抽取，重复的重抽。
    """
    cdf = np.cumsum(p)
    cdf[-1] = 1.0
    flat_w = np.concatenate([np.full(c, 1 / c) for c in counts])
    owner = np.concatenate([np.full(c, i) for i, c in enumerate(counts)])
    n = len(p)
    shares, distinct = np.empty(rounds), np.empty(rounds)
    for r in range(rounds):
        draw = np.searchsorted(cdf, rng.random(len(flat_w)), side="right")
        while True:
            keys = owner * n + draw
            order = np.argsort(keys, kind="stable")
            dup = order[1:][keys[order][1:] == keys[order][:-1]]
            if not len(dup):
                break
            draw[dup] = np.searchsorted(cdf, rng.random(len(dup)), side="right")
        totals = np.bincount(draw, weights=flat_w, minlength=n)
        hit = totals[totals > 0]
        distinct[r] = len(hit)
        top = np.partition(hit, -k)[-k:] if len(hit) > k else hit
        shares[r] = top.sum() / totals.sum()
    return shares, distinct


def analyse(bug_keys: list[list[str]], sizes: dict[str, int], k: int, rounds: int, uniform: bool) -> dict:
    names = sorted(sizes)
    p = np.ones(len(names)) if uniform else np.array([sizes[n] for n in names], dtype=float)
    p /= p.sum()
    w = weights(bug_keys)
    shares, distinct = simulate([len(b) for b in bug_keys], p, k, rounds, np.random.default_rng(SEED))
    observed = top_share(w, k)
    return {
        "bugs": len(bug_keys), "units": len(names), "k": k,
        "observed_share": observed, "null_mean_share": float(shares.mean()),
        "null_pct_share": float(np.percentile(shares, PERCENTILE)),
        "ratio": observed / float(shares.mean()),
        "observed_hit": len(w), "null_mean_hit": float(distinct.mean()),
        "p_value": float((1 + (shares >= observed).sum()) / (1 + rounds)),
    }


def passes(result: dict) -> bool:
    return result["observed_share"] > result["null_pct_share"] and result["ratio"] >= MIN_RATIO


def forecast(dev: list[list[str]], later: list[list[str]], sizes: dict[str, int], k: int) -> dict:
    """用开发集挑 bug 权重最高的 k 个函数，看后来的 bug 有多少改到了它们。"""
    w = weights(dev)
    hot = {name for name, _ in sorted(w.items(), key=lambda kv: (-kv[1], kv[0]))[:k]}
    hits = sum(bool(hot & set(b)) for b in later)
    code = sum(sizes[h] for h in hot) / sum(sizes.values())
    # 零假设下一个改了 n 个函数的 bug 至少碰到一次热点的概率（按行数近似为有放回）
    expected = sum(1 - (1 - code) ** len(b) for b in later) / len(later)
    return {"k": k, "hot_code_share": code, "later_bugs": len(later), "hits": hits,
            "hit_share": hits / len(later), "expected_share": expected,
            "lift": (hits / len(later)) / expected if expected else 0.0}


def build_dataset(root: Path, repo: Path) -> tuple[list[dict], dict[str, int], dict]:
    sizes = inventory(repo, REFERENCE)
    rows, mapped, total = [], 0, 0
    for path in sorted((root / "corpus" / "bugs").glob("*/bug.yaml")):
        meta = yaml.safe_load(path.read_text(encoding="utf-8"))
        found, m, t = map_bug(repo, meta)
        mapped, total = mapped + m, total + t
        for key, size in found.items():
            sizes.setdefault(key, size)  # 参考版里已删除或改名的函数
        rows.append({"id": meta["id"], "split": meta["split"], "functions": sorted(found)})
    return rows, sizes, {"hunks_mapped": mapped, "hunks_total": total}


def run(rows: list[dict], sizes: dict[str, int], rounds: int) -> dict:
    engine_sizes = {k: v for k, v in sizes.items() if k.startswith("src/")}
    file_sizes = collections.Counter()
    for k, v in engine_sizes.items():
        file_sizes[k.split(":")[0]] += v

    def keys(split: str | None, engine: bool = True) -> list[list[str]]:
        out = []
        for r in rows:
            if split and r["split"] != split:
                continue
            f = [x for x in r["functions"] if x.startswith("src/") or not engine]
            if f:
                out.append(f)
        return out

    def files(split: str | None) -> list[list[str]]:
        return [sorted({x.split(":")[0] for x in b}) for b in keys(split)]

    result = {
        "bugs_total": len(rows),
        "bugs_mapped": sum(bool(r["functions"]) for r in rows),
        "main": analyse(keys(None), engine_sizes, TOP_FUNCTIONS, rounds, uniform=False),
        "variants": {
            "只看开发集": analyse(keys("dev"), engine_sizes, TOP_FUNCTIONS, rounds, uniform=False),
            "只看留出集": analyse(keys("heldout"), engine_sizes, TOP_FUNCTIONS, rounds, uniform=False),
            "含扩展模块 ext/": analyse(keys(None, engine=False), sizes, TOP_FUNCTIONS, rounds, uniform=False),
            "零假设改为每个函数等概率": analyse(keys(None), engine_sizes, TOP_FUNCTIONS, rounds, uniform=True),
            "按文件（前 10 个文件）": analyse(files(None), dict(file_sizes), TOP_FILES, rounds, uniform=False),
        },
        "forecast": [forecast(keys("dev"), keys("heldout"), engine_sizes, k) for k in HOT_SIZES],
    }
    result["pass"] = passes(result["main"])
    w = weights(keys(None))
    total_lines = sum(engine_sizes.values())
    result["top_functions"] = [
        {"function": name, "bugs": sum(name in b for b in keys(None)), "weight": round(v, 2),
         "code_share": engine_sizes[name] / total_lines}
        for name, v in sorted(w.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_FUNCTIONS]]
    fw = weights(files(None))
    result["top_files"] = [
        {"file": name, "bugs": sum(name in b for b in files(None)), "weight": round(v, 2),
         "code_share": file_sizes[name] / total_lines}
        for name, v in sorted(fw.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_FILES]]
    return result


def render(r: dict) -> str:
    m = r["main"]
    out = ["# 实验 1.1 聚集性", "",
           "重算：`mingw32-make clustering`。本文件由 `phase1/clustering.py` 生成。", "",
           f"## 结论：{'通过' if r['pass'] else '**未通过**'}", "",
           f"bug 权重最多的 {m['k']} 个引擎函数占了 {m['observed_share']:.1%}；按代码行数随机落点时平均只占 "
           f"{m['null_mean_share']:.1%}（{PERCENTILE} 分位 {m['null_pct_share']:.1%}）。"
           f"是随机情况的 {m['ratio']:.1f} 倍，p = {m['p_value']:.4f}（{SIMULATIONS} 次模拟）。", "",
           f"通过线（运行前定下）：超过零假设的 {PERCENTILE} 分位，且不低于均值的 {MIN_RATIO} 倍。", "",
           "## 数据", "",
           f"- 语料 {r['bugs_total']} 个 bug，{r['bugs_mapped']} 个能把补丁映射到出错版的 C 函数；"
           f"主口径用其中改到引擎 `src/` 的 {m['bugs']} 个。",
           f"- hunk 映射到函数的比例：{r['hunks_mapped']}/{r['hunks_total']}。其余改的是函数外的代码"
           "（宏、结构体、注释、新增函数）。",
           f"- 引擎函数共 {m['units']} 个。每个 bug 权重 1，平分给它改到的函数。", "",
           "## 稳健性", "",
           "| 口径 | bug 数 | 实测占比 | 随机均值 | 倍数 | 超过 99 分位 |", "| --- | --- | --- | --- | --- | --- |"]
    for name, v in [("主口径", m), *r["variants"].items()]:
        out.append(f"| {name} | {v['bugs']} | {v['observed_share']:.1%} | {v['null_mean_share']:.1%} | "
                   f"{v['ratio']:.1f} | {'是' if v['observed_share'] > v['null_pct_share'] else '否'} |")
    out += ["", "## 用早期 bug 预测后来的 bug", "",
            "只用开发集（较早的一半）挑热点函数，看留出集（较晚的一半）的 bug 有多少改到了它们。"
            "这是「定位」用法真正需要的性质。", "",
            "| 热点函数数 | 占引擎代码 | 后来的 bug 命中 | 随机预期 | 提升倍数 |", "| --- | --- | --- | --- | --- |"]
    for f in r["forecast"]:
        out.append(f"| {f['k']} | {f['hot_code_share']:.1%} | {f['hits']}/{f['later_bugs']}（{f['hit_share']:.1%}） | "
                   f"{f['expected_share']:.1%} | {f['lift']:.1f} |")
    for title, key, rows in (("函数", "function", r["top_functions"]), ("文件", "file", r["top_files"])):
        out += ["", f"## bug 最多的{title}", "",
                f"| {title} | 涉及的 bug 数 | 权重 | 占引擎代码 |", "| --- | --- | --- | --- |"]
        out += [f"| `{x[key]}` | {x['bugs']} | {x['weight']} | {x['code_share']:.2%} |" for x in rows]
    out += ["", "## 局限", "",
            "- 语料不是随机样本：只收了能复现的 bug，来源偏向 SQLancer 和带回归测试的修复提交。"
            "某些模块的 bug 可能因为更容易被这些方法发现而显得集中。",
            f"- 函数大小取参考版本 `{REFERENCE[:12]}`，不是每个 bug 当时的版本。",
            "- 补丁改到的地方不一定是缺陷的根源。", ""]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", type=Path, default=REPO_ROOT / "third_party" / "sqlite")
    ap.add_argument("--simulations", type=int, default=SIMULATIONS)
    a = ap.parse_args(argv)
    rows, sizes, hunks = build_dataset(REPO_ROOT, a.repo)
    result = {**run(rows, sizes, a.simulations), **hunks}
    results = REPO_ROOT / "phase1" / "results"
    results.mkdir(parents=True, exist_ok=True)
    with open(results / "bug_functions.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["bug_id", "split", "function"])
        w.writerows([r["id"], r["split"], fn] for r in rows for fn in r["functions"])
    (REPO_ROOT / "reports" / "1.1_clustering.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    (REPO_ROOT / "reports" / "1.1_clustering.md").write_text(render(result), encoding="utf-8", newline="\n")
    print(json.dumps({"pass": result["pass"], "main": result["main"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
