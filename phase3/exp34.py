"""Experiment 3.4. Analyse archived pair outcomes and replicate failure patterns.

Unprefixed proportions are raw. Macro proportions use equal mutant, database
and oracle weights with pair attribution. For macro_F2_given_miss the hierarchy
is rebuilt on misses. macro_joint_F2_given_miss conditions the defined sample.
"""
from __future__ import annotations

import argparse
import csv
import itertools
import json
import math
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Many small Newton systems. Avoid oversubscribing the host with BLAS workers.
if __name__ == "__main__":
    os.environ["OPENBLAS_NUM_THREADS"] = "1"

import numpy as np

from phase3 import common, stats

SCENE = ("g", "source", "projection", "null_check", "collate", "cast", "in",
         "between", "like", "subquery", "n_tables", "ast_bin", "db_tables",
         "db_index", "db_view", "db_collation")
FEATURES = {"scene": SCENE, "additive": SCENE + ("oracle",),
            "interaction": SCENE + ("oracle", "oracle_g")}
OUTCOMES = ("F1", "F2", "Hit")
FOLD_AXIS = {"function": "fn_fold", "db": "db_fold", "strict": "fn_fold"}


def ratio(n, d):
    return float(n / d) if d else None


def archive_gaps(gaps, folder):
    """Historical reference-valid pairs include MUT_UNKNOWN in n."""
    all_pc, query_pc = set(), set()
    for path in sorted(folder.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        for oracle, mid, tier, n, _, _ in data["base"]:
            if mid in gaps and oracle in common.BASELINES and tier in ("P", "C") and n:
                all_pc.add(mid)
                if not data["setup_flag"][mid]:
                    query_pc.add(mid)
    return all_pc, query_pc


def group_weights(mutant, database, mass):
    """Input has one row per active (mutant, db, oracle), with its attribution mass."""
    weights = np.zeros(len(mass))
    active = mass > 0
    if active.any():
        weights[active] = stats.hierarchical_weights(mutant[active], database[active]) / mass[active]
    return weights


def outcome_counts(mid, db, counts, masses):
    """One row per m,db,oracle. Columns in OUTCOMES order. Reweight within each subset."""
    raw = counts.sum(axis=0)
    result = dict(zip(OUTCOMES, map(int, raw)))
    result.update(defined=int(raw.sum()), misses=int(raw[:2].sum()), mutants=len(np.unique(mid)))
    for i, label in enumerate(OUTCOMES):
        result[label + "_mutants"] = len(np.unique(mid[counts[:, i] > 0]))
    macro = group_weights(mid, db, masses.sum(axis=1)) @ masses
    miss = group_weights(mid, db, masses[:, :2].sum(axis=1)) @ masses[:, :2]
    for prefix, vals, missed in (("", raw, raw[:2]), ("macro_", macro, miss)):
        for name, n in zip(OUTCOMES, vals):
            result[prefix + name + "_over_defined"] = ratio(n, vals.sum())
        result[prefix + "F2_given_miss"] = ratio(missed[1], missed.sum())
    result["macro_joint_F2_given_miss"] = ratio(macro[1], macro[:2].sum())
    return result


def describe(con, cohort):
    rows = []
    totals = {}
    con.execute("""
        create or replace temp table bins as
        select mutant_id,db_id,oracle,function,g,q.source,setup_flag,in_h,
               case when trace_ok then tier end reliable_tier, outcome, hit_kind,
               count(*)::bigint n, sum(attr_w) mass
        from sample join queries q using(db_id,q_idx) group by all
    """)
    measures = ", ".join(
        f"coalesce(sum({col}) filter(outcome='{y}'),0)::{dtype} {col}{i}"
        for col, dtype in (("n", "bigint"), ("mass", "double")) for i, y in enumerate(OUTCOMES))

    def report(layer, where, dimension, key="'all'"):
        data = con.execute(f"""
            select {key} as category, mutant_id,db_id,oracle,{measures},
                coalesce(sum(n) filter(hit_kind='one_side'),0)::bigint one_side,
                coalesce(sum(n) filter(hit_kind='both_differ'),0)::bigint both_differ
            from bins where {where} group by all order by category,mutant_id,db_id,oracle
        """).fetchnumpy()
        cats = data["category"]
        bounds = np.r_[0, np.flatnonzero(cats[1:] != cats[:-1]) + 1, len(cats)]
        for start, end in zip(bounds, bounds[1:]):
            sl = slice(start, end)
            if not len(cats) and key != "'all'":
                continue
            counts, masses = (np.column_stack([data[f"{col}{i}"][sl] for i in range(3)])
                              for col in ("n", "mass"))
            info = outcome_counts(data["mutant_id"][sl], data["db_id"][sl], counts, masses)
            for kind in ("one_side", "both_differ"):
                info[kind] = int(data[kind][sl].sum())
            rows.append(dict(cohort=cohort, layer=layer, dimension=dimension,
                             value=cats[start] if len(cats) else "all", **info))
            if key == "'all'":
                totals.setdefault(layer, {})[dimension] = info

    for layer, cond in (("query", "not setup_flag"), ("setup", "setup_flag"), ("all", "true")):
        report(layer, cond, "total")
        report(layer, cond + " and reliable_tier is null", "unreliable_trace")
        if layer != "all":
            for col in ("oracle", "g", "source", "function"):
                report(layer, cond, col, col)
            report(layer, cond + " and reliable_tier is not null", "tier", "reliable_tier")
        if cohort == "H":
            if layer == "query":
                report(layer, cond + " and mutant_id in (select mid from historical where query_pc)",
                       "gap_historical_query_pc")
            for label, clause in (
                ("gap_historical_pc", "mutant_id in (select mid from historical)"),
                ("gap_observed_pc", """mutant_id in (select mid from historical)
                    and mutant_id in (select distinct mutant_id from bins
                        where """ + cond + """ and reliable_tier in ('P','C'))"""),
                ("S_hit", "reliable_tier='S' and outcome='Hit'"),
                ("PC_miss", "reliable_tier in ('P','C') and outcome in ('F1','F2')"),
            ):
                report(layer, f"{cond} and {clause}", label)
        if cohort == "R":
            report(layer, cond + " and not in_h", "R_minus_H")
    con.execute("drop table bins")
    return rows, totals


def opportunity_codes(status, outcome):
    """0 is unavailable. 1 and 2 are misses, 3 is Hit."""
    return np.where(status == "defined", np.select([outcome == y for y in OUTCOMES],
                                                   [1, 2, 3], default=0), 0).astype(np.int8)


def cohort_filter(cohort):
    flag = "in_r" if cohort == "R" else "in_h"
    op = "<>" if cohort == "P" else "="
    return f"""{flag} and "group" {op} 'baseline'"""


def load_opportunities(con, cohort):
    oracles = common.BASELINES
    if cohort == "P":
        panel = common.load_manifest()["assignments"]["panel"]
        oracles = tuple(itertools.chain.from_iterable(panel.values()))
    # Pivot the preselected opportunity per oracle, keeping unavailable peers as zero.
    columns = ", ".join(f"coalesce(max(outcome) filter(oracle=?), '') o{i}, "
                        f"coalesce(max(status) filter(oracle=?), '') s{i}"
                        for i in range(len(oracles)))
    data = con.execute(f"""
        select mutant_id,db_id,q_idx,g,function,fn_fold,db_fold,{columns}
        from opp anti join excluded using(mutant_id)
        where {cohort_filter(cohort)} and not setup_flag
        group by all order by mutant_id,db_id,q_idx
    """, [o for o in oracles for _ in range(2)]).fetchnumpy()
    codes = {o: opportunity_codes(data.pop(f"s{i}"), data.pop(f"o{i}"))
             for i, o in enumerate(oracles)}
    for col in ("mutant_id", "db_id"):
        data[col] = np.unique(data[col], return_inverse=True)[1].ravel()
    return data, codes


def is_miss(a):
    return (a == 1) | (a == 2)


def paired_rates(a, b, mid, db):
    keep = is_miss(a) & is_miss(b)
    x, y = a[keep], b[keep]
    w = stats.hierarchical_weights(mid[keep], db[keep]) if len(x) else np.array([])
    both1 = int(np.sum((x == 1) & (y == 1)))
    both2 = int(np.sum((x == 2) & (y == 2)))
    defined = int(np.sum((a > 0) & (b > 0)))
    result = dict(both_defined=defined, common=len(x), mutants=len(np.unique(mid[keep])), both_F1=both1,
                  both_F2=both2, mixed=len(x) - both1 - both2,
                  F2_a=ratio(w @ (x == 2), w.sum()), F2_b=ratio(w @ (y == 2), w.sum()),
                  F2_diff=ratio(w @ (x - y), w.sum()), raw_diff=ratio((x - y).sum(), len(x)))
    for side, u, v in (("a", a, b), ("b", b, a)):
        for i in (1, 2):
            prefix = f"{side}_F{i}"
            valid = (u == i) & (v > 0)
            hits = int(np.sum(valid & (v == 3)))
            result[prefix + "_defined_peer"] = int(valid.sum())
            result[prefix + "_peer_hits"] = hits
            result[prefix + "_peer_hit_rate"] = ratio(hits, valid.sum())
            result[prefix + "_and_hit_over_defined"] = ratio(hits, defined)
    return result


def common_misses(data, codes):
    rows = [dict(oracle_a=a, oracle_b=b,
                 **paired_rates(codes[a], codes[b], data["mutant_id"], data["db_id"]))
            for a, b in itertools.combinations(codes, 2)]
    any_hits = {}
    values = np.stack(list(codes.values()))
    comparable = (values > 0).sum(axis=0) >= 2
    # A focal miss cannot itself be the hit.
    has_hit = (values == 3).any(axis=0)
    for name, a in codes.items():
        for i in (1, 2):
            valid = (a == i) & comparable
            n = int(np.sum(valid & has_hit))
            any_hits.setdefault(name, {})[f"F{i}"] = dict(hits=n, denominator=int(valid.sum()),
                                                           rate=ratio(n, valid.sum()))
    for i in (1, 2):
        valid = comparable & (values == i).any(axis=0)
        n = int(np.sum(valid & has_hit))
        any_hits.setdefault("any_oracle", {})[f"F{i}"] = dict(
            hits=n, denominator=int(valid.sum()), rate=ratio(n, valid.sum()),
            comparable=int(comparable.sum()), joint_rate=ratio(n, comparable.sum()))
    return rows, any_hits

def paired_gap(a, b, mid, db):
    """Mean of within-db differences, averaged across db then mutants."""
    joint = is_miss(a) & is_miss(b)
    if not joint.any():
        return None
    m = mid[joint]
    # Integer IDs, already sorted by mutant and database in load_opportunities.
    d = db[joint]
    starts = np.r_[0, np.flatnonzero((m[1:] != m[:-1]) | (d[1:] != d[:-1])) + 1]
    delta = np.add.reduceat((a[joint] - b[joint]).astype(float), starts) / np.diff(np.r_[starts, len(m)])
    mutants = m[starts]
    first = np.r_[0, np.flatnonzero(mutants[1:] != mutants[:-1]) + 1]
    return float(np.mean(np.add.reduceat(delta, first) / np.diff(np.r_[first, len(delta)])))


def select_cells(data, codes, train, cfg):
    cells = []
    for g in np.unique(data["g"][train]):
        idx = np.flatnonzero(train & (data["g"] == g))
        mid, db = data["mutant_id"][idx], data["db_id"][idx]
        values = {o: v[idx] for o, v in codes.items()}
        for oracle, a in values.items():
            miss = is_miss(a)
            nm, nd, nf = (len(np.unique(x[miss])) for x in (mid, db, data["function"][idx]))
            if (nm < cfg["min_train_mutants"] or nd < cfg["min_train_databases"]
                    or nf < cfg["min_train_functions"]):
                continue
            gaps = {o: gap for o, b in values.items() if o != oracle
                    and (gap := paired_gap(a, b, mid, db)) is not None}
            if gaps:
                diff = math.fsum(gaps.values()) / len(gaps)
                if abs(diff) >= cfg["min_abs_gap"]:
                    cells.append(dict(oracle=oracle, g=g, opponents=tuple(gaps), train_gap=diff,
                                      train_mutants=nm, train_databases=nd, train_functions=nf))
    return cells


def check_cell(data, codes, test, cell):
    idx = np.flatnonzero(test & (data["g"] == cell["g"]))
    a, mid, db = codes[cell["oracle"]][idx], data["mutant_id"][idx], data["db_id"][idx]
    diffs = [gap for o in cell["opponents"]
             if (gap := paired_gap(a, codes[o][idx], mid, db)) is not None]
    diff = ratio(math.fsum(diffs), len(diffs))
    return dict(**cell, test_gap=diff, same_direction=None if diff is None else cell["train_gap"] * diff > 0,
                test_opponents=len(diffs))


def replication(data, codes, split, cfg, removed=None):
    rows = []
    folds = data[FOLD_AXIS[split]]
    allowed = np.ones(len(folds), bool) if removed is None else data["function"] != removed
    for i in range(cfg["sampling"]["folds"]):
        selected = select_cells(data, codes, allowed & (folds != i), cfg["34"])
        for cell in selected:
            row = check_cell(data, codes, allowed & (folds == i), cell)
            row["opponents"] = json.dumps(row["opponents"])
            rows.append(dict(split=split, removed=removed or "", fold=i, **row))
    valid = [r for r in rows if r["test_gap"] is not None]
    same = sum(r["same_direction"] for r in valid)
    return rows, dict(selected=len(rows), verifiable=len(valid), same=same,
                      test_folds=len({r["fold"] for r in valid}), agreement=ratio(same, len(valid)))


def prepare_model(con):
    # Keep pair identities inside DuckDB. A block is one (mutant,db,oracle).
    # setup and outcome are shared across all query owners of each pair.
    # Hence sum(attr_w) is one per retained pair, including multi-owner pairs.
    con.execute("""
        create or replace temp view misses as
          select mutant_id,db_id,oracle,q_idx,pair_key,attr_w,function,fn_fold,db_fold,
                 (outcome='F2')::tinyint z
          from sample where not setup_flag and outcome in ('F1','F2');
        create or replace temp table blocks as
          select *, (row_number() over(order by mutant_id,db_id,oracle)-1)::int bid
          from (select mutant_id,db_id,oracle,function,fn_fold,db_fold,sum(attr_w) mass
                from misses group by all)
    """)
    # IDs only compress duplicate patterns. Vocabulary and unknowns are fold-local.
    expr = []
    for col in FEATURES["interaction"]:
        value = f'"{col}"'
        if col == "n_tables":
            value = "case when try_cast(n_tables as int)>=3 then '3+' else n_tables end"
        if col == "oracle_g":
            value = "oracle || ':' || g"
        expr.append(f"""coalesce(({value})::varchar,'missing') as "{col}" """)
    con.execute(f"""
        create or replace temp table patterns as
        select db_id,q_idx,{', '.join(expr)}
        from (select distinct db_id,q_idx,oracle from misses) join queries using(db_id,q_idx)
    """)
    names = ",".join(f'"{col}"' for col in FEATURES["interaction"])
    con.execute(f"""
        create or replace temp table pattern_ids as
        select *, (dense_rank() over(order by {names})-1)::int xid from patterns
    """)
    patterns = con.execute(f"select distinct xid,{names} from pattern_ids order by xid").fetchnumpy()
    blocks = con.execute("select * from blocks order by bid").fetchnumpy()
    rows = con.execute("""
        select bid,xid,z,sum(attr_w) mass,count(*)::int n
        from misses join blocks using(mutant_id,db_id,oracle)
        join (select db_id,q_idx,oracle,xid from pattern_ids) using(db_id,q_idx,oracle)
        group by all order by bid,xid,z
    """).fetchnumpy()
    return patterns, blocks, rows


def fit_fold(patterns, rows, w, test_ids, cfg):
    """Collapse training mass by pattern and class before constructing one-hot matrices."""
    xid, z = rows["xid"], rows["z"]
    mass = np.bincount(2 * xid + z, weights=w, minlength=2 * len(patterns["xid"])).reshape(-1, 2)
    ids, labels = np.nonzero(mass)
    predictions, fits = {}, {}
    for model, cols in FEATURES.items():
        # Aggregate integer level vectors before expanding to the dense one-hot design.
        train = {c: patterns[c][ids] for c in cols}
        values = {c: np.unique(v, return_inverse=True) for c, v in train.items()}
        encoded = np.column_stack([values[c][1].ravel() for c in cols])
        levels, _, counts = stats.aggregate(encoded, labels, mass[ids, labels])
        compact = {c: values[c][0][levels[:, i].astype(int)] for i, c in enumerate(cols)}
        design = stats.Design(categorical=cols).fit(compact)
        X = design.transform(compact)
        fit = stats.fit_logistic(X, None, counts, l2=cfg["l2"], max_steps=cfg["max_steps"],
                                 tol=cfg["tolerance"])
        fits[model] = dict(optimizer=fit.optimizer, converged=fit.converged, steps=fit.steps,
                           single_class=fit.single_class, grad_norm=fit.grad_norm)
        predictions[model] = fit.predict_proba(design.transform({c: patterns[c][test_ids] for c in cols}))
    return predictions, fits


def crossfit(patterns, blocks, rows, split, cfg, removed=None):
    folds = blocks[FOLD_AXIS[split]]
    allowed = np.ones(len(folds), bool) if removed is None else blocks["function"] != removed
    bid, xid = rows["bid"], rows["xid"]
    weights = np.zeros(len(folds))
    fit_info, records = {}, []
    pred = {k: np.full(len(xid), np.nan) for k in FEATURES}
    for fold in range(cfg["sampling"]["folds"]):
        train, test = allowed & (folds != fold), allowed & (folds == fold)
        if split == "strict":
            train &= blocks["db_fold"] != fold
            test &= blocks["db_fold"] == fold
        if not train.any() or not test.any():
            fit_info[fold] = {"skipped": "empty train" if not train.any() else "empty test"}
            continue
        scale = group_weights(blocks["mutant_id"], blocks["db_id"], blocks["mass"] * train)
        idx = np.flatnonzero(test[bid])
        test_ids, inv = np.unique(xid[idx], return_inverse=True)
        values, fit_info[fold] = fit_fold(patterns, rows, rows["mass"] * scale[bid],
                                          test_ids, cfg["logistic"])
        for name, p in values.items():
            pred[name][idx] = p[inv.ravel()]
        weights[test] = blocks["mass"][test]
        records.append(dict(fold=np.full(len(test_ids), fold, np.int32), xid=test_ids, **values))
    scale = group_weights(blocks["mutant_id"], blocks["db_id"], weights)
    return pred, scale, fit_info, records


def write_oof(con, path, cohort, split, scale, records):
    axis = FOLD_AXIS[split]
    empty = dict(fold=np.array([], np.int32), xid=np.array([], np.int32),
                 **{model: np.array([], float) for model in FEATURES})
    predictions = {k: np.concatenate([r[k] for r in records]) if records else v for k, v in empty.items()}
    con.register("predictions", predictions)
    con.register("scales", dict(bid=np.arange(len(scale), dtype=np.int32), factor=scale))
    con.execute(f"""
        copy (
            select '{cohort}' cohort, '{split}' as split, {axis} as fold,
                   mutant_id,db_id,q_idx,oracle,pair_key,function,z,attr_w,attr_w*factor as weight,
                   scene as p_scene, additive as p_additive, interaction as p_interaction
            from misses join (select mutant_id,db_id,oracle,bid from blocks) using(mutant_id,db_id,oracle)
            join scales using(bid)
            join (select db_id,q_idx,oracle,xid from pattern_ids) p using(db_id,q_idx,oracle)
            join predictions on predictions.xid=p.xid and predictions.fold={axis}
            where factor > 0
        ) to '{path.as_posix()}' (format parquet, compression zstd)
    """)
    con.unregister("predictions")
    con.unregister("scales")

def relative(before, after):
    return 1 - after / before if before > 0 else np.nan


def comparisons(losses):
    scene, additive, interaction = losses
    return dict(ll=dict(zip(FEATURES, losses)), primary=relative(additive, interaction),
                oracle_effect=relative(scene, additive), absolute=additive - interaction)


def compare_clusters(table, fold_metrics, cfg, cohort, split, fits):
    # Table columns: three weighted LL sums and two class masses per cluster.
    n, boot = len(table), cfg["bootstrap"]
    point = comparisons(table[:, :3].sum(axis=0) / table[:, 3:].sum() if n else [np.nan] * 3)
    draws = np.empty((boot["replicates"], 3))
    for i in range(len(draws)):
        rng = common.rng("34", cohort, split, i)
        draws[i] = np.bincount(rng.integers(n, size=n), minlength=n) @ table[:, :3] if n else np.nan
    result = {}
    for j, key in enumerate(("oracle_effect", "primary")):
        valid = draws[:, j] > 0
        tail = (1 - boot["level"]) / 2
        samples = 1 - draws[valid, j + 1] / draws[valid, j]
        lo, hi = np.quantile(samples, [tail, 1 - tail]) if valid.any() else (np.nan, np.nan)
        diffs = [v[key] for v in fold_metrics.values()]
        pos, neg = (int(np.count_nonzero(table[:, col])) for col in (4, 3))
        verdict = stats.verdict(point[key], lo, hi, cfg["delta"]["34_relative_ll"], diffs,
                                n, pos, neg, valid.mean(), cfg)
        models = tuple(FEATURES)[j:j + 2]
        converged = bool(n) and all(f[m]["converged"] for f in fits.values()
                                    if "skipped" not in f for m in models)
        if n and not converged:
            verdict = dict(label="insufficient", reasons=["证据不足，训练折单类或优化未收敛"])
        result[key] = dict(point=point[key], lo=lo, hi=hi, n_clusters=n, positive_clusters=pos,
                           negative_clusters=neg, valid_fraction=valid.mean(), converged=converged,
                           positive_folds=sum(int(x > 0) for x in diffs), verdict=verdict,
                           before=point["ll"][models[0]], after=point["ll"][models[1]],
                           absolute=point["ll"][models[0]] - point["ll"][models[1]])
    return result


def evaluate(model, split, cohort, cfg, output=None, removed=None):
    patterns, blocks, rows = model
    pred, scale, fits, records = crossfit(*model, split, cfg, removed)
    if output:
        con, path = output
        write_oof(con, path, cohort, split, scale, records)
    axis = FOLD_AXIS[split]
    bid = rows["bid"]
    ok = scale[bid] > 0
    b, z = bid[ok], rows["z"][ok]
    w = rows["mass"][ok] * scale[b]
    clip = cfg["logistic"]["probability_clip"]
    losses = []
    ancillary = {}
    for name, p in pred.items():
        p = np.clip(p[ok], clip, 1 - clip)
        losses.append(-np.where(z, np.log(p), np.log1p(-p)))
        if len(w) and removed is None and split != "strict":
            ancillary[name] = dict(ap=stats.average_precision(z, p, w), brier=stats.brier(z, p, w),
                                   calibration=stats.calibration_bins(z, p, w))
    loss = np.column_stack(losses)

    def score(weight):
        return comparisons(weight @ loss / weight.sum() if weight.sum() else [np.nan] * 3)

    overall = score(w)
    if split == "strict" or removed is not None:
        return dict(**overall, fits=fits, n=int(rows["n"][ok].sum()),
                    n_functions=len(np.unique(blocks["function"][scale > 0])))
    for before, after in (("scene", "additive"), ("additive", "interaction")):
        if ancillary:
            ancillary[after]["delta_ap"] = ancillary[after]["ap"] - ancillary[before]["ap"]
    fold_stats = {}
    for i in range(cfg["sampling"]["folds"]):
        test = blocks[axis] == i
        if not (test & (scale > 0)).any():
            continue
        sel = test[b]
        fold_w = group_weights(blocks["mutant_id"], blocks["db_id"],
                               blocks["mass"] * test)[b] * rows["mass"][ok]
        fold_stats[i] = dict(**score(fold_w), n=int(rows["n"][ok][sel].sum()),
                             positive_rate=ratio(fold_w @ z, fold_w.sum()))
    funcs, fn = np.unique(blocks["function"], return_inverse=True)
    fn = fn.ravel()[b]
    contribution = np.bincount(fn, weights=w * (loss[:, 1] - loss[:, 2]), minlength=len(funcs))
    largest = funcs[np.abs(contribution).argmax()] if len(w) else None
    clusters = fn if split == "function" else np.unique(blocks["db_id"], return_inverse=True)[1].ravel()[b]
    def totals(v):
        return np.bincount(clusters, weights=w * v, minlength=1).astype(float)

    table = np.column_stack([totals(v) for v in [*losses, 1 - z, z]])
    table = table[table[:, 3:].sum(axis=1) > 0]
    effect = compare_clusters(table, fold_stats, cfg, cohort, split, fits)
    sensitivity = dict(pair_equal=score(rows["mass"][ok]),
                       function_equal=score(w / np.bincount(fn, weights=w)[fn]))
    source = patterns["source"][rows["xid"][ok]]
    sensitivity["by_query_source"] = {s: score(w * (source == s)) for s in np.unique(source)}
    return dict(**effect, overall=overall, n=int(rows["n"][ok].sum()), weight=w.sum(),
                positive_rate=ratio(w @ z, w.sum()), folds=fold_stats, fits=fits,
                ancillary=ancillary, sensitivity=sensitivity, largest_function=largest,
                function_contributions=dict(zip(funcs, contribution)))


def reversed_direction(x, y):
    return bool(x * y < 0) if np.isfinite([x, y]).all() else None


def conclusions(result, cfg):
    main, oracle = result["primary"], result["oracle_effect"]
    stable = (oracle["converged"] and oracle["lo"] > 0
              and oracle["positive_folds"] >= cfg["stability"]["positive_folds"]
              and oracle["n_clusters"] >= cfg["stability"]["min_clusters"]
              and min(oracle["positive_clusters"], oracle["negative_clusters"]) >= cfg["stability"]["min_class_clusters"]
              and oracle["valid_fraction"] >= cfg["bootstrap"]["minimum_valid_fraction"])
    interaction = main["verdict"]["label"] in ("support", "strong_support")
    rep = result.get("replication")
    memory = (interaction and rep is not None and rep["test_folds"] >= 3 and rep["verifiable"] >= 5
              and rep["agreement"] >= .7)
    return dict(oracle_stable=bool(stable), interaction_stable=interaction, memory_candidate=memory)


def clean(value):
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, np.ndarray)):
        return [clean(v) for v in value]
    if isinstance(value, np.generic):
        return clean(value.item())
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def save_csv(path, rows, header):
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else header)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: "NA" if v is None else v for k, v in clean(row).items()})


def setup_views(con, excluded, tables):
    for name in ("units", "queries", "opp", "mutants"):
        path = tables / (name + ".parquet")
        if not path.exists():
            path = tables / name / "*.parquet"
        con.read_parquet(str(path)).create_view(name)
    con.execute("create temp table excluded as select unnest(?::varchar[]) mutant_id", [excluded])
    gaps = {x for x, in con.execute(
        "select mutant_id from mutants anti join excluded using(mutant_id) where gap").fetchall()}
    all_pc, query_pc = archive_gaps(gaps, common.REPO_ROOT / "builds/_divcov/db")
    con.execute("""create temp table historical as
        select mid, list_contains(?::varchar[],mid) query_pc
        from (select unnest(?::varchar[]) mid)""", [sorted(query_pc), sorted(all_pc)])
    return dict(gaps=len(gaps), including_setup=len(all_pc), historical_query_pc=len(query_pc),
                historical_ids=sorted(all_pc), historical_query_ids=sorted(query_pc))


def setup_sample(con, cohort):
    con.execute(f"""
        create or replace temp table sample as
        select mutant_id,db_id,q_idx,oracle,pair_key,attr_w,function,fn_fold,db_fold,
               outcome,hit_kind,setup_flag,in_h,trace_ok,tier
        from units anti join excluded using(mutant_id)
        where {cohort_filter(cohort)} and outcome in ('F1','F2','Hit')
    """)


def slice1_coverage(counts):
    """Both use new defined query rows. Only the legacy subset requires historical query P/C."""
    query = counts["query"]
    current = query["gap_historical_pc"]
    legacy = query["gap_historical_query_pc"]
    return dict(covered_defined=counts["all"]["gap_historical_pc"]["mutants"],
                query_only=current["mutants"], covered_query_defined=current["mutants"],
                query_only_counts={k: current[k] for k in OUTCOMES},
                historical_query_pc_defined=legacy["mutants"],
                historical_query_pc_counts={k: legacy[k] for k in OUTCOMES},
                observed_query_pc_defined=query["gap_observed_pc"]["mutants"])


def run_cohort(con, cohort, splits, cfg, stage, output_rows):
    counts, common_rows, reps = output_rows
    setup_sample(con, cohort)
    rows, totals = describe(con, cohort)
    counts.extend(rows)
    query, setup = (totals[k]["total"] for k in ("query", "setup"))
    share = ratio(setup["F2"], setup["F2"] + query["F2"])
    result = dict(counts=totals, setup_share_of_F2=share,
                  F2_mainly_setup=None if share is None else share > .5,
                  F1_dominant=query["F1"] > query["F2"] if query["misses"] else None)
    print(cohort, "query", {k: query[k] for k in OUTCOMES}, flush=True)
    data, codes = load_opportunities(con, cohort)
    pairs, result["any_peer_hit"] = common_misses(data, codes)
    common_rows.extend(dict(cohort=cohort, **pair) for pair in pairs)

    def replicate(split, removed=None):
        cells, metrics = replication(data, codes, split, cfg, removed)
        reps.extend(dict(cohort=cohort, **cell) for cell in cells)
        return metrics

    model = prepare_model(con)
    for split in splits:
        path = stage / f"oof_{cohort}_{split}.parquet"
        r = evaluate(model, split, cohort, cfg, (con, path))
        result[split] = r
        if split == "strict":
            print(cohort, split, clean({k: r[k] for k in ("ll", "primary", "n", "n_functions")}),
                  flush=True)
            continue
        r["replication"] = replicate(split)
        largest = r["largest_function"]
        if largest is not None:
            refit = evaluate(model, split, cohort, cfg, removed=largest)
            refit["reversed"] = reversed_direction(r["primary"]["point"], refit["primary"])
            r["without_largest"] = refit
            refit["replication"] = replicate(split, largest)
            before, after = r["replication"], refit["replication"]
            refit["replication_change"] = {
                k: after[k] - before[k] if None not in (before[k], after[k]) else None
                for k in before
            }
        r.update(conclusions(r, cfg))
        print(cohort, split, clean(r["primary"]), flush=True)
    return result


def scope(summary):
    h = summary.get("H", {})
    if "function" not in h:
        return
    main = h["function"]
    effect = main["primary"]["point"]
    flips = {"without_largest": main.get("without_largest", {}).get("reversed")}
    for key, other in (("db", h.get("db")), ("R", summary.get("R", {}).get("function")),
                       ("P", summary.get("P", {}).get("function"))):
        flips[key] = reversed_direction(effect, other["primary"]["point"]) if other else None
    scoped = any(flips[k] for k in ("without_largest", "db", "R"))
    panel = summary.get("P", {}).get("function")

    def baseline_only(key):
        return not panel[key] if main[key] and panel is not None else None

    summary.update(direction_reversals=flips, sample_dependent=scoped,
                   baseline_only=baseline_only("interaction_stable"),
                   oracle_baseline_only=baseline_only("oracle_stable"),
                   conclusion="依赖样本范围" if scoped else main["primary"]["verdict"]["label"],
                   memory_candidate=main["memory_candidate"] and not scoped)


def run(cohorts, splits, excluded, tag):
    import duckdb

    start = time.monotonic()
    cfg = common.load_config()
    out = common.RESULTS
    suffix = "_" + tag if tag else ""
    output_rows = ([], [], [])
    summary = dict(tag=tag, excluded=excluded, features=FEATURES, config=cfg)
    with tempfile.TemporaryDirectory() as temp, duckdb.connect() as con:
        stage = Path(temp)
        con.execute("set threads=3; set memory_limit='1800MB'; set preserve_insertion_order=false")
        con.execute(f"set temp_directory='{stage.as_posix()}/spill'")
        summary["slice1"] = setup_views(con, excluded, common.BUILD / "tables")
        for cohort in cohorts:
            summary[cohort] = run_cohort(con, cohort, splits, cfg, stage, output_rows)
        if "H" in summary:
            summary["slice1"].update(slice1_coverage(summary["H"]["counts"]))
        scope(summary)
        con.execute(f"""copy (from read_parquet('{stage.as_posix()}/oof_*.parquet'))
            to '{(stage / '34_f2_oof.parquet').as_posix()}' (format parquet, compression zstd)""")
        save_csv(stage / "34_outcome_counts.csv", output_rows[0], [])
        save_csv(stage / "34_common_misses.csv", output_rows[1],
                 ["cohort", "oracle_a", "oracle_b", *paired_rates(*[np.array([], int)] * 4)])
        save_csv(stage / "34_replication.csv", output_rows[2],
                 ["cohort", "split", "removed", "fold", "oracle", "g", "opponents", "train_gap", "train_mutants",
                  "train_databases", "train_functions", "test_gap", "same_direction", "test_opponents"])
        for path in stage.glob("34_*"):
            dest = out / (path.stem + suffix + path.suffix)
            shutil.copyfile(path, dest)
    summary["seconds"] = time.monotonic() - start
    common.atomic_write_json(out / f"34_summary{suffix}.json", clean(summary))
    print("slice1", {k: v for k, v in summary["slice1"].items() if isinstance(v, int)},
          "seconds", summary["seconds"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    cmd = parser.add_subparsers(required=True).add_parser("run", help="Run on existing analysis tables")
    cmd.add_argument("--cohort", choices=list("HRP"), help="Default: all cohorts")
    cmd.add_argument("--split", choices=list(FOLD_AXIS), help="Default: both axes and strict review")
    cmd.add_argument("--exclude-mutants", type=Path, help="JSON array of mutant IDs")
    cmd.add_argument("--tag", help="Append _TAG to all five output filenames")
    args = parser.parse_args(argv)
    if args.tag is not None and not re.fullmatch(r"[\w.-]+", args.tag):
        parser.error("invalid --tag")
    excluded = []
    if args.exclude_mutants:
        excluded = json.loads(args.exclude_mutants.read_text(encoding="utf-8-sig"))
        if not isinstance(excluded, list) or not all(isinstance(x, str) for x in excluded):
            parser.error("--exclude-mutants requires a JSON array of strings")
    run(args.cohort or "HRP", [args.split] if args.split else list(FOLD_AXIS), excluded, args.tag)


if __name__ == "__main__":
    main()
