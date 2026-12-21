"""3.5D2. Same target: what changes when only the input, or only the candidate, is replaced (design section 3).

Uses only the 4,403,573 archived cells, plus the archived 32-oracle panel as an outside check. No execution.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from . import common as c
from . import data as d
from . import stats

METRICS = {"D": lambda x: x >= c.F1, "O": lambda x: x >= c.F2, "H": lambda x: x == c.HIT, "V": lambda x: x == c.ALARM}
# start codes -> end codes. "fail->Hit" is the single primary reading fixed in design 5.1.
MOVES = {"fail->Hit": ((c.F1, c.F2), (c.HIT,)), "F1->F2": ((c.F1,), (c.F2,)), "F1->Hit": ((c.F1,), (c.HIT,)),
         "F1->O": ((c.F1,), (c.F2, c.HIT)), "F2->Hit": ((c.F2,), (c.HIT,))}


# ---------------------------------------------------------------- 3.2 replacements
def unconditional(z: np.ndarray) -> dict:
    """Exact average over every replacement of one unsuccessful cell of the full rectangle."""
    z = np.asarray(z, dtype=float)
    n, m = z.shape
    a, b = z.sum(0), z.sum(1)
    f = n * m - z.sum()
    swap_c = ((n - a) * a).sum() / ((n - 1) * f) if n > 1 and f > 0 else np.nan
    swap_i = ((m - b) * b).sum() / ((m - 1) * f) if m > 1 and f > 0 else np.nan
    return dict(n_start=int(f), swap_candidate=swap_c, swap_input=swap_i)


def conditional(code: np.ndarray, db: np.ndarray, start: tuple, end: tuple, weight=None, db_equal=False) -> dict:
    """Start in `start`, replacements restricted to co-defined cells, never the start cell itself.

    weight: one non-negative weight per candidate, applied to starts and to the choice of another candidate.
    Per start the two success shares are computed first and then differenced, so both use the same start.
    """
    w = np.ones(len(code)) if weight is None else np.asarray(weight, dtype=float)
    keep = w > 0
    code, w = code[keep], w[keep]
    defined, good = code >= c.F1, np.isin(code, end)
    i, j = np.nonzero(np.isin(code, start))
    out = dict(n_start=len(i), n_common=0, n_not_comparable=0, swap_candidate=np.nan, swap_input=np.nan, diff=np.nan,
               swap_same_db=np.nan, swap_other_db=np.nan, upper_candidate=np.nan, upper_input=np.nan,
               n_start_candidate=0, n_start_input=0, all_swap_candidate=np.nan, all_swap_input=np.nan)
    if not len(i):
        return out
    names, block = np.unique(db, return_inverse=True)
    col_n, col_w, col_g, col_any = defined.sum(0), w @ defined, w @ good, good.any(0)
    row_n, row_g = defined.sum(1), good.sum(1)
    def_db = np.stack([defined[:, block == k].sum(1) for k in range(len(names))], axis=1)
    good_db = np.stack([good[:, block == k].sum(1) for k in range(len(names))], axis=1)
    has_c, has_i = col_n[j] >= 2, row_n[i] >= 2
    with np.errstate(divide="ignore", invalid="ignore"):
        p_c = np.where(has_c, col_g[j] / (col_w[j] - w[i]), np.nan)
        p_i = np.where(has_i, row_g[i] / (row_n[i] - 1), np.nan)
        k = block[j]
        p_same = np.where(def_db[i, k] >= 2, good_db[i, k] / (def_db[i, k] - 1), np.nan)
        share = np.where(def_db > 0, good_db / np.maximum(def_db, 1), 0.0)
        others = (def_db > 0).sum(1)[i] - 1
        p_other = np.where(others >= 1, (share.sum(1)[i] - share[i, k]) / np.maximum(others, 1), np.nan)
    ws = w[i]

    def mean(x, mask):
        mask = mask & ~np.isnan(x)
        if not mask.any():
            return np.nan
        if not db_equal:
            return float(np.average(x[mask], weights=ws[mask]))
        return float(np.mean([np.average(x[mask & (k == u)], weights=ws[mask & (k == u)]) for u in np.unique(k[mask])]))

    both = has_c & has_i
    everything = np.ones(len(i), dtype=bool)
    out.update(n_common=int(both.sum()), n_not_comparable=int((~both).sum()), n_start_candidate=int(has_c.sum()),
               n_start_input=int(has_i.sum()), swap_candidate=mean(p_c, both), swap_input=mean(p_i, both),
               diff=mean(p_c - p_i, both), swap_same_db=mean(p_same, both), swap_other_db=mean(p_other, both),
               all_swap_candidate=mean(p_c, everything), all_swap_input=mean(p_i, everything),
               upper_candidate=mean(col_any[j].astype(float), both), upper_input=mean((row_g[i] > 0).astype(float), both))
    return out


# ---------------------------------------------------------------- 3.3 variance split
def components(z: np.ndarray) -> dict:
    z = np.asarray(z, dtype=float)
    mu, r, k = z.mean(), z.mean(1), z.mean(0)
    v_all, v_orc, v_input = ((z - mu) ** 2).mean(), ((r - mu) ** 2).mean(), ((k - mu) ** 2).mean()
    v_joint = ((z - r[:, None] - k[None, :] + mu) ** 2).mean()
    if abs(v_all - v_orc - v_input - v_joint) >= 1e-10:
        raise ValueError("variance split does not add up")
    share = [x / v_all if v_all > 0 else np.nan for x in (v_orc, v_input, v_joint)]
    return dict(mean=mu, v_all=v_all, v_orc=v_orc, v_input=v_input, v_joint=v_joint, share_orc=share[0],
                share_input=share[1], share_joint=share[2], constant="NA" if v_all > 0 else "all_one" if mu > 0 else "all_zero")


def shares(z: np.ndarray) -> tuple[float, float, float]:
    """Row, column and interaction share of a 0/1 matrix. The interaction follows from the exact identity."""
    n, m = z.shape
    r, k = z.sum(1, dtype=np.int64) / m, z.sum(0, dtype=np.int64) / n
    mu = r.mean()
    v_all = mu * (1 - mu)
    if v_all <= 0:
        return np.nan, np.nan, np.nan
    a, b = ((r - mu) ** 2).mean() / v_all, ((k - mu) ** 2).mean() / v_all
    return a, b, 1 - a - b


def permuted_shares(z: np.ndarray, gen: np.random.Generator, axis: int, reps: int) -> list:
    """Full-matrix shuffles inside rows (axis 1) or inside columns (axis 0)."""
    flat = np.ascontiguousarray(z if axis == 1 else z.T).astype(np.uint8)
    out = [shares(gen.permuted(flat, axis=1)) for _ in range(reps)]
    return out if axis == 1 else [(b, a, j) for a, b, j in out]


def shuffle(code: np.ndarray, gen: np.random.Generator, axis: int, dst: np.ndarray) -> np.ndarray:
    """Permute F1/F2/Hit among the defined positions of each row (axis 1) or column (axis 0)."""
    keys = gen.random(code.shape)
    keys[code < c.F1] = 2.0
    out = code.copy()
    np.put_along_axis(out, dst, np.take_along_axis(code, np.argsort(keys, axis=axis), axis), axis)
    return out


def permutation_layout(code: np.ndarray, axis: int) -> np.ndarray:
    return np.argsort(code < c.F1, axis=axis, kind="stable")


def movable(code: np.ndarray, axis: int) -> bool:
    """False when every row (or column) holds a single defined label, so shuffling cannot change anything."""
    top = np.where(code >= c.F1, code, 0).max(axis)
    low = np.where(code >= c.F1, code, 99).min(axis)
    return bool(((top > low) & (low < 99)).any())


# ---------------------------------------------------------------- 3.3 rectangles
def draw_rectangles(target: str, db: np.ndarray, n: int, defined: np.ndarray) -> tuple[list, int]:
    """Distinct candidate pairs x input pairs of one database, in hash order. Looks at D only, never at H or O."""
    blocks = {u: np.nonzero(db == u)[0] for u in sorted(set(db.tolist()))}
    blocks = [v for v in blocks.values() if len(v) >= 2]
    out, seen = [], set()
    if n < 2 or not blocks:
        return out, 0
    for step in range(c.FROZEN["d2_rectangle_draws"]):
        h = int(c.digest(c.SEED, "rectangle", target, step), 16)
        h, a = divmod(h, n)
        h, b = divmod(h, n - 1)
        h, u = divmod(h, len(blocks))
        cols = blocks[u]
        h, x = divmod(h, len(cols))
        h, y = divmod(h, len(cols) - 1)
        key = (*sorted((a, b + (b >= a))), *sorted((int(cols[x]), int(cols[y + (y >= x)]))))
        if key in seen:
            continue
        seen.add(key)
        if defined[key[0], key[2]] and defined[key[0], key[3]] and defined[key[1], key[2]] and defined[key[1], key[3]]:
            out.append(key)
            if len(out) == c.FROZEN["d2_rectangles"]:
                break
    return out, len(seen)


def rectangle_counts(z: np.ndarray, rects: np.ndarray) -> tuple[int, int]:
    """(non-constant rectangles, crossing reversals). A reversal is one of the two diagonals, counted once."""
    if not len(rects):
        return 0, 0
    a, b, e, f = (z[rects[:, p], rects[:, q]].astype(int) for p, q in ((0, 2), (0, 3), (1, 2), (1, 3)))
    total = a + b + e + f
    return int(((total > 0) & (total < 4)).sum()), int(((a == f) & (b == e) & (a != b)).sum())


def exact_reversals(z: np.ndarray, defined: np.ndarray, db: np.ndarray) -> tuple[int, int]:
    """Every co-defined same-database 2x2, not just the sample: (reversals, rectangles)."""
    rev = total = 0
    for u in np.unique(db):
        zz, dd = z[:, db == u].astype(np.int64), defined[:, db == u].astype(np.int64)
        up = zz @ (dd - zz).T
        both = dd @ dd.T
        i, j = np.triu_indices(len(zz), 1)
        rev += int((up[i, j] * up[j, i]).sum())
        total += int((both[i, j] * (both[i, j] - 1) // 2).sum())
    return rev, total


def target_structure(target: str) -> tuple[list, list]:
    """Variance split, two shuffled references and rectangles for one target."""
    mat = d.g122()[target]
    code, reps = mat.code, c.FROZEN["d2_permutations"]
    defined = code >= c.F1
    rects, drawn = draw_rectangles(target, mat.db, len(code), defined)
    rects = np.array(rects, dtype=int).reshape(-1, 4)
    comp, rect = [], []
    ref = {}
    for axis, name in ((1, "within_candidate"), (0, "within_input")):
        gen = c.rng("permutation", target, name)
        for m in ("D", "V"):
            z = METRICS[m](code)
            if z.any() and not z.all():
                ref[m, name] = permuted_shares(z, gen, axis, reps)
        if (code >= c.F2).any() and movable(code, axis):
            dst = permutation_layout(code, axis)
            got = {"O": [], "H": []}
            crossing = {"O": [], "H": []}
            for _ in range(reps):
                s = shuffle(code, gen, axis, dst)
                for m in got:
                    z = METRICS[m](s)
                    got[m].append(shares(z))
                    crossing[m].append(rectangle_counts(z, rects)[1])
            for m in got:
                ref[m, name], ref["rect", m, name] = got[m], crossing[m]
    for m, f in METRICS.items():
        z = f(code)
        row = dict(target_id=target, metric=m, n_candidates=code.shape[0], n_inputs=code.shape[1], **components(z))
        for name in ("within_candidate", "within_input"):
            values = ref.get((m, name))
            row[f"{name}_degenerate"] = values is None or row["constant"] != "NA"
            for k, part in enumerate(("orc", "input", "joint")):
                q = [np.nan] * 3 if row[f"{name}_degenerate"] else np.percentile([v[k] for v in values], [50, 2.5, 97.5])
                row.update({f"{name}_{part}_{s}": x for s, x in zip(("median", "low", "high"), q)})
        comp.append(row)
    for m in ("H", "O"):
        z = METRICS[m](code)
        mixed, cross = rectangle_counts(z, rects)
        full, total = exact_reversals(z, defined, mat.db)
        row = dict(target_id=target, metric=m, drawn=drawn, codefined=len(rects), nonconstant=mixed, reversals=cross,
                   all_rectangles=total, all_reversals=full)
        for name in ("within_candidate", "within_input"):
            v = ref.get(("rect", m, name))
            q = [np.nan] * 3 if v is None else np.percentile(v, [50, 2.5, 97.5])
            row.update({f"{name}_{s}": x for s, x in zip(("median", "low", "high"), q)})
        rect.append(row)
    return comp, rect


# ---------------------------------------------------------------- variants
def slot_frequency(fold: int) -> dict:
    n = defaultdict(int)
    for (f, _, _), ids in d.portfolios().items():
        if f == fold:
            for e in ids:
                n[e] += 1
    return n


def variant_weights(cands: list, fold: int) -> dict:
    """Candidate weights: exact template, structure (average and hash representative), original slot frequency."""
    groups = defaultdict(list)
    for e in cands:
        groups[d.structs()[e] or f"unknown:{e}"].append(e)
    size = {e: len(g) for g in groups.values() for e in g}
    chosen = {min(g, key=lambda e: (c.digest(c.SEED, "struct", e), e)) for g in groups.values()}
    freq = slot_frequency(fold)
    return dict(exact=np.ones(len(cands)), struct_mean=np.array([1 / size[e] for e in cands]),
                struct_representative=np.array([float(e in chosen) for e in cands]),
                slot_frequency=np.array([float(freq[e]) for e in cands]))


def replacement_rows(target: str) -> list:
    mat, info = d.g122()[target], d.targets().loc[target]
    rows = []
    for name, f in METRICS.items():
        rows.append(dict(target_id=target, variant="full_matrix", move=f"0->{name}", **unconditional(f(mat.code))))
    weights = variant_weights(mat.cands, info.fold)
    views = [(v, mat, w, False) for v, w in weights.items()] + [
        ("db_equal", mat, None, True), ("six_defined", mat.inputs(d.six_defined()[target]), None, False),
        ("Gclean", mat.inputs(d.clean_mask(mat)), None, False)]
    for variant, m, w, eq in views:
        for move, (start, end) in MOVES.items():
            rows.append(dict(target_id=target, variant=variant, move=move, **conditional(m.code, m.db, start, end, w, eq)))
    return rows


VALUES = ["swap_candidate", "swap_input", "diff", "swap_same_db", "swap_other_db", "upper_candidate", "upper_input",
          "all_swap_candidate", "all_swap_input"]


def summarize_replacements(rows: pd.DataFrame) -> pd.DataFrame:
    """Target means, equal within function, equal across functions, plus the checks named in design 5.1."""
    t = d.targets()
    x = rows.join(t[["function", "binary"]], on="target_id")
    out = []
    for (variant, move), g in x.groupby(["variant", "move"], sort=False):
        uncond = variant == "full_matrix"
        base = g if uncond else g[g.n_common > 0]
        row = dict(variant=variant, move=move, targets_total=len(g), targets_supported=len(base),
                   functions_supported=base.function.nunique(), starts=int(g.n_start.sum()),
                   common_starts=np.nan if uncond else int(g.n_common.sum()),
                   not_comparable=np.nan if uncond else int(g.n_not_comparable.sum()),
                   targets_candidate_changes=int((base.swap_candidate > 0).sum()),
                   targets_input_changes=int((base.swap_input > 0).sum()),
                   targets_neither=int(((base.swap_candidate == 0) & (base.swap_input == 0)).sum()))
        if uncond:
            base = base.assign(diff=base.swap_candidate - base.swap_input)
        for v in VALUES:
            if v not in base or base[v].isna().all():
                continue
            fn = stats.by_function(base, v, ["function", "target_id"])
            row[f"{v}_per_1000"] = 1000 * fn.mean()
            if v == "diff":
                s = stats.summarize(fn, "d2", variant, move)
                row.update({f"diff_{k}_per_1000": 1000 * s[k] for k in ("ci_low", "ci_high", "loo_min", "loo_max")},
                           diff_loo_min_drops=s["loo_min_drops"], diff_loo_max_drops=s["loo_max_drops"],
                           diff_nonzero_functions=s["n_nonzero_functions"],
                           diff_target_equal_per_1000=1000 * base[v].mean(),
                           diff_binary_equal_per_1000=1000 * stats.nested_mean(base, v, ["function", "binary", "target_id"]))
        out.append(row)
    return pd.DataFrame(out)


# ---------------------------------------------------------------- 3.5 outside panel and reverse check
@lru_cache(maxsize=None)
def panel_templates(db: str) -> dict:
    """q_idx -> (exact_id, struct_id) columns of the 32 preselected subpairs; "?" marks an unresolved template."""
    ids = d.old_templates()
    qs = sorted({q for b, q, _ in ids if b == db})
    return {q: [ids.get((db, q, o), ("?", "?")) for o in d.panel()] for q in qs}


def old_panel_rows(job: tuple) -> list:
    """Archived preselected subpairs on the same K. A panel row with the start candidate's exact (or structural)
    template is never a comparator for that start. Returns one row per exclusion rule."""
    target, group = job
    mat, old = d.g122()[target], d.old_mats()[target]
    start_code, good = (c.F1, (c.F2, c.HIT)) if group == "F1_only" else (c.F2, (c.HIT,))
    blank = [("?", "?")] * len(d.panel())
    ids = [panel_templates(str(b)).get(int(q), blank) for b, q in zip(old.db, old.q)]
    defined = old.code >= c.F1
    starts = mat.code == start_code
    at = starts.any(0)
    out = []
    for k, rule, own in ((0, "exact", mat.cands), (1, "struct", [d.structs()[e] for e in mat.cands])):
        table = np.array([[x[k] or "unknown" for x in col] for col in ids]).T
        known = defined & (table != "?") & (table != "unknown")
        hit = known & np.isin(old.code, good)
        n, h = known.sum(0), hit.sum(0)
        share, some = np.full(mat.code.shape, np.nan), np.zeros(mat.code.shape, dtype=bool)
        for i, e in enumerate(own):
            if e is None:
                continue                    # unknown structure: no comparator can be proven different
            same = table == e
            left, right = n - (known & same).sum(0), h - (hit & same).sum(0)
            ok = starts[i] & (left > 0)
            share[i, ok] = right[ok] / left[ok]
            some[i] = ok & (right > 0)
        usable = (~np.isnan(share)).any(0)
        per_input = np.nansum(share[:, usable], axis=0) / (~np.isnan(share[:, usable])).sum(0)
        out.append(dict(group=group, target_id=target, rule=rule, start_inputs=int(at.sum()), comparable_inputs=int(usable.sum()),
                        inputs_with_difference=int(some.any(0).sum()), mean_share=per_input.mean() if usable.any() else np.nan,
                        upper_share=some.any(0)[usable].mean() if usable.any() else np.nan,
                        other_inputs_with_difference=int((defined & np.isin(old.code, good))[:, ~at].any(0).sum()),
                        unresolved_templates=int((defined & (table == "?")).sum())))
    return out


def summarize_old_panel(rows: pd.DataFrame) -> pd.DataFrame:
    t = d.targets()
    x = rows.join(t["function"], on="target_id")
    out = []
    for (group, rule), g in x.groupby(["group", "rule"]):
        s = g[g.comparable_inputs > 0]
        out.append(dict(group=group, rule=rule, targets=len(g), targets_comparable=len(s), functions_comparable=s.function.nunique(),
                        comparable_inputs=int(s.comparable_inputs.sum()), inputs_with_difference=int(s.inputs_with_difference.sum()),
                        targets_with_difference=int((s.inputs_with_difference > 0).sum()),
                        functions_with_difference=s[s.inputs_with_difference > 0].function.nunique(),
                        targets_only_on_other_inputs=int(((g.inputs_with_difference == 0) & (g.other_inputs_with_difference > 0)).sum()),
                        mean_share_per_1000=1000 * stats.nested_mean(s, "mean_share", ["function", "target_id"]),
                        upper_share_per_1000=1000 * stats.nested_mean(s, "upper_share", ["function", "target_id"]),
                        unresolved_templates=int(g.unresolved_templates.sum())))
    return pd.DataFrame(out)


def reverse_rows() -> pd.DataFrame:
    """Start from each single five-slot portfolio; comparators are this fold's candidates outside that portfolio."""
    t = d.targets()
    rows = []
    for (f, r, arm), ids in d.portfolios().items():
        if not ids:
            continue
        for m in t.index[t.fold == f]:
            mat = d.g122()[m]
            own = mat.rows(ids)
            rest = np.setdiff1d(np.arange(len(mat.cands)), own)
            defined = mat.code[rest] >= c.F1
            n = defined.sum(0)
            for move, (start, end) in MOVES.items():
                good = np.isin(mat.code[rest], end).sum(0)
                _, j = np.nonzero(np.isin(mat.code[own], start))
                ok = n[j] > 0
                rows.append(dict(arm=arm, fold=f, rep=r, target_id=m, function=t.function[m], move=move, starts=len(j),
                                 comparable=int(ok.sum()), share=(good[j][ok] / n[j][ok]).mean() if ok.any() else np.nan,
                                 upper=(good[j][ok] > 0).mean() if ok.any() else np.nan))
    return pd.DataFrame(rows)


def summarize_reverse(rows: pd.DataFrame) -> pd.DataFrame:
    out = []
    levels = ["function", "target_id", "rep"]
    for (arm, move), g in rows.groupby(["arm", "move"]):
        s = g[g.comparable > 0]
        out.append(dict(arm=arm, move=move, starts=int(g.starts.sum()), comparable=int(g.comparable.sum()),
                        targets=s.target_id.nunique(), functions=s.function.nunique(),
                        share_per_1000=1000 * stats.nested_mean(s, "share", levels),
                        upper_per_1000=1000 * stats.nested_mean(s, "upper", levels)))
    return pd.DataFrame(out)


# ---------------------------------------------------------------- 3.4.4 H-only against R-only databases
def hr_check() -> pd.DataFrame:
    """Same target, archived 32-oracle panel only. Equal number of databases and inputs per side, 200 resamples."""
    t = d.targets()
    index = c.read_json(c.R3 / "shards_index.json")
    jobs = pd.concat([c.read_table(c.B3 / f"shards/{db}/mutants.parquet").assign(db_id=db) for db in sorted(index)])
    jobs = jobs[jobs.mutant_id.isin(t.index) & ~jobs.setup_flag.astype(bool) & jobs.setup_stable_mut.astype(bool)
                & jobs.mut_vs_ref_setup_equal.eq(True)]
    side = np.where(jobs.in_h.astype(bool) & ~jobs.in_r.astype(bool), "H", np.where(jobs.in_r.astype(bool) & ~jobs.in_h.astype(bool), "R", "both"))
    jobs = jobs.assign(side=side)
    jobs = jobs[jobs.side != "both"]
    both = sorted(set(jobs[jobs.side == "H"].mutant_id) & set(jobs[jobs.side == "R"].mutant_id))
    q = d.opp_rows(both)
    cells = {k: np.stack([np.bincount(x.code, minlength=len(c.LABELS)) for _, x in g.groupby("q_idx")])
             for k, g in q.groupby(["mutant_id", "db_id"])}
    rows = []
    for m in both:
        dbs = {s: sorted(jobs[(jobs.mutant_id == m) & (jobs.side == s)].db_id) for s in "HR"}
        k = min(len(v) for v in dbs.values())
        gen = c.rng("hr", m)
        for rep in range(c.FROZEN["hr_resamples"]):
            pick = {s: [dbs[s][i] for i in gen.permutation(len(dbs[s]))[:k]] for s in "HR"}
            n = min(len(cells[m, x]) for v in pick.values() for x in v)
            row = dict(target_id=m, function=t.function[m], rep=rep, dbs=k, inputs=n)
            for s in "HR":
                total = sum(cells[m, x][gen.permutation(len(cells[m, x]))[:n]].sum(0) for x in pick[s])
                size = total.sum()
                row.update({f"{s}_defined": total[c.F1:].sum() / size, f"{s}_changed": total[c.F2:].sum() / size, f"{s}_hit": total[c.HIT] / size})
            rows.append(row)
    x = pd.DataFrame(rows)
    out = []
    for z in ("defined", "changed", "hit"):
        x["diff"] = x[f"H_{z}"] - x[f"R_{z}"]
        per = x.groupby(["function", "target_id"])[[f"H_{z}", f"R_{z}", "diff"]].mean().reset_index()
        s = stats.summarize(stats.by_function(per, "diff", ["function", "target_id"]), "hr", z)
        by_rep = x.groupby(["rep", "function", "target_id"])["diff"].mean().groupby(["rep", "function"]).mean().groupby("rep").mean()
        out.append(dict(metric=z, targets=len(both), functions=per.function.nunique(), H_only_jobs=int((jobs.side == "H").sum()),
                        R_only_jobs=int((jobs.side == "R").sum()),
                        H_rate=stats.nested_mean(per, f"H_{z}", ["function", "target_id"]), R_rate=stats.nested_mean(per, f"R_{z}", ["function", "target_id"]),
                        difference=s["estimate"], ci_low=s["ci_low"], ci_high=s["ci_high"], resample_low=np.percentile(by_rep, 2.5),
                        resample_high=np.percentile(by_rep, 97.5), targets_positive=int((per["diff"] > 0).sum()),
                        targets_negative=int((per["diff"] < 0).sum()), loo_min=s["loo_min"], loo_max=s["loo_max"]))
    return pd.DataFrame(out)


# ---------------------------------------------------------------- tables
def target_level(mat) -> str:
    """Raw evidence level of one target, ignoring confirmation: highest of Hit, F2, F1."""
    top = int(mat.code.max())
    return {c.HIT: "has_Hit", c.F2: "F2_no_hit", c.F1: "F1_only"}.get(top, "no_defined")


def support_rows() -> pd.DataFrame:
    t = d.targets()
    rows = []
    for m, mat in d.g122().items():
        defined = mat.code >= c.F1
        keep = defined.mean(1) >= c.FROZEN["d2_sub_row_min"]
        cols = defined[keep].all(0) if keep.any() else np.zeros(defined.shape[1], dtype=bool)
        sub = mat.code[keep][:, cols]
        row = dict(target_id=m, function=t.function[m], fold=t.fold[m], level=target_level(mat), n_candidates=len(mat.cands),
                   n_inputs=len(mat.q), n_dbs=len(set(mat.db)), cells=mat.code.size, rows_with_defined=int(defined.any(1).sum()),
                   columns_with_defined=int(defined.any(0).sum()), **{f"n_{a}": int((mat.code == i).sum()) for i, a in enumerate(c.LABELS)},
                   **{f"has_{k}": bool(f(mat.code).any()) for k, f in METRICS.items()},
                   sub_candidates=int(keep.sum()), sub_inputs=int(cols.sum()), sub_cell_share=sub.size / mat.code.size)
        for k in ("O", "H"):
            s = components(METRICS[k](sub)) if sub.size else {}
            row.update({f"sub_{k}_{p}": s.get(p, np.nan) for p in ("share_orc", "share_input", "share_joint")}, **{f"sub_{k}_constant": s.get("constant", "empty")})
        rows.append(row)
    return pd.DataFrame(rows)


def build(out: Path, jobs: int) -> None:
    names = sorted(d.g122())
    support = support_rows()
    level = support.set_index("target_id").level
    groups = [(m, g) for g in ("F1_only", "F2_no_hit") for m in sorted(level.index[level == g])]
    if Counter(g for _, g in groups) != Counter(F1_only=87, F2_no_hit=19):
        raise ValueError("level counts differ from the frozen snapshot")
    with ProcessPoolExecutor(jobs) as pool:
        hr_job, reverse_job = pool.submit(hr_check), pool.submit(reverse_rows)
        structure = pool.map(target_structure, names)
        swaps = pool.map(replacement_rows, names, chunksize=4)
        old = pool.map(old_panel_rows, groups, chunksize=4)
        structure, swaps, old = list(structure), pd.DataFrame([r for x in swaps for r in x]), pd.DataFrame([r for x in old for r in x])
        hr, reverse = hr_job.result(), reverse_job.result()
    comp = pd.DataFrame([r for a, _ in structure for r in a]).join(d.targets()["function"], on="target_id")
    rect = pd.DataFrame([r for _, b in structure for r in b]).join(d.targets()["function"], on="target_id")
    c.write_csv(out / "d2_matrix_support.csv", support, ["target_id"])
    c.write_csv(out / "d2_replacements.csv", summarize_replacements(swaps))
    c.write_csv(out / "d2_replacements_by_target.csv", swaps, ["variant", "move", "target_id"])
    c.write_csv(out / "d2_components.csv", comp, ["metric", "target_id"])
    c.write_csv(out / "d2_rectangles.csv", rect, ["metric", "target_id"])
    c.write_csv(out / "d2_old_panel.csv", summarize_old_panel(old))
    c.write_csv(out / "d2_old_panel_by_target.csv", old, ["group", "rule", "target_id"])
    c.write_csv(out / "d2_reverse.csv", summarize_reverse(reverse), ["move", "arm"])
    c.write_csv(out / "d2_hr_check.csv", hr)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m phase3.exp35de d2", description=__doc__)
    ap.add_argument("--out", type=Path, default=c.RESULTS)
    ap.add_argument("--jobs", type=int, default=12)
    args = ap.parse_args(argv)
    d.g122(), d.old_mats()          # build the caches once, before worker processes start
    build(args.out, args.jobs)
    print(pd.read_csv(args.out / "d2_replacements.csv").query("variant == 'exact'").T.to_string())
    return 0
