"""Experiment 3.1: oracle complementarity on the archived hit matrix.

Reads frozen Phase 2 scores and the Phase 3 manifest. Does not execute SQLite
and does not call a model.

    python phase3/exp31.py run [--pool clean|unflagged|raw]
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import sys
from collections import Counter, defaultdict
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from phase3.common import (
    BASELINES,
    RESULTS,
    atomic_write_json,
    atomic_write_text,
    load_config,
    load_manifest,
    rng as make_rng,
    template,
    tie_key,
)

CARD_SCORES = ROOT / "phase2" / "results" / "card_mutants" / "scores.json"
REAL_SCORES = ROOT / "phase2" / "results" / "rescore" / "scores.json"
POOLS = ("clean", "unflagged", "raw")
COUNT_STRATEGIES = ("top", "greedy")
COST_STRATEGIES = ("cost_individual", "cost_marginal")

VERDICT_SUPPORT = "支持继续"
VERDICT_STRONG = "实用幅度有较强支持"
VERDICT_SHORT = "未达到实用幅度"
VERDICT_REVERSE = "未达到实用幅度（反向）"
VERDICT_INSUFFICIENT = "证据不足"
VERDICT_SCOPED = "依赖样本范围"


def cover_prob(n: int, h: int, k: int) -> Fraction:
    """P(a column is covered) = 1 - C(n-h, K) / C(n, K). h is used only here."""
    if k <= 0 or n <= 0 or h <= 0:
        return Fraction(0)
    if h > n:
        raise ValueError(f"column hit count h={h} exceeds pool size n={n}")
    if k > n:
        return Fraction(1)
    return 1 - Fraction(math.comb(n - h, k), math.comb(n, k))


def expected_hit_count(n: int, hit_counts, k: int) -> float:
    """Closed-form expected number of covered columns. n is the pool size."""
    total = sum((cover_prob(n, int(h), k) for h in hit_counts), Fraction(0))
    return float(total)


def canonical_cost(pairs) -> int:
    """Number of unique direction-normalized sub-template pairs."""
    return len({tuple(sorted(p)) for p in pairs})


def _prepare(records, require_cost: bool = False) -> list[dict]:
    out = []
    for rec in records:
        cost = rec.get("cost", None)
        if require_cost and (not isinstance(cost, int) or cost <= 0):
            raise ValueError(f"template cost must be a positive int, got {cost!r} for {rec.get('key')}")
        out.append({
            "key": rec["key"],
            "template_id": rec["template_id"],
            "hits": rec["hits"],
            "cost": cost,
            "tie": rec.get("tie") or tie_key(rec["template_id"]),
        })
    return out


def select_order(records, columns, strategy: str) -> list[dict]:
    """Full ranking. Top: individual coverage desc. Greedy: marginal desc, then individual.

    Ties break by tie_key(template_id) ascending, then key ascending.
    Hits outside ``columns`` are ignored, so a test fold cannot change this order.
    """
    if strategy not in COUNT_STRATEGIES:
        raise ValueError(f"unknown count strategy {strategy}")
    colset = set(columns)
    remaining = _prepare(records)
    if strategy == "top":
        return sorted(remaining, key=lambda r: (-len(r["hits"] & colset), r["tie"], r["key"]))
    chosen = []
    covered: set = set()
    while remaining:
        best_i = min(
            range(len(remaining)),
            key=lambda i: (
                -len((remaining[i]["hits"] & colset) - covered),
                -len(remaining[i]["hits"] & colset),
                remaining[i]["tie"],
                remaining[i]["key"],
            ),
        )
        best = remaining.pop(best_i)
        chosen.append(best)
        covered |= best["hits"] & colset
    return chosen


def select_cost(records, columns, strategy: str, budget: int) -> list[dict]:
    """Pack templates until no remaining template fits in the pair budget.

    cost_individual ranks by individual coverage / cost once.
    cost_marginal re-ranks by new coverage / cost after each pick.
    A later cheaper template is still taken when a higher-ranked one does not fit.
    """
    if strategy not in COST_STRATEGIES:
        raise ValueError(f"unknown cost strategy {strategy}")
    colset = set(columns)
    pool = _prepare(records, require_cost=True)
    chosen = []
    spent = 0
    covered: set = set()
    if strategy == "cost_individual":
        ranked = sorted(
            pool,
            key=lambda r: (-Fraction(len(r["hits"] & colset), r["cost"]), -len(r["hits"] & colset), r["tie"], r["key"]),
        )
        for rec in ranked:
            if spent + rec["cost"] <= budget:
                chosen.append(rec)
                spent += rec["cost"]
        return chosen
    while True:
        affordable = [r for r in pool if spent + r["cost"] <= budget]
        if not affordable:
            return chosen
        best = min(
            affordable,
            key=lambda r: (
                -Fraction(len((r["hits"] & colset) - covered), r["cost"]),
                -len(r["hits"] & colset),
                r["tie"],
                r["key"],
            ),
        )
        pool.remove(best)
        chosen.append(best)
        spent += best["cost"]
        covered |= best["hits"] & colset


def coverage(order, columns, k: int | None = None):
    """Return (numerator, denominator, rate). Denominator is len(columns)."""
    cols = list(columns)
    den = len(cols)
    take = order if k is None else order[:k]
    hit = set()
    for rec in take:
        hit |= rec["hits"]
    num = sum(1 for c in cols if c in hit)
    rate = (num / den) if den else float("nan")
    return num, den, rate


def strategy_delta(num_a, num_b, den) -> float:
    if den == 0:
        raise ZeroDivisionError("coverage denominator is 0")
    return (num_a - num_b) / den


def oof_covered(orders_by_fold, columns, fold_of, k: int | None = None) -> list:
    """Columns hit by the prefix (or full list) of the order for their own fold."""
    out = []
    for col in columns:
        order = orders_by_fold[fold_of[col]]
        take = order if k is None else order[:k]
        if any(col in rec["hits"] for rec in take):
            out.append(col)
    return out


def marginal_counts(orders_by_fold, columns, fold_of, k_max: int) -> list[int]:
    """New out-of-fold columns first covered at each position 1..k_max."""
    counts = [0] * k_max
    for col in columns:
        order = orders_by_fold[fold_of[col]]
        for pos, rec in enumerate(order[:k_max], 1):
            if col in rec["hits"]:
                counts[pos - 1] += 1
                break
    return counts


def exclusive_counts(orders_by_fold, columns, fold_of, k: int | None = None) -> Counter:
    """Columns hit by exactly one selected template, attributed to that key."""
    acc: Counter = Counter()
    seen: Counter = Counter()
    for col in columns:
        order = orders_by_fold[fold_of[col]]
        take = order if k is None else order[:k]
        hitters = [rec["key"] for rec in take if col in rec["hits"]]
        for key in {rec["key"] for rec in take}:
            seen[key] += 0
        if len(hitters) == 1:
            acc[hitters[0]] += 1
    for key in seen:
        acc.setdefault(key, 0)
    return acc


def paired_cluster_deltas(cluster_ids, covered_a, covered_b, draws) -> list[float]:
    """Cluster bootstrap of Coverage(A) - Coverage(B).

    Each draw resamples cluster ids with replacement. An object whose cluster is
    drawn w times has weight w. The same draw is applied to both strategies.
    """
    clusters = [int(c) for c in cluster_ids]
    a = [int(x) for x in covered_a]
    b = [int(x) for x in covered_b]
    if not (len(clusters) == len(a) == len(b)):
        raise ValueError("cluster ids and coverage flags differ in length")
    by: dict[int, list[int]] = defaultdict(list)
    for i, cid in enumerate(clusters):
        by[cid].append(i)
    out = []
    for draw in draws:
        weight = Counter(int(x) for x in draw)
        num_a = num_b = den = 0
        for cid, w in weight.items():
            for i in by.get(cid, ()):
                den += w
                num_a += w * a[i]
                num_b += w * b[i]
        out.append(float("nan") if den == 0 else (num_a / den - num_b / den))
    return out


def quantile_ci(values):
    """Return (low, high, valid_fraction) at the 2.5% and 97.5% quantiles."""
    import numpy as np

    arr = np.asarray(list(values), dtype=float)
    if len(arr) == 0:
        return None, None, 0.0
    mask = np.isfinite(arr)
    frac = float(mask.mean())
    if not mask.any():
        return None, None, frac
    good = arr[mask]
    try:
        lo, hi = np.quantile(good, [0.025, 0.975], method="linear")
    except TypeError:
        lo, hi = np.quantile(good, [0.025, 0.975], interpolation="linear")
    return float(lo), float(hi), frac


def judge(*, delta, lo, hi, positive_folds, computable_folds, diff_clusters,
          effective_clusters, valid_fraction, lofo_sign_flip, delta_min=0.03,
          need_positive_folds=4, min_clusters=10, min_diff_clusters=5,
          min_valid_fraction=0.95):
    """Map the primary contrast to the design's verdict vocabulary.

    A positive verdict also requires at least ``min_diff_clusters`` functions
    that contain an object hit by exactly one of the two strategies.
    """
    reasons = []
    support = (delta >= delta_min and lo > 0 and positive_folds >= need_positive_folds
               and computable_folds >= 4)
    if support and lo > delta_min:
        base = VERDICT_STRONG
    elif support:
        base = VERDICT_SUPPORT
    elif hi < delta_min:
        base = VERDICT_REVERSE if hi < 0 else VERDICT_SHORT
        if hi < 0:
            reasons.append("区间上界<0，反向")
    else:
        base = VERDICT_INSUFFICIENT
    hard = False
    if effective_clusters < min_clusters:
        reasons.append(f"有效簇 {effective_clusters} < {min_clusters}")
        hard = True
    if computable_folds < 4:
        reasons.append(f"可算折 {computable_folds} < 4")
        hard = True
    if valid_fraction < min_valid_fraction:
        reasons.append(f"有效 bootstrap 比例 {valid_fraction} < {min_valid_fraction}")
        hard = True
    if hard:
        base = VERDICT_INSUFFICIENT
    elif base in (VERDICT_SUPPORT, VERDICT_STRONG) and diff_clusters < min_diff_clusters:
        reasons.append(f"有胜负差异的函数簇 {diff_clusters} < {min_diff_clusters}，不能给稳定正结论")
        base = VERDICT_INSUFFICIENT
    verdict = base
    if lofo_sign_flip:
        reasons.append("剔除影响最大的单一函数并重新排序后方向反转")
        if base in (VERDICT_SUPPORT, VERDICT_STRONG):
            verdict = VERDICT_SCOPED
    return {"verdict": verdict, "base_verdict": base, "reasons": reasons}


def record_from(candidate: dict, hit_of: dict) -> dict:
    pairs = candidate["pairs"]
    return {
        "key": candidate["key"],
        "template_id": template(pairs),
        "hits": set(hit_of.get(candidate["key"], ())),
        "cost": canonical_cost(pairs),
    }


def representatives(candidates, hit_of):
    """One row per template. The representative is the lexicographically smallest key.

    Hit sets are that key's hits only. Groups whose keys disagree are returned
    separately and are not unioned.
    """
    groups = defaultdict(list)
    for cand in candidates:
        groups[template(cand["pairs"])].append(cand)
    reps = []
    diffs = []
    for tid, group in groups.items():
        ordered = sorted(group, key=lambda c: c["key"])
        rep = record_from(ordered[0], hit_of)
        reps.append(rep)
        if len(ordered) == 1:
            continue
        compared = []
        different = False
        for other in ordered[1:]:
            other_hits = set(hit_of.get(other["key"], ()))
            only_rep = sorted(rep["hits"] - other_hits)
            only_other = sorted(other_hits - rep["hits"])
            different = different or bool(only_rep or only_other)
            compared.append({
                "key": other["key"],
                "only_representative": only_rep,
                "only_other": only_other,
            })
        if different:
            diffs.append({
                "template_id": tid,
                "representative": rep["key"],
                "keys": [c["key"] for c in ordered],
                "compared_to_representative": compared,
            })
    stats = {
        "templates": len(groups),
        "multi_key_groups": sum(len(v) > 1 for v in groups.values()),
        "different_hit_groups": len(diffs),
    }
    return reps, diffs, stats


def build_pools(candidates, hit_of):
    clean_src = [c for c in candidates if not c.get("hardcoded_own")]
    clean, clean_diff, clean_stats = representatives(clean_src, hit_of)
    unflagged, unflagged_diff, unflagged_stats = representatives(candidates, hit_of)
    raw = [record_from(c, hit_of) for c in sorted(candidates, key=lambda c: c["key"])]
    pools = {"clean": clean, "unflagged": unflagged, "raw": raw}
    diffs = {"clean": clean_diff, "unflagged": unflagged_diff, "raw": []}
    stats = {"clean": clean_stats, "unflagged": unflagged_stats,
             "raw": {"templates": len(raw), "multi_key_groups": 0, "different_hit_groups": 0,
                     "keys": len(raw)}}
    return pools, diffs, stats


def _hit_counts(records, columns):
    return [sum(1 for rec in records if col in rec["hits"]) for col in columns]


def _simulate_random(records, columns, ks, n_orders: int):
    """Mean covered-count of n_orders permutations. Seed is fixed per call."""
    ordered = sorted(records, key=lambda r: r["key"])
    colset = set(columns)
    sets = [rec["hits"] & colset for rec in ordered]
    n = len(sets)
    if n == 0:
        return {k: 0.0 for k in ks}
    gen = make_rng("31", "H", "function", "random_orders")
    kset = set(ks)
    max_k = max(ks)
    sums = {k: 0.0 for k in ks}
    for _ in range(n_orders):
        perm = gen.permutation(n)
        covered: set = set()
        for i, idx in enumerate(perm, 1):
            covered |= sets[int(idx)]
            if i in kset:
                sums[i] += len(covered)
            if i >= max_k or i >= n:
                if i < max_k:
                    for k in ks:
                        if k > i:
                            sums[k] += len(covered)
                break
    return {k: sums[k] / n_orders for k in ks}


def _orders_for_folds(records, columns, fold_of, strategy: str):
    folds = sorted(set(fold_of.values()))
    return {f: select_order(records, [c for c in columns if fold_of[c] != f], strategy) for f in folds}


def _cost_orders_for_folds(records, columns, fold_of, strategy: str, budget: int):
    folds = sorted(set(fold_of.values()))
    return {f: select_cost(records, [c for c in columns if fold_of[c] != f], strategy, budget) for f in folds}


def _drop_orders(records, columns, fold_of, drop_n: int):
    """Re-select after removing the first ``drop_n`` of the training Top ranking."""
    folds = sorted(set(fold_of.values()))
    out = {}
    for f in folds:
        train = [c for c in columns if fold_of[c] != f]
        ranking = select_order(records, train, "top")
        dropped = {rec["key"] for rec in ranking[:drop_n]}
        kept = [rec for rec in records if rec["key"] not in dropped]
        out[f] = {s: select_order(kept, train, s) for s in COUNT_STRATEGIES}
    return out


def _flags(orders_by_fold, columns, fold_of, k):
    covered = set(oof_covered(orders_by_fold, columns, fold_of, k))
    return [1 if c in covered else 0 for c in columns]


def _fmt(value):
    if value is None:
        return ""
    if isinstance(value, float):
        return format(value, ".17g")
    return str(value)


def _cell(gset, tset, columns):
    both = len(gset & tset)
    greedy_only = len(gset - tset)
    top_only = len(tset - gset)
    neither = len(columns) - both - greedy_only - top_only
    return {"both": both, "greedy_only": greedy_only, "top_only": top_only, "neither": neither}


def _jaccard(gset, tset):
    empty = (0 if gset else 1) + (0 if tset else 1)
    if not gset and not tset:
        return None, empty
    return len(gset & tset) / len(gset | tset), empty


def _lofo_drop_only(functions, covered_g, covered_t):
    rows_in = list(zip(functions, covered_g, covered_t))
    n = len(rows_in)
    if n == 0:
        return []
    full_g = sum(g for _, g, _ in rows_in) / n
    full_t = sum(t for _, _, t in rows_in) / n
    full = full_g - full_t
    grouped = defaultdict(list)
    for fn, g, t in rows_in:
        grouped[fn].append((g, t))
    rows = []
    for fn in sorted(grouped):
        rest_n = n - len(grouped[fn])
        if rest_n == 0:
            continue
        gsum = sum(g for f, g, t in rows_in if f != fn)
        tsum = sum(t for f, g, t in rows_in if f != fn)
        delta = gsum / rest_n - tsum / rest_n
        rows.append({
            "function": fn,
            "n_removed": len(grouped[fn]),
            "delta": delta,
            "abs_change": abs(delta - full),
        })
    return rows


def _lofo_sensitivity(records, columns, fold_of, fn_of, covered, k, full_delta):
    """Refit Layer B after deleting each function's gap columns from all folds."""
    functions = [fn_of[c] for c in columns]
    counts = Counter(functions)
    drop_only = _lofo_drop_only(
        functions, [c in covered["greedy"] for c in columns], [c in covered["top"] for c in columns],
    )
    rows = []
    for fn in sorted(counts):
        remaining = [c for c in columns if fn_of[c] != fn]
        if not remaining:
            continue
        remaining_folds = {c: fold_of[c] for c in remaining}
        nums = {}
        for strategy in COUNT_STRATEGIES:
            orders = _orders_for_folds(records, remaining, remaining_folds, strategy)
            nums[strategy] = len(oof_covered(orders, remaining, remaining_folds, k))
        delta = strategy_delta(nums["greedy"], nums["top"], len(remaining))
        rows.append({
            "function": fn,
            "n_removed": counts[fn],
            "delta": delta,
            "abs_change": abs(delta - full_delta),
        })
    most = max(rows, key=lambda r: (r["abs_change"], r["n_removed"], r["function"]), default=None)
    return {
        "lofo_refit": True,
        "lofo_sign_flip": most is not None and full_delta * most["delta"] < 0,
        "lofo_zero": full_delta == 0 or (most is not None and most["delta"] == 0),
        "lofo_most_influential": most,
        "lofo": rows,
        "lofo_drop_only": drop_only,
    }


def _real_summary(rows, fixes):
    hit_ids = [r["target_id"] for r in rows if r["hit"]]
    commits = []
    missing = 0
    for tid in hit_ids:
        commit = fixes.get(tid)
        if commit:
            commits.append(commit)
        else:
            missing += 1
    fa_targets = sum(1 for r in rows if r["hit"] and r["false_alarms"])
    return {
        "n_hit": len(hit_ids),
        "n_targets": len(rows),
        "hit_ids": hit_ids,
        "n_fix_commits": len(set(commits)),
        "n_missing_fix": missing,
        "sum_false_alarms": sum(r["false_alarms"] for r in rows),
        "n_false_alarm_targets": fa_targets,
    }


def load_fix_commits(target_ids):
    """Read corpus/bugs/<id>/bug.yaml fix.git_fixed for the given dev targets only."""
    import yaml

    found = {}
    missing = []
    for tid in target_ids:
        path = ROOT / "corpus" / "bugs" / tid / "bug.yaml"
        if not path.is_file():
            missing.append(tid)
            found[tid] = None
            continue
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        commit = (doc.get("fix") or {}).get("git_fixed") if isinstance(doc, dict) else None
        if isinstance(commit, str) and commit:
            found[tid] = commit
        else:
            missing.append(tid)
            found[tid] = None
    return found, missing


def load_archived():
    """Load scores through the Phase 2 helpers named by the design."""
    from phase2.card_mutant_score import current_labels
    from phase2.rescore import catches

    card = json.loads(CARD_SCORES.read_text(encoding="utf-8"))
    real = json.loads(REAL_SCORES.read_text(encoding="utf-8"))
    return {
        "card": card,
        "labels": current_labels(),
        "real": real,
        "hit": catches(real),
        "hit_strict": catches(real, strict=True),
    }


def _baseline_misses(real, hit):
    ids = [t["id"] for t in real["targets"] if "results" in t]
    covered = set()
    for name in BASELINES:
        covered |= set(hit.get(name, ()))
    missed = sorted(set(ids) - covered)
    return ids, covered, missed


def _apply_real(order, k, target_ids, hit_map, false_alarms):
    chosen = [rec["key"] for rec in order[:k]]
    rows = []
    for tid in target_ids:
        catchers = [key for key in chosen if tid in hit_map.get(key, ())]
        fa = sum(false_alarms.get((key, tid), 0) for key in catchers)
        rows.append({"target_id": tid, "hit": int(bool(catchers)), "false_alarms": fa,
                     "n_train_removed": ""})
    return rows


def compute(data, pool_filter=None, write=True, out_dir: Path = RESULTS):
    cfg = load_config()
    manifest = load_manifest()
    ks = list(cfg["31"]["k"])
    primary_k = int(cfg["31"]["primary_k"])
    budget = int(cfg["31"]["cost_budget"])
    n_orders = int(cfg["31"]["random_orders"])
    n_boot = int(cfg["bootstrap"]["replicates"])
    n_folds = int(cfg["sampling"]["folds"])
    issues = []

    card = data["card"]
    labels = data["labels"]
    real = data["real"]
    mutants = card["mutants"]
    candidates = card["candidates"]
    mut_by_id = {m["id"]: m for m in mutants}
    if set(labels) != set(mut_by_id):
        raise ValueError("current_labels keys do not match card-mutant score ids")
    if len({c["key"] for c in candidates}) != len(candidates):
        raise ValueError("duplicate candidate keys in card-mutant scores")
    hit_of = defaultdict(set)
    for key, mid in card["caught"]:
        hit_of[key].add(mid)
    fn_of = {mid: m["function"] for mid, m in mut_by_id.items()}
    db_of = {mid: set(m.get("databases") or []) for mid, m in mut_by_id.items()}
    function_fold = manifest["assignments"]["function_fold"]
    gaps = sorted(mid for mid, lab in labels.items() if not lab)
    all_mutants = sorted(mut_by_id)
    for mid in all_mutants:
        if fn_of[mid] not in function_fold:
            raise ValueError(f"function {fn_of[mid]} has no function_fold assignment")
        fold = function_fold[fn_of[mid]]
        if fold not in range(n_folds):
            raise ValueError(f"function fold {fold} is outside 0..{n_folds - 1}")

    pools, diffs, pool_stats = build_pools(candidates, hit_of)
    if pool_filter is not None:
        if pool_filter not in pools:
            raise ValueError(f"unknown pool {pool_filter}")
        active = (pool_filter,)
    else:
        active = POOLS

    ids, covered_base, missed = _baseline_misses(real, data["hit"])
    fixes, missing_fix = load_fix_commits(missed)
    if missing_fix:
        issues.append("fix.git_fixed missing for: " + ", ".join(missing_fix))
    false_alarms = {}
    for target in real["targets"]:
        for key, row in target.get("results", {}).items():
            false_alarms[(key, target["id"])] = int(row.get("false_alarms") or 0)

    gap_functions = sorted({fn_of[mid] for mid in gaps})
    all_functions = sorted({fn_of[mid] for mid in all_mutants})
    boot_draws = {
        "gap": make_rng("31", "H", "function", "bootstrap").choice(
            len(gap_functions), size=(n_boot, len(gap_functions)), replace=True),
        "all": make_rng("31", "H", "function", "bootstrap_all").choice(
            len(all_functions), size=(n_boot, len(all_functions)), replace=True),
    }
    cluster_names = {"gap": gap_functions, "all": all_functions}
    universes = {"gap": gaps, "all": all_mutants}

    selection_rows = []
    coverage_rows = []
    overlap_rows = []
    real_rows = []
    real_report = {}
    stored = {}
    random_worst = 0.0

    def add_selection(pool, layer, universe, fold, strategy, order, train_columns, k_value, prefix):
        colset = set(train_columns)
        covered: set = set()
        meta = []
        limit = max(ks) if prefix else len(order)
        for pos, rec in enumerate(order, 1):
            if pos > limit:
                break
            individual = len(rec["hits"] & colset)
            marginal = len((rec["hits"] & colset) - covered)
            covered |= rec["hits"] & colset
            meta.append((pos, rec, individual, marginal))
        ks_here = ks if prefix else (k_value,)
        for k in ks_here:
            for pos, rec, individual, marginal in meta:
                if prefix and pos > k:
                    continue
                selection_rows.append([
                    pool, layer, universe, fold, strategy, k if prefix else k_value, pos, rec["key"],
                    rec["template_id"], individual, marginal, rec["cost"],
                ])

    for pool_name in active:
        records = pools[pool_name]
        stored[pool_name] = {}
        for universe, columns in universes.items():
            fold_of = {mid: function_fold[fn_of[mid]] for mid in columns}
            layer_orders = {}
            # Layer A: one order fit on the same columns it is scored on.
            layer_orders["A"] = {
                s: {"all": select_order(records, columns, s)} for s in COUNT_STRATEGIES
            }
            for s in COST_STRATEGIES:
                layer_orders["A"][s] = {"all": select_cost(records, columns, s, budget)}
            # Layer B: each test fold is ranked on the other folds only.
            layer_orders["B"] = {s: _orders_for_folds(records, columns, fold_of, s) for s in COUNT_STRATEGIES}
            for s in COST_STRATEGIES:
                layer_orders["B"][s] = _cost_orders_for_folds(records, columns, fold_of, s, budget)
            for s in COUNT_STRATEGIES:
                firsts = [layer_orders["B"][s][f][0]["key"] for f in range(n_folds) if layer_orders["B"][s][f]]
                _ = firsts
                if layer_orders["B"]["top"] and layer_orders["B"]["greedy"]:
                    for f in range(n_folds):
                        if layer_orders["B"]["top"][f][0]["key"] != layer_orders["B"]["greedy"][f][0]["key"]:
                            raise ValueError(f"K=1 Top and Greedy differ in {pool_name} {universe} fold {f}")
                if layer_orders["A"]["top"]["all"][0]["key"] != layer_orders["A"]["greedy"]["all"][0]["key"]:
                    raise ValueError(f"K=1 Top and Greedy differ in {pool_name} {universe} layer A")

            for layer in ("A", "B"):
                for strategy in COUNT_STRATEGIES:
                    for fold, order in layer_orders[layer][strategy].items():
                        if layer == "A":
                            train_columns = columns
                        else:
                            train_columns = [c for c in columns if fold_of[c] != fold]
                        add_selection(pool_name, layer, universe, fold, strategy, order, train_columns, None, True)
                for strategy in COST_STRATEGIES:
                    for fold, order in layer_orders[layer][strategy].items():
                        if layer == "A":
                            train_columns = columns
                        else:
                            train_columns = [c for c in columns if fold_of[c] != fold]
                        add_selection(pool_name, layer, universe, fold, strategy, order, train_columns, budget, False)

            hs = _hit_counts(records, columns)
            sim = _simulate_random(records, columns, ks, n_orders)
            ceiling_num = sum(1 for h in hs if h > 0)
            ceiling_den = len(columns)
            pack = {}
            for layer in ("A", "B"):
                fold_map = {mid: ("all" if layer == "A" else fold_of[mid]) for mid in columns}
                for k in ks:
                    closed = expected_hit_count(len(records), hs, k)
                    random_worst = max(random_worst, abs(closed - sim[k]))
                    for strategy, num in (
                        ("random", closed),
                        ("random_sim", sim[k]),
                        ("union_ceiling", ceiling_num),
                    ):
                        den = ceiling_den
                        coverage_rows.append([
                            pool_name, layer, universe, strategy, k, num, den,
                            (num / den) if den else "", "", "",
                        ])
                    nums = {}
                    sets = {}
                    for strategy in COUNT_STRATEGIES:
                        if layer == "A":
                            num, den, rate = coverage(layer_orders["A"][strategy]["all"], columns, k)
                            covered = [c for c in columns if c in set().union(
                                *(rec["hits"] for rec in layer_orders["A"][strategy]["all"][:k]))]
                        else:
                            covered = oof_covered(layer_orders["B"][strategy], columns, fold_of, k)
                            num, den = len(covered), len(columns)
                            rate = num / den if den else float("nan")
                        nums[strategy] = num
                        sets[strategy] = set(covered)
                        coverage_rows.append([
                            pool_name, layer, universe, strategy, k, num, den, rate, "", "",
                        ])
                    delta = strategy_delta(nums["greedy"], nums["top"], den)
                    ci_lo = ci_hi = ""
                    ci_pair = (None, None, None)
                    if layer == "B":
                        names = cluster_names[universe]
                        index = {name: i for i, name in enumerate(names)}
                        cluster_ids = [index[fn_of[c]] for c in columns]
                        flags_g = [1 if c in sets["greedy"] else 0 for c in columns]
                        flags_t = [1 if c in sets["top"] else 0 for c in columns]
                        deltas = paired_cluster_deltas(cluster_ids, flags_g, flags_t, boot_draws[universe])
                        lo, hi, frac = quantile_ci(deltas)
                        ci_pair = (lo, hi, frac)
                        ci_lo, ci_hi = lo, hi
                    coverage_rows.append([
                        pool_name, layer, universe, "greedy_minus_top", k,
                        nums["greedy"] - nums["top"], den, delta, ci_lo, ci_hi,
                    ])
                    cell = _cell(sets["greedy"], sets["top"], columns)
                    if sum(cell.values()) != len(columns):
                        raise ValueError("four-cell does not add up to the denominator")
                    jacc, empty_n = _jaccard(sets["greedy"], sets["top"])
                    for item, value in cell.items():
                        overlap_rows.append([
                            pool_name, layer, universe, "", k, "four_cell", "greedy_vs_top",
                            item, value, len(columns), 0,
                        ])
                    overlap_rows.append([
                        pool_name, layer, universe, "", k, "jaccard", "greedy_vs_top",
                        "covered_sets", "" if jacc is None else jacc, len(columns), int(jacc is None),
                    ])
                    overlap_rows.append([
                        pool_name, layer, universe, "", k, "empty_sets", "greedy_vs_top",
                        "count", empty_n, len(columns), 0,
                    ])
                    pack[(layer, k)] = {
                        "nums": nums, "den": den, "delta": delta, "sets": sets,
                        "cell": cell, "jaccard": jacc, "empty_sets": empty_n, "ci": ci_pair,
                    }
                for strategy in COST_STRATEGIES:
                    if layer == "A":
                        num, den, rate = coverage(layer_orders["A"][strategy]["all"], columns, None)
                    else:
                        covered = oof_covered(layer_orders["B"][strategy], columns, fold_of, None)
                        num, den, rate = len(covered), len(columns), (len(covered) / len(columns) if columns else float("nan"))
                    coverage_rows.append([
                        pool_name, layer, universe, strategy, budget, num, den, rate, "", "",
                    ])
                    pack[(layer, strategy)] = {"numerator": num, "denominator": den, "coverage": rate}

                for strategy in COUNT_STRATEGIES:
                    orders = ({"all": layer_orders["A"][strategy]["all"]} if layer == "A"
                              else layer_orders["B"][strategy])
                    fmap = {c: "all" for c in columns} if layer == "A" else fold_of
                    marg = marginal_counts(orders, columns, fmap, max(ks))
                    if sum(marg[:primary_k]) != pack[(layer, primary_k)]["nums"][strategy]:
                        raise ValueError(
                            f"marginal sum disagrees with coverage for {pool_name} {layer} {universe} {strategy}")
                    for pos, value in enumerate(marg, 1):
                        overlap_rows.append([
                            pool_name, layer, universe, "", pos, "marginal", strategy,
                            str(pos), value, len(columns), 0,
                        ])
                    for k in ks:
                        exc = exclusive_counts(orders, columns, fmap, k)
                        for key, value in sorted(exc.items()):
                            overlap_rows.append([
                                pool_name, layer, universe, "", k, "exclusive", strategy,
                                key, value, len(columns), 0,
                            ])

                for drop_n in (1, 3):
                    if layer == "A":
                        ranking = layer_orders["A"]["top"]["all"]
                        dropped = {rec["key"] for rec in ranking[:drop_n]}
                        kept = [rec for rec in records if rec["key"] not in dropped]
                        dropped_orders = {"all": {s: select_order(kept, columns, s) for s in COUNT_STRATEGIES}}
                        fmap = {c: "all" for c in columns}
                    else:
                        dropped_orders = _drop_orders(records, columns, fold_of, drop_n)
                        fmap = fold_of
                    drop_nums = {}
                    for strategy in COUNT_STRATEGIES:
                        covered = oof_covered(
                            {f: dropped_orders[f][strategy] for f in dropped_orders}, columns, fmap, primary_k)
                        drop_nums[strategy] = len(covered)
                        for k in ks:
                            covered_k = oof_covered(
                                {f: dropped_orders[f][strategy] for f in dropped_orders}, columns, fmap, k)
                            overlap_rows.append([
                                pool_name, layer, universe, "", k, f"drop{drop_n}", strategy,
                                "numerator", len(covered_k), len(columns), 0,
                            ])
                    drop_delta = strategy_delta(drop_nums["greedy"], drop_nums["top"], len(columns))
                    overlap_rows.append([
                        pool_name, layer, universe, "", primary_k, f"drop{drop_n}", "greedy_minus_top",
                        "delta", drop_delta, len(columns), 0,
                    ])
                    pack[(layer, f"drop{drop_n}")] = {
                        "numerator_greedy": drop_nums["greedy"],
                        "numerator_top": drop_nums["top"],
                        "denominator": len(columns),
                        "delta": drop_delta,
                    }

            stored[pool_name][universe] = {
                "orders": layer_orders, "fold_of": fold_of, "columns": columns, "pack": pack,
            }

        # Real dev targets: one order from all 152 gaps, applied unchanged.
        gap_columns = universes["gap"]
        real_orders = {s: select_order(records, gap_columns, s) for s in COUNT_STRATEGIES}
        for strategy, order in real_orders.items():
            for k in ks:
                for mode, hit_map in (("apply", data["hit"]), ("strict", data["hit_strict"])):
                    detail = _apply_real(order, k, missed, hit_map, false_alarms)
                    summary = _real_summary(detail, fixes)
                    real_report.setdefault(pool_name, {}).setdefault(strategy, {}).setdefault(mode, {})[str(k)] = summary
                    real_rows.append(_real_csv_row(
                        "summary", pool_name, strategy, k, mode, "", "", "", "", summary))
                    for row in detail:
                        real_rows.append(_real_csv_row(
                            "target", pool_name, strategy, k, mode, row["target_id"], row["hit"],
                            fixes.get(row["target_id"]) or "", row["false_alarms"], summary))
        for strategy in COUNT_STRATEGIES:
            by_k = {k: [] for k in ks}
            for tid in missed:
                train = [mid for mid in gap_columns if tid not in db_of[mid]]
                removed = len(gap_columns) - len(train)
                order = select_order(records, train, strategy)
                for k in ks:
                    chosen = [rec["key"] for rec in order[:k]]
                    catchers = [key for key in chosen if tid in data["hit"].get(key, ())]
                    fa = sum(false_alarms.get((key, tid), 0) for key in catchers)
                    by_k[k].append({"target_id": tid, "hit": int(bool(catchers)), "false_alarms": fa,
                                    "n_train_removed": removed})
            for k in ks:
                detail = by_k[k]
                summary = _real_summary(detail, fixes)
                real_report.setdefault(pool_name, {}).setdefault(strategy, {}).setdefault(
                    "sensitivity", {})[str(k)] = summary
                real_rows.append(_real_csv_row(
                    "summary", pool_name, strategy, k, "sensitivity", "", "", "", "", summary))
                for row in detail:
                    real_rows.append(_real_csv_row(
                        "target", pool_name, strategy, k, "sensitivity", row["target_id"], row["hit"],
                        fixes.get(row["target_id"]) or "", row["false_alarms"], summary,
                        n_train_removed=row["n_train_removed"]))

    # Sampling noise of 2,000 orders is about one column on the gap set and about
    # one column of standard error on the full mutant set. A formula bug moves
    # the expectation by much more than this.
    if random_worst > 15:
        raise ValueError(f"random simulation disagrees with the closed form by {random_worst}")

    real_rows.insert(0, _real_csv_row(
        "summary", "", "baselines", "", "union", "", len(covered_base), "", "",
        {"n_hit": len(covered_base), "n_targets": len(ids), "hit_ids": sorted(covered_base),
         "n_fix_commits": "", "n_missing_fix": "", "sum_false_alarms": "",
         "n_false_alarm_targets": ""}))

    primary = None
    if "clean" in stored and "gap" in stored["clean"]:
        primary = _primary_block(
            stored["clean"]["gap"], gaps, fn_of, function_fold, ks, primary_k, budget,
            cfg, n_boot, n_folds)
    summary = {
        "protocol": cfg["protocol"],
        "command": "python phase3/exp31.py run" + (f" --pool {pool_filter}" if pool_filter else ""),
        "pools_scored": list(active),
        "counts": {
            "candidates": len(candidates),
            "hardcoded_own": sum(bool(c.get("hardcoded_own")) for c in candidates),
            "caught_records": len(card["caught"]),
            "mutants": len(all_mutants),
            "gaps": len(gaps),
            "gap_functions": len(gap_functions),
            "fold_gaps": {
                str(f): sum(function_fold[fn_of[mid]] == f for mid in gaps) for f in range(n_folds)
            },
            "pool_stats": pool_stats,
        },
        "template_hit_differences": diffs,
        "random_closed_form_max_abs_diff": random_worst,
        "random_orders": n_orders,
        "random_seed": "rng('31','H','function','random_orders')",
        "bootstrap_seed": "rng('31','H','function','bootstrap')",
        "lofo_refit": primary is not None,
        "real_baseline": {
            "covered": len(covered_base),
            "targets": len(ids),
            "missed": len(missed),
            "missed_ids": missed,
            "fix_field": "corpus/bugs/<id>/bug.yaml fix.git_fixed",
        },
        "real": real_report,
        "contrasts": _contrast_table(stored, primary_k),
        "primary": primary,
        "issues": issues,
    }
    if write:
        _write_outputs(out_dir, candidates, hit_of, all_mutants, selection_rows, coverage_rows,
                       overlap_rows, real_rows, summary)
    return summary


def _real_csv_row(kind, pool, strategy, k, mode, target_id, hit, fix_commit, false_alarms, summary,
                  n_train_removed=""):
    return [
        kind, pool, strategy, k, mode, target_id, hit, fix_commit, false_alarms,
        summary.get("n_hit", ""), summary.get("n_targets", ""), summary.get("n_fix_commits", ""),
        summary.get("sum_false_alarms", ""), summary.get("n_false_alarm_targets", ""), n_train_removed,
    ]


def _fold_rows(pack_sets, columns, fold_of, k):
    rows = []
    positive = 0
    computable = 0
    for fold in sorted({fold_of[c] for c in columns}):
        cols = [c for c in columns if fold_of[c] == fold]
        if not cols:
            continue
        computable += 1
        g = sum(1 for c in cols if c in pack_sets["greedy"])
        t = sum(1 for c in cols if c in pack_sets["top"])
        diff = g - t
        if diff > 0:
            positive += 1
        rows.append({"fold": fold, "n": len(cols), "greedy": g, "top": t, "diff": diff})
    return rows, positive, computable


def _diff_clusters(columns, functions, gset, tset):
    g_only = defaultdict(int)
    t_only = defaultdict(int)
    for col, fn in zip(columns, functions):
        if col in gset and col not in tset:
            g_only[fn] += 1
        elif col in tset and col not in gset:
            t_only[fn] += 1
    names = set(g_only) | set(t_only)
    return {
        "diff_clusters": len(names),
        "positive_clusters": sum(1 for fn in names if g_only[fn]),
        "negative_clusters": sum(1 for fn in names if t_only[fn]),
    }


def _primary_block(gap_store, gaps, fn_of, function_fold, ks, primary_k, budget, cfg, n_boot, n_folds):
    pack = gap_store["pack"]
    point = pack[("B", primary_k)]
    lo, hi, frac = point["ci"]
    functions = [fn_of[c] for c in gap_store["columns"]]
    records = _any_records(gap_store)
    sensitivity = _lofo_sensitivity(
        records, gap_store["columns"], gap_store["fold_of"], fn_of, point["sets"], primary_k, point["delta"],
    )
    folds, positive, computable = _fold_rows(point["sets"], gap_store["columns"], gap_store["fold_of"], primary_k)
    clusters = _diff_clusters(gap_store["columns"], functions, point["sets"]["greedy"], point["sets"]["top"])
    judged = judge(
        delta=point["delta"], lo=lo, hi=hi, positive_folds=positive, computable_folds=computable,
        diff_clusters=clusters["diff_clusters"], effective_clusters=len({fn_of[c] for c in gaps}),
        valid_fraction=frac, lofo_sign_flip=sensitivity["lofo_sign_flip"], delta_min=cfg["delta"]["31_coverage"],
        need_positive_folds=cfg["stability"]["positive_folds"],
        min_clusters=cfg["stability"]["min_clusters"],
        min_diff_clusters=cfg["stability"]["min_class_clusters"],
        min_valid_fraction=cfg["bootstrap"]["minimum_valid_fraction"],
    )
    ceiling_hits = sum(1 for c in gap_store["columns"] if any(c in rec["hits"] for rec in records))
    # ceiling is already in coverage rows; recover it from pack via column hit, recomputed below by caller if needed
    orders = gap_store["orders"]["B"]
    marginal = {
        s: marginal_counts(orders[s], gap_store["columns"], gap_store["fold_of"], max(ks))
        for s in COUNT_STRATEGIES
    }
    exclusive = {
        s: dict(sorted(exclusive_counts(orders[s], gap_store["columns"], gap_store["fold_of"], primary_k).items()))
        for s in COUNT_STRATEGIES
    }
    return {
        "pool": "clean",
        "layer": "B",
        "universe": "gap",
        "k": primary_k,
        "delta": point["delta"],
        "numerator_greedy": point["nums"]["greedy"],
        "numerator_top": point["nums"]["top"],
        "denominator": point["den"],
        "coverage_greedy": point["nums"]["greedy"] / point["den"],
        "coverage_top": point["nums"]["top"] / point["den"],
        "ci_low": lo,
        "ci_high": hi,
        "bootstrap_replicates": n_boot,
        "bootstrap_valid_fraction": frac,
        "fold_diffs": folds,
        "positive_folds": positive,
        "computable_folds": computable,
        "verdict": judged["verdict"],
        "verdict_base": judged["base_verdict"],
        "verdict_reasons": judged["reasons"],
        "diff_clusters": clusters["diff_clusters"],
        "positive_clusters": clusters["positive_clusters"],
        "negative_clusters": clusters["negative_clusters"],
        "effective_clusters": len({fn_of[c] for c in gaps}),
        **sensitivity,
        "four_cell": point["cell"],
        "jaccard": point["jaccard"],
        "empty_set_count": point["empty_sets"],
        "marginal_greedy": marginal["greedy"],
        "marginal_top": marginal["top"],
        "exclusive_greedy": exclusive["greedy"],
        "exclusive_top": exclusive["top"],
        "drop1": pack[("B", "drop1")],
        "drop3": pack[("B", "drop3")],
        "cost_budget": budget,
        "cost_individual": pack[("B", "cost_individual")],
        "cost_marginal": pack[("B", "cost_marginal")],
        "greedy_advantage": point["delta"] > 0,
        "union_ceiling_numerator": ceiling_hits,
        "by_k": {
            str(k): {
                "numerator_greedy": pack[("B", k)]["nums"]["greedy"],
                "numerator_top": pack[("B", k)]["nums"]["top"],
                "delta": pack[("B", k)]["delta"],
                "ci_low": pack[("B", k)]["ci"][0],
                "ci_high": pack[("B", k)]["ci"][1],
                "four_cell": pack[("B", k)]["cell"],
            } for k in ks
        },
    }


def _any_records(gap_store):
    """Any candidate list is enough to test the ceiling; use the layer-A top order's pool via hits.

    The order contains every record exactly once, so membership over that list is the pool.
    """
    return gap_store["orders"]["A"]["top"]["all"]


def _contrast_table(stored, primary_k):
    out = {}
    for pool_name, universes in stored.items():
        out[pool_name] = {}
        for universe, blob in universes.items():
            row = {}
            for layer in ("A", "B"):
                point = blob["pack"][(layer, primary_k)]
                row[layer] = {
                    "numerator_greedy": point["nums"]["greedy"],
                    "numerator_top": point["nums"]["top"],
                    "denominator": point["den"],
                    "delta": point["delta"],
                    "ci_low": point["ci"][0],
                    "ci_high": point["ci"][1],
                }
            out[pool_name][universe] = row
    return out


def _write_outputs(out_dir, candidates, hit_of, mutant_ids, selection_rows, coverage_rows,
                   overlap_rows, real_rows, summary):
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_matrix(out_dir / "31_matrix.parquet", candidates, hit_of, mutant_ids)
    _write_csv(out_dir / "31_selection.csv", [
        "pool", "layer", "universe", "fold", "strategy", "k", "position", "key", "template_id",
        "train_individual", "train_marginal", "cost",
    ], selection_rows)
    _write_csv(out_dir / "31_coverage.csv", [
        "pool", "layer", "universe", "strategy", "k", "numerator", "denominator", "coverage",
        "ci_low", "ci_high",
    ], coverage_rows)
    _write_csv(out_dir / "31_overlap.csv", [
        "pool", "layer", "universe", "fold", "k", "kind", "strategy", "item", "value",
        "denominator", "na",
    ], overlap_rows)
    _write_csv(out_dir / "31_real.csv", [
        "record", "pool", "strategy", "k", "mode", "target_id", "hit", "fix_commit", "false_alarms",
        "n_hit", "n_targets", "n_fix_commits", "sum_false_alarms", "n_false_alarm_targets",
        "n_train_removed",
    ], real_rows)
    atomic_write_json(out_dir / "31_summary.json", summary)


def _write_csv(path: Path, header, rows):
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow([_fmt(v) for v in row])
    atomic_write_text(path, buf.getvalue())


def _write_matrix(path: Path, candidates, hit_of, mutant_ids):
    import duckdb

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / (path.name + ".tmp")
    if tmp.exists():
        tmp.unlink()
    rows = []
    for cand in sorted(candidates, key=lambda c: c["key"]):
        tid = template(cand["pairs"])
        hits = hit_of.get(cand["key"], ())
        for mid in mutant_ids:
            rows.append((cand["key"], tid, mid, 1 if mid in hits else 0))
    dest = tmp.resolve().as_posix().replace("'", "''")
    con = duckdb.connect()
    try:
        con.execute(
            "CREATE TABLE m (oracle_key VARCHAR, template_id VARCHAR, mutant_id VARCHAR, hit INTEGER)")
        con.executemany("INSERT INTO m VALUES (?,?,?,?)", rows)
        con.execute(
            f"COPY (SELECT oracle_key, template_id, mutant_id, hit FROM m "
            f"ORDER BY oracle_key, mutant_id) TO '{dest}' (FORMAT PARQUET)")
    finally:
        con.close()
    os.replace(tmp, path)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="Score archived hits and write the 3.1 tables")
    run.add_argument(
        "--pool", choices=POOLS,
        help="Score one pool. Default: clean, unflagged and raw. "
             "The primary verdict uses the clean pool, layer B.")
    args = parser.parse_args(argv)
    if args.command == "run":
        summary = compute(load_archived(), pool_filter=args.pool)
        primary = summary.get("primary") or {}
        print(json.dumps({
            "verdict": primary.get("verdict"),
            "delta": primary.get("delta"),
            "ci_low": primary.get("ci_low"),
            "ci_high": primary.get("ci_high"),
            "fold_diffs": primary.get("fold_diffs"),
            "real_baseline": summary.get("real_baseline"),
            "counts": summary.get("counts"),
            "issues": summary.get("issues"),
        }, ensure_ascii=False, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
