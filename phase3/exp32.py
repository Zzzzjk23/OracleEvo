"""Experiment 3.2: does knowing the input scenario justify switching oracles?

Reads the frozen analysis tables. Does not execute SQLite and does not call a model.
Training rates use only the training fold. Test labels are read only when scoring.

    python phase3/exp32.py run [--cohort H|R|P|all] [--split function|db|all]
        [--exclude-mutants FILE] [--tag NAME]
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import time
from pathlib import Path

import numpy as np

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from phase3 import common, stats

# Status codes written by the loader. Values below ABSENT are real attempt outcomes.
DEFINED, REF_UNKNOWN, REF_MISMATCH, MUT_UNKNOWN = 0, 1, 2, 3
NO_SLOT, NOT_EXPANDED, ABSENT = 4, 5, 6
REASONS = {REF_UNKNOWN: "ref_unknown", REF_MISMATCH: "ref_mismatch", MUT_UNKNOWN: "mut_unknown"}
EXPANDED = np.array([DEFINED, REF_UNKNOWN, REF_MISMATCH, MUT_UNKNOWN])
PRIMARY_MASS_KEY = "primary"
NA = float("nan")


def clean(value):
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if isinstance(value, np.ndarray):
        return clean(value.tolist())
    if isinstance(value, np.generic):
        return clean(value.item())
    if isinstance(value, float) and not np.isfinite(value):
        return None
    return value


def sql_path(path):
    return Path(path).resolve().as_posix().replace("'", "''")


def load_exclude(path):
    """A JSON list of mutant ids. A dict with an ``exclude`` list is accepted too."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        if not isinstance(data.get("exclude"), list):
            raise ValueError("exclude-mutants object must contain an 'exclude' list")
        data = data["exclude"]
    if not isinstance(data, list) or not all(isinstance(x, str) for x in data):
        raise ValueError("exclude-mutants JSON must be a list of mutant id strings")
    return data


def opportunity_weights(mutant, db, q):
    """One per mutant, split equally across databases, then across (db, q) opportunities."""
    mutant = np.asarray(mutant)
    if len(mutant) == 0:
        return np.zeros(0, dtype=np.float64)
    _, db_code = np.unique(db, return_inverse=True)
    _, q_code = np.unique(q, return_inverse=True)
    stride = int(q_code.max()) + 1
    unit = db_code.astype(np.int64) * stride + q_code.astype(np.int64)
    return stats.hierarchical_weights(mutant, db, unit)


def hierarchical_rate(group, mutant, db, values, n_groups):
    """Per group: sum and count of mutant values, and distinct databases.

    A mutant value is the unweighted mean of its database means. A database mean
    is the unweighted mean of the opportunity labels in that database.
    """
    zeros = np.zeros(n_groups, dtype=np.float64)
    iz = np.zeros(n_groups, dtype=np.int64)
    if len(values) == 0:
        return zeros, iz, iz.copy()
    key = np.column_stack((
        np.asarray(group, dtype=np.int64),
        np.asarray(mutant, dtype=np.int64),
        np.asarray(db, dtype=np.int64),
    ))
    uniq, inverse = np.unique(key, axis=0, return_inverse=True)
    means = np.bincount(inverse, weights=np.asarray(values, dtype=np.float64)) / np.bincount(inverse)
    pair = np.column_stack((uniq[:, 0], uniq[:, 1]))
    upair, inverse = np.unique(pair, axis=0, return_inverse=True)
    mutant_means = np.bincount(inverse, weights=means) / np.bincount(inverse)
    groups = upair[:, 0]
    total = np.bincount(groups, weights=mutant_means, minlength=n_groups)
    count = np.bincount(groups, minlength=n_groups)
    db_pair = np.unique(np.column_stack((uniq[:, 0], uniq[:, 2])), axis=0)
    n_db = np.bincount(db_pair[:, 0], minlength=n_groups)
    return total, count.astype(np.int64), n_db.astype(np.int64)


def pool_rate(mutant, db, y):
    """Equal-mutant mean after mixing every defined oracle inside each database."""
    if len(mutant) == 0:
        return NA
    m = np.asarray(mutant, dtype=np.int64)
    d = np.asarray(db, dtype=np.int64)
    width = int(d.max()) + 1
    if m.max() > 100_000 or width > 100_000:
        raise ValueError("mutant and db must be small integer codes")
    size = (int(m.max()) + 1) * width
    total = np.zeros(size)
    count = np.zeros(size)
    finite = np.isfinite(y)
    for k in range(y.shape[1]):
        ok = finite[:, k]
        if not ok.any():
            continue
        key = m[ok] * width + d[ok]
        total += np.bincount(key, weights=y[ok, k], minlength=size)
        count += np.bincount(key, minlength=size)
    have = count > 0
    if not have.any():
        return NA
    means = total[have] / count[have]
    mutant_id = np.flatnonzero(have) // width
    summed = np.bincount(mutant_id, weights=means)
    n = np.bincount(mutant_id)
    keep = n > 0
    return float(np.mean(summed[keep] / n[keep]))


def prior_stats(mutant, db, g, y, min_mutants, min_databases, n_groups=None):
    """Training sufficient statistics. ``g`` is coded 0 .. G-1. Labels may be NaN.

    Pass ``n_groups`` from the whole analysis, not from the training rows, so a
    scenario that is missing in this fold still has a column.
    """
    n, k = y.shape
    groups = int(g.max()) + 1 if n else 0
    if n_groups is not None:
        groups = max(groups, int(n_groups))
    s_o = np.zeros(k)
    n_o = np.zeros(k, dtype=np.int64)
    s_og = np.zeros((k, groups))
    n_og = np.zeros((k, groups), dtype=np.int64)
    db_og = np.zeros((k, groups), dtype=np.int64)
    finite = np.isfinite(y)
    for oracle in range(k):
        ok = finite[:, oracle]
        if not ok.any():
            continue
        s, count, _ = hierarchical_rate(np.zeros(ok.sum(), dtype=np.int64), mutant[ok], db[ok], y[ok, oracle], 1)
        s_o[oracle], n_o[oracle] = s[0], count[0]
        s_og[oracle], n_og[oracle], db_og[oracle] = hierarchical_rate(
            g[ok], mutant[ok], db[ok], y[ok, oracle], groups)
    pool = pool_rate(mutant, db, y)
    p_o = np.full(k, pool)
    have = n_o > 0
    p_o[have] = (s_o[have] + 0.5) / (n_o[have] + 1)
    supported = (n_og >= min_mutants) & (db_og >= min_databases)
    return {"p_o": p_o, "s_og": s_og, "n_og": n_og, "supported": supported, "pool": pool,
            "n_o": n_o, "db_og": db_og}


def apply_mass(stats_row, prior_mass):
    """Shrink supported cells toward ``p_o``. Unsupported cells fall back to ``p_o``."""
    if prior_mass <= 0:
        raise ValueError("prior mass must be positive")
    p_o = stats_row["p_o"]
    shrunk = (stats_row["s_og"] + prior_mass * p_o[:, None]) / (stats_row["n_og"] + prior_mass)
    p_og = np.where(stats_row["supported"], shrunk, p_o[:, None])
    return p_og, ~stats_row["supported"]


def fit_priors(mutant, db, g, y, prior_mass, min_mutants, min_databases):
    """Return ``p_o``, ``p_og``, ``fallback``, ``pool`` for one training fold."""
    raw = prior_stats(mutant, db, g, y, min_mutants, min_databases)
    p_og, fallback = apply_mass(raw, prior_mass)
    return raw["p_o"], p_og, fallback, raw["pool"]


def select_oracle(scores, permitted, tie_rank):
    """Highest score in the permitted set. Lower ``tie_rank`` wins an exact tie."""
    scores = np.asarray(scores, dtype=np.float64)
    permitted = np.asarray(permitted, dtype=bool)
    n, k = scores.shape
    chosen = np.full(n, -1, dtype=np.int32)
    best = np.full(n, -np.inf)
    for oracle in np.argsort(np.asarray(tie_rank), kind="mergesort")[::-1]:
        better = permitted[:, oracle] & (scores[:, oracle] >= best)
        chosen[better] = oracle
        best[better] = scores[better, oracle]
    return chosen


def take_label(y, choice):
    """Chosen label, with an undefined or missing choice scored as 0."""
    out = np.zeros(len(choice), dtype=np.float64)
    ok = choice >= 0
    if ok.any():
        rows = np.flatnonzero(ok)
        got = y[rows, choice[ok]]
        out[ok] = np.where(np.isfinite(got), got, 0.0)
    return out


def uniform_and_upper(y, permitted):
    """Uniform is the mean label in the permitted set. Undefined labels pay 0.

    The upper bound is the best permitted label and is not a deployable policy.
    """
    filled = np.where(np.isfinite(y), y, 0.0)
    count = permitted.sum(axis=1)
    uniform = np.divide((filled * permitted).sum(axis=1), count, out=np.zeros(len(y)), where=count > 0)
    upper = np.max(np.where(permitted, filled, 0.0), axis=1)
    return uniform, upper


def weighted_delta(y_cond, y_global, weight):
    """1000 times the weighted mean of the paired difference. NaN if weight is 0."""
    weight = np.asarray(weight, dtype=np.float64)
    den = float(weight.sum()) if len(weight) else 0.0
    if not np.isfinite(den) or den <= 0:
        return NA
    num = float(weight @ (np.asarray(y_cond, dtype=np.float64) - np.asarray(y_global, dtype=np.float64)))
    return 1000.0 * num / den


def prepare_comparison(status, mode):
    """Row mask and the permitted oracle matrix for one comparison."""
    status = np.asarray(status)
    defined = status == DEFINED
    expanded = (status == DEFINED) | (status == REF_UNKNOWN) | (status == REF_MISMATCH) | (status == MUT_UNKNOWN)
    if mode == "intersection":
        return defined.all(axis=1), np.ones(status.shape, dtype=bool)
    if mode == "availability":
        return expanded.sum(axis=1) >= 2, expanded
    raise ValueError(f"unknown comparison {mode}")


def _slice_rows(mask, **columns):
    return {name: np.asarray(values)[mask] for name, values in columns.items()}


def cross_validate(mutant, db, q, g, fold, cluster, y, permitted, tie_rank, folds, prior_masses,
                   min_mutants, min_databases):
    """Fit every listed prior mass on each training mask and score the paired test rows.

    ``folds`` is a list of ``(fold_id, train_mask, test_mask)`` over the rows passed in.
    Masks of one fold must not overlap, so each row is scored at most once.
    """
    y = np.asarray(y, dtype=np.float64)
    permitted = np.asarray(permitted, dtype=bool)
    mutant = np.asarray(mutant)
    n, k = y.shape
    n_groups = int(g.max()) + 1 if n else 0
    pieces = {mass: {"choice_g": [], "choice_c": [], "score_g": [], "score_c": [], "fallback": [],
                     "y_g": [], "y_c": []} for mass in prior_masses}
    held = {"fold": [], "index": []}
    models = {mass: {} for mass in prior_masses}
    lost = {}
    eligible = np.zeros(n, dtype=bool)
    for fold_id, train, test in folds:
        test_at = np.flatnonzero(np.asarray(test, dtype=bool))
        train_at = np.flatnonzero(np.asarray(train, dtype=bool))
        eligible[test_at] = True
        raw = prior_stats(mutant[train_at], db[train_at], g[train_at], y[train_at],
                          min_mutants, min_databases, n_groups)
        if not np.isfinite(raw["pool"]):
            lost[int(fold_id)] = test_at
            for mass in prior_masses:
                models[mass][int(fold_id)] = None
            continue
        for mass in prior_masses:
            p_og, fallback = apply_mass(raw, mass)
            models[mass][int(fold_id)] = {"p_o": raw["p_o"], "p_og": p_og, "fallback": fallback,
                                          "pool": raw["pool"], "n_o": raw["n_o"], "n_og": raw["n_og"]}
            if not len(test_at):
                continue
            local_g = g[test_at]
            allow = permitted[test_at]
            global_scores = np.repeat(raw["p_o"][None, :], len(test_at), axis=0)
            cond_scores = p_og[:, local_g].T
            choice_g = select_oracle(global_scores, allow, tie_rank)
            choice_c = select_oracle(cond_scores, allow, tie_rank)
            safe = choice_c >= 0
            fell = np.zeros(len(test_at), dtype=bool)
            fell[safe] = fallback[choice_c[safe], local_g[safe]]
            slot = pieces[mass]
            slot["choice_g"].append(choice_g)
            slot["choice_c"].append(choice_c)
            slot["score_g"].append(np.where(choice_g >= 0, raw["p_o"][choice_g], NA))
            slot["score_c"].append(np.where(safe, p_og[choice_c, local_g], NA))
            slot["fallback"].append(fell)
            slot["y_g"].append(take_label(y[test_at], choice_g))
            slot["y_c"].append(take_label(y[test_at], choice_c))
        if len(test_at):
            held["fold"].append(np.full(len(test_at), int(fold_id), dtype=np.int32))
            held["index"].append(test_at)
    # Quantify loss before renormalizing the scored subset, excluding off-axis strict rows.
    loss = {"n_opportunities": 0, "weight": 0.0, "folds": {}}
    if lost:
        weights = np.zeros(n)
        weights[eligible] = opportunity_weights(mutant[eligible], db[eligible], q[eligible])
        loss["reason"] = "训练池没有有效标签，无法估计选择分数"
        for fid, indices in lost.items():
            weight = float(weights[indices].sum())
            loss["folds"][str(fid)] = {"n_opportunities": len(indices), "weight": weight}
            loss["n_opportunities"] += len(indices)
            loss["weight"] += weight
    if not held["index"]:
        empty = np.zeros(0, dtype=np.int32)
        out = {"index": empty, "fold": empty, "weight": np.zeros(0), "y_uniform": np.zeros(0),
               "y_upper": np.zeros(0), "models": models, "mutant": empty, "db": empty, "q": empty,
               "g": empty, "cluster": empty, "permitted": np.zeros((0, k), dtype=bool),
               "y": np.zeros((0, k)), "no_history_loss": loss}
        for mass in prior_masses:
            out[mass] = {key: empty.astype(np.float64) for key in
                         ("choice_g", "choice_c", "score_g", "score_c", "fallback", "y_g", "y_c")}
            out[mass]["choice_g"] = empty
            out[mass]["choice_c"] = empty
            out[mass]["fallback"] = empty.astype(bool)
        return out
    index = np.concatenate(held["index"])
    if len(np.unique(index)) != len(index):
        raise ValueError("a row was scored in more than one fold")
    order = np.argsort(index, kind="mergesort")
    index = index[order]
    y_u, y_up = uniform_and_upper(y[index], permitted[index])
    out = {"index": index, "fold": np.concatenate(held["fold"])[order],
           "weight": opportunity_weights(mutant[index], db[index], q[index]), "no_history_loss": loss,
           "y_uniform": y_u, "y_upper": y_up, "models": models,
           "mutant": mutant[index], "db": db[index], "q": q[index], "g": g[index],
           "cluster": np.asarray(cluster)[index], "permitted": permitted[index], "y": y[index]}
    for mass, slot in pieces.items():
        out[mass] = {key: np.concatenate(values)[order] for key, values in slot.items()}
    return out


def standard_folds(fold, n_folds):
    fold = np.asarray(fold)
    return [(i, fold != i, fold == i) for i in range(n_folds)]


def strict_folds(fn_fold, db_fold, n_folds):
    fn_fold = np.asarray(fn_fold)
    db_fold = np.asarray(db_fold)
    return [(i, (fn_fold != i) & (db_fold != i), (fn_fold == i) & (db_fold == i)) for i in range(n_folds)]


def _cluster_delta(cluster, diff, weight, seed_parts, reps, level):
    codes, inverse = np.unique(cluster, return_inverse=True)
    num = np.bincount(inverse, weights=weight * diff)
    den = np.bincount(inverse, weights=weight)

    def statistic(mult):
        total = float(mult @ den)
        if total <= 0:
            return NA
        return 1000.0 * float(mult @ num) / total

    return stats.cluster_bootstrap(np.arange(len(codes)), statistic, reps=reps,
                                   seed_parts=seed_parts, level=level)


def _option_poles(y, permitted):
    positive = (permitted & (y == 1)).any(axis=1)
    negative = (permitted & (y == 0)).any(axis=1)
    return positive, negative


def analysis_weights(scored, scheme, at=None):
    """Reweight the fixed OOF choices. Equal functions retain the hierarchy within each function."""
    if at is None:
        weight = scored["weight"]
    else:
        weight = opportunity_weights(scored["mutant"][at], scored["db"][at], scored["q"][at])
    if scheme == "mutant":
        return weight
    if scheme == "pair":
        return np.ones_like(weight)
    if scheme != "function":
        raise ValueError(scheme)
    fn = scored["function"] if at is None else scored["function"][at]
    _, code = np.unique(fn, return_inverse=True)
    return weight / np.bincount(code, weights=weight)[code]


def effect_record(scored, mass, cfg, seed_parts, n_folds, reps, level, delta, scheme="mutant"):
    """Point estimate, fold diffs, cluster interval and the shared verdict for one mass."""
    block = scored[mass]
    weight = analysis_weights(scored, scheme)
    y_c, y_g = block["y_c"], block["y_g"]
    den = float(weight.sum()) if len(weight) else 0.0
    num = float(weight @ (y_c - y_g)) if len(weight) else 0.0
    point = 1000.0 * num / den if den > 0 else NA
    fold_diffs = []
    for fold_id in range(n_folds):
        at = scored["fold"] == fold_id
        if not at.any():
            fold_diffs.append(NA)
            continue
        fold_w = analysis_weights(scored, scheme, at)
        fold_diffs.append(weighted_delta(y_c[at], y_g[at], fold_w))
    clusters = scored["cluster"]
    n_clusters = int(len(np.unique(clusters))) if len(clusters) else 0
    pos_row, neg_row = _option_poles(scored["y"], scored["permitted"])
    n_pos = int(len(np.unique(clusters[pos_row]))) if pos_row.any() else 0
    n_neg = int(len(np.unique(clusters[neg_row]))) if neg_row.any() else 0
    boot = None
    if reps and den > 0 and n_clusters:
        boot = _cluster_delta(clusters, y_c - y_g, weight, seed_parts, reps, level)
        # The bootstrap point is the same functional of the same weights.
        point = boot.point
        judged = stats.verdict(boot.point, boot.lo, boot.hi, delta, fold_diffs, n_clusters,
                               n_pos, n_neg, boot.valid_fraction, cfg)
    else:
        reasons = ["证据不足，仅报描述"]
        if not len(weight):
            reasons.append("没有可评分的机会")
        elif den <= 0:
            reasons.append("权重和为零")
        else:
            reasons.append("没有有效簇")
        judged = {"label": "insufficient", "reasons": reasons}
    same = (block["choice_g"] == block["choice_c"]) & (block["choice_g"] >= 0)
    switched = (block["choice_g"] != block["choice_c"]) & (block["choice_g"] >= 0) & (block["choice_c"] >= 0)
    win = switched & (y_c > y_g)
    tie = switched & (y_c == y_g)
    loss = switched & (y_c < y_g)

    def share(mask, base):
        base_w = float(weight[base].sum()) if base.any() else 0.0
        if base_w <= 0:
            return NA
        return float(weight[mask].sum() / base_w)

    hit_c = set(scored["mutant"][y_c == 1].tolist())
    hit_g = set(scored["mutant"][y_g == 1].tolist())
    upper_gap = weighted_delta(scored["y_upper"], y_g, weight)
    record = {
        "prior_mass": mass,
        "delta": point,
        "numerator": num,
        "denominator": den,
        "lo": None if boot is None else boot.lo,
        "hi": None if boot is None else boot.hi,
        "valid_fraction": None if boot is None else boot.valid_fraction,
        "fold_diffs": fold_diffs,
        "positive_folds": int(np.sum(np.asarray(fold_diffs) > 0)),
        "n_clusters": n_clusters,
        "n_pos_clusters": n_pos,
        "n_neg_clusters": n_neg,
        "n_opportunities": int(len(weight)),
        "n_mutants": int(len(np.unique(scored["mutant"]))) if len(weight) else 0,
        "label": judged["label"],
        "reasons": judged["reasons"],
        "same_rate": share(same, np.ones(len(weight), dtype=bool)) if len(weight) else NA,
        "switch_rate": share(switched, np.ones(len(weight), dtype=bool)) if len(weight) else NA,
        "switch_win": share(win, switched),
        "switch_tie": share(tie, switched),
        "switch_loss": share(loss, switched),
        "switch_win_n": int(win.sum()) if len(weight) else 0,
        "switch_tie_n": int(tie.sum()) if len(weight) else 0,
        "switch_loss_n": int(loss.sum()) if len(weight) else 0,
        "only_conditional_mutants": len(hit_c - hit_g),
        "only_global_mutants": len(hit_g - hit_c),
        "fallback_rate": share(block["fallback"].astype(bool), np.ones(len(weight), dtype=bool)) if len(weight) else NA,
        "global_per_1000": weighted_delta(y_g, np.zeros_like(y_g), weight) if den > 0 else NA,
        "conditional_per_1000": weighted_delta(y_c, np.zeros_like(y_c), weight) if den > 0 else NA,
        "uniform_per_1000": weighted_delta(scored["y_uniform"], np.zeros_like(y_g), weight) if den > 0 else NA,
        "upper_per_1000": weighted_delta(scored["y_upper"], np.zeros_like(y_g), weight) if den > 0 else NA,
        "upper_minus_global": upper_gap,
        "upper_note": "该池改善空间有限" if np.isfinite(upper_gap) and upper_gap < delta else "",
        "no_history_loss": scored["no_history_loss"],
    }
    loss = scored["no_history_loss"]
    missing = {}
    for i, value in enumerate(fold_diffs):
        if not np.isfinite(value):
            missing[f"fold_diffs[{i}]"] = (loss["reason"] if str(i) in loss["folds"]
                                           else "该折没有可评分的机会")
    for key, value in record.items():
        if value is None or (isinstance(value, float) and not np.isfinite(value)):
            if den <= 0:
                missing[key] = loss.get("reason", "没有正权重的可评分机会")
            elif key.startswith("switch_"):
                missing[key] = "没有换选机会"
            else:
                missing[key] = "未执行 bootstrap" if not reps else "无有效 bootstrap 区间"
    record["na_reasons"] = missing
    return record


def leave_one_function(scored, function_names, rebuild, cfg, seed_parts, n_folds, reps, level, delta, mass):
    """Drop the function with the largest absolute OOF numerator, then refit once."""
    if not len(scored["weight"]):
        return {"function": None, "contribution": None, "sign_flip": None, "delta": None,
                "na_reason": "没有可评分的机会",
                "label": "insufficient", "reasons": ["没有可评分的机会"], "base_delta": None}
    block = scored[mass]
    diff = block["y_c"] - block["y_g"]
    codes = scored["cluster"]
    best_code, best_key = None, None
    for code in np.unique(codes):
        at = codes == code
        contribution = abs(float(scored["weight"][at] @ diff[at]))
        name = function_names[int(code)]
        key = (-contribution, -float(scored["weight"][at].sum()), name)
        if best_key is None or key < best_key:
            best_key, best_code = key, int(code)
    kept = rebuild(best_code)
    kept_record = effect_record(kept, mass, cfg, seed_parts + ("lofo",), n_folds, reps, level, delta)
    base_delta = effect_record(scored, mass, cfg, seed_parts, n_folds, 0, level, delta)["delta"]
    new_delta = kept_record["delta"]
    flip = sign_flip(base_delta, new_delta)
    if flip is None:
        kept_record["na_reasons"]["sign_flip"] = "剔除后没有可计算的效应"
    kept_record.update(function=function_names[best_code], contribution=float(-best_key[0]),
                       sign_flip=flip, base_delta=base_delta)
    return kept_record


def average_ranks(values):
    """1-based average ranks. Larger values get the smaller rank number."""
    values = np.asarray(values, dtype=np.float64)
    order = np.argsort(-values, kind="mergesort")
    ranks = np.empty(len(values), dtype=np.float64)
    start = 0
    ordered = values[order]
    while start < len(values):
        stop = start + 1
        while stop < len(values) and ordered[stop] == ordered[start]:
            stop += 1
        ranks[order[start:stop]] = 0.5 * ((start + 1) + stop)
        start = stop
    return ranks


def spearman(left, right):
    """Spearman on average ranks. NA when fewer than 3 items or either side is tied flat."""
    left = np.asarray(left, dtype=np.float64)
    right = np.asarray(right, dtype=np.float64)
    if len(left) < 3 or len(left) != len(right):
        return NA
    a, b = average_ranks(left), average_ranks(right)
    if np.ptp(a) == 0 or np.ptp(b) == 0:
        return NA
    a = a - a.mean()
    b = b - b.mean()
    return float(a @ b / np.sqrt((a @ a) * (b @ b)))


def top1(scores, tie_rank, mask):
    chosen = -1
    for oracle in np.flatnonzero(mask):
        if chosen < 0:
            chosen = int(oracle)
            continue
        better = scores[oracle] > scores[chosen]
        tied = scores[oracle] == scores[chosen] and tie_rank[oracle] < tie_rank[chosen]
        if better or tied:
            chosen = int(oracle)
    return chosen


def support_rows(pop, cohort, setup, mask):
    """Attempt-level funnel for each scenario and oracle. Rates use the previous stage."""
    rows = []
    g = pop["g"][mask]
    status = pop["status"][mask]
    y = pop["y"][mask]
    mutant = pop["mutant"][mask]
    db = pop["db"][mask]
    for gi, g_name in enumerate(pop["g_names"]):
        at = g == gi
        if not at.any():
            continue
        for oracle, name in enumerate(pop["oracle_names"]):
            st = status[at, oracle]
            n = int(at.sum())
            n_exp = int(((st == DEFINED) | (st == REF_UNKNOWN) | (st == REF_MISMATCH) | (st == MUT_UNKNOWN)).sum())
            n_ref = int(((st == DEFINED) | (st == MUT_UNKNOWN)).sum())
            n_def = int((st == DEFINED).sum())
            n_hit = int(((st == DEFINED) & (y[at, oracle] == 1)).sum())
            valid = at & (status[:, oracle] == DEFINED)
            total, count, databases = hierarchical_rate(
                np.zeros(n_def, dtype=int), mutant[valid], db[valid], y[valid, oracle], 1)
            raw = n_hit / n_def if n_def else NA
            weighted = total[0] / count[0] if n_def else NA
            rows.append({
                "cohort": cohort, "setup": setup, "g": g_name, "oracle": name,
                "n_attempts": n, "n_expandable": n_exp,
                "expandable_rate": n_exp / n if n else NA,
                "n_ref_holds": n_ref,
                "ref_holds_rate": n_ref / n_exp if n_exp else NA,
                "n_defined": n_def,
                "mut_defined_rate": n_def / n_ref if n_ref else NA,
                "n_hits": n_hit,
                "conditional_hit_rate": weighted,
                "conditional_hit_rate_raw": raw,
                "hits_per_1000": 1000.0 * n_hit / n if n else NA,
                "n_mutants": int(count[0]), "n_databases": int(databases[0]),
                "na_reason": "，".join(reason for missing, reason in (
                    (not n_exp, "无可展开行"), (not n_ref, "无参考成立行"), (not n_def, "无有效行"))
                    if missing),
            })
    return rows


def _scenario_rates(mutant, db, g, y, n_groups, k):
    rates = np.full((n_groups, k), NA)
    finite = np.isfinite(y)
    for oracle in range(k):
        ok = finite[:, oracle]
        if not ok.any():
            continue
        total, count, _ = hierarchical_rate(g[ok], mutant[ok], db[ok], y[ok, oracle], n_groups)
        good = count > 0
        rates[good, oracle] = total[good] / count[good]
    return rates


def _rank_stats(left, right):
    corr = spearman(left, right)
    reason = ""
    if not np.isfinite(corr):
        reason = "共同 Oracle 少于 3 个" if len(left) < 3 else "至少一侧排名全平"
    return {"spearman": corr, "n_common": len(left), "spearman_na_reason": reason}


def cross_scenario_rows(pop, cohort, mask):
    y = pop["y"][mask]
    rates = _scenario_rates(pop["mutant"][mask], pop["db"][mask], pop["g"][mask], y,
                            len(pop["g_names"]), y.shape[1])
    rows = []
    for left in range(len(pop["g_names"])):
        for right in range(left + 1, len(pop["g_names"])):
            common = np.isfinite(rates[left]) & np.isfinite(rates[right])
            rows.append({"cohort": cohort, "kind": "cross_scenario", "split": "", "fold": "",
                         "g": pop["g_names"][left], "g2": pop["g_names"][right],
                         **_rank_stats(rates[left, common], rates[right, common]),
                         "top1_train": "", "top1_test": "", "top1_agree": ""})
    return rows


def train_test_rank_rows(pop, scored, cohort, split, mass):
    """Within each held-out fold, compare the training score order with the test hit-rate order."""
    rows = []
    names = pop["oracle_names"]
    tie = pop["tie_rank"]
    k = len(names)
    groups = len(pop["g_names"])
    kinds = ("train_test", "train_test_with_fallback")
    for fold_id, model in sorted(scored["models"][mass].items()):
        at = scored["fold"] == fold_id
        if model is None:
            if scored["no_history_loss"]["folds"][str(fold_id)]["n_opportunities"]:
                for kind in kinds:
                    reason = scored["no_history_loss"]["reason"]
                    rows.append(dict(cohort=cohort, kind=kind, split=split, fold=fold_id,
                                     n_common=0, spearman=NA, spearman_na_reason=reason,
                                     top1_agree=NA, top1_na_reason=reason))
            continue
        if not at.any():
            continue
        test_y = scored["y"]
        rates = _scenario_rates(scored["mutant"][at], scored["db"][at], scored["g"][at], test_y[at], groups, k)
        for gi, g_name in enumerate(pop["g_names"]):
            test_ok = np.isfinite(rates[gi])
            train_score = model["p_og"][:, gi] if gi < model["p_og"].shape[1] else np.full(k, NA)
            available = test_ok & np.isfinite(train_score)
            supported = available.copy()
            if gi < model["fallback"].shape[1]:
                supported &= ~model["fallback"][:, gi]
            for kind, mask in zip(kinds, (supported, available)):
                train_top = top1(train_score, tie, mask)
                test_top = top1(rates[gi], tie, mask)
                rows.append({
                    "cohort": cohort, "kind": kind, "split": split, "fold": fold_id, "g": g_name,
                    **_rank_stats(train_score[mask], rates[gi, mask]),
                    "top1_train": names[train_top] if train_top >= 0 else NA,
                    "top1_test": names[test_top] if test_top >= 0 else NA,
                    "top1_agree": train_top == test_top if train_top >= 0 else NA,
                    "top1_na_reason": "" if train_top >= 0 else "没有共同支持的 Oracle",
                })
    for kind in kinds:
        valid = [r["top1_agree"] for r in rows if r["kind"] == kind and r["n_common"]]
        rows.append(dict(cohort=cohort, kind=kind + "_summary", split=split,
                         top1_matches=sum(valid), top1_comparisons=len(valid),
                         top1_agreement_rate=sum(valid) / len(valid) if valid else NA,
                         top1_na_reason="" if valid else "没有可比较的折与场景"))
    return rows


def _unsmoothed_rates(mutant, db, g, y, n_groups):
    """Mutant-hierarchical hit rates. A cell with no records stays NaN."""
    raw = prior_stats(mutant, db, g, y, 1, 1, n_groups)
    k = y.shape[1]
    rate_o = np.full(k, NA)
    finite = np.isfinite(y)
    for oracle in range(k):
        ok = finite[:, oracle]
        if not ok.any():
            continue
        total, count, _ = hierarchical_rate(np.zeros(ok.sum(), dtype=np.int64), mutant[ok], db[ok],
                                            y[ok, oracle], 1)
        rate_o[oracle] = total[0] / count[0]
    rate_og = np.full((k, raw["s_og"].shape[1]), NA)
    good = raw["n_og"] > 0
    rate_og[good] = raw["s_og"][good] / raw["n_og"][good]
    return rate_o, rate_og, raw


def _cell_advantages(mutant, db, g, y, min_mutants, min_databases, n_groups=None):
    raw = prior_stats(mutant, db, g, y, min_mutants, min_databases, n_groups)
    rate_o, rate_og, _ = _unsmoothed_rates(mutant, db, g, y, raw["s_og"].shape[1])
    advantage = rate_og - rate_o[:, None]
    advantage[~raw["supported"]] = -np.inf
    return advantage, rate_o, rate_og


def _blank_interaction(cohort, split, setup, row_type, fold, n_opportunities):
    return {"cohort": cohort, "split": split, "setup": setup, "row_type": row_type, "fold": fold,
            "ll_additive": NA, "ll_interaction": NA, "ll_difference": NA, "relative_reduction": NA,
            "ci_low": "", "ci_high": "", "valid_fraction": "",
            "n_opportunities": n_opportunities, "n_clusters": "", "weight": "",
            "cell1_oracle": "", "cell1_g": "", "cell2_oracle": "", "cell2_g": "",
            "train_advantage_diff": NA, "test_advantage_diff": NA, "same_direction": "",
            "converged_additive": "", "converged_interaction": "",
            "single_class_additive": "", "single_class_interaction": "", "n_supported_cells": 0}


def interaction_rows(pop, mask, cohort, split, setup, folds, cfg, seed_parts, n_folds, reps, level,
                     min_mutants, min_databases):
    """Out-of-fold log loss of oracle+g versus oracle+g+oracle×g on the complete intersection."""
    mutant, db, q = pop["mutant"][mask], pop["db"][mask], pop["q"][mask]
    g, y = pop["g"][mask], pop["y"][mask]
    # Database split clusters by database. Function and strict splits cluster by function.
    cluster = (pop["db"] if split == "db" else pop["function"])[mask]
    n, k = y.shape
    groups = int(g.max()) + 1 if n else 0
    names, g_names = pop["oracle_names"], pop["g_names"]
    clip = cfg["logistic"]["probability_clip"]
    p_add = np.full((n_folds, k, max(groups, 1)), NA)
    p_int = np.full((n_folds, k, max(groups, 1)), NA)
    fold_rows = []
    for fold_id, train, test in folds:
        train = np.asarray(train, dtype=bool)
        test = np.asarray(test, dtype=bool)
        if len(train) != n:
            raise ValueError("interaction fold masks must match the analysis rows")
        info = _blank_interaction(cohort, split, setup, "fold", fold_id, int(test.sum()))
        if k == 0 or not train.any() or not np.isfinite(y[train]).any():
            info["na_reason"] = "训练折没有有效标签"
            fold_rows.append(info)
            continue
        advantage, _, _ = _cell_advantages(mutant[train], db[train], g[train], y[train],
                                           min_mutants, min_databases, groups)
        supported = np.isfinite(advantage) & (advantage > -np.inf)
        info["n_supported_cells"] = int(supported.sum())
        if supported.sum() >= 2:
            order = sorted(np.argwhere(supported), key=lambda pair: (
                -advantage[pair[0], pair[1]], pop["tie_rank"][pair[0]], int(pair[1]), int(pair[0])))
            (a_o, a_g), (b_o, b_g) = (int(v) for v in order[0]), (int(v) for v in order[1])
            info.update(cell1_oracle=names[a_o], cell1_g=g_names[a_g], cell2_oracle=names[b_o],
                        cell2_g=g_names[b_g],
                        train_advantage_diff=float(advantage[a_o, a_g] - advantage[b_o, b_g]))
            if test.any():
                # Direction uses the raw rates even when the test cell is below the support rule.
                rate_o, rate_og = _unsmoothed_rates(mutant[test], db[test], g[test], y[test], groups)[:2]
                in_range = a_g < rate_og.shape[1] and b_g < rate_og.shape[1]
                if in_range and np.isfinite(rate_og[a_o, a_g]) and np.isfinite(rate_og[b_o, b_g]) \
                        and np.isfinite(rate_o[a_o]) and np.isfinite(rate_o[b_o]):
                    test_diff = (rate_og[a_o, a_g] - rate_o[a_o]) - (rate_og[b_o, b_g] - rate_o[b_o])
                    info["test_advantage_diff"] = float(test_diff)
                    if info["train_advantage_diff"] > 0 and test_diff != 0:
                        info["same_direction"] = "true" if test_diff > 0 else "false"
        # Each stacked (opportunity, oracle) row carries the opportunity weight divided by K.
        weight = opportunity_weights(mutant[train], db[train], q[train]) / k
        fits = _fit_pair(names, g_names, g[train], y[train], weight, cfg)
        if fits is None:
            info["na_reason"] = "没有有效的训练权重"
            fold_rows.append(info)
            continue
        (design_add, fit_add), (design_int, fit_int) = fits
        info["converged_additive"] = bool(fit_add.converged)
        info["converged_interaction"] = bool(fit_int.converged)
        info["single_class_additive"] = bool(fit_add.single_class)
        info["single_class_interaction"] = bool(fit_int.single_class)
        if groups == 0:
            fold_rows.append(info)
            continue
        grid_g = np.repeat(np.arange(groups), k)
        grid_o = np.tile(np.arange(k), groups)
        pair_add = (design_add, fit_add)
        pair_int = (design_int, fit_int)
        p_add[fold_id] = _predict_grid(pair_add, names, g_names, grid_o, grid_g, groups, k)
        p_int[fold_id] = _predict_grid(pair_int, names, g_names, grid_o, grid_g, groups, k)
        finite_test = test & np.isfinite(p_add[fold_id, 0, g])
        if finite_test.any():
            ww = opportunity_weights(mutant[finite_test], db[finite_test], q[finite_test]) / k
            ll_a = _stacked_loss(y[finite_test], g[finite_test], p_add[fold_id], ww, clip)
            ll_b = _stacked_loss(y[finite_test], g[finite_test], p_int[fold_id], ww, clip)
            info["ll_additive"] = ll_a
            info["ll_interaction"] = ll_b
            info["ll_difference"] = ll_a - ll_b if np.isfinite(ll_a) and np.isfinite(ll_b) else NA
            info["relative_reduction"] = (1 - ll_b / ll_a) if ll_a and np.isfinite(ll_a) else NA
            info["weight"] = float(ww.sum() * k)
            info["n_clusters"] = int(len(np.unique(cluster[finite_test])))
        missing = []
        if not np.isfinite(info["ll_additive"]):
            missing.append("测试折无可评分机会")
        elif not np.isfinite(info["relative_reduction"]):
            missing.append("加性模型 LL 为零或无效")
        if not np.isfinite(info["train_advantage_diff"]):
            missing.append("训练支持格不足两项")
        elif not np.isfinite(info["test_advantage_diff"]):
            missing.append("测试折缺少预选格")
        elif info["same_direction"] == "":
            missing.append("训练或测试优势差为零")
        info["na_reason"] = "，".join(missing)
        fold_rows.append(info)
    oof = _fill_oof_interaction(
        {"mutant": mutant, "db": db, "q": q, "g": g, "y": y}, np.ones(n, dtype=bool), folds,
        p_add, p_int, cluster, clip, seed_parts, reps, level,
        _blank_interaction(cohort, split, setup, "oof", "", int(n)))
    _interaction_status(oof, fold_rows)
    return fold_rows + [oof]


def _interaction_status(oof, fold_rows):
    """Only fits used for OOF prediction count. A constant fit skips optimization."""
    fitted = [r for r in fold_rows if r["n_opportunities"] and r["single_class_additive"] != ""]
    failed = set()
    constant = set()
    for model in ("additive", "interaction"):
        optimized = []
        for row in fitted:
            if row[f"single_class_{model}"]:
                constant.add(row["fold"])
            else:
                optimized.append(row[f"converged_{model}"])
                if not optimized[-1]:
                    failed.add(row["fold"])
        oof[f"converged_{model}"] = all(optimized) if optimized else ""
    oof["n_single_class_folds"] = len(constant)
    oof["n_nonconverged_folds"] = len(failed)
    oof["nonconverged_folds"] = sorted(failed)
    oof["train_advantage_diff"] = oof["test_advantage_diff"] = ""  # fold-specific only
    oof["na_reason"] = ""
    if not np.isfinite(oof["ll_additive"]):
        oof["na_reason"] = "没有可评分的折外预测"
    elif not np.isfinite(oof["relative_reduction"]):
        oof["na_reason"] = "加性模型 LL 为零或无效"
    elif oof["ci_low"] != "" and not np.isfinite(oof["ci_low"]):
        oof["na_reason"] = "无有效 bootstrap 区间"
    # The protocol sets a practical threshold for policy yield only, not this LL diagnostic.
    oof["label"] = "insufficient" if failed or oof["na_reason"] else "descriptive"
    oof["reasons"] = [oof["na_reason"]] if oof["na_reason"] else []
    if failed:
        oof["reasons"].append("交互验证模型优化未收敛，LL 仅供描述，证据不足")


def _design_rows(names, g_names, oracle_idx, g_idx):
    oracle = np.array([names[i] for i in oracle_idx], dtype=object)
    scene = np.array([g_names[i] for i in g_idx], dtype=object)
    crossed = np.array([a + "\t" + b for a, b in zip(oracle, scene)], dtype=object)
    return {"oracle": oracle, "g": scene, "oracle_g": crossed}


def _fit_pair(names, g_names, g, y, weight, cfg):
    """One row per (oracle, g) cell, then fit the additive and interaction models.

    The bincount is the same reduction as ``stats.aggregate``: positive and negative
    weight, with undefined labels in neither column. ``weight`` is already the
    per-oracle share (opportunity weight / K).
    """
    k = y.shape[1]
    if k == 0 or len(g) == 0:
        return None
    groups = int(g.max()) + 1
    pos = np.zeros((k, groups))
    neg = np.zeros((k, groups))
    weight = np.asarray(weight, dtype=np.float64)
    for oracle in range(k):
        pos[oracle] = np.bincount(g, weights=weight * (y[:, oracle] == 1), minlength=groups)
        neg[oracle] = np.bincount(g, weights=weight * (y[:, oracle] == 0), minlength=groups)
    keep = np.flatnonzero((pos + neg).ravel() > 0)
    if len(keep) == 0:
        return None
    oracle_idx, g_idx = np.unravel_index(keep, (k, groups))
    counts = np.column_stack((pos.ravel()[keep], neg.ravel()[keep]))
    rows = _design_rows(names, g_names, oracle_idx, g_idx)
    logistic = cfg["logistic"]
    fits = []
    for fields in (("oracle", "g"), ("oracle", "g", "oracle_g")):
        design = stats.Design(fields).fit(rows)
        matrix = design.transform(rows)
        fit = stats.fit_logistic(matrix, None, counts, l2=logistic["l2"],
                                 max_steps=logistic["max_steps"], tol=logistic["tolerance"])
        fits.append((design, fit))
    return fits


def _predict_grid(fitted, names, g_names, oracle_idx, g_idx, groups, k):
    design, fit = fitted
    rows = _design_rows(names, g_names, oracle_idx, g_idx)
    prob = fit.predict_proba(design.transform(rows))
    grid = np.full((k, groups), NA)
    grid[oracle_idx, g_idx] = prob
    return grid


def _stacked_loss(y, g, grid, weight, clip):
    """``weight`` is already the per-oracle share (opportunity weight / K)."""
    total_w = 0.0
    total_nll = 0.0
    for oracle in range(y.shape[1]):
        prob = np.clip(grid[oracle, g], clip, 1 - clip)
        label = y[:, oracle]
        nll = -label * np.log(prob) - (1 - label) * np.log1p(-prob)
        total_nll += float(weight @ nll)
        total_w += float(weight.sum())
    return total_nll / total_w if total_w else NA


def _fill_oof_interaction(pop, mask, folds, p_add, p_int, cluster_of_mask, clip, seed_parts, reps, level,
                          base_info):
    """Score merged out-of-fold rows. ``folds`` aligns with ``mask``."""
    y = pop["y"][mask]
    g = pop["g"][mask]
    mutant, db, q = pop["mutant"][mask], pop["db"][mask], pop["q"][mask]
    k = y.shape[1]
    # A row is usable when its test fold has a fitted grid.
    fold_of = np.full(len(y), -1, dtype=np.int32)
    for fold_id, _, test in folds:
        fold_of[np.asarray(test, dtype=bool)] = fold_id
    usable = fold_of >= 0
    if usable.any() and p_add.shape[1] > 0:
        gg = g[usable]
        ff = fold_of[usable]
        picked = np.zeros(len(gg), dtype=bool)
        in_range = (gg >= 0) & (gg < p_add.shape[2])
        if in_range.any():
            picked[in_range] = np.isfinite(p_add[ff[in_range], 0, gg[in_range]])
        usable[usable] = picked
    elif p_add.shape[1] == 0:
        usable[:] = False
    info = dict(base_info)
    info["n_opportunities"] = int(usable.sum())
    if not usable.any():
        return info
    ww = opportunity_weights(mutant[usable], db[usable], q[usable])
    share = ww / k
    info["weight"] = float(ww.sum())
    clusters = cluster_of_mask[usable]
    info["n_clusters"] = int(len(np.unique(clusters)))
    codes, inverse = np.unique(clusters, return_inverse=True)
    num_add = np.zeros(len(codes))
    num_int = np.zeros(len(codes))
    den = np.zeros(len(codes))
    g_u, y_u, fold_u = g[usable], y[usable], fold_of[usable]
    for oracle in range(k):
        for kind, grid, dest in (("add", p_add, num_add), ("int", p_int, num_int)):
            prob = np.clip(grid[fold_u, oracle, g_u], clip, 1 - clip)
            label = y_u[:, oracle]
            nll = -label * np.log(prob) - (1 - label) * np.log1p(-prob)
            dest += np.bincount(inverse, weights=share * nll, minlength=len(codes))
        den += np.bincount(inverse, weights=share, minlength=len(codes))
    total_den = float(den.sum())
    ll_a = float(num_add.sum() / total_den) if total_den else NA
    ll_b = float(num_int.sum() / total_den) if total_den else NA
    info["ll_additive"] = ll_a
    info["ll_interaction"] = ll_b
    info["ll_difference"] = ll_a - ll_b if np.isfinite(ll_a) and np.isfinite(ll_b) else NA
    info["relative_reduction"] = 1 - ll_b / ll_a if ll_a else NA
    if reps and len(codes):
        def statistic(mult):
            base = float(mult @ num_add)
            if base == 0 or not np.isfinite(base):
                return NA
            return 1 - float(mult @ num_int) / base

        boot = stats.cluster_bootstrap(np.arange(len(codes)), statistic, reps=reps,
                                       seed_parts=seed_parts, level=level)
        info["relative_reduction"] = boot.point
        info["ci_low"] = boot.lo
        info["ci_high"] = boot.hi
        info["valid_fraction"] = boot.valid_fraction
    return info


def _label_matrix(pop, source):
    if source == "y":
        return pop["y"]
    # All-subtemplate label: defined only when at least one pair was defined.
    y = np.array(pop["y_any"], dtype=np.float64, copy=True)
    y[pop["n_valid_pairs"] <= 0] = NA
    return y


def all_pair_status(status, n_valid, modal_failure):
    """Valid includes both Hit and miss. Only all-undefined attempts require a reason."""
    result = status.copy()
    result[n_valid > 0] = DEFINED
    failed = (status < NO_SLOT) & (n_valid == 0)
    if not np.isin(modal_failure[failed], list(REASONS)).all():
        raise ValueError("Missing all-pair failure reason for an expanded oracle")
    result[failed] = modal_failure[failed]
    return result


def run_folds(pop, use, y, allow, folds, masses, cfg):
    """``use``, ``y`` and ``allow`` are row-aligned with ``pop``. Fold masks are too."""
    spec = []
    for fold_id, train, test in folds:
        train = np.asarray(train, dtype=bool)[use]
        test = np.asarray(test, dtype=bool)[use]
        spec.append((fold_id, train, test))
    rule = cfg["32"]
    return cross_validate(
        pop["mutant"][use], pop["db"][use], pop["q"][use], pop["g"][use], None,
        pop["cluster"][use], y[use], allow[use], pop["tie_rank"], spec, masses,
        rule["min_mutants"], rule["min_databases"])


def subset_scored(scored, mask, mass_keys):
    """Reweight a subset of an already scored fold. Choices stay as they were."""
    keys = ["index", "fold", "mutant", "db", "q", "g", "cluster", "permitted", "y"]
    keys.extend(key for key in ("status", "function") if key in scored)
    out = {key: scored[key][mask] for key in keys}
    out["weight"] = opportunity_weights(out["mutant"], out["db"], out["q"])
    out["y_uniform"] = scored["y_uniform"][mask]
    out["y_upper"] = scored["y_upper"][mask]
    out["models"] = scored["models"]
    out["no_history_loss"] = scored["no_history_loss"]
    for mass in mass_keys:
        out[mass] = {key: values[mask] for key, values in scored[mass].items()}
    return out


def both_defined_mask(scored, status_rows, mass):
    choice_g = scored[mass]["choice_g"]
    choice_c = scored[mass]["choice_c"]
    n = len(choice_g)
    ok = (choice_g >= 0) & (choice_c >= 0)
    rows = np.arange(n)
    ok[ok] = (status_rows[rows[ok], choice_g[ok]] == DEFINED) & (status_rows[rows[ok], choice_c[ok]] == DEFINED)
    return ok


def _most_influential_rebuild(pop, use, y, allow, folds, masses, cfg, drop_code):
    """``y`` and ``allow`` are row-aligned with ``pop``. ``keep`` is aligned with ``use``."""
    keep = pop["function"][use] != drop_code
    spec = []
    for fold_id, train, test in folds:
        # Masks must be the same length as the rows that remain after the drop.
        train = np.asarray(train, dtype=bool)[use][keep]
        test = np.asarray(test, dtype=bool)[use][keep]
        spec.append((fold_id, train, test))
    rule = cfg["32"]
    return cross_validate(
        pop["mutant"][use][keep], pop["db"][use][keep], pop["q"][use][keep], pop["g"][use][keep], None,
        pop["function"][use][keep], y[use][keep], allow[use][keep], pop["tie_rank"], spec, masses,
        rule["min_mutants"], rule["min_databases"])


def both_defined_subset(scored, mass):
    mask = both_defined_mask(scored, scored["status"], mass)
    return subset_scored(scored, mask, [mass])


def attach_sensitivity(record, scored, masses, primary, cfg, seed_parts, n_folds, reps, level, delta,
                       both_defined=False):
    record["sensitivity"] = {}
    for mass in masses:
        if mass == primary:
            continue
        sample = both_defined_subset(scored, mass) if both_defined else scored
        record["sensitivity"][str(mass)] = effect_record(
            sample, mass, cfg, seed_parts, n_folds, reps, level, delta)
    return record


def sign_flip(left, right):
    if left is None or right is None:
        return None
    if not np.isfinite(left) or not np.isfinite(right):
        return None
    return bool(left * right < 0)


def oof_columns(pop, scored, cohort, split, comparison, setup, mass):
    """Columns for the policy parquet. One row per scored opportunity.

    ``scored`` rows are already aligned: ``status``, ``function`` and ``q`` are not
    indexed by the within-subset ``index``.
    """
    block = scored[mass]
    n = len(scored["index"])
    if n == 0:
        return None
    names = pop["oracle_names"]
    order = np.argsort(pop["tie_rank"], kind="mergesort")
    options = []
    reason_g = []
    reason_c = []
    status_rows = scored["status"]
    permitted = scored["permitted"]
    for i in range(n):
        picked = [names[j] for j in order if permitted[i, j]]
        options.append("|".join(picked))
        for dest, choice in ((reason_g, block["choice_g"][i]), (reason_c, block["choice_c"][i])):
            if choice < 0:
                dest.append("")
                continue
            dest.append(REASONS.get(int(status_rows[i, choice]), ""))
    mutant = [pop["mutant_names"][i] for i in scored["mutant"]]
    db = [pop["db_names"][i] for i in scored["db"]]
    scene = [pop["g_names"][i] for i in scored["g"]]
    function = [pop["function_names"][int(i)] for i in scored["function"]]
    global_name = [names[i] if i >= 0 else "" for i in block["choice_g"]]
    cond_name = [names[i] if i >= 0 else "" for i in block["choice_c"]]
    return {
        "cohort": np.full(n, cohort, dtype=object),
        "split": np.full(n, split, dtype=object),
        "comparison": np.full(n, comparison, dtype=object),
        "setup": np.full(n, setup, dtype=object),
        "mutant": np.array(mutant, dtype=object),
        "db": np.array(db, dtype=object),
        "q_idx": scored["q"].astype(np.int32),
        "fold": scored["fold"].astype(np.int32),
        "options": np.array(options, dtype=object),
        "global_oracle": np.array(global_name, dtype=object),
        "global_score": block["score_g"].astype(np.float64),
        "cond_oracle": np.array(cond_name, dtype=object),
        "cond_score": block["score_c"].astype(np.float64),
        "fallback": block["fallback"].astype(bool),
        "y_global": block["y_g"].astype(np.float64),
        "y_cond": block["y_c"].astype(np.float64),
        "y_uniform": scored["y_uniform"].astype(np.float64),
        "y_upper": scored["y_upper"].astype(np.float64),
        "weight": scored["weight"].astype(np.float64),
        "g": np.array(scene, dtype=object),
        "function": np.array(function, dtype=object),
        "reason_global": np.array(reason_g, dtype=object),
        "reason_cond": np.array(reason_c, dtype=object),
    }


def write_parquet(path, frames):
    import duckdb

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / (path.name + ".tmp")
    if tmp.exists():
        tmp.unlink()
    dest = sql_path(tmp)
    columns = ["cohort", "split", "comparison", "setup", "mutant", "db", "q_idx", "fold", "options",
               "global_oracle", "global_score", "cond_oracle", "cond_score", "fallback",
               "y_global", "y_cond", "y_uniform", "y_upper", "weight", "g", "function",
               "reason_global", "reason_cond"]
    con = duckdb.connect()
    try:
        types = {"q_idx": "INTEGER", "fold": "INTEGER", "global_score": "DOUBLE", "cond_score": "DOUBLE",
                 "fallback": "BOOLEAN", "y_global": "DOUBLE", "y_cond": "DOUBLE", "y_uniform": "DOUBLE",
                 "y_upper": "DOUBLE", "weight": "DOUBLE"}
        declared = ", ".join(f"{name} {types.get(name, 'VARCHAR')}" for name in columns)
        con.execute(f"create table oof ({declared})")
        for frame in frames:
            if frame is None:
                continue
            params = []
            select = []
            for name in columns:
                values = frame[name]
                kind = types.get(name, "VARCHAR")
                select.append(f"unnest(?::{kind}[])")
                if kind == "BOOLEAN":
                    params.append(np.asarray(values, dtype=bool).tolist())
                elif kind == "INTEGER":
                    params.append(np.asarray(values, dtype=np.int32).tolist())
                elif kind == "DOUBLE":
                    params.append(np.asarray(values, dtype=np.float64).tolist())
                else:
                    params.append(np.asarray(values, dtype=object).tolist())
            con.execute(f"insert into oof select {', '.join(select)}", params)
        con.execute(f"copy (select * from oof order by cohort, split, comparison, setup, mutant, db, q_idx) "
                    f"to '{dest}' (format parquet, compression zstd)")
    finally:
        con.close()
    tmp.replace(path)


def write_csv(path, rows, columns):
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=columns, lineterminator="\n", extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({key: _fmt(row.get(key, "")) for key in columns})
    common.atomic_write_text(path, buf.getvalue())


def _fmt(value):
    if value is None:
        return "NA"
    if isinstance(value, (float, np.floating)):
        if not np.isfinite(value):
            return "NA"
        return repr(float(value)) if abs(value) >= 1e-4 else f"{float(value):.6g}"
    if isinstance(value, (bool, np.bool_)):
        return "true" if value else "false"
    return value


def tagged(stem, tag):
    if not tag:
        return stem
    path = Path(stem)
    return f"{path.stem}_{tag}{path.suffix}"


def _setup_mask(pop, setup):
    if setup == "false":
        return ~pop["setup"]
    if setup == "true":
        return pop["setup"]
    if setup == "all":
        return np.ones(len(pop["setup"]), dtype=bool)
    raise ValueError(setup)


def _drop_oracles(pop, keep):
    """Return a view that contains only the listed oracle columns."""
    keep = np.asarray(keep, dtype=int)
    out = dict(pop)
    for name in ("y", "y_any", "status", "n_valid_pairs"):
        out[name] = pop[name][:, keep]
    out["oracle_names"] = [pop["oracle_names"][i] for i in keep]
    out["tie_rank"] = _tie_ranks([pop["ties"][i] for i in keep], out["oracle_names"])
    out["template_ids"] = [pop["template_ids"][i] for i in keep]
    out["ties"] = [pop["ties"][i] for i in keep]
    return out


def _tie_ranks(ties, names):
    order = sorted(range(len(names)), key=lambda i: (ties[i], names[i]))
    rank = np.empty(len(names), dtype=np.int32)
    for place, oracle in enumerate(order):
        rank[oracle] = place
    return rank


def _failure_modes(con, shards, where, params):
    """For all-undefined cells, every reference-holding pair must be mut_unknown.

    Count distinct pairs as in tables.preselect. Break frequency ties by status code.
    Use only the databases present in the input table, never other shards.
    """
    con.execute("create or replace temp table modes(db_id varchar, q_idx integer, oracle varchar, code tinyint)")
    # Setup rows are loaded before the analysis filter, and the reason is a
    # property of the pair. A database whose undefined cells are all setup
    # still has to be scanned.
    databases = con.execute(f"""
        select distinct o.db_id from opp o where {where}
        and o.n_pairs > 0 and o.n_valid_pairs = 0
    """, params).fetchall()
    for (db_id,) in databases:
        folder = shards / db_id
        con.execute("""
            insert into modes
            with counts as (
                select a.db_id, a.q_idx, a.oracle,
                       case p.ref_state when 'ref_unknown' then 1 when 'mismatch' then 2
                            when 'holds' then 3 else error('Unknown reference state') end as code,
                       count(distinct a.pair_key) as frequency
                from read_parquet(?) a join read_parquet(?) p using(pair_key)
                join oracles using(oracle)
                where "group" <> 'baseline'
                group by all
            )
            select db_id, q_idx, oracle, code from counts
            qualify row_number() over (partition by db_id, q_idx, oracle order by frequency desc, code) = 1
        """, [str(folder / "attempts.parquet"), str(folder / "pairs.parquet")])


def _shared_pairs(con, where, params):
    """Count each preselection once per db, query and oracle, independent of mutant multiplicity."""
    shared, total = con.execute(f"""
        with owners as (
            select o.db_id, o.q_idx, o.chosen_pair_key, count(distinct o.oracle) as n
            from opp o where {where} and not o.setup_flag and o.chosen_pair_key is not null
            and o.fn_fold is not null and o.db_fold is not null
            group by all
        )
        select coalesce(sum(n) filter(n>1), 0), coalesce(sum(n), 0) from owners
    """, params).fetchone()
    return {"shared_selections": shared, "total_selections": total, "rate": shared / total if total else NA,
            "na_reason": "" if total else "没有可展开的预选对"}


def load_cohort(con, cohort, exclude, shards):
    """Pivot one cohort to one row per opportunity. Oracle columns follow a fixed order."""
    if cohort == "P":
        oracle_rows = con.execute(
            """select oracle, tie, template_id from oracles where "group" <> 'baseline' order by oracle"""
        ).fetchall()
        where = "o.in_h and o.\"group\" <> 'baseline'"
    else:
        wanted = list(common.BASELINES)
        found = {row[0]: row for row in con.execute(
            "select oracle, tie, template_id from oracles where oracle in (select unnest(?::varchar[]))",
            [wanted]).fetchall()}
        missing = [name for name in wanted if name not in found]
        if missing:
            raise ValueError(f"baseline oracles missing from oracles.parquet: {missing}")
        oracle_rows = [found[name] for name in wanted]
        flag = "in_h" if cohort == "H" else "in_r"
        where = f"o.{flag} and o.\"group\" = 'baseline'"
    if exclude:
        where += " and o.mutant_id not in (select unnest(?::varchar[]))"
        params = [exclude]
    else:
        params = []
    join_modes = ""
    if cohort == "P":
        _failure_modes(con, shards, where, params)
        join_modes = "left join modes m on m.db_id=o.db_id and m.q_idx=o.q_idx and m.oracle=o.oracle"
    pieces = []
    for i, (name, _, _) in enumerate(oracle_rows):
        literal = "'" + name.replace("'", "''") + "'"
        pieces.append(
            f"coalesce(max(case when o.oracle = {literal} then "
            f"case o.status when 'defined' then 0 when 'ref_unknown' then 1 when 'ref_mismatch' then 2 "
            f"when 'mut_unknown' then 3 when 'no_slot' then 4 when 'not_expanded' then 5 else 6 end end), 6)"
            f"::tinyint status_{i}")
        pieces.append(
            f"coalesce(max(case when o.oracle = {literal} and o.status = 'defined' "
            f"then case when o.y then 1 else 0 end end), -1)::tinyint y_{i}")
        pieces.append(
            f"coalesce(max(case when o.oracle = {literal} then "
            f"case when o.y_any is null then -1 when o.y_any then 1 else 0 end end), -1)::tinyint any_{i}")
        pieces.append(
            f"coalesce(max(case when o.oracle = {literal} then o.n_valid_pairs end), 0)::integer pairs_{i}")
        if cohort == "P":
            pieces.append(f"coalesce(max(case when o.oracle = {literal} then m.code end), 6)::tinyint mode_{i}")
    sql = f"""
        select o.mutant_id, o.db_id, o.q_idx,
               coalesce(any_value(o.g), 'unknown') g,
               coalesce(any_value(o.function), 'unknown') function,
               any_value(o.fn_fold)::integer fn_fold,
               any_value(o.db_fold)::integer db_fold,
               coalesce(any_value(o.setup_flag), false) setup_flag,
               coalesce(any_value(q.source), '') source,
               {", ".join(pieces)}
        from opp o
        join queries q on q.db_id = o.db_id and q.q_idx = o.q_idx
        {join_modes}
        where {where} and o.fn_fold is not null and o.db_fold is not null
        group by o.mutant_id, o.db_id, o.q_idx
    """
    data = con.execute(sql, params).fetchnumpy()
    n = len(data["mutant_id"])
    k = len(oracle_rows)
    status = np.column_stack([data.pop(f"status_{i}").astype(np.int8) for i in range(k)]) if n else np.zeros((0, k), np.int8)
    y_code = np.column_stack([data.pop(f"y_{i}").astype(np.int8) for i in range(k)]) if n else np.zeros((0, k), np.int8)
    any_code = np.column_stack([data.pop(f"any_{i}").astype(np.int8) for i in range(k)]) if n else np.zeros((0, k), np.int8)
    pairs = np.column_stack([data.pop(f"pairs_{i}").astype(np.int32) for i in range(k)]) if n else np.zeros((0, k), np.int32)
    y = np.where(y_code < 0, NA, y_code.astype(np.float64))
    y_any = np.where(any_code < 0, NA, any_code.astype(np.float64))
    mutant_names, mutant = _factor(data["mutant_id"])
    db_names, db = _factor(data["db_id"])
    g_names, g = _factor(data["g"])
    function_names, function = _factor(data["function"])
    names = [row[0] for row in oracle_rows]
    ties = [row[1] for row in oracle_rows]
    pop = {
        "mutant": mutant, "db": db, "q": data["q_idx"].astype(np.int32), "g": g,
        "function": function, "fn_fold": data["fn_fold"].astype(np.int32),
        "db_fold": data["db_fold"].astype(np.int32),
        "setup": np.asarray(data["setup_flag"], dtype=bool),
        "original": np.asarray(data["source"], dtype=object) == "original",
        "y": y, "y_any": y_any, "status": status, "n_valid_pairs": pairs,
        "mutant_names": mutant_names, "db_names": db_names, "g_names": g_names,
        "function_names": function_names, "oracle_names": names, "ties": ties,
        "tie_rank": _tie_ranks(ties, names), "template_ids": [row[2] for row in oracle_rows],
    }
    pop["cluster"] = pop["function"]
    pop["shared_pairs"] = _shared_pairs(con, where, params)
    if cohort == "P":
        modal = np.column_stack([data.pop(f"mode_{i}") for i in range(k)])
        pop["status_any"] = all_pair_status(status, pairs, modal)
    return pop


def _factor(values):
    values = np.asarray(values, dtype=object)
    if len(values) == 0:
        return [], np.zeros(0, dtype=np.int32)
    names, codes = np.unique(values, return_inverse=True)
    return names.tolist(), codes.astype(np.int32)


def _comparison_plan(cohort):
    """Primary comparison first. Extra P comparisons are appended by the caller."""
    primary = "availability" if cohort == "P" else "intersection"
    plan = [primary]
    if primary != "intersection":
        plan.append("intersection")
    if "availability" not in plan:
        plan.append("availability")
    return primary, plan


def _record_base(record, cohort, split, comparison, setup):
    record.update(cohort=cohort, split=split, comparison=comparison, setup=setup)
    return record


def execute(cohorts, splits, exclude, cfg, tables, results):
    import duckdb

    t0 = time.perf_counter()
    con = duckdb.connect()
    con.execute("set threads=4")
    for name in ("opp", "oracles", "queries"):
        path = sql_path(tables / f"{name}.parquet")
        con.execute(f"create view {name} as select * from read_parquet('{path}')")
    baseline_templates = set(con.execute(
        "select template_id from oracles where \"group\" = 'baseline'").fetchnumpy()["template_id"].tolist())
    masses = []
    for mass in (cfg["32"]["prior_mass"], 5, 20):
        if mass not in masses:
            masses.append(mass)
    primary_mass = masses[0]
    n_folds = int(cfg["sampling"]["folds"])
    reps = int(cfg["bootstrap"]["replicates"])
    level = float(cfg["bootstrap"]["level"])
    delta = float(cfg["delta"]["32_hits_per_1000"])
    summary = {"protocol": common.PROTOCOL, "exclude_mutants": len(exclude), "cohorts": {}}
    frames, support, ranks, interactions = [], [], [], []
    stored = {}
    for cohort in cohorts:
        pop = load_cohort(con, cohort, exclude, tables.parent / "shards")
        pop_summary, pop_frames, pop_support, pop_ranks, pop_inter, stored[cohort] = _run_cohort(
            pop, cohort, splits, masses, primary_mass, n_folds, reps, level, delta, cfg,
            baseline_templates)
        summary["cohorts"][cohort] = pop_summary
        pop_summary["shared_pairs"] = pop["shared_pairs"]
        frames.extend(pop_frames)
        support.extend(pop_support)
        ranks.extend(pop_ranks)
        interactions.extend(pop_inter)
        del pop
    _apply_scope(summary, stored)
    summary["elapsed_sec"] = time.perf_counter() - t0
    summary["primary"] = summary["cohorts"].get("H", {}).get("function", {}).get("intersection")
    if summary["primary"] is None:
        summary["primary_na_reason"] = "本次未运行 H 按函数主比较"
    return summary, frames, support, ranks, interactions


def _run_cohort(pop, cohort, splits, masses, primary_mass, n_folds, reps, level, delta, cfg, baseline_templates):
    primary_mode, modes = _comparison_plan(cohort)
    setups = ("false", "true", "all") if cohort == "H" else ("false",)
    overlap = [name for name, template in zip(pop["oracle_names"], pop["template_ids"])
               if template in baseline_templates and not name.startswith(common.BASELINE_PREFIX)]
    summary, frames = {}, []
    support, ranks, interactions = [], [], []
    stored_primary = {}
    support_done = False
    cross_done = False
    for setup in setups:
        base_mask = _setup_mask(pop, setup)
        if not support_done and setup == "false":
            support.extend(support_rows(pop, cohort, setup, base_mask))
            if cohort == "H":
                support.extend(support_rows(pop, cohort, "true", _setup_mask(pop, "true")))
                support.extend(support_rows(pop, cohort, "all", _setup_mask(pop, "all")))
            support_done = True
        if not cross_done and setup == "false":
            ranks.extend(cross_scenario_rows(pop, cohort, base_mask))
            cross_done = True
        for split in splits:
            pop["cluster"] = pop["db"] if split == "db" else pop["function"]
            if split == "strict":
                folds = strict_folds(pop["fn_fold"], pop["db_fold"], n_folds)
            else:
                axis = pop["db_fold"] if split == "db" else pop["fn_fold"]
                folds = standard_folds(axis, n_folds)
            bucket = summary.setdefault(split, {})
            seed = ("32", cohort, split, "bootstrap")
            ran = {}
            for mode in modes:
                if split == "strict" and mode != primary_mode:
                    continue
                for label_name, comparison in _variants(pop, cohort, mode, setup, overlap):
                    key_name = comparison if setup == "false" else f"{comparison}_setup_{setup}"
                    if comparison == "availability_exclude_overlap" and not overlap:
                        bucket[key_name] = _record_base({
                            "label": "insufficient", "reasons": ["没有与六基线模板完全相同的候选"],
                            "delta": None, "overlap_oracles": [],
                        }, cohort, split, comparison, setup)
                        continue
                    work, use, y, allow = _materialize(pop, base_mask, mode, label_name, comparison, overlap)
                    if y.shape[1] == 0:
                        bucket[key_name] = _record_base({
                            "label": "insufficient", "reasons": ["没有可评分的机会"],
                            "delta": None,
                        }, cohort, split, comparison, setup)
                        continue
                    scored = run_folds(work, use, y, allow, folds, masses, cfg)
                    _annotate_scored(scored, work, use)
                    record = effect_record(scored, primary_mass, cfg, seed, n_folds, reps, level, delta)
                    attach_sensitivity(record, scored, masses, primary_mass, cfg, seed, n_folds, reps, level, delta)
                    record = _record_base(record, cohort, split, comparison, setup)
                    if comparison == primary_mode and setup == "false":
                        record["weight_sensitivity"] = {
                            scheme: effect_record(scored, primary_mass, cfg, seed, n_folds, reps, level,
                                                  delta, scheme)
                            for scheme in ("function", "pair")
                        }
                    if comparison == "availability_y_any":
                        if len(scored["index"]):
                            rows = np.flatnonzero(use)[scored["index"]]
                            record["sum_n_valid_pairs"] = int(work["n_valid_pairs"][rows].sum())
                        else:
                            record["sum_n_valid_pairs"] = 0
                    if comparison == "availability_exclude_overlap":
                        record["overlap_oracles"] = overlap
                    if split == "strict":
                        record["coverage"] = _coverage(use, scored)
                    bucket[key_name] = record
                    frames.append(oof_columns(work, scored, cohort, split, comparison, setup, primary_mass))
                    ran[comparison] = (scored, work, use, y, allow, folds)
                    if mode == "availability" and label_name == "y" and comparison == "availability":
                        sub = both_defined_subset(scored, primary_mass)
                        sub_rec = effect_record(sub, primary_mass, cfg, seed, n_folds, reps, level, delta)
                        attach_sensitivity(sub_rec, scored, masses, primary_mass, cfg, seed, n_folds, reps,
                                           level, delta, both_defined=True)
                        name = "availability_both_defined"
                        sub_key = name if setup == "false" else f"{name}_setup_{setup}"
                        bucket[sub_key] = _record_base(sub_rec, cohort, split, name, setup)
                        frames.append(oof_columns(work, sub, cohort, split, name, setup, primary_mass))
            if split == "function" and setup == "false" and primary_mode in ran:
                scored, work, use, y, allow, folds_used = ran[primary_mode]
                def rebuild(drop_code, _work=work, _use=use, _y=y, _allow=allow, _folds=folds_used):
                    return _most_influential_rebuild(_work, _use, _y, _allow, _folds, masses, cfg, drop_code)
                bucket["leave_one_function"] = leave_one_function(
                    scored, work["function_names"], rebuild, cfg, seed, n_folds, reps, level, delta, primary_mass)
                stored_primary["function"] = bucket[primary_mode]["delta"]
                stored_primary["lofo_flip"] = bucket["leave_one_function"]["sign_flip"]
                ranks.extend(train_test_rank_rows(work, scored, cohort, split, primary_mass))
            if split == "db" and setup == "false" and primary_mode in ran:
                stored_primary["db"] = bucket[primary_mode]["delta"]
                ranks.extend(train_test_rank_rows(ran[primary_mode][1], ran[primary_mode][0], cohort, split, primary_mass))
            if split in ("function", "db") and "intersection" in ran:
                work, use, _, _ = _materialize(pop, base_mask, "intersection", "y", "intersection", overlap)
                inter_folds = _restrict_folds(folds, use)
                diagnostic = interaction_rows(
                    _masked_view(work, use), np.ones(int(use.sum()), dtype=bool), cohort, split, setup,
                    inter_folds, cfg, ("32", cohort, split, "interaction"), n_folds, reps, level,
                    cfg["32"]["min_mutants"], cfg["32"]["min_databases"])
                interactions.extend(diagnostic)
                key = "intersection" if setup == "false" else f"intersection_setup_{setup}"
                bucket[key]["interaction"] = diagnostic[-1]
    return summary, frames, support, ranks, interactions, stored_primary


def _variants(pop, cohort, mode, setup, overlap):
    """Yield (label source, comparison name) for one mode."""
    if mode == "intersection":
        yield "y", "intersection"
        return
    yield "y", "availability"
    if setup == "false":
        yield "y", "availability_no_original"
    if cohort == "P" and setup == "false":
        if overlap:
            yield "y", "availability_exclude_overlap"
        yield "y_any", "availability_y_any"


def _materialize(pop, base_mask, mode, label_name, comparison, overlap):
    """Return the population, row mask, labels and permitted set, all row-aligned."""
    work = pop
    mask = base_mask
    if comparison == "availability_no_original":
        mask = mask & ~pop["original"]
    if comparison == "availability_exclude_overlap":
        blocked = set(overlap)
        keep = [i for i, name in enumerate(pop["oracle_names"]) if name not in blocked]
        work = _drop_oracles(pop, keep)
    y = _label_matrix(work, "y_any" if label_name == "y_any" else "y")
    if label_name == "y_any":
        work = dict(work, status=work["status_any"])
    row_mask, permitted = prepare_comparison(work["status"], mode)
    use = mask & row_mask
    return work, use, y, permitted


def _annotate_scored(scored, work, use):
    """Attach status and function aligned with scored rows, not with the full population."""
    k = work["status"].shape[1]
    if not len(scored["index"]):
        scored["status"] = np.zeros((0, k), dtype=np.int8)
        scored["function"] = np.zeros(0, dtype=np.int32)
        return scored
    rows = np.flatnonzero(use)[scored["index"]]
    scored["status"] = work["status"][rows]
    scored["function"] = work["function"][rows]
    return scored


def _restrict_folds(folds, use):
    spec = []
    for fold_id, train, test in folds:
        train = np.asarray(train, dtype=bool)
        test = np.asarray(test, dtype=bool)
        # interaction_rows receives the already sliced population, so masks must be sliced too.
        spec.append((fold_id, train[use], test[use]))
    return spec


def _masked_view(pop, use):
    out = dict(pop)
    for name in ("mutant", "db", "q", "g", "function", "fn_fold", "db_fold", "setup", "original", "y", "y_any",
                 "status", "n_valid_pairs"):
        out[name] = pop[name][use]
    out["cluster"] = pop["function"][use]
    return out


def _coverage(use, scored):
    scored_n = len(scored["index"])
    return {
        "population_opportunities": int(use.sum()),
        "scored_opportunities": scored_n,
        "fraction_scored": float(scored_n / use.sum()) if use.any() else NA,
        "na_reason": "" if use.any() else "严格复核的候选机会数为零",
        "n_mutants": int(len(np.unique(scored["mutant"]))) if scored_n else 0,
        "n_functions": int(len(np.unique(scored["function"]))) if scored_n else 0,
        "n_databases": int(len(np.unique(scored["db"]))) if scored_n else 0,
    }


def _apply_scope(summary, stored):
    """A supported H result is marked 依赖样本范围 when R, the db split, or the dropped function flips."""
    cohorts = summary["cohorts"]
    if "H" not in cohorts or "function" not in cohorts["H"]:
        return
    primary = cohorts["H"]["function"].get("intersection")
    if not primary:
        return
    supported = ("support", "strong_support")
    positive = primary.get("label") in supported
    checks = {
        "R": sign_flip(primary.get("delta"), stored.get("R", {}).get("function")),
        "db": sign_flip(primary.get("delta"), stored.get("H", {}).get("db")),
        "leave_one_function": stored.get("H", {}).get("lofo_flip"),
    }
    primary["scope_checks"] = checks
    missing = primary.setdefault("na_reasons", {})
    for name, flip in checks.items():
        if flip is None:
            missing[f"scope_checks.{name}"] = "主效应或复核效应缺失"
    triggers = [name for name, flip in checks.items() if flip]
    primary["scope_triggers"] = triggers
    primary["conclusion"] = primary["label"]
    if positive and triggers:
        primary["conclusion"] = "依赖样本范围"
        primary["scope"] = "依赖样本范围"
        summary["primary_scope"] = "依赖样本范围"
    panel = cohorts.get("P", {}).get("function", {}).get("availability")
    if positive and panel:
        primary["baseline_only"] = panel["label"] not in supported
    else:
        primary["baseline_only"] = None
        missing["baseline_only"] = "H 主判定未获支持" if not positive else "本次未运行 P 可用性主比较"


def run_outputs(summary, frames, support, ranks, interactions, tag, results):
    results.mkdir(parents=True, exist_ok=True)
    write_parquet(results / tagged("32_policy_oof.parquet", tag), frames)
    write_csv(results / tagged("32_support.csv", tag), support, [
        "cohort", "setup", "g", "oracle", "n_attempts", "n_expandable", "expandable_rate",
        "n_ref_holds", "ref_holds_rate", "n_defined", "mut_defined_rate", "n_hits",
        "conditional_hit_rate", "conditional_hit_rate_raw", "hits_per_1000", "n_mutants", "n_databases",
        "na_reason"])
    write_csv(results / tagged("32_rank.csv", tag), ranks, [
        "cohort", "kind", "split", "fold", "g", "g2", "n_common", "spearman",
        "spearman_na_reason", "top1_train", "top1_test", "top1_agree", "top1_matches",
        "top1_comparisons", "top1_agreement_rate", "top1_na_reason"])
    write_csv(results / tagged("32_interaction.csv", tag), interactions, [
        "cohort", "split", "setup", "row_type", "fold", "ll_additive", "ll_interaction",
        "ll_difference", "relative_reduction", "ci_low", "ci_high", "valid_fraction",
        "n_opportunities", "n_clusters", "weight", "cell1_oracle", "cell1_g", "cell2_oracle",
        "cell2_g", "train_advantage_diff", "test_advantage_diff", "same_direction",
        "converged_additive", "converged_interaction", "single_class_additive",
        "single_class_interaction", "n_supported_cells", "n_single_class_folds",
        "n_nonconverged_folds", "nonconverged_folds", "label", "reasons", "na_reason"])
    common.atomic_write_json(results / tagged("32_summary.json", tag), clean(summary))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="Score fold-wise oracle policies and write the 3.2 tables")
    run.add_argument("--cohort", choices=("H", "R", "P", "all"), default="all")
    run.add_argument("--split", choices=("function", "db", "all"), default="all",
                     help="function is the primary split. all also refits by database and runs the strict review.")
    run.add_argument("--exclude-mutants", type=Path, default=None,
                     help="JSON list of mutant ids to drop before fitting. Output is still the main result unless --tag is set.")
    run.add_argument("--tag", default=None, help="Suffix output filenames so a sensitivity run does not overwrite them.")
    args = parser.parse_args(argv)
    if args.command != "run":
        return 2
    cohorts = ("H", "R", "P") if args.cohort == "all" else (args.cohort,)
    splits = ("function", "db", "strict") if args.split == "all" else (
        ("db", "strict") if args.split == "db" else ("function",))
    exclude = load_exclude(args.exclude_mutants) if args.exclude_mutants else []
    started = time.perf_counter()
    cfg = common.load_config()
    summary, frames, support, ranks, interactions = execute(
        cohorts, splits, exclude, cfg, common.BUILD / "tables", common.RESULTS)
    run_outputs(summary, frames, support, ranks, interactions, args.tag, common.RESULTS)
    primary = summary.get("primary") or {}
    if sys.platform == "linux":
        import resource
        print(f"run_elapsed_sec={time.perf_counter() - started:.3f} "
              f"peak_rss_kib={resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}")
    print(json.dumps(clean({
        "elapsed_sec": summary["elapsed_sec"],
        "cohort": primary.get("cohort"),
        "split": primary.get("split"),
        "comparison": primary.get("comparison"),
        "setup": primary.get("setup"),
        "delta": primary.get("delta"),
        "lo": primary.get("lo"),
        "hi": primary.get("hi"),
        "numerator": primary.get("numerator"),
        "denominator": primary.get("denominator"),
        "label": primary.get("label"),
        "reasons": primary.get("reasons"),
        "fold_diffs": primary.get("fold_diffs"),
        "n_clusters": primary.get("n_clusters"),
        "n_pos_clusters": primary.get("n_pos_clusters"),
        "n_neg_clusters": primary.get("n_neg_clusters"),
        "n_opportunities": primary.get("n_opportunities"),
        "upper_note": primary.get("upper_note"),
        "scope": primary.get("scope", ""),
        "na_reasons": primary.get("na_reasons", summary.get("primary_na_reason", {})),
    }), ensure_ascii=False, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
