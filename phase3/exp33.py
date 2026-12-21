"""Phase 3.3. Cross-fitted incremental information of divergence on frozen units."""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

if __name__ == "__main__":
    # Default: one BLAS thread (small Newton systems). Full-size runs may set OPENBLAS_NUM_THREADS;
    # the value used is recorded in the summary (thread count only changes floating-point summation order).
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    os.environ.setdefault("MKL_NUM_THREADS", os.environ["OPENBLAS_NUM_THREADS"])
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np

from phase3 import common, stats

TIERS = ("N", "S", "C", "P")
SCENE = ("g", "q_source", "projection", "parse_ok", "null_check", "collate", "cast",
         "in", "between", "like", "subquery", "n_tables", "ast_bin", "db_tables",
         "db_index", "db_view", "db_collation")
HISTORY = ("p_o", "log_n_o", "p_og", "log_n_og", "p_os", "log_n_os")
BLIND = ("blind_jaccard", "blind_l1", "blind_one_side")
MODELS = ("A", "B", "C", "Reach", "Asym", "D")
AXES = {"function": "fn_fold", "db": "db_fold"}
COHORTS = {
    "H": """u.in_h and u."group"='baseline'""",
    "R": """u.in_r and u."group"='baseline'""",
    "P": """u.in_h and u."group"<>'baseline' and not u.cont_logic""",
}
NA = float("nan")


def clean(value):
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items()}
    if isinstance(value, (tuple, list, np.ndarray)):
        return [clean(v) for v in value]
    if isinstance(value, np.generic):
        return clean(value.item())
    if isinstance(value, float) and not np.isfinite(value):
        return None
    return value


def ratio(num, den):
    return float(num / den) if den else NA


def select(data, mask):
    return {k: v[mask] for k, v in data.items()}


def pack(*columns):
    """Injective mixed-radix codes for small nonnegative integer dimensions."""
    key = columns[0].astype(np.int64)
    for col in columns[1:]:
        key *= int(col.max(initial=0)) + 1
        key += col
    return key


def groups(*columns):
    _, first, inverse = np.unique(pack(*columns), return_index=True, return_inverse=True)
    return first, inverse.ravel().astype(np.int32)


def weights(d):
    """One vote per mutant. Input is ordered by mutant, db, oracle, pair, q."""
    n = len(d["y"])
    if not n:
        return np.empty(0)
    boundary = np.zeros(n - 1, bool)
    starts = []
    for name in ("mutant", "db", "oracle", "pair_key"):
        x = d[name]
        boundary |= x[1:] != x[:-1]
        starts.append(np.r_[0, np.flatnonzero(boundary) + 1])
    mass = np.ones(len(starts[0]))
    for parent, child in zip(starts, starts[1:]):
        counts = np.diff(np.r_[np.searchsorted(child, parent), len(child)])
        mass = np.repeat(mass / counts, counts)
    attr = d["attr_w"]
    return attr * np.repeat(mass / np.add.reduceat(attr, starts[-1]), np.diff(np.r_[starts[-1], n]))


def history_cells(d):
    """Sufficient counts at the finest history cell, before any fold is selected."""
    fields = ("mutant", "db", "oracle", "g", "q_source")
    first, idx = groups(*(d[k] for k in fields))
    h = {k: d[k][first] for k in (*fields, "fn_fold", "db_fold")}
    h["hits"] = np.bincount(idx, d["attr_w"] * d["y"])
    h["total"] = np.bincount(idx, d["attr_w"])
    return h


def rates(h, cell):
    """Within each cell average pairs per database, databases per mutant."""
    first, idx = groups(cell, h["mutant"], h["db"])
    means = np.bincount(idx, h["hits"]) / np.bincount(idx, h["total"])
    cells = cell[first]
    m, mid = groups(cells, h["mutant"][first])
    by_mutant = np.bincount(mid, means) / np.bincount(mid)
    db, _ = groups(cells, h["db"][first])
    size = int(cell.max()) + 1
    return (np.bincount(cells[m], by_mutant, minlength=size),
            np.bincount(cells[m], minlength=size), np.bincount(cells[db], minlength=size))


def cross_history(h, rows, axis, outer, cfg, strict=False):
    """Use only training history, excluding each training row's own inner fold."""
    out = {k: np.zeros(len(rows["oracle"])) for k in (*HISTORY, "missing")}
    other = "db_fold" if strict else axis
    allowed = (h[axis] != outer) & (h[other] != outer)
    starts, _ = groups(rows[axis], rows[other])
    for j, k in zip(rows[axis][starts], rows[other][starts]):
        dest = (rows[axis] == j) & (rows[other] == k)
        use = allowed & (h[axis] != j) & (h[other] != k)
        if not use.any():
            for name in HISTORY[::2]:
                out[name][dest] = 0.5
            out["missing"][dest] = 1
            continue
        train = select(h, use)
        s, n, _ = rates(train, np.zeros(use.sum(), dtype=int))
        pool = s[0] / n[0]
        oracle = train["oracle"]
        target = rows["oracle"][dest]
        s, n, _ = rates(train, oracle)
        size = int(max(target.max(), oracle.max())) + 1
        prior = np.full(size, pool)
        prior[:len(n)] = np.where(n > 0, (s + 0.5) / (n + 1), pool)
        p = prior[target]
        out["p_o"][dest] = p
        out["log_n_o"][dest] = np.log1p(np.pad(n, (0, size - len(n)))[target])
        for field, suffix in (("g", "og"), ("q_source", "os")):
            stride = int(max(train[field].max(), rows[field].max())) + 1
            s, n, db = rates(train, oracle.astype(int) * stride + train[field])
            code = target.astype(int) * stride + rows[field][dest]
            lookup = np.minimum(code, len(n) - 1)
            count = np.where(code < len(n), n[lookup], 0)
            supported = (count >= cfg["min_mutants"]) & (db[lookup] >= cfg["min_databases"])
            smooth = (s[lookup] + cfg["prior_mass"] * p) / (count + cfg["prior_mass"])
            out["p_" + suffix][dest] = np.where(supported, smooth, p)
            out["log_n_" + suffix][dest] = np.log1p(count)
    return out


def exchangeable(d):
    _, code = groups(d["mutant"], d["db"], d["oracle"], d["r"])
    low = np.full(code.max(initial=-1) + 1, len(TIERS), dtype=int)
    high = np.zeros_like(low)
    np.minimum.at(low, code, d["tier"])
    np.maximum.at(high, code, d["tier"])
    return code, (low != high)[code]


def shuffle_tier(tier, group, train, test, rng):
    """Independent random permutations within partition and (m,db,o,r)."""
    result = tier.copy()
    for mask in (train, test):
        ids = np.flatnonzero(mask)
        order = np.argsort(group[ids], kind="stable")
        shuffled = rng.permutation(ids)
        result[ids[order]] = tier[shuffled[np.argsort(group[shuffled], kind="stable")]]
    return result


def compress(d, axis, blind=False, strict=False):
    # A representative carries only scenario, oracle and fold information.
    # Blind summaries are constant for each (db,pair).
    fields = ["oracle", "scene", axis]
    if strict:
        fields.append("db_fold")
    if blind:
        fields.extend(("db", "pair_key"))
    first, index = groups(*(d[k] for k in fields))
    names = ("oracle", *SCENE, "fn_fold", "db_fold")
    if blind:
        names += (*BLIND, "blind_empty")
    return {k: d[k][first] for k in names}, index


def prepare(rows, freq, interaction=False, blind=False):
    """Learn levels and unweighted scaling from training rows with multiplicities."""
    train = freq > 0
    cats = ["oracle", *SCENE, "missing"]
    if interaction:
        rows["interaction"] = pack(rows["oracle"], rows["g"])
        cats.append("interaction")
    if blind:
        cats.append("blind_empty")
    cont = HISTORY + (BLIND if blind else ())
    design = stats.Design(cats, cont).fit(select(rows, train))
    # Restore pre-compression means/SDs. No test-fold frequencies enter here.
    for name in cont:
        x = rows[name][train]
        mean = np.average(x, weights=freq[train])
        design.means[name] = mean
        design.stds[name] = (np.sqrt(np.average((x - mean)**2, weights=freq[train]))
                             if np.ptp(x) else 0.)
    X = design.transform(rows)
    a = len(design.vocab["oracle"])
    b = a + sum(len(design.vocab[k]) for k in SCENE)
    base = {"A": X[:, :a], "B": X[:, :b], "C": X}
    if blind:
        start = X.shape[1] - len(cont)
        base["Blind"] = X
        base["C"] = np.column_stack((X[:, :start - len(design.vocab["blind_empty"])],
                                     X[:, start:start + len(HISTORY)]))
    return base


def fit_model(base, index, train, test, y, w, cfg, extra=None):
    """Reduce by base cell and extra category before building the dense design."""
    if extra is None:
        code, stride = index, 1
    else:
        stride = int(extra.max()) + 1
        code = index * stride + extra
    size = len(base) * stride
    wt = w[train]
    pos = np.bincount(code[train], wt * y[train], minlength=size)
    neg = np.bincount(code[train], wt * (1 - y[train]), minlength=size)
    used = np.flatnonzero(pos + neg)
    lookup = np.zeros(size)
    cells = np.union1d(used, np.unique(code[test]))
    X = base[cells // stride]
    if extra is not None:
        design = stats.Design(["extra"]).fit({"extra": used % stride})
        X = np.column_stack((X, design.transform({"extra": cells % stride})))
    # Fold-specific histories or constant columns can collapse further cells.
    # Fold labels are training counts only, even for cells shared with test.
    idx = np.searchsorted(cells, used)
    # Exact byte keys avoid sorting many wide one-hot columns twice (one copy
    # per class). Only training cells enter the dictionary and aggregation.
    train_x = np.ascontiguousarray(X[idx])
    keys = train_x.view(np.dtype((np.void, train_x.strides[0]))).ravel()
    _, first, ids = np.unique(keys, return_index=True, return_inverse=True)
    counts = np.r_[pos[used], neg[used]]
    nz = np.flatnonzero(counts)
    codes = np.tile(ids.ravel(), 2)[nz, None]
    unique, _, summed = stats.aggregate(codes, nz < len(used), counts[nz])
    reduced = train_x[first[unique[:, 0].astype(int)]]
    del train_x, keys
    fit = stats.fit_logistic(reduced, None, summed, l2=cfg["l2"],
                             max_steps=cfg["max_steps"], tol=cfg["tolerance"])
    lookup[cells] = fit.predict_proba(X)
    return lookup[code[test]], dict(converged=fit.converged, steps=fit.steps,
                                    single_class=fit.single_class, optimizer=fit.optimizer,
                                    grad_norm=fit.grad_norm)


def predict(d, w, split, models, cfg, *, interaction=False, strict=False, permutations=0,
            cohort="H", only_fold=None, historical=None):
    axis = AXES[split]
    h = history_cells(d) if historical is None else historical
    rows, index = compress(d, axis, "Blind" in models, strict)
    y, fold = d["y"], d[axis]
    preds = {m: np.full(len(y), NA) for m in models}
    fits = {m: {} for m in models}
    if permutations:
        group, valid = exchangeable(d)
        assert valid.all()
        generators = [common.rng("33", cohort, split, "neg", k) for k in range(permutations)]
    perm_loss = np.zeros(permutations)
    perm_fits = [{} for _ in range(permutations)]
    for i in sorted(np.unique(fold).tolist()):
        if only_fold is not None and i != only_fold:
            continue
        test, train = fold == i, fold != i
        if strict:
            test &= d["db_fold"] == i
            train &= d["db_fold"] != i
        if not test.any() or not train.any():
            continue
        rows.update(cross_history(h, rows, axis, i, cfg["32"], strict))
        freq = np.bincount(index[train], minlength=len(rows["oracle"]))
        base = prepare(rows, freq, interaction, "Blind" in models)
        extras = {"D": d["tier"], "Reach": d["r"], "Asym": d["a"]}
        for model in models:
            X = base.get(model, base["C"])
            if model == "Asym":
                # Two additive binary indicators, with separate unknown levels.
                reach = stats.Design(["r"]).fit({"r": d["r"][train]})
                binary = reach.transform({"r": np.array([0, 1])})
                X = np.column_stack((np.repeat(X, 2, axis=0), np.tile(binary, (len(X), 1))))
            ix = index * 2 + d["r"] if model == "Asym" else index
            preds[model][test], fits[model][str(i)] = fit_model(
                X, ix, train, test, y, w, cfg["logistic"], extras.get(model))
            del X
        for k in range(permutations):
            tier = shuffle_tier(d["tier"], group, train, test, generators[k])
            p, perm_fits[k][str(i)] = fit_model(base["C"], index, train, test, y, w,
                                                 cfg["logistic"], tier)
            perm_loss[k] += stats.log_loss(y[test], p, w[test]) * w[test].sum()
        del base
    return preds, fits, perm_loss, perm_fits


def intervals(totals, cfg, seed):
    """Paired bootstrap for every model using the same whole-cluster draws."""
    n = len(totals)
    reps = cfg["replicates"]
    rng = common.rng("33", *seed)
    draws = np.empty((reps, totals.shape[1]))
    for start in range(0, reps, 100):
        batch = draws[start:start + 100]
        ids = rng.integers(n, size=(len(batch), n))
        batch[:] = totals[ids].sum(axis=1)
    return draws


def comparison(before, after, w, resampled, cfg):
    delta = resampled[:, before] - resampled[:, after]
    with np.errstate(divide="ignore", invalid="ignore"):
        rel = delta / resampled[:, before]
        absolute = delta / resampled[:, w]
    tail = (1 - cfg["bootstrap"]["level"]) / 2

    def bounds(a):
        valid = np.isfinite(a)
        return np.quantile(a[valid], [tail, 1 - tail]) if valid.any() else (NA, NA)

    lo, hi = bounds(rel)
    alo, ahi = bounds(absolute)
    return dict(lo=lo, hi=hi, abs_lo=alo, abs_hi=ahi, valid_fraction=np.isfinite(rel).mean())


def metrics(y, p, w):
    return dict(ll=stats.log_loss(y, p, w), ap=stats.average_precision(y, p, w),
                brier=stats.brier(y, p, w), positive_rate=np.average(y, weights=w),
                calibration=stats.calibration_bins(y, p, w))


def converged(fits):
    """Check optimizations only. A smoothed constant needs no optimizer."""
    return bool(fits) and all(f["single_class"] or f["converged"] for f in fits.values())


def summarize(d, w, preds, fits, cohort, split, subset, cfg):
    fold, cluster = d[AXES[split]], d[split]
    y = d["y"]
    keys = dict(cohort=cohort, split=split, subset=subset)
    models = list(preds)
    valid = np.isfinite(preds[models[0]])
    # All models share training labels and weights. Count each fold once.
    single_class = [i for i, fit in fits[models[0]].items() if fit["single_class"]]
    base = dict(**keys, rows=len(y), positives=y.sum(), functions=len(np.unique(d["function"])),
                scored_functions=len(np.unique(d["function"][valid])),
                single_class_folds=len(single_class), single_class_fold_ids=single_class,
                scored=valid.sum(), missing_folds=sorted(set(range(cfg["sampling"]["folds"]))
                                                        - set(fold[valid].tolist())))
    report = dict(**base, fits=fits, models={}, comparisons={})
    rows = []
    if not valid.any():
        decision = dict(label="insufficient", reasons=["证据不足，缺少可用训练或测试样本"])
        report["verdict"] = decision
        for m in models:
            rows.append(dict(**base, model=m, verdict=decision["label"], converged=False))
        return report, rows
    if not valid.all():
        y, w, cluster, fold = (x[valid] for x in (y, w, cluster, fold))
        preds = select(preds, valid)
    base.update(clusters=len(np.unique(cluster)), pos_clusters=len(np.unique(cluster[y == 1])),
                neg_clusters=len(np.unique(cluster[y == 0])), sum_w=w.sum(), sum_wy=w @ y)
    report.update(base)
    clip = cfg["logistic"]["probability_clip"]
    losses = {}
    for m, p in preds.items():
        prob = np.clip(p, clip, 1 - clip)
        losses[m] = -w * np.where(y, np.log(prob), np.log1p(-prob))
        report["models"][m] = dict(**metrics(y, p, w), sum_w_loss=losses[m].sum(),
                                   converged=converged(fits[m]))
    seed = (cohort, split, subset)

    def bootstrap(mask, *parts):
        idx = np.unique(cluster[mask], return_inverse=True)[1].ravel()
        totals = np.column_stack([np.bincount(idx, a[mask]) for a in (*losses.values(), w)])
        return intervals(totals, cfg["bootstrap"], (*seed, *parts))

    boot = bootstrap(slice(None))
    by_fold = {}
    for i in np.unique(fold).tolist():
        mask = fold == i
        scores = {m: metrics(y[mask], p[mask], w[mask]) for m, p in preds.items()}
        draws = bootstrap(mask, i) if subset == "main" else None
        by_fold[str(i)] = (scores, draws)
    report["fold_scores"] = {k: s for k, (s, _) in by_fold.items()}
    pairs = {"B": "A", "C": "B", "Reach": "C", "Asym": "Reach" if "Reach" in models else "C",
             "D": "C" if "C" in models else "Reach", "Blind": "C"}
    comparisons = [(pairs.get(m), m) for m in models]
    if "Asym" in models and "D" in models:
        comparisons.append(("Asym", "D"))
    if "Reach" in models and "C" in models and "D" in models:
        comparisons.append(("Reach", "D"))
    scores = report["models"]
    for prev, model in comparisons:
        row = dict(**base, model=model, **scores[model], fits=fits[model])
        if prev not in models:
            rows.append(row)
            continue
        name = prev + "->" + model
        before, after = models.index(prev), models.index(model)
        diff = comparison(before, after, -1, boot, cfg)
        folds = {}
        for i, (s, draws) in by_fold.items():
            change = s[prev]["ll"] - s[model]["ll"]
            folds[i] = dict(absolute=change, relative=ratio(change, s[prev]["ll"]))
            if draws is not None:
                folds[i].update(comparison(before, after, -1, draws, cfg))
        absolute = scores[prev]["ll"] - scores[model]["ll"]
        gain = ratio(absolute, scores[prev]["ll"])
        dap = scores[model]["ap"] - scores[prev]["ap"]
        reliable = scores[prev]["converged"] and scores[model]["converged"]
        verdict = stats.verdict(gain, diff["lo"], diff["hi"], cfg["delta"]["33_relative_ll"],
                                [f["relative"] for f in folds.values()], base["clusters"],
                                base["pos_clusters"], base["neg_clusters"], diff["valid_fraction"], cfg)
        if not reliable:
            verdict = dict(label="insufficient", reasons=["证据不足，存在优化未收敛的训练折"])
        diff.update(relative=gain, absolute=absolute, delta_ap=dap, folds=folds,
                    note="只说明概率估计更好" if gain > 0 and dap < 0 else "",
                    reliable=reliable, verdict=verdict)
        report["comparisons"][name] = diff
        rows.append(dict(row, reference=prev, **{**diff, "verdict": verdict["label"]}))
        if name in ("C->D", "C->Blind") or (name == "Reach->D" and "C" not in models):
            report["verdict"] = verdict
    if set(("C", "Reach", "Asym", "D")).issubset(models):
        path = ("C", "Reach", "Asym", "D")
        parts, total = stats.ll_decomposition([scores[m]["ll"] for m in path])
        report["decomposition"] = {a + "->" + b: v for a, b, v in zip(path, path[1:], parts)}
        assert abs(total - report["comparisons"]["C->D"]["absolute"]) <= 1e-12
    return report, rows


def strata(d, w, cohort):
    y, tier = d["y"], d["tier"]
    rows = []
    for i, name in enumerate(TIERS):
        mask = tier == i
        hits = mask & (y == 1)
        rows.append(dict(cohort=cohort, tier=name, rows=mask.sum(), hits=hits.sum(),
                         weight=w[mask].sum(), hit_weight=w[hits].sum(),
                         hit_given_tier=ratio(w[hits].sum(), w[mask].sum()),
                         tier_given_hit=ratio(w[hits].sum(), w @ y),
                         raw_hit_given_tier=ratio(hits.sum(), mask.sum()),
                         raw_tier_given_hit=ratio(hits.sum(), y.sum())))
    _, code = groups(d["mutant"], d["db"], d["oracle"], d["g"])
    support = {}
    for key, weight in (("weighted", w), ("raw", np.ones(len(w)))):
        def totals(mask):
            return np.bincount(code, weight * mask)
        s, cp = totals(tier == 1), totals(tier >= 2)
        both = (s > 0) & (cp > 0)
        delta = (totals((tier >= 2) * y)[both] / cp[both] - totals((tier == 1) * y)[both] / s[both])
        mass = (s + cp)[both]
        support[key] = dict(groups=len(s), shared=both.sum(), fraction=ratio(both.sum(), len(s)),
                            mass_fraction=ratio(mass.sum(), (s + cp).sum()),
                            cp_minus_s=ratio(delta @ mass, mass.sum()),
                            mean_group_difference=ratio(delta.sum(), len(delta)))
    return rows, support


def influential(d, w, pred):
    if not np.isfinite(pred["C"]).any():
        return None
    def contribution(p):
        p = np.clip(p, 1e-12, 1 - 1e-12)
        return -w * np.where(d["y"], np.log(p), np.log1p(-p))
    ids, idx = np.unique(d["function"], return_inverse=True)
    diff = np.bincount(idx.ravel(), contribution(pred["C"]) - contribution(pred["D"]))
    return ids[np.argmax(np.abs(diff))]


def negative_control(d, w, cohort, split, cfg):
    _, use = exchangeable(d)
    info = dict(cohort=cohort, split=split, rows=len(w), exchangeable=use.sum(),
                coverage=ratio(use.sum(), len(w)), weighted_coverage=ratio(w[use].sum(), w.sum()))
    if not use.any():
        return info, [info]
    sample, wt = select(d, use), w[use]
    p, fits, losses, perm_fits = predict(sample, wt, split, ("Reach", "D"), cfg, cohort=cohort,
                                         historical=history_cells(d),
                                         permutations=cfg["33"]["negative_control_repeats"])
    if not np.isfinite(p["Reach"]).all():
        return info, [info]
    reach, real = [stats.log_loss(sample["y"], p[m], wt) for m in ("Reach", "D")]
    diffs = reach - losses / wt.sum()
    info.update(ll_reach=reach, ll_d=real, real_difference=reach - real, perm_mean=diffs.mean(),
                perm_quantiles=np.quantile(diffs, [.025, .5, .975]), fits=fits,
                converged=all(converged(f) for f in (*fits.values(), *perm_fits)))
    return info, [dict(**info, repeat=k, perm_difference=v, perm_fits=perm_fits[k])
                  for k, v in enumerate(diffs)]


def sql_path(path):
    return path.as_posix().replace("'", "''")


def setup(con, tables, excluded):
    con.execute("set threads=2; set memory_limit='900MB'")
    for table in ("queries", "mutants", "units"):
        path = tables / f"{table}.parquet"
        if not path.exists():
            path = tables / table / "*.parquet"
        con.execute(f"create view {table} as select * from read_parquet('{sql_path(path)}')")
    con.execute("""
        create temp table m as
        select mutant_id, function, (row_number() over(order by mutant_id)-1)::int mutant,
               (dense_rank() over(order by function)-1)::int fn from mutants where n_slots>0;
        create temp table o as
        with keys as (
            select unnest(?) as oracle
            union
            select distinct oracle from units where in_h and "group"<>'baseline'
        )
        select oracle, (row_number() over(order by oracle)-1)::int as oid from keys
    """, [list(common.BASELINES)])
    if excluded:
        con.execute("delete from m where mutant_id in (select unnest(?))", [excluded])
    funcs = dict(con.execute("select distinct fn,function from m").fetchall())
    # Codes here are only for storage/grouping. Design.fit learns levels per train fold.
    cols = ", ".join(f'"{k}"' for k in SCENE)
    con.execute(f"""
        create temp table q as
        with features as (
            select * exclude(source,n_tables), source as q_source,
                   case when try_cast(n_tables as integer)>=3 then '3+' else n_tables end n_tables
            from queries
        )
        select db_id, q_idx, (dense_rank() over(order by db_id)-1)::int db,
               (dense_rank() over(order by {cols})-1)::int scene, {cols} from features;
        create temp table dbs as select distinct db,db_id from q
    """)
    scenes = con.execute(f"select distinct scene,{cols} from q order by scene").fetchnumpy()
    features = {k: np.unique(scenes[k], return_inverse=True)[1].ravel().astype(np.int16)
                for k in SCENE}
    return funcs, features


def load_units(con, cohort, setup_flag, features):
    data = con.execute(f"""
        select m.mutant, m.fn as function, q.db, u.pair_key, u.q_idx, o.oid as oracle, q.scene,
               u.fn_fold::tinyint fn_fold, u.db_fold::tinyint db_fold,
               u.attr_w, (u.outcome='Hit')::tinyint y, u.cont_logic, starts_with(u.source,'llm') llm,
               (case u.tier when 'N' then 0 when 'S' then 1 when 'C' then 2 when 'P' then 3
                else error('invalid trace tier') end)::tinyint tier, u.r, u.a,
               coalesce(u.blind_ok,false) blind_ok, coalesce(u.blind_empty,false) blind_empty,
               coalesce(u.blind_jaccard,0) blind_jaccard, coalesce(u.blind_l1,0) blind_l1,
               coalesce(u.blind_one_side,0) blind_one_side
        from units u join m using(mutant_id) join o using(oracle) join q using(db_id,q_idx)
        where {COHORTS[cohort]} and u.setup_flag=?
          and u.outcome in ('Hit','F1','F2') and u.trace_ok
        order by m.mutant,q.db,o.oid,u.pair_key,u.q_idx
    """, [setup_flag]).fetchnumpy()
    data.update({k: values[data["scene"]] for k, values in features.items()})
    return data


def write_part(con, temp, keys, d, w, preds):
    cohort, split, subset = keys
    out = {k: d[k] for k in ("mutant", "db", "pair_key", "q_idx", "oracle", "fn_fold", "db_fold",
                             "tier", "r", "a", "y")}
    out["weight"] = w
    for model in (*MODELS, "Blind"):
        out["p_" + model] = preds[model] if model in preds else np.full(len(w), NA)
    con.register("prediction_rows", out)
    path = temp / ("_".join(keys) + ".parquet")
    probs = ", ".join(f'if(isfinite(p_{m}),p_{m},null) as "p_{m}"' for m in (*MODELS, "Blind"))
    con.execute(f"""
        copy (select '{cohort}' cohort, '{split}' as split, '{subset}' as subset,
                     m.mutant_id, dbs.db_id, p.pair_key, o.oracle, p.q_idx, m.function,
                     p.fn_fold,p.db_fold,p.{AXES[split]} as fold, p.weight,p.y,p.r,p.a,
                     substr('NSCP',p.tier+1,1) as tier, {probs}
              from prediction_rows p join m using(mutant) join dbs using(db)
              join o on p.oracle=o.oid)
        to '{sql_path(path)}' (format parquet, compression zstd)
    """)
    con.unregister("prediction_rows")


def write_csv(path, rows):
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: json.dumps(v, ensure_ascii=False, allow_nan=False)
                             if isinstance(v, (dict, list)) else v for k, v in clean(row).items()})


def effect(report, name="C->D"):
    return report["comparisons"].get(name, {})


def reversal(a, b):
    if not a or not b:
        return None
    return a["relative"] * b["relative"] < 0


def analyze(con, temp, cohort, split, data, funcs, cfg, outputs):
    ablation, tiers, controls = outputs
    reports = {}

    def evaluate(name, sample, models=("C", "D"), mass=None, **options):
        w = weights(sample) if mass is None else mass
        pred, fits, _, _ = predict(sample, w, split, models, cfg, **options)
        if options.get("strict"):
            eligible = sample["fn_fold"] == sample["db_fold"]
            sample, w, pred = select(sample, eligible), w[eligible], select(pred, eligible)
        info, rows = summarize(sample, w, pred, fits, cohort, split, name, cfg)
        reports[name] = info
        ablation.extend(rows)
        write_part(con, temp, (cohort, split, name), sample, w, pred)
        return pred

    main = select(data, ~data["cont_logic"]) if cfg["33"]["exclude_continuation"] else data
    w = weights(main)
    p = evaluate("main", main, MODELS, mass=w)
    if cohort == "P":
        # Panel replication is limited to the main comparison and decomposition.
        return reports
    fn = influential(main, w, p)
    del p
    if fn is not None:
        evaluate("drop_function", select(main, main["function"] != fn))
        reports["drop_function"]["removed"] = funcs[fn]
    evaluate("reach_only", select(main, main["r"]), ("C", "Asym", "D"))
    evaluate("both_reached", select(main, np.isin(main["tier"], [1, 2])))
    evaluate("interaction", main, interaction=True, mass=w)
    evaluate("blind", select(main, main["blind_ok"]), ("C", "Blind"))
    evaluate("include_cont", data, MODELS)
    for name, mask in (("llm", main["llm"]), ("mechanical", ~main["llm"])):
        evaluate(name, select(main, mask), MODELS)
    info, neg = negative_control(main, w, cohort, split, cfg)
    reports["negative"] = info
    controls.extend(neg)
    if split == "function":
        evaluate("strict", main, strict=True, mass=w)
    if len(w):
        norm = np.bincount(main["function"], w)[main["function"]]
        evaluate("raw", main, mass=np.ones(len(w)))
        evaluate("equal_function", main, mass=w / norm)
        evaluate("equal_pair", main, mass=main["attr_w"])
    if not any(r["cohort"] == cohort for r in tiers):
        rows, support = strata(main, w, cohort)
        tiers.extend(rows)
        reports["main"]["common_support"] = support
    return reports


def conclusions(all_runs, cohort, split):
    reports = all_runs[cohort][split]
    main = reports["main"]
    primary = effect(main)
    asym = effect(main, "Reach->Asym")
    checks = {"drop_function": effect(reports.get("drop_function", {"comparisons": {}}))}
    if cohort == "H" and "R" in all_runs:
        checks["R"] = effect(all_runs["R"][split]["main"])
    if split == "function" and "db" in all_runs[cohort]:
        checks["db"] = effect(all_runs[cohort]["db"]["main"])
    reversals = {k: reversal(primary, v) for k, v in checks.items()}
    verdict = main["verdict"]
    support = ("strong_support", "support")
    supported = verdict["label"] in support
    reversed_checks = [name for name, flipped in reversals.items() if flipped]
    notes = []
    if reversed_checks:
        notes.append("依赖样本范围（" + "、".join(reversed_checks) + " 方向反转）")
    baseline_only = None
    if cohort == "H" and split == "function" and supported and "function" in all_runs.get("P", {}):
        baseline_only = all_runs["P"]["function"]["main"]["verdict"]["label"] not in support
        if baseline_only:
            notes.append("P 不复现，结论限制在手写基线")
    result = dict(verdict=verdict, primary_verdict=verdict, d_better_than_c=supported,
                  scope_dependent=bool(reversed_checks), reversals=reversals,
                  baseline_only=baseline_only, conclusion="。".join(notes),
                  note=primary.get("note", ""))
    if cohort == "P":
        return result
    reachable = effect(reports["reach_only"], "C->Asym")
    strong = effect(reports["interaction"])
    blind = effect(reports["blind"], "C->Blind")
    sc = effect(reports["both_reached"])
    focus = bool(supported and all(x.get("reliable") for x in (asym, reachable, strong))
                 and asym["abs_lo"] > 0 and reachable["absolute"] > 0 and strong["relative"] >= 0)
    return dict(**result, interaction_reversal=reversal(primary, strong),
                asymmetry_focus=focus, blind_stable=blind.get("verdict", {}).get("label") in support,
                reach_only=bool(supported and asym.get("reliable") and asym["absolute"] <= 0),
                single_side_only=bool(focus and sc.get("reliable") and sc["abs_hi"] <= 0))


def plot(path, runs):
    """Paired absolute LL reductions and cluster intervals for each observed fold."""
    lines = []
    for cohort, splits in runs.items():
        for axis, reports in splits.items():
            for name in ("C->D", "Reach->Asym"):
                folds = effect(reports["main"], name).get("folds", {})
                for i, f in folds.items():
                    lines.append((f"{cohort}   {axis}   {name.replace('->', '→')}   fold {i}", f))
    extent = max([1e-9] + [abs(f[k]) for _, f in lines for k in ("abs_lo", "abs_hi")])
    height = len(lines) * 26 + 84
    svg = [f'<svg xmlns="http://www.w3.org/2000/svg" width="900" height="{height}">',
           '<rect width="100%" height="100%" fill="white"/>',
           '<g font-family="sans-serif" font-size="14" fill="#18354a">',
           '<text x="18" y="24">Paired OOF log loss reduction (nats) · 95% cluster intervals</text>',
           f'<path stroke="#a6b2b9" d="M490 43 V{height - 10}"/>',
           '<text x="486" y="42">0</text>']
    for j, (label, f) in enumerate(lines):
        y = 63 + j * 26
        a, mid, b = [490 + 200 * f[k] / extent for k in ("abs_lo", "absolute", "abs_hi")]
        color = "#00756c" if "Reach" in label else "#305bbc"
        svg.extend([f'<text x="18" y="{y+4}">{label}</text>',
                    f'<path stroke="{color}" stroke-width="2" d="M{a} {y} H{b}"/>',
                    f'<circle cx="{mid}" cy="{y}" r="4" fill="{color}"/>',
                    f'<text x="706" y="{y+4}">{f["absolute"]:+.6f}</text>'])
    common.atomic_write_text(path, "\n".join(svg + ["</g></svg>"]))


def run(cohorts, splits, excluded, tag, *, tables=common.BUILD / "tables", results=common.RESULTS):
    import duckdb

    start = time.perf_counter()
    cfg = common.load_config()
    results.mkdir(exist_ok=True, parents=True)
    suffix = "_" + tag if tag else ""

    def output(stem, ext):
        return results / f"33_{stem}{suffix}.{ext}"

    runs = {}
    outputs = ([], [], [])
    with tempfile.TemporaryDirectory() as tmp, duckdb.connect() as con:
        temp = Path(tmp)
        funcs, features = setup(con, tables, excluded)
        for cohort in cohorts:
            runs[cohort] = {}
            data = load_units(con, cohort, False, features)
            for split in splits:
                reports = analyze(con, temp, cohort, split, data, funcs, cfg, outputs)
                runs[cohort][split] = reports
                print(cohort, split, clean(effect(reports["main"]).get("relative")),
                      reports["main"]["verdict"]["label"], flush=True)
            del data
            if cohort == "P":
                continue
            setup_data = load_units(con, cohort, True, features)
            sample = select(setup_data, ~setup_data["cont_logic"])
            del setup_data
            w = weights(sample)
            for split in splits:
                pred, fits, _, _ = predict(sample, w, split, MODELS, cfg)
                info, rows = summarize(sample, w, pred, fits, cohort, split, "setup", cfg)
                runs[cohort][split]["setup"] = info
                outputs[0].extend(rows)
                write_part(con, temp, (cohort, split, "setup"), sample, w, pred)
                del pred
            del sample, w
        con.execute(f"""copy (select * from read_parquet('{sql_path(temp / "*.parquet")}'))
                        to '{sql_path(output("oof", "parquet"))}' (format parquet, compression zstd)""")
    for stem, rows in zip(("ablation", "tier_strata", "negative_control"), outputs):
        write_csv(output(stem, "csv"), rows)
    plot(output("folds", "svg"), runs)
    for cohort, splits_run in runs.items():
        for split, reports in splits_run.items():
            reports["conclusions"] = conclusions(runs, cohort, split)
    summary = dict(runs=runs, excluded_mutants=excluded, tag=tag, blas_threads=os.environ.get("OPENBLAS_NUM_THREADS"),
                   seconds=time.perf_counter() - start,
                   intervals="paired cluster bootstrap conditional on fixed OOF predictions",
                   negative_control="exchangeable rows only, fixed full-sample C histories and weights")
    if sys.platform == "linux":
        import resource
        summary["max_rss_mib"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    common.atomic_write_json(output("summary", "json"), clean(summary))
    print(f"elapsed {summary['seconds']:.2f}s; max_rss_mib={summary.get('max_rss_mib')}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(required=True)
    cmd = sub.add_parser("run", help="Fit H, R and panel P on both axes unless restricted")
    cmd.add_argument("--cohort", choices=list(COHORTS))
    cmd.add_argument("--split", choices=list(AXES))
    cmd.add_argument("--exclude-mutants", type=Path, help="JSON list of mutant IDs")
    cmd.add_argument("--tag", default="", help="Append _TAG to each output stem")
    args = parser.parse_args(argv)
    if args.tag and not re.fullmatch(r"[\w.-]+", args.tag):
        parser.error("invalid filename tag")
    excluded = []
    if args.exclude_mutants:
        excluded = json.loads(args.exclude_mutants.read_text(encoding="utf-8-sig"))
        if not isinstance(excluded, list) or not all(isinstance(v, str) for v in excluded):
            parser.error("expected a JSON list of mutant IDs")
    run([args.cohort] if args.cohort else list(COHORTS),
        [args.split] if args.split else list(AXES), excluded, args.tag)


if __name__ == "__main__":
    main()

