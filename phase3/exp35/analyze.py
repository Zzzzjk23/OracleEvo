"""OracleEvo 3.5 v1 host-side statistics (docs/exp35_impl.md section 8, design section 7).

Pure functions compare two arms on target-level 0/1 scores. ``main`` only reads result
files and writes aggregates. It does not call a model and does not read private prompts.
"""
from __future__ import annotations

import argparse
import csv
import io
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from phase3.exp35 import common

# Section 8: one shared draw matrix per cohort, built once and reused.
_STATS = common.FROZEN["stats"]
BOOTSTRAP_B = int(_STATS["bootstrap"])
BOOTSTRAP_SEED = int(_STATS["bootstrap_seed"])
PRACTICAL_PP = float(_STATS["practical_pp"])
ALARM_WARN_PP = float(_STATS["alarm_warn_pp"])
COST_WARN_RATIO = float(_STATS["cost_warn_ratio"])
MIN_FUNCTIONS = int(_STATS["min_functions"])

METRICS = (
    "any_strict", "new_only", "reuse_only", "new_increment",
    "new_only_exact", "old_or_unknown_only_exact", "new_increment_exact",
    "any_strict_stable",
)
SCORE_VARIANTS = ("main", "six_def", "excl_card_db")
DECISION_CONTRAST = {"A": ("M2-M1", None), "B": ("M3-M2", "M3-M3S"), "C": ("M5-M4", "M5-M5S")}
_ZERO = 1e-9

COMPARISON_COLUMNS = [
    "cohort", "variant", "eligibility", "contrast", "metric",
    "n_targets", "n_clusters", "n11", "n10", "n01", "n00",
    "delta_pp", "ci_low_pp", "ci_high_pp", "mean_targets_per_round",
    "positive_folds", "positive_reps", "n_functions_net", "func_equal_pp",
    "lofo_min_pp", "lofo_max_pp", "drop_top_pp", "drop_top_flips",
    "coverage_x", "coverage_y", "verdict",
]
PRODUCTION_COLUMNS = [
    "cohort", "variant", "arm", "stat", "key", "numerator", "denominator", "value",
]

# Design 7.3, second table. Comparisons use _ZERO so a 1e-16 residual is not a sign.
# 稳定优于 = 区间下界 > 0 且正向折 ≥ 3、正向重复 ≥ 2.
# 优于 / 有优势 = 区间下界 > 0. 有增益 / 正向 = delta > 0. 无明显增量 = 区间下界不大于 0.
# 难以覆盖 = 各组主口径覆盖都为 0.
_G122_D25_ACTION = "先看真实目标适用率和误报，优先补独立已修复根因，暂不声称真实迁移"
_DEFINITIONS = {
    "稳定优于": "区间下界 > 0 且正向折 ≥ 3、正向重复 ≥ 2",
    "优于": "区间下界 > 0",
    "有增益": "delta > 0",
    "难以覆盖": "各组主口径覆盖都为 0",
    "只有重复模板": "全部有效候选中没有 novelty 为 new，且至少一个 reuse；unknown 与被拒绝的候选不参与",
    "正向": "delta > 0",
    "无增益或反转": "delta ≤ 0",
    "容差": "1e-9；>0 写成 x > 1e-9，≥ 阈值写成 x >= 阈值-1e-9，< 阈值写成 x < 阈值-1e-9，超过阈值写成 x > 阈值+1e-9",
}
PATTERNS = (
    ("keep_simple_list",
     "M2 稳定优于 M1，M3 未优于 M2",
     "保留简单成败列表。按失败类型或历史来源检查效率改进",
     "稳定优于(G122 M2-M1 any_strict) 且 非优于(G122 M3-M2 any_strict)。" + _DEFINITIONS["稳定优于"] + "；优于 = " + _DEFINITIONS["优于"]),
    ("verify_pairing",
     "M3 优于 M2 和 M3S，且新模板带来独立覆盖",
     "在 3.6 用全新修复组优先验证配对，暂不增加在线记忆更新",
     "优于(G122 M3-M2 any_strict) 且 优于(G122 M3-M3S any_strict) 且 有增益(G122 M3-M2 new_increment)。优于 = " + _DEFINITIONS["优于"] + "；有增益 = " + _DEFINITIONS["有增益"]),
    ("store_reach",
     "M4 有增益，M5 相对 M4 无明显增量",
     "先存历史 Reach，尤其是失败侧。保留分歧字段为诊断项",
     "有增益(G122 M4-M3 any_strict) 且 非优于(G122 M5-M4 any_strict)。有增益 = " + _DEFINITIONS["有增益"] + "；无明显增量 = 区间下界不大于 0"),
    ("recheck_trace",
     "M5 同时优于 M4 和 M5S，且有新增覆盖",
     "在 3.6 单独复验历史分歧，另计轨迹采集成本。生成期仍不提供测试位置",
     "优于(G122 M5-M4 any_strict) 且 优于(G122 M5-M5S any_strict) 且 有增益(G122 M5-M4 new_increment)。优于 = " + _DEFINITIONS["优于"] + "；有增益 = " + _DEFINITIONS["有增益"]),
    ("interaction_gap",
     "M3 本身没有优势，M5 有优势",
     "补做无链接加同量历史等级的交互对照，再判断配对是否必需。本轮没有这个组",
     "非优于(G122 M3-M2 any_strict) 且 优于(G122 M5-M4 any_strict)。有优势 = " + _DEFINITIONS["优于"]),
    ("g122_not_d25_A",
     "G122 的 A（M2−M1）正向而 D25 无增益或反转",
     _G122_D25_ACTION,
     "有增益(G122 M2-M1 any_strict) 且 非有增益(D25 M2-M1 any_strict)。正向 = " + _DEFINITIONS["正向"] + "；无增益或反转 = " + _DEFINITIONS["无增益或反转"]),
    ("g122_not_d25_B",
     "G122 的 B（M3−M2）正向而 D25 无增益或反转",
     _G122_D25_ACTION,
     "有增益(G122 M3-M2 any_strict) 且 非有增益(D25 M3-M2 any_strict)。正向 = " + _DEFINITIONS["正向"] + "；无增益或反转 = " + _DEFINITIONS["无增益或反转"]),
    ("g122_not_d25_C",
     "G122 的 C（M5−M4）正向而 D25 无增益或反转",
     _G122_D25_ACTION,
     "有增益(G122 M5-M4 any_strict) 且 非有增益(D25 M5-M4 any_strict)。正向 = " + _DEFINITIONS["正向"] + "；无增益或反转 = " + _DEFINITIONS["无增益或反转"]),
    ("all_hard_or_reuse",
     "所有组都难以覆盖或只有重复模板",
     "先定位语法、适用率、验证淘汰、模板同质化和样本支持各损失多少。静态收益未确立前暂缓 3.7",
     "难以覆盖 = " + _DEFINITIONS["难以覆盖"] + "；或者只有重复模板 = " + _DEFINITIONS["只有重复模板"]),
)


def _positive(value) -> bool:
    """True when ``value`` is greater than 0 by more than the residual tolerance."""
    return float(value) > _ZERO


def _negative(value) -> bool:
    return float(value) < -_ZERO


def _at_least(value, threshold) -> bool:
    return float(value) >= float(threshold) - _ZERO


def _below(value, threshold) -> bool:
    return float(value) < float(threshold) - _ZERO


def _above(value, threshold) -> bool:
    """Strictly above ``threshold``. A residual of 1e-9 does not count."""
    return float(value) > float(threshold) + _ZERO


class ContrastView:
    """Numbers ``decide`` reads. Units of ``*_pp`` are percentage points."""

    __slots__ = ("delta_pp", "ci_low_pp", "ci_high_pp", "positive_folds", "positive_reps",
                 "drop_top_pp", "n_functions_net", "all_zero")

    def __init__(self, **kw):
        missing = [k for k in self.__slots__ if k not in kw]
        if missing:
            raise ValueError(f"ContrastView missing {missing}")
        for key in self.__slots__:
            setattr(self, key, kw[key])


def _as_view(obj) -> ContrastView:
    if isinstance(obj, ContrastView):
        return obj
    if isinstance(obj, dict):
        return ContrastView(**obj)
    raise ValueError("contrast stats must be a ContrastView or a dict")


def contrasts():
    """(label, X, Y) with delta = X − Y, in the frozen A/B/C order, duplicates removed."""
    out = []
    seen = set()
    for group in ("A", "B", "C"):
        for pair in common.FROZEN["contrasts"][group]:
            label = f"{pair[0]}-{pair[1]}"
            if label not in seen:
                seen.add(label)
                out.append((label, pair[0], pair[1]))
    return out


def bootstrap_indices(n_clusters: int, B: int, seed: int) -> np.ndarray:
    """Draw ``B`` rows of ``n_clusters`` cluster indices with replacement.

    Generator is ``numpy.random.Generator(PCG64(seed))`` as specified in section 8.
    Column ``j`` of a row is one draw from ``0 .. n_clusters-1``.
    """
    n_clusters, B = int(n_clusters), int(B)
    if n_clusters < 1 or B < 1:
        raise ValueError("n_clusters and B must be positive")
    rng = np.random.Generator(np.random.PCG64(int(seed)))
    return rng.integers(0, n_clusters, size=(B, n_clusters))


def _cluster_names(clusters, cluster_names):
    if cluster_names is None:
        names = sorted({str(c) for c in clusters}, key=str)
    else:
        names = [str(c) for c in cluster_names]
    if len(names) != len(set(names)):
        raise ValueError("cluster names must be unique")
    return names


def bootstrap_deltas(d, clusters, idx, cluster_names=None) -> np.ndarray:
    """One replicate per row of ``idx``.

    A drawn cluster contributes every one of its targets, once per time the cluster
    is drawn. ``delta* = sum(d of drawn targets) / count(drawn targets)``.
    Replicates that draw no targets are NaN.
    """
    d = np.asarray(d, dtype=np.float64).reshape(-1)
    clusters = np.asarray([str(c) for c in clusters])
    if d.shape != clusters.shape:
        raise ValueError("d and clusters must have the same length")
    if d.size == 0:
        raise ValueError("no targets")
    idx = np.asarray(idx, dtype=np.int64)
    names = _cluster_names(clusters, cluster_names)
    if idx.ndim != 2 or idx.shape[1] != len(names):
        raise ValueError(f"idx shape {idx.shape} does not match {len(names)} clusters")
    if idx.size and (idx.min() < 0 or idx.max() >= len(names)):
        raise ValueError("bootstrap index out of range")
    index = {name: i for i, name in enumerate(names)}
    try:
        codes = np.array([index[c] for c in clusters], dtype=np.int64)
    except KeyError as exc:
        raise ValueError(f"cluster {exc.args[0]!r} is not in the cluster list") from exc
    sums = np.bincount(codes, weights=d, minlength=len(names)).astype(np.float64)
    counts = np.bincount(codes, minlength=len(names)).astype(np.float64)
    drawn_n = counts[idx].sum(axis=1)
    drawn_s = sums[idx].sum(axis=1)
    out = np.full(idx.shape[0], np.nan, dtype=np.float64)
    ok = drawn_n > 0
    out[ok] = drawn_s[ok] / drawn_n[ok]
    return out


def cluster_ci(d, clusters, idx, cluster_names=None) -> tuple[float, float]:
    """2.5% and 97.5% quantiles of the cluster bootstrap. NaN replicates are dropped."""
    deltas = bootstrap_deltas(d, clusters, idx, cluster_names)
    finite = deltas[np.isfinite(deltas)]
    if finite.size == 0:
        raise ValueError("bootstrap produced no finite replicate")
    lo, hi = np.quantile(finite, [0.025, 0.975], method="linear")
    return float(lo), float(hi)


def _require_columns(df, columns, what):
    missing = [c for c in columns if c not in df.columns]
    if missing:
        raise ValueError(f"{what} missing columns {missing}")


def _prepare(scores: pd.DataFrame, X: str, Y: str) -> pd.DataFrame:
    """One row per (target, fold, rep) with columns x, y. Duplicate inputs collapse."""
    _require_columns(scores, ["target_id", "rep", "arm", "value"], "scores")
    df = scores.copy()
    if "fold" not in df.columns:
        df["fold"] = 0
    df["target_id"] = df["target_id"].astype(str)
    df["arm"] = df["arm"].astype(str)
    df["fold"] = df["fold"].astype(int)
    df["rep"] = df["rep"].astype(int)
    df["value"] = df["value"].astype(float)
    df = df[df["arm"].isin([X, Y])]
    if df.empty:
        raise ValueError(f"no rows for arms {X} and {Y}")
    bad = [v for v in df["value"].unique() if float(v) not in (0.0, 1.0)]
    if bad:
        raise ValueError(f"coverage values must be 0 or 1, got {bad}")
    keys = ["target_id", "fold", "rep", "arm"]
    nunique = df.groupby(keys, sort=False)["value"].nunique(dropna=False)
    if (nunique > 1).any():
        raise ValueError("conflicting values for the same target, fold, rep and arm")
    df = df.drop_duplicates(keys)
    wide = df.pivot(index=["target_id", "fold", "rep"], columns="arm", values="value")
    if X not in wide.columns or Y not in wide.columns:
        raise ValueError(f"arms {X} and {Y} do not both appear")
    if wide[[X, Y]].isna().any().any():
        raise ValueError(f"arms {X} and {Y} do not cover the same targets")
    out = wide[[X, Y]].reset_index().rename(columns={X: "x", Y: "y"})
    per = out.groupby("target_id").size()
    if per.nunique() != 1:
        raise ValueError("targets do not have the same number of repeats")
    return out


def paired(scores: pd.DataFrame, X: str, Y: str) -> pd.Series:
    """Per-target ``d_i = mean(Y[X] − Y[Y])`` over that target's repeats (and folds)."""
    wide = _prepare(scores, X, Y)
    diff = wide["x"] - wide["y"]
    return diff.groupby(wide["target_id"], sort=True).mean()


def four_cells(scores: pd.DataFrame, X: str, Y: str) -> dict:
    """Paired 2×2 counts. Totals and one row per repeat.

    n10 is X only, n01 is Y only. Every repeat of a G122 run sums to the target count.
    """
    wide = _prepare(scores, X, Y)
    x = wide["x"].to_numpy()
    y = wide["y"].to_numpy()
    cells = {
        "n11": int(((x == 1) & (y == 1)).sum()),
        "n10": int(((x == 1) & (y == 0)).sum()),
        "n01": int(((x == 0) & (y == 1)).sum()),
        "n00": int(((x == 0) & (y == 0)).sum()),
    }
    cells["n_obs"] = cells["n11"] + cells["n10"] + cells["n01"] + cells["n00"]
    per_rep = []
    for rep, part in wide.groupby("rep", sort=True):
        px, py = part["x"].to_numpy(), part["y"].to_numpy()
        per_rep.append({
            "rep": int(rep),
            "n11": int(((px == 1) & (py == 1)).sum()),
            "n10": int(((px == 1) & (py == 0)).sum()),
            "n01": int(((px == 0) & (py == 1)).sum()),
            "n00": int(((px == 0) & (py == 0)).sum()),
        })
    cells["per_rep"] = per_rep
    return cells


def by_fold(scores: pd.DataFrame, X: str, Y: str) -> pd.DataFrame:
    """Fold raw difference = sum over targets of the within-fold mean repeat difference."""
    wide = _prepare(scores, X, Y)
    wide["diff"] = wide["x"] - wide["y"]
    per = wide.groupby(["fold", "target_id"], sort=True)["diff"].mean().reset_index()
    rows = []
    for fold, part in per.groupby("fold", sort=True):
        rows.append({"fold": int(fold), "sum_d": float(part["diff"].sum()), "n_targets": int(len(part))})
    return pd.DataFrame(rows, columns=["fold", "sum_d", "n_targets"])


def by_repeat(scores: pd.DataFrame, X: str, Y: str) -> pd.DataFrame:
    """Per repeat, the four cells and ``net = n10 − n01``."""
    cells = four_cells(scores, X, Y)
    rows = []
    for item in cells["per_rep"]:
        rows.append({**item, "net": item["n10"] - item["n01"]})
    return pd.DataFrame(rows, columns=["rep", "n11", "n10", "n01", "n00", "net"])


def _aligned_functions(d: pd.Series, functions) -> pd.Series:
    if not isinstance(functions, pd.Series):
        functions = pd.Series(functions, index=d.index)
    functions = functions.reindex(d.index)
    if functions.isna().any():
        raise ValueError("missing function label")
    return functions.astype(str)


def by_function(d: pd.Series, functions) -> pd.DataFrame:
    """Per function: sum of d_i, target count, and the within-function mean."""
    functions = _aligned_functions(d, functions)
    frame = pd.DataFrame({"d": d.to_numpy(), "function": functions.to_numpy()})
    rows = []
    for name, part in frame.groupby("function", sort=True):
        rows.append({
            "function": str(name),
            "sum_d": float(part["d"].sum()),
            "n_targets": int(len(part)),
            "mean_d": float(part["d"].mean()),
        })
    return pd.DataFrame(rows, columns=["function", "sum_d", "n_targets", "mean_d"])


def lofo(d: pd.Series, functions) -> dict:
    """Leave one function out. ``drop_top`` removes the largest positive sum of d_i.

    Ties break by function name. With a single function the leave-one-out mean is undefined.
    """
    functions = _aligned_functions(d, functions)
    frame = pd.DataFrame({"d": d.to_numpy(), "function": functions.to_numpy()})
    rows = []
    names = sorted(frame["function"].unique(), key=str)
    for name in names:
        rest = frame[frame["function"] != name]["d"]
        if rest.empty:
            continue
        rows.append({
            "function": name,
            "delta": float(rest.sum() / len(rest)),
            "n_targets": int(len(rest)),
            "sum_d": float(rest.sum()),
        })
    table = pd.DataFrame(rows, columns=["function", "delta", "n_targets", "sum_d"])
    origin = float(d.sum() / len(d))
    # min/max are always defined. An all-zero contrast stays at 0, including a single group.
    if table.empty:
        bound = 0.0 if abs(origin) <= _ZERO else float("nan")
        return {
            "rows": table, "min": bound, "max": bound,
            "drop_top": origin, "drop_top_flips": False, "dropped": "",
        }
    lo = float(table["delta"].min())
    hi = float(table["delta"].max())
    contrib = frame.groupby("function")["d"].sum()
    positive = contrib[contrib > _ZERO]
    if positive.empty:
        return {
            "rows": table, "min": lo, "max": hi,
            "drop_top": origin, "drop_top_flips": False, "dropped": "",
        }
    top = float(positive.max())
    dropped = sorted(str(name) for name, value in positive.items() if abs(float(value) - top) <= _ZERO)[0]
    rest = frame[frame["function"] != dropped]["d"]
    drop_top = float(rest.sum() / len(rest))
    # Positive to zero is not a flip. Only a strict sign change is.
    flips = (_positive(origin) and _negative(drop_top)) or (_negative(origin) and _positive(drop_top))
    return {
        "rows": table,
        "min": lo,
        "max": hi,
        "drop_top": drop_top,
        "drop_top_flips": bool(flips),
        "dropped": dropped,
    }


def _labels(scores: pd.DataFrame, targets: pd.Index) -> pd.DataFrame:
    _require_columns(scores, ["target_id", "cluster_id", "function"], "scores")
    lab = scores[["target_id", "cluster_id", "function"]].copy()
    lab["target_id"] = lab["target_id"].astype(str)
    lab["cluster_id"] = _label_text(lab["cluster_id"], "cluster_id")
    lab["function"] = _label_text(lab["function"], "function")
    nunique = lab.groupby("target_id").nunique(dropna=False)
    if (nunique["cluster_id"] > 1).any() or (nunique["function"] > 1).any():
        raise ValueError("a target has more than one cluster or function")
    lab = lab.drop_duplicates("target_id").set_index("target_id")
    missing = [t for t in targets if t not in lab.index]
    if missing:
        raise ValueError(f"missing labels for {missing[:3]}")
    return lab.loc[list(targets)]


def summarize(scores: pd.DataFrame, X: str, Y: str, idx, cluster_names) -> dict:
    """One contrast: four cells, target-weighted delta, shared-index interval, LOFO."""
    d = paired(scores, X, Y)
    cells = four_cells(scores, X, Y)
    n_targets = int(len(d))
    if n_targets == 0:
        raise ValueError("no targets")
    n_obs = cells["n_obs"]
    if n_obs % n_targets != 0:
        raise ValueError("observation count is not a multiple of the target count")
    n_per = n_obs // n_targets
    if not cells["per_rep"]:
        raise ValueError("no repeats")
    net = 0
    per_rep_n = None
    for item in cells["per_rep"]:
        total = item["n11"] + item["n10"] + item["n01"] + item["n00"]
        if per_rep_n is None:
            per_rep_n = total
        elif total != per_rep_n:
            raise ValueError("four-cell repeat totals differ")
        net += item["n10"] - item["n01"]
    wide_grid = _prepare(scores, X, Y)
    fold_n = wide_grid.groupby("target_id")["fold"].nunique()
    if int(fold_n.nunique()) != 1:
        raise ValueError("targets do not have the same number of folds")
    n_folds = int(fold_n.iloc[0])
    if per_rep_n != n_targets * n_folds:
        raise ValueError(
            f"four-cell repeat sum {per_rep_n} != {n_targets} targets x {n_folds} folds")
    if n_reps := len(cells["per_rep"]):
        if n_reps * per_rep_n != n_obs:
            raise ValueError("four-cell repeats do not cover every observation")
    # Integer net, not the sum of float means. Those two can differ by ~1e-16.
    delta = net / (n_per * n_targets)
    if abs(delta - float(d.sum()) / n_targets) >= _ZERO:
        raise ValueError("per-target sum disagrees with the integer four-cell net")
    labels = _labels(scores, d.index)
    lo, hi = cluster_ci(d.to_numpy(), labels["cluster_id"].to_numpy(), idx, cluster_names)
    folds = by_fold(scores, X, Y)
    reps = by_repeat(scores, X, Y)
    functions = by_function(d, labels["function"])
    left = lofo(d, labels["function"])
    wide = _prepare(scores, X, Y)
    coverage_x = float(wide.groupby("target_id")["x"].mean().mean())
    coverage_y = float(wide.groupby("target_id")["y"].mean().mean())
    return {
        "n_targets": n_targets,
        "n_clusters": int(len(list(cluster_names))),
        "n11": cells["n11"], "n10": cells["n10"], "n01": cells["n01"], "n00": cells["n00"],
        "delta": delta,
        "delta_pp": 100.0 * delta,
        "ci_low_pp": 100.0 * lo,
        "ci_high_pp": 100.0 * hi,
        "mean_targets_per_round": net / n_per,
        "positive_folds": int((folds["sum_d"] > _ZERO).sum()),
        "positive_reps": int((reps["net"] > 0).sum()),
        "n_functions_net": int((functions["sum_d"].abs() > _ZERO).sum()),
        "func_equal_pp": 100.0 * float(functions["mean_d"].mean()) if len(functions) else float("nan"),
        "lofo_min_pp": float("nan") if left["min"] != left["min"] else 100.0 * float(left["min"]),
        "lofo_max_pp": float("nan") if left["max"] != left["max"] else 100.0 * float(left["max"]),
        "drop_top_pp": 100.0 * left["drop_top"],
        "drop_top_flips": bool(left["drop_top_flips"]),
        "coverage_x": coverage_x,
        "coverage_y": coverage_y,
        "all_zero": bool(np.all(np.abs(d.to_numpy()) <= _ZERO)),
        "folds": folds,
        "reps": reps,
        "functions": functions,
        "lofo_rows": left["rows"],
    }


def decide(experiment: str, primary, *, new_increment_delta: float, control=None,
           budget_delta_pp: float | None = None, mechanism_ok: bool = True,
           alarm_diff_pp: float | None = None, cost_ratio: float | None = None) -> dict:
    """Design 7.3 levels for one of A, B, C. Tags do not replace the level.

    ``reuse_only`` and ``budget_vanishes`` are hold reasons: they block expand and strong.
    An engineering warning never changes the level.
    """
    if experiment not in DECISION_CONTRAST:
        raise ValueError(f"unknown experiment {experiment}")
    primary = _as_view(primary)
    if experiment in ("B", "C"):
        if control is None:
            raise ValueError(f"{experiment} needs its negative control")
        control = _as_view(control)
    elif control is not None:
        raise ValueError("A has no negative control")
    new_ok = _positive(new_increment_delta)
    expand = (
        _at_least(primary.delta_pp, PRACTICAL_PP)
        and primary.positive_folds >= 3
        and primary.positive_reps >= 2
        and _positive(primary.drop_top_pp)
        and new_ok
    )
    strong_control = True
    if control is not None:
        expand = expand and _positive(control.delta_pp)
        strong_control = _positive(control.ci_low_pp)
    strong = (
        expand
        and _positive(primary.ci_low_pp)
        and primary.n_functions_net >= MIN_FUNCTIONS
        and primary.positive_folds >= 4
        and strong_control
    )
    tags = []
    reuse_only = _positive(primary.delta_pp) and not new_ok
    if reuse_only:
        tags.append("reuse_only")
    budget_vanishes = (
        budget_delta_pp is not None and not _positive(budget_delta_pp) and _positive(primary.delta_pp)
    )
    if budget_vanishes:
        tags.append("budget_vanishes")
    if primary.all_zero or primary.n_functions_net < MIN_FUNCTIONS:
        tags.append("sparse")
    if not mechanism_ok:
        tags.append("weak_control")
    warnings = []
    if alarm_diff_pp is not None and _above(alarm_diff_pp, ALARM_WARN_PP):
        warnings.append("alarm")
    if cost_ratio is not None and _above(cost_ratio, COST_WARN_RATIO) and budget_vanishes:
        warnings.append("cost")
    forced_hold = reuse_only or budget_vanishes
    if strong and not forced_hold:
        level = "strong"
    elif expand and not forced_hold:
        level = "expand"
    elif ((not expand) and _below(primary.ci_high_pp, PRACTICAL_PP)) or forced_hold:
        level = "hold"
    else:
        level = "insufficient"
    return {"experiment": experiment, "level": level, "tags": tags, "warnings": warnings}


def _gain(row, key="delta_pp"):
    """有增益 / 正向: the point estimate is above 0."""
    return _positive(row[key])


def _superior(row):
    """优于 / 有优势: the interval lower bound is above 0."""
    return _positive(row["ci_low_pp"])


def _stable(row):
    """稳定优于: interval above 0, at least 3 positive folds and 2 positive repeats."""
    return _superior(row) and int(row["positive_folds"]) >= 3 and int(row["positive_reps"]) >= 2


def patterns(stats: dict) -> list[dict]:
    """Judge each row of the design 7.3 pattern table. Missing inputs raise."""
    try:
        g, d25 = stats["G122"], stats["D25"]
        coverage = stats["coverage"]
        effective_new = stats["effective_new"]
        eligible_reuse = stats["eligible_reuse"]
    except KeyError as exc:
        raise ValueError(f"patterns missing {exc.args[0]}") from exc

    def cell(block, contrast, metric):
        try:
            return block[contrast][metric]
        except KeyError as exc:
            raise ValueError(f"patterns missing {contrast} {metric}") from exc

    m2m1 = cell(g, "M2-M1", "any_strict")
    m3m2 = cell(g, "M3-M2", "any_strict")
    m3m3s = cell(g, "M3-M3S", "any_strict")
    m4m3 = cell(g, "M4-M3", "any_strict")
    m5m4 = cell(g, "M5-M4", "any_strict")
    m5m5s = cell(g, "M5-M5S", "any_strict")
    new_b = cell(g, "M3-M2", "new_increment")
    new_c = cell(g, "M5-M4", "new_increment")
    d25_a = cell(d25, "M2-M1", "any_strict")
    d25_b = cell(d25, "M3-M2", "any_strict")
    d25_c = cell(d25, "M5-M4", "any_strict")
    hard = bool(coverage) and max(float(v) for v in coverage.values()) <= _ZERO
    # Eligible slots only. Unknown and rejected slots do not count as new or reuse.
    only_reuse = float(effective_new) == 0 and float(eligible_reuse) > 0
    flags = [
        _stable(m2m1) and not _superior(m3m2),
        _superior(m3m2) and _superior(m3m3s) and _gain(new_b),
        _gain(m4m3) and not _superior(m5m4),
        _superior(m5m4) and _superior(m5m5s) and _gain(new_c),
        (not _superior(m3m2)) and _superior(m5m4),
        _gain(m2m1) and not _gain(d25_a),
        _gain(m3m2) and not _gain(d25_b),
        _gain(m5m4) and not _gain(d25_c),
        hard or only_reuse,
    ]
    return [
        {"id": pid, "matched": bool(flag), "when": when, "action": action, "definition": definition}
        for (pid, when, action, definition), flag in zip(PATTERNS, flags)
    ]


def _cell(value):
    if isinstance(value, (bool, np.bool_)):
        return "1" if bool(value) else "0"
    if isinstance(value, (int, np.integer)):
        return str(int(value))
    if value is None:
        return ""
    if isinstance(value, (float, np.floating)):
        if math.isnan(float(value)):
            return ""
        return f"{float(value):.6f}"
    return str(value)


def _write_csv(path: Path, rows: list[dict], columns: list[str]) -> None:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=columns, lineterminator="\n", extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({key: _cell(row.get(key, "")) for key in columns})
    common.atomic_write_text(path, buf.getvalue())


def _jsonify(value):
    if isinstance(value, dict):
        return {str(k): _jsonify(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonify(v) for v in value]
    if isinstance(value, (np.bool_, bool)):
        return bool(value)
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        number = float(value)
        return None if math.isnan(number) else number
    return value


def _bool_series(series: pd.Series) -> pd.Series:
    if series.dtype == bool:
        return series.fillna(False)
    return series.map(lambda v: str(v).strip().lower() in {"1", "true", "t", "yes"})


def _check_identity_columns(scores: pd.DataFrame) -> None:
    """new_increment is any_strict minus old-or-unknown. The exact column uses the exact mask."""
    pairs = (
        ("any_strict", "old_or_unknown_only", "new_increment"),
        ("any_strict", "old_or_unknown_only_exact", "new_increment_exact"),
    )
    for left, right, out in pairs:
        got = scores[out].astype(float)
        base = scores[left].astype(float) - scores[right].astype(float)
        if not np.allclose(got, base):
            raise ValueError(f"{out} != {left} - {right}")


def _metric_values(frame: pd.DataFrame, metric: str) -> pd.Series:
    if metric == "any_strict_stable":
        _require_columns(frame, ["any_strict", "unstable_only"], "target_scores")
        covered = frame["any_strict"].astype(float) == 1
        unstable = frame["unstable_only"].astype(float) == 1
        return (covered & ~unstable).astype(float)
    _require_columns(frame, [metric], "target_scores")
    return frame[metric].astype(float)


def _label_text(series: pd.Series, what: str) -> pd.Series:
    """String labels. A missing value is an error, not a single group named nan."""
    if series.isna().any():
        raise ValueError(f"{what} is missing")
    text = series.astype(str).str.strip()
    if text.isin(["", "nan", "None", "<NA>"]).any():
        raise ValueError(f"{what} is missing")
    return text


def _group_label(lab: pd.DataFrame, cohort: str) -> pd.Series:
    """Column stored as ``function``. D25 groups by the fix commit, not a function name."""
    cluster = _label_text(lab["cluster_id"], f"{cohort} cluster_id")
    if cohort == "D25":
        return cluster
    return _label_text(lab["function"], f"{cohort} function")


def _attach_labels(frame: pd.DataFrame, elig: pd.DataFrame, cohort: str) -> pd.DataFrame:
    lab = elig[elig["cohort"].astype(str) == cohort].copy()
    _require_columns(lab, ["target_id", "function", "cluster_id", "old_zero56"], "eligibility")
    lab["target_id"] = lab["target_id"].astype(str)
    lab["old_zero56"] = _bool_series(lab["old_zero56"])
    if lab["target_id"].duplicated().any():
        raise ValueError(f"eligibility has duplicate targets in {cohort}")
    lab["group"] = _group_label(lab, cohort)
    lab["cluster_elig"] = _label_text(lab["cluster_id"], f"{cohort} cluster_id")
    keep = lab[["target_id", "group", "cluster_elig", "old_zero56"]].rename(columns={"group": "function"})
    out = frame.drop(columns=[c for c in ("function", "old_zero56") if c in frame.columns]).copy()
    out["target_id"] = out["target_id"].astype(str)
    out = out.merge(keep, on="target_id", how="left")
    if out["function"].isna().any():
        raise ValueError(f"{cohort} score target is missing from eligibility")
    if "cluster_id" in frame.columns:
        bad = out["cluster_id"].isna() | (out["cluster_id"].astype(str) != out["cluster_elig"].astype(str))
        if bad.any():
            raise ValueError(f"{cohort} cluster_id disagrees with eligibility")
    else:
        out["cluster_id"] = out["cluster_elig"]
    return out.drop(columns=["cluster_elig"])


def _cohort_clusters(elig: pd.DataFrame, cohort: str) -> list[str]:
    lab = elig[elig["cohort"].astype(str) == cohort]
    if cohort == "G122":
        _require_columns(lab, ["status"], "eligibility")
        lab = lab[lab["status"].astype(str) == "G122"]
    names = sorted(set(_label_text(lab["cluster_id"], f"{cohort} cluster_id")), key=str)
    if not names:
        raise ValueError(f"no clusters for {cohort}")
    return names


def _g122_folds(elig: pd.DataFrame) -> pd.Series:
    _require_columns(elig, ["cohort", "status", "target_id", "fold"], "eligibility")
    status = elig[(elig["cohort"].astype(str) == "G122") & (elig["status"].astype(str) == "G122")].copy()
    status["target_id"] = status["target_id"].astype(str)
    if status["target_id"].duplicated().any():
        raise ValueError("duplicate G122 target in eligibility")
    if status.empty or status["fold"].isna().any():
        raise ValueError("G122 eligibility fold is missing")
    return status.set_index("target_id")["fold"].astype(int)


def _assert_grid(frame: pd.DataFrame, cohort: str, fold_of: pd.Series | None = None) -> None:
    """Every target has exactly its (fold, rep, arm) cells. A hole stops the run.

    G122 uses the target's own fold, three repeats and eight arms.
    D25 uses five folds, three repeats and eight arms.
    """
    arms = tuple(common.ARMS)
    reps = (0, 1, 2)
    _require_columns(frame, ["target_id", "fold", "rep", "arm"], cohort)
    work = frame[["target_id", "fold", "rep", "arm"]].copy()
    work["target_id"] = work["target_id"].astype(str)
    if work.duplicated().any():
        raise ValueError(f"{cohort} has duplicate (target, fold, rep, arm) rows")
    targets = sorted(set(work["target_id"]))
    if not targets:
        raise ValueError(f"{cohort} grid is empty")
    for target in targets:
        if cohort == "G122":
            if fold_of is None or target not in fold_of.index:
                raise ValueError(f"G122 target {target} has no eligibility fold")
            folds = (int(fold_of.loc[target]),)
        elif cohort == "D25":
            folds = (0, 1, 2, 3, 4)
        else:
            raise ValueError(f"unknown cohort {cohort}")
        expected = {(fold, rep, arm) for fold in folds for rep in reps for arm in arms}
        part = work[work["target_id"] == target]
        got = set(zip(part["fold"].astype(int), part["rep"].astype(int), part["arm"].astype(str)))
        if got != expected:
            missing = sorted(expected - got)[:3]
            extra = sorted(got - expected)[:3]
            raise ValueError(
                f"{cohort} target {target} grid is incomplete: "
                f"missing {len(expected - got)} {missing}, extra {len(got - expected)} {extra}")


def _balanced(frame: pd.DataFrame) -> None:
    arms = list(common.ARMS)
    present = set(frame["arm"].astype(str))
    missing = [arm for arm in arms if arm not in present]
    if missing:
        raise ValueError(f"missing arms {missing}")
    base = None
    for arm in arms:
        part = frame[frame["arm"].astype(str) == arm]
        keys = set(zip(part["fold"].astype(int), part["rep"].astype(int), part["target_id"].astype(str)))
        if base is None:
            base = keys
        elif keys != base:
            raise ValueError(f"arm {arm} does not cover the same targets as {arms[0]}")


def _value_frame(raw: pd.DataFrame, metric: str) -> pd.DataFrame:
    out = raw[["fold", "rep", "arm", "target_id", "cluster_id", "function"]].copy()
    out["value"] = _metric_values(raw, metric).to_numpy()
    return out


def _accumulate(bucket, summary, cohort, variant, eligibility, contrast, metric):
    row = {
        "cohort": cohort, "variant": variant, "eligibility": eligibility,
        "contrast": contrast, "metric": metric, "verdict": "",
    }
    for name in COMPARISON_COLUMNS:
        if name not in row and name in summary:
            row[name] = summary[name]
    row["all_zero"] = bool(summary["all_zero"])
    bucket["comparisons"].append(row)
    for fold_row in summary["folds"].to_dict("records"):
        bucket["folds"].append({
            "cohort": cohort, "variant": variant, "eligibility": eligibility,
            "contrast": contrast, "metric": metric, **fold_row,
        })
    for rep_row in summary["reps"].to_dict("records"):
        bucket["reps"].append({
            "cohort": cohort, "variant": variant, "eligibility": eligibility,
            "contrast": contrast, "metric": metric, **rep_row,
        })
    for fn_row in summary["functions"].to_dict("records"):
        bucket["functions"].append({
            "cohort": cohort, "variant": variant, "eligibility": eligibility,
            "contrast": contrast, "metric": metric, **fn_row,
        })
    for left_row in summary["lofo_rows"].to_dict("records"):
        bucket["lofo"].append({
            "cohort": cohort, "variant": variant, "eligibility": eligibility,
            "contrast": contrast, "metric": metric,
            "function": left_row["function"],
            "delta_pp": 100.0 * left_row["delta"],
            "n_targets": left_row["n_targets"],
            "sum_d": left_row["sum_d"],
        })


def _run_grid(frame, bucket, idx, cluster_names, cohort, variant, eligibility, metrics):
    _balanced(frame)
    for metric in metrics:
        valued = _value_frame(frame, metric)
        for label, left, right in contrasts():
            summary = summarize(valued, left, right, idx, cluster_names)
            _accumulate(bucket, summary, cohort, variant, eligibility, label, metric)


def _score_slices(scores, elig, idx_of, clusters_of, bucket):
    g122_folds = _g122_folds(elig)
    for cohort in ("G122", "D25"):
        part = scores[scores["cohort"].astype(str) == cohort]
        if part.empty:
            raise ValueError(f"target_scores has no {cohort} rows")
        labeled = _attach_labels(part, elig, cohort)
        if cohort == "G122":
            expected = set(g122_folds.index)
            for variant in SCORE_VARIANTS:
                for eligibility in ("main", "half"):
                    sub = labeled[(labeled["variant"].astype(str) == variant)
                                  & (labeled["eligibility"].astype(str) == eligibility)]
                    if sub.empty:
                        raise ValueError(f"missing {cohort} {variant} {eligibility}")
                    got = set(sub["target_id"].astype(str))
                    if got != expected:
                        raise ValueError(f"{variant}/{eligibility} target set is not the G122 set")
                    _assert_grid(sub, "G122", g122_folds)
                    got_fold = sub.drop_duplicates("target_id").set_index("target_id")["fold"].astype(int)
                    if not got_fold.sort_index().equals(g122_folds.sort_index()):
                        raise ValueError("G122 score fold disagrees with eligibility")
                    _run_grid(sub, bucket, idx_of[cohort], clusters_of[cohort],
                              cohort, variant, eligibility, METRICS)
            status = elig[(elig["cohort"].astype(str) == "G122") & (elig["status"].astype(str) == "G122")]
            flagged = set(status.loc[_bool_series(status["old_zero56"]), "target_id"].astype(str))
            if flagged:
                base = labeled[(labeled["variant"].astype(str) == "main")
                               & (labeled["target_id"].isin(flagged))]
                for eligibility in ("main", "half"):
                    sub = base[base["eligibility"].astype(str) == eligibility]
                    _assert_grid(sub, "G122", g122_folds)
                    _run_grid(sub, bucket, idx_of[cohort], clusters_of[cohort],
                              cohort, "old_zero56", eligibility, METRICS)
        else:
            expected = set(elig.loc[elig["cohort"].astype(str) == "D25", "target_id"].astype(str))
            for eligibility in ("main", "half"):
                sub = labeled[(labeled["variant"].astype(str) == "main")
                              & (labeled["eligibility"].astype(str) == eligibility)]
                if sub.empty:
                    raise ValueError(f"missing D25 main {eligibility}")
                if set(sub["target_id"].astype(str)) != expected:
                    raise ValueError("D25 target set disagrees with eligibility")
                _assert_grid(sub, "D25")
                _run_grid(sub, bucket, idx_of[cohort], clusters_of[cohort],
                          cohort, "main", eligibility, METRICS)


def _budget_keys(frame: pd.DataFrame) -> pd.DataFrame:
    out = frame.copy()
    out["fold"] = out["fold"].astype(int)
    out["rep"] = out["rep"].astype(int)
    out["arm"] = out["arm"].astype(str)
    out["eligibility"] = out["eligibility"].astype(str)
    out["target_id"] = out["target_id"].astype(str)
    return out


def _check_budget_scores(budget: pd.DataFrame, scores: pd.DataFrame) -> None:
    """budget covered / prefix alarms must equal the budget rows of target_scores."""
    keys = ["fold", "rep", "arm", "eligibility", "target_id"]
    _require_columns(budget, keys + ["covered", "n_ref_alarm_prefix"], "budget_target")
    _require_columns(scores, keys + ["cohort", "variant", "any_strict", "n_ref_alarm"], "target_scores")
    left = _budget_keys(budget)
    if left.duplicated(keys).any():
        raise ValueError("budget_target keys are not unique")
    src = scores[(scores["cohort"].astype(str) == "G122") & (scores["variant"].astype(str) == "budget")]
    if src.empty:
        raise ValueError("target_scores has no G122 budget rows")
    right = _budget_keys(src)
    if right.duplicated(keys).any():
        raise ValueError("target_scores budget keys are not unique")
    merged = left[keys + ["covered", "n_ref_alarm_prefix"]].merge(
        right[keys + ["any_strict", "n_ref_alarm"]], on=keys, how="outer", indicator=True)
    if not bool((merged["_merge"] == "both").all()):
        raise ValueError("budget_target keys do not match target_scores budget rows")
    covered = merged["covered"].to_numpy(dtype=float)
    strict = merged["any_strict"].to_numpy(dtype=float)
    if not np.array_equal(covered, strict):
        raise ValueError("budget covered disagrees with target_scores any_strict")
    alarm = merged["n_ref_alarm_prefix"].to_numpy(dtype=float)
    ref = merged["n_ref_alarm"].to_numpy(dtype=float)
    if not np.array_equal(alarm, ref):
        raise ValueError("budget n_ref_alarm_prefix disagrees with target_scores n_ref_alarm")


def _budget_frame(budget, elig):
    _require_columns(budget, ["fold", "rep", "arm", "eligibility", "target_id", "covered"], "budget_target")
    frame = _budget_keys(budget)
    fold_of = _g122_folds(elig)
    allowed = set(fold_of.index)
    extra = set(frame["target_id"]) - allowed
    if extra:
        raise ValueError("budget_target has targets outside G122")
    frame = _attach_labels(frame, elig, "G122")
    # Budget stores one bit, `covered`. It is the any_strict of the capped prefix.
    frame["any_strict"] = frame["covered"].astype(float)
    out = {}
    for eligibility in ("main", "half"):
        sub = frame[frame["eligibility"] == eligibility]
        if set(sub["target_id"]) != allowed:
            raise ValueError(f"budget eligibility {eligibility} does not cover G122")
        _assert_grid(sub, "G122", fold_of)
        out[eligibility] = sub
    return out


def _production_generation(validation: pd.DataFrame) -> list[dict]:
    _require_columns(validation, [
        "request_id", "arm", "slot", "parse_status", "novelty", "duplicate_of",
        "verdict", "eligible", "exact_id", "reason",
    ], "validation")
    counts = validation.groupby("request_id").size()
    if counts.empty or not bool((counts == 5).all()):
        raise ValueError("each request must have exactly 5 slots")
    rows = []
    eligible = _bool_series(validation["eligible"])
    for arm, part in validation.groupby(validation["arm"].astype(str), sort=True):
        n_slots = int(len(part))
        flag = eligible.loc[part.index]

        def add(stat, key, n):
            rows.append({
                "cohort": "", "variant": "", "arm": arm, "stat": stat, "key": key,
                "numerator": int(n), "denominator": n_slots, "value": 100.0 * int(n) / n_slots,
            })

        novelty = part["novelty"].astype(str)
        add("new_struct", "", int((novelty == "new").sum()))
        add("effective_new", "", int(((novelty == "new") & flag).sum()))
        add("reuse", "", int((novelty == "reuse").sum()))
        add("eligible_reuse", "", int(((novelty == "reuse") & flag).sum()))
        dup = part.apply(_is_duplicate, axis=1)
        add("duplicate", "", int(dup.sum()))
        invalid = part.loc[~flag.to_numpy()]
        if invalid.empty:
            add("invalid", "", 0)
        else:
            keys = invalid.apply(_invalid_key, axis=1)
            for key, n in sorted(keys.value_counts().items(), key=lambda kv: str(kv[0])):
                add("invalid", str(key), int(n))
        verdicts = part["verdict"].map(_verdict_text)
        failed = verdicts[(verdicts != "") & (verdicts != "passed")]
        if failed.empty:
            add("verdict_fail", "", 0)
        else:
            for key, n in sorted(failed.value_counts().items(), key=lambda kv: str(kv[0])):
                add("verdict_fail", str(key), int(n))
    return rows


def _is_duplicate(row) -> bool:
    if str(row.get("reason") or "") == "duplicate":
        return True
    value = row.get("duplicate_of")
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return False
    return str(value).strip() not in {"", "nan", "None"}


def _invalid_key(row) -> str:
    reason = str(row.get("reason") or "").strip()
    if reason and reason.lower() != "nan":
        return reason
    status = str(row.get("parse_status") or "").strip()
    return status if status and status.lower() != "nan" else "unspecified"


def _verdict_text(value) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    text = str(value).strip()
    return "" if text.lower() in {"", "nan", "none"} else text


def _alarm_lookup(table: pd.DataFrame, cohort: str, fold_of: pd.Series | None):
    """Sum alarms on the targets a slot is allowed to see.

    G122 is keyed by (fold, exact_id): a slot ignores every other fold.
    D25 sums all of its targets.
    """
    work = table.copy()
    work["exact_id"] = work["exact_id"].astype(str)
    work["target_id"] = work["target_id"].astype(str)
    if cohort == "G122":
        work["fold"] = work["target_id"].map(fold_of)
        if work["fold"].isna().any():
            raise ValueError("candidate_target target is outside G122")
        work["fold"] = work["fold"].astype(int)
        grouped = work.groupby(["fold", "exact_id"], sort=False)[["n_ref_alarm", "n_ref_defined"]].sum()
        known = set(work["exact_id"])
        return grouped, known
    grouped = work.groupby("exact_id", sort=False)[["n_ref_alarm", "n_ref_defined"]].sum()
    return grouped, set(grouped.index)


def _slot_alarm(grouped, known, cohort: str, fold: int, exact_id: str) -> tuple[float, float]:
    if exact_id not in known:
        raise ValueError(f"eligible exact_id missing from candidate_target: {exact_id}")
    key = (int(fold), exact_id) if cohort == "G122" else exact_id
    if key not in grouped.index:
        return 0.0, 0.0
    hit = grouped.loc[key]
    return float(hit["n_ref_alarm"]), float(hit["n_ref_defined"])


def _candidate_alarm(validation, candidates, elig) -> list[dict]:
    _require_columns(candidates, [
        "cohort", "variant", "exact_id", "target_id", "n_ref_defined", "n_ref_alarm",
    ], "candidate_target")
    _require_columns(validation, ["request_id", "fold", "arm", "exact_id", "eligible"], "validation")
    main = candidates[candidates["variant"].astype(str) == "main"].copy()
    keys = ["cohort", "exact_id", "target_id"]
    if main.duplicated(keys).any():
        raise ValueError("candidate_target main rows are not unique on cohort, exact_id, target_id")
    fold_of = _g122_folds(elig)
    eligible = validation.loc[_bool_series(validation["eligible"])].copy()
    arms = sorted(set(validation["arm"].astype(str)))
    n_req = validation.groupby(validation["arm"].astype(str))["request_id"].nunique().to_dict()
    rows = []
    for cohort in ("G122", "D25"):
        cohort_rows = main[main["cohort"].astype(str) == cohort]
        grouped, known = _alarm_lookup(cohort_rows, cohort, fold_of)
        for arm in arms:
            part = eligible[eligible["arm"].astype(str) == arm]
            num_a = 0.0
            num_d = 0.0
            seen = {}
            for fold, exact_id in zip(part["fold"].astype(int), part["exact_id"].astype(str)):
                alarm, defined = _slot_alarm(grouped, known, cohort, int(fold), exact_id)
                num_a += alarm
                num_d += defined
                unit = (int(fold), exact_id) if cohort == "G122" else exact_id
                seen[unit] = seen.get(unit, 0.0) + alarm
            den_req = int(n_req.get(arm, 0))
            rows.append({
                "cohort": cohort, "variant": "main", "arm": arm, "stat": "ref_alarm_rate", "key": "",
                "numerator": num_a, "denominator": num_d,
                "value": (num_a / num_d) if num_d else None,
            })
            # Every request of the arm is in the denominator, including ones with no eligible slot.
            rows.append({
                "cohort": cohort, "variant": "main", "arm": arm, "stat": "alarms_per_5slots", "key": "",
                "numerator": num_a, "denominator": den_req,
                "value": (num_a / den_req) if den_req else None,
            })
            hit = int(sum(1 for value in seen.values() if value > 0))
            rows.append({
                "cohort": cohort, "variant": "main", "arm": arm, "stat": "alarm_candidate_rate",
                "key": "", "numerator": hit, "denominator": int(len(seen)),
                "value": (hit / len(seen)) if seen else None,
            })
    return rows


def _applicability(scores: pd.DataFrame) -> list[dict]:
    rows = []
    group_cols = ["cohort", "variant", "eligibility", "arm"]
    for key, part in scores.groupby(group_cols, sort=True):
        cohort, variant, eligibility, arm = key
        num = float(part["n_applicable"].sum())
        den = float(part["n_inputs"].sum())
        rows.append({
            "cohort": str(cohort), "variant": str(variant), "arm": str(arm),
            "stat": "applicable_rate", "key": str(eligibility),
            "numerator": num, "denominator": den, "value": (num / den) if den else None,
        })
    id_cols = ["cohort", "variant", "eligibility", "target_id"]
    counted = (scores.groupby(id_cols, sort=True)["n_inputs"].max() > 0).rename("with_inputs").reset_index()
    totals = scores.groupby(["cohort", "variant", "eligibility"], sort=True)["target_id"].nunique()
    with_inputs = counted.groupby(["cohort", "variant", "eligibility"], sort=True)["with_inputs"].sum()
    for key, den in totals.items():
        cohort, variant, eligibility = key
        num = int(with_inputs.loc[key]) if key in with_inputs.index else 0
        rows.append({
            "cohort": str(cohort), "variant": str(variant), "arm": "",
            "stat": "targets_with_inputs", "key": str(eligibility),
            "numerator": num, "denominator": int(den), "value": float(num),
        })
    return rows


def _requests_by_arm(requests: list[dict]) -> dict[str, dict]:
    by_id = {}
    for row in requests:
        rid = row.get("request_id")
        if rid in by_id:
            raise ValueError(f"duplicate request_id {rid}")
        by_id[rid] = row
    out = {}
    for row in requests:
        arm = str(row["arm"])
        slot = out.setdefault(arm, {"n": 0, "input_tokens": 0.0, "output_tokens": 0.0, "cost_usd": 0.0})
        slot["n"] += 1
        for key in ("input_tokens", "output_tokens", "cost_usd"):
            if key not in row:
                raise ValueError(f"requests.jsonl missing {key}")
            slot[key] += float(row[key])
    return out


def _cost_rows(costs: pd.DataFrame, requests: dict[str, dict]) -> list[dict]:
    if "arm" not in costs.columns:
        raise ValueError("costs.csv needs an arm column")
    rows = []
    seen = set()
    for _, cost in costs.iterrows():
        arm = str(cost["arm"])
        if arm in seen:
            raise ValueError(f"duplicate costs row for {arm}")
        seen.add(arm)
        if arm not in requests:
            raise ValueError(f"costs.csv arm {arm} has no requests")
        req = requests[arm]
        n_req = int(cost["n_requests"]) if "n_requests" in costs.columns else req["n"]
        if int(n_req) != int(req["n"]):
            raise ValueError(f"{arm} request count disagrees between costs.csv and requests.jsonl")
        for key, label in (("input_tokens", "input_tokens"), ("output_tokens", "output_tokens")):
            if key in costs.columns and abs(float(cost[key]) - req[key]) > 0.5:
                raise ValueError(f"{arm} {key} disagrees between costs.csv and requests.jsonl")
        fields = {
            "input_tokens_per_5slots": req["input_tokens"],
            "output_tokens_per_5slots": req["output_tokens"],
            "cost_usd_per_5slots": req["cost_usd"],
        }
        wall_col = None
        if "wall_seconds_shared" in costs.columns:
            wall_col = "wall_seconds_shared"
        elif "wall_seconds" in costs.columns:
            wall_col = "wall_seconds"
        for src, name in (
            ("logical_checks", "logical_per_5slots"),
            ("logical_sides", "logical_sides_per_5slots"),
            ("validation_cases", "validation_cases_per_5slots"),
            ("n_query_texts", "query_texts_per_5slots"),
            ("cache_hits", "cache_hits_per_5slots"),
        ):
            if src in costs.columns:
                fields[name] = float(cost[src])
        if wall_col is not None:
            # Shared-batch wall clock is display only. It is not a per-arm cost.
            fields["wall_per_5slots"] = float(cost[wall_col])
        for stat, total in fields.items():
            rows.append({
                "cohort": "", "variant": "", "arm": arm, "stat": stat, "key": "",
                "numerator": float(total), "denominator": int(n_req),
                "value": float(total) / int(n_req) if n_req else None,
            })
    missing = [arm for arm in requests if arm not in seen]
    if missing:
        raise ValueError(f"costs.csv missing arms {missing}")
    return rows


def _lookup(rows, **want):
    found = [row for row in rows if all(row.get(key) == value for key, value in want.items())]
    if len(found) != 1:
        raise ValueError(f"expected one comparison for {want}, found {len(found)}")
    return found[0]


def _view_from(row) -> ContrastView:
    return ContrastView(
        delta_pp=float(row["delta_pp"]), ci_low_pp=float(row["ci_low_pp"]),
        ci_high_pp=float(row["ci_high_pp"]), positive_folds=int(row["positive_folds"]),
        positive_reps=int(row["positive_reps"]), drop_top_pp=float(row["drop_top_pp"]),
        n_functions_net=int(row["n_functions_net"]), all_zero=bool(row["all_zero"]),
    )


def _prod_value(prod_rows, stat, arm, cohort="G122", variant="main"):
    found = [row for row in prod_rows if row["stat"] == stat and row["arm"] == arm
             and row["cohort"] == cohort and row["variant"] == variant]
    if len(found) != 1 or found[0]["value"] is None:
        return None
    return float(found[0]["value"])


def _pair_ratio(prod_rows, stat, left, right, cohort="", variant=""):
    """Ratio of per-five-slot values. Shared wall clock is not a valid stat here."""
    left_v = _prod_value(prod_rows, stat, left, cohort=cohort, variant=variant)
    right_v = _prod_value(prod_rows, stat, right, cohort=cohort, variant=variant)
    if left_v is None or right_v is None:
        return None
    if right_v == 0:
        return 1.0 if left_v == 0 else math.inf
    return left_v / right_v


def _decide_all(comp_rows, prod_rows, mechanism_ok: bool):
    decisions = {}
    for experiment, (primary_name, control_name) in DECISION_CONTRAST.items():
        primary = _lookup(comp_rows, cohort="G122", variant="main", eligibility="main",
                          contrast=primary_name, metric="any_strict")
        new_row = _lookup(comp_rows, cohort="G122", variant="main", eligibility="main",
                          contrast=primary_name, metric="new_increment")
        budget = _lookup(comp_rows, cohort="G122", variant="budget", eligibility="main",
                         contrast=primary_name, metric="any_strict")
        control = None
        if control_name:
            control = _view_from(_lookup(
                comp_rows, cohort="G122", variant="main", eligibility="main",
                contrast=control_name, metric="any_strict"))
        left, right = primary_name.split("-")
        alarm_x = _prod_value(prod_rows, "ref_alarm_rate", left)
        alarm_y = _prod_value(prod_rows, "ref_alarm_rate", right)
        alarm_diff = None if alarm_x is None or alarm_y is None else 100.0 * (alarm_x - alarm_y)
        # Cost warning uses logical_sides counted before the cache, not shared wall clock.
        ratio = _pair_ratio(prod_rows, "logical_sides_per_5slots", left, right)
        token_ratio = _pair_ratio(prod_rows, "output_tokens_per_5slots", left, right)
        result = decide(
            experiment, _view_from(primary), new_increment_delta=float(new_row["delta_pp"]),
            control=control, budget_delta_pp=float(budget["delta_pp"]),
            mechanism_ok=mechanism_ok, alarm_diff_pp=alarm_diff, cost_ratio=ratio,
        )
        result["contrast"] = primary_name
        result["control"] = control_name or ""
        result["alarm_diff_pp"] = alarm_diff
        result["cost_ratio"] = None if ratio is None or math.isinf(ratio) else ratio
        result["cost_ratio_stat"] = "logical_sides_per_5slots"
        result["output_token_ratio"] = None if token_ratio is None or math.isinf(token_ratio) else token_ratio
        tag = result["level"] if not result["tags"] else result["level"] + "+" + "+".join(result["tags"])
        primary["verdict"] = tag
        decisions[experiment] = result
    return decisions


def _pattern_stats(comp_rows, prod_rows) -> dict:
    stats = {"G122": {}, "D25": {}, "coverage": {}, "effective_new": 0.0, "reuse": 0.0}
    for row in comp_rows:
        if row["variant"] != "main" or row["eligibility"] != "main":
            continue
        if row["cohort"] not in ("G122", "D25"):
            continue
        block = stats[row["cohort"]].setdefault(row["contrast"], {})
        block[row["metric"]] = {
            "delta_pp": float(row["delta_pp"]),
            "ci_low_pp": float(row["ci_low_pp"]),
            "positive_folds": int(row["positive_folds"]),
            "positive_reps": int(row["positive_reps"]),
        }
        if row["cohort"] == "G122" and row["metric"] == "any_strict":
            left, right = row["contrast"].split("-")
            for arm, value in ((left, row["coverage_x"]), (right, row["coverage_y"])):
                value = float(value)
                previous = stats["coverage"].get(arm)
                if previous is not None and abs(previous - value) > 1e-6:
                    raise ValueError(f"coverage of {arm} disagrees across contrasts")
                stats["coverage"][arm] = value
    for stat, key in (("effective_new", "effective_new"), ("eligible_reuse", "eligible_reuse")):
        stats[key] = float(sum(row["numerator"] for row in prod_rows if row["stat"] == stat))
    return stats


def _sort_key(row, columns):
    return tuple(str(row.get(column, "")) for column in columns)


def _load_inputs(results: Path):
    needed = [
        "target_scores.parquet", "budget_target.parquet", "candidate_target.parquet",
        "costs.csv", "validation.parquet", "requests.jsonl", "eligibility.csv",
        "shuffle_checks.csv", "folds.csv", "manifest.json",
    ]
    missing = [name for name in needed if not (results / name).is_file()]
    if missing:
        raise ValueError(f"results dir missing {missing}")
    scores = pd.read_parquet(results / "target_scores.parquet")
    budget = pd.read_parquet(results / "budget_target.parquet")
    candidates = pd.read_parquet(results / "candidate_target.parquet")
    costs = pd.read_csv(results / "costs.csv", encoding="utf-8-sig")
    validation = pd.read_parquet(results / "validation.parquet")
    requests = common.read_jsonl(results / "requests.jsonl")
    elig = pd.read_csv(results / "eligibility.csv", encoding="utf-8-sig")
    shuffle = pd.read_csv(results / "shuffle_checks.csv", encoding="utf-8-sig")
    pd.read_csv(results / "folds.csv", encoding="utf-8-sig")
    manifest = common.read_json(results / "manifest.json")
    protocol = manifest.get("protocol")
    if protocol is not None and protocol != common.PROTOCOL:
        raise ValueError(f"manifest protocol {protocol} != {common.PROTOCOL}")
    return scores, budget, candidates, costs, validation, requests, elig, shuffle


def _check_request_ids(validation: pd.DataFrame, requests: list[dict]) -> None:
    arm_of = {}
    for row in requests:
        rid = str(row["request_id"])
        if rid in arm_of:
            raise ValueError(f"duplicate request_id {rid}")
        arm_of[rid] = str(row["arm"])
    got = validation["request_id"].astype(str)
    if set(got) != set(arm_of):
        raise ValueError("validation request_id set disagrees with requests.jsonl")
    mapped = got.map(arm_of)
    if not bool((mapped.to_numpy() == validation["arm"].astype(str).to_numpy()).all()):
        raise ValueError("validation arm disagrees with requests.jsonl")


def _mechanism_ok(shuffle: pd.DataFrame) -> bool:
    if "mechanism_ok" not in shuffle.columns or shuffle.empty:
        raise ValueError("shuffle_checks.csv needs mechanism_ok rows")
    flags = _bool_series(shuffle["mechanism_ok"])
    return bool(flags.all())


DIAGNOSTIC_COLUMNS = [
    "cohort", "variant", "arm", "stat", "key", "numerator", "denominator", "value", "note",
]
_NOALARM_NOTE = "事后诊断：只用在全部评价目标上均无已观察参考误报的候选，重算主口径覆盖"
_PREFIX_NOTE = (
    "NA：budget_target 没有前缀内参考有定义数；"
    "candidate_target 只有全量 n_ref_defined，不能当作共同预算前缀的分母"
)


def _cover_map(table: pd.DataFrame) -> dict:
    _require_columns(table, ["exact_id", "target_id", "covers"], "candidate_target")
    out = {}
    for exact_id, target_id, flag in zip(
            table["exact_id"].astype(str), table["target_id"].astype(str), table["covers"]):
        out[(exact_id, target_id)] = bool(flag)
    return out


def _noalarm_coverage(validation, candidates, elig) -> list[dict]:
    """Post-hoc main coverage using only candidates with no observed reference alarm."""
    _require_columns(candidates, [
        "cohort", "variant", "exact_id", "target_id", "n_ref_alarm", "covers",
    ], "candidate_target")
    _require_columns(validation, ["request_id", "fold", "rep", "arm", "exact_id", "eligible"], "validation")
    main = candidates[candidates["variant"].astype(str) == "main"].copy()
    eligible = validation.loc[_bool_series(validation["eligible"])].copy()
    eligible["arm"] = eligible["arm"].astype(str)
    eligible["exact_id"] = eligible["exact_id"].astype(str)
    eligible["fold"] = eligible["fold"].astype(int)
    eligible["rep"] = eligible["rep"].astype(int)
    fold_of = _g122_folds(elig)
    by_fold = {}
    for target, fold in fold_of.items():
        by_fold.setdefault(int(fold), []).append(str(target))
    d25_targets = sorted(set(elig.loc[elig["cohort"].astype(str) == "D25", "target_id"].astype(str)))
    requests = validation.copy()
    requests["arm"] = requests["arm"].astype(str)
    requests["fold"] = requests["fold"].astype(int)
    requests["rep"] = requests["rep"].astype(int)
    combos = requests.groupby(["fold", "rep", "arm"], sort=False).size().reset_index()[["fold", "rep", "arm"]]
    rows = []
    for cohort, targets in (("G122", list(fold_of.index.astype(str))), ("D25", d25_targets)):
        table = main[main["cohort"].astype(str) == cohort].copy()
        table["exact_id"] = table["exact_id"].astype(str)
        table["target_id"] = table["target_id"].astype(str)
        if table.duplicated(["exact_id", "target_id"]).any():
            raise ValueError(f"{cohort} candidate_target main rows are not unique")
        alarm = table.groupby("exact_id")["n_ref_alarm"].sum()
        clean = set(alarm.index[alarm.to_numpy(dtype=float) <= 0])
        covers = _cover_map(table)
        known = set(alarm.index)
        groups = {}
        cohort_slots = eligible
        for (fold, rep, arm), part in cohort_slots.groupby(["fold", "rep", "arm"], sort=False):
            missing = sorted(set(part["exact_id"]) - known)
            if missing:
                raise ValueError(f"eligible exact_id missing from {cohort} candidate_target: {missing[:3]}")
            groups[(int(fold), int(rep), str(arm))] = {i for i in part["exact_id"] if i in clean}
        for arm in sorted(set(requests["arm"])):
            per_target = {target: [] for target in targets}
            arm_combos = combos[combos["arm"] == arm]
            for fold, rep in zip(arm_combos["fold"].astype(int), arm_combos["rep"].astype(int)):
                ids = groups.get((int(fold), int(rep), arm), set())
                use = by_fold.get(int(fold), []) if cohort == "G122" else targets
                for target in use:
                    hit = False
                    for exact_id in ids:
                        key = (exact_id, target)
                        if key not in covers:
                            raise ValueError(f"{cohort} missing covers for {exact_id} on {target}")
                        if covers[key]:
                            hit = True
                            break
                    per_target[target].append(1.0 if hit else 0.0)
            if any(not seq for seq in per_target.values()):
                raise ValueError(f"{cohort} {arm} no-alarm diagnostic has a target with no cells")
            numerator = float(sum(sum(seq) for seq in per_target.values()))
            denominator = int(sum(len(seq) for seq in per_target.values()))
            means = [sum(seq) / len(seq) for seq in per_target.values()]
            rows.append({
                "cohort": cohort, "variant": "main", "arm": arm, "stat": "noalarm_coverage", "key": "",
                "numerator": numerator, "denominator": denominator,
                "value": (sum(means) / len(means)) if means else None,
                "note": _NOALARM_NOTE,
            })
    return rows


def _prefix_alarm_rate(budget: pd.DataFrame, candidates: pd.DataFrame) -> list[dict]:
    """Reference-alarm rate inside the common budget prefix. NA when the denominator is absent."""
    _require_columns(budget, ["arm", "eligibility", "n_ref_alarm_prefix"], "budget_target")
    defined_col = next((name for name in ("n_ref_defined_prefix", "n_ref_defined") if name in budget.columns), None)
    candidate_defined = "n_ref_defined_prefix" in getattr(candidates, "columns", [])
    if defined_col is None:
        note = _PREFIX_NOTE if not candidate_defined else (
            "NA：candidate_target 的前缀有定义数无法按 fold/rep/arm 对齐到 budget_target"
        )
    else:
        note = "共同预算前缀内 Σ 参考误报 / Σ 参考有定义"
    rows = []
    work = budget.copy()
    work["arm"] = work["arm"].astype(str)
    work["eligibility"] = work["eligibility"].astype(str)
    for (arm, eligibility), part in work.groupby(["arm", "eligibility"], sort=True):
        numerator = float(part["n_ref_alarm_prefix"].sum())
        if defined_col is None:
            denominator, value = None, None
        else:
            denominator = float(part[defined_col].sum())
            value = (numerator / denominator) if denominator else None
        rows.append({
            "cohort": "G122", "variant": "budget", "arm": str(arm), "stat": "prefix_ref_alarm_rate",
            "key": str(eligibility), "numerator": numerator, "denominator": denominator,
            "value": value, "note": note,
        })
    return rows


def _diagnostics(validation, candidates, elig, budget) -> list[dict]:
    rows = []
    rows.extend(_noalarm_coverage(validation, candidates, elig))
    rows.extend(_prefix_alarm_rate(budget, candidates))
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="phase3.exp35 analyze",
                                     description="Paired coverage contrasts for OracleEvo 3.5 v1.")
    parser.add_argument("--results-dir", type=Path, default=common.RESULTS)
    parser.add_argument("--build-dir", type=Path, default=common.BUILD,
                        help="Accepted for a uniform CLI. Analyze does not read it.")
    try:
        args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    except SystemExit as exc:
        return int(exc.code or 0)
    results = Path(args.results_dir)
    scores, budget, candidates, costs, validation, requests, elig, shuffle = _load_inputs(results)
    _require_columns(scores, [
        "cohort", "variant", "eligibility", "fold", "rep", "arm", "target_id", "cluster_id",
        "any_strict", "new_only", "reuse_only", "old_or_unknown_only", "new_increment",
        "new_only_exact", "old_or_unknown_only_exact", "new_increment_exact", "unstable_only",
        "n_inputs", "n_applicable", "n_ref_defined", "n_ref_alarm",
    ], "target_scores")
    _check_identity_columns(scores)
    clusters_of = {cohort: _cohort_clusters(elig, cohort) for cohort in ("G122", "D25")}
    idx_of = {
        cohort: bootstrap_indices(len(names), BOOTSTRAP_B, BOOTSTRAP_SEED)
        for cohort, names in clusters_of.items()
    }
    bucket = {"comparisons": [], "folds": [], "reps": [], "functions": [], "lofo": []}
    _score_slices(scores, elig, idx_of, clusters_of, bucket)
    _check_request_ids(validation, requests)
    _check_budget_scores(budget, scores)
    budget_frames = _budget_frame(budget, elig)
    for eligibility, frame in budget_frames.items():
        _run_grid(frame, bucket, idx_of["G122"], clusters_of["G122"],
                  "G122", "budget", eligibility, ("any_strict",))
    prod = []
    prod.extend(_production_generation(validation))
    prod.extend(_candidate_alarm(validation, candidates, elig))
    prod.extend(_applicability(scores))
    prod.extend(_cost_rows(costs, _requests_by_arm(requests)))
    decisions = _decide_all(bucket["comparisons"], prod, _mechanism_ok(shuffle))
    pattern_rows = patterns(_pattern_stats(bucket["comparisons"], prod))
    payload = {
        "protocol": common.PROTOCOL,
        "bootstrap": BOOTSTRAP_B,
        "bootstrap_seed": BOOTSTRAP_SEED,
        "definitions": _DEFINITIONS,
        "decisions": decisions,
        "patterns": pattern_rows,
    }
    diagnostic = _diagnostics(validation, candidates, elig, budget)
    order = ["cohort", "variant", "eligibility", "contrast", "metric"]
    bucket["comparisons"].sort(key=lambda row: _sort_key(row, order))
    bucket["folds"].sort(key=lambda row: _sort_key(row, order + ["fold"]))
    bucket["reps"].sort(key=lambda row: _sort_key(row, order + ["rep"]))
    bucket["functions"].sort(key=lambda row: _sort_key(row, order + ["function"]))
    bucket["lofo"].sort(key=lambda row: _sort_key(row, order + ["function"]))
    prod.sort(key=lambda row: _sort_key(row, PRODUCTION_COLUMNS[:5]))
    diagnostic.sort(key=lambda row: _sort_key(row, DIAGNOSTIC_COLUMNS[:5]))
    _write_csv(results / "comparisons.csv", bucket["comparisons"], COMPARISON_COLUMNS)
    _write_csv(results / "by_fold.csv", bucket["folds"],
               order + ["fold", "sum_d", "n_targets"])
    _write_csv(results / "by_repeat.csv", bucket["reps"],
               order + ["rep", "n11", "n10", "n01", "n00", "net"])
    _write_csv(results / "by_function.csv", bucket["functions"],
               order + ["function", "sum_d", "n_targets", "mean_d"])
    _write_csv(results / "leave_one_out.csv", bucket["lofo"],
               order + ["function", "delta_pp", "n_targets", "sum_d"])
    _write_csv(results / "production.csv", prod, PRODUCTION_COLUMNS)
    _write_csv(results / "diagnostic_noalarm.csv", diagnostic, DIAGNOSTIC_COLUMNS)
    common.atomic_write_json(results / "decisions.json", _jsonify(payload))
    return 0
