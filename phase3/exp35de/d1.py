"""3.5D1. A: the history cards themselves. B1: same mutant, new inputs. B2: new mutant, same function. C: held out.

Comparison one fixes target and inputs and changes the portfolio (design 2.3). Comparison two fixes the portfolio and
inputs and changes the target (design 2.4). All reads come from archived cells plus the shards written by `replay`.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from . import common as c
from . import data as d
from . import stats

CELL = ["exact_id", "target_id", "db_id", "q_idx"]
REPLAY = c.BUILD / "replay"
NEST = ["function", "target_id", "batch", "arm"]


# ---------------------------------------------------------------- cells
@lru_cache(maxsize=1)
def new_events() -> pd.DataFrame:
    parts = []
    for path in sorted((REPLAY / "events").glob("*.parquet")):
        done = c.read_json(path.with_suffix(".done"))
        if c.sha256_file(path) != done["sha256"] or done["expected"] != done["observed"]:
            raise ValueError(f"unfinished shard {path}")
        parts.append(c.read_table(path, CELL + ["outcome"]))
    return pd.concat(parts, ignore_index=True)


@lru_cache(maxsize=1)
def bridge() -> dict:
    """Target -> Mat of every B1/B2 candidate on the target's whole Gclean scope. Holes raise."""
    key = c.sha256_file(c.BUILD / "units_b.parquet"), c.read_json(REPLAY / "fingerprint.json")["sha256"]
    mark = d.BRIDGE_MATS.with_suffix(".key")
    if not (d.BRIDGE_MATS.exists() and mark.exists() and c.read_json(mark) == list(key)):
        d._store(d.BRIDGE_MATS, build_bridge())
        c.write_json(mark, list(key))
    return d.load_mats(d.BRIDGE_MATS)


def build_bridge() -> dict:
    b = c.read_table(c.BUILD / "units_b.parquet")
    s = c.read_table(c.BUILD / "scope_inputs.parquet")
    s = s[s.source == "Gclean"]
    events = new_events()
    events = {m: g for m, g in events[~events.db_id.isin(d.card_dbs())].groupby("target_id")}
    out = {}
    for m, ids in b.groupby("target_id").exact_id.agg(list).items():
        mat = d.empty_mat(m, ids, s[s.target_id == m])
        old = clean(m)
        if not (np.array_equal(mat.db, old.db) and np.array_equal(mat.q, old.q)):
            raise ValueError("Gclean input order")
        shared = sorted(set(ids) & set(old.cands))
        mat.code[mat.rows(shared)] = old.code[old.rows(shared)]
        if m in events:
            g = events[m]
            d.fill(mat, g.exact_id.tolist(), g.db_id.tolist(), g.q_idx.tolist(), g.outcome.tolist())
        out[m] = d.complete(mat)
    return out


@lru_cache(maxsize=None)
def clean(target: str):
    mat = d.g122()[target]
    return mat.inputs(d.clean_mask(mat))


@lru_cache(maxsize=1)
def card_cells() -> dict:
    """(exact_id, K) -> outcome for every eligible candidate on its batch's cards."""
    a = c.read_table(c.BUILD / "units_a.parquet")
    e = new_events()
    e = e[e.db_id.isin(d.card_dbs())]
    out = {(x, m, b, int(q)): o for x, m, b, q, o in e[CELL + ["outcome"]].itertuples(index=False, name=None)}
    for x, m, b, q in a[a.in_v1.astype(bool)][CELL].itertuples(index=False, name=None):
        mat = d.g122()[m]
        j = np.nonzero((mat.db == b) & (mat.q == q))[0][0]
        out[x, m, b, int(q)] = c.LABELS[mat.code[mat.rows([x])[0], j]]
    if len(out) != len(a):
        raise ValueError("A cells incomplete")
    return out


# ---------------------------------------------------------------- strict score per scope
@lru_cache(maxsize=1)
def decisions() -> tuple[dict, dict]:
    conf = {(r["exact_id"], r["target_id"], r["db_id"], r["q_idx"]): r["ok"] for r in c.read_jsonl(REPLAY / "confirm.jsonl")}
    hard = {(r["exact_id"], r["target_id"]): r["ok"] for r in c.read_jsonl(REPLAY / "hardcoded.jsonl")}
    return conf, hard


def pair_score(cid: str, target: str, db, q, code: np.ndarray, conf: dict, hard: dict) -> dict:
    """The 3.5 `covers` rule on exactly this scope. One reference alarm anywhere in the scope vetoes the pair."""
    n = np.bincount(code, minlength=len(c.LABELS))
    row = dict(n_inputs=len(code), **{"n_" + ("hit" if a == "Hit" else a): int(k) for a, k in zip(c.LABELS, n)})
    hits = np.nonzero(code == c.HIT)[0]
    checks = [] if n[c.ALARM] else [conf[cid, target, str(db[j]), int(q[j])] for j in hits[:c.FROZEN["confirm_tries"]]]
    neutral = bool(len(hits) and hard[cid, target])
    return dict(row, n_confirm_tried=len(checks), confirmed=any(checks), hardcoded=neutral, unstable_seen=not all(checks),
                covers=any(checks) and not neutral)


@lru_cache(maxsize=1)
def pair_scores() -> pd.DataFrame:
    conf, hard = decisions()
    rows = []
    for m in d.g122():
        mats = [("C", clean(m))] + ([("B", bridge()[m])] if m in bridge() else [])
        for side, mat in mats:
            for cid, code in zip(mat.cands, mat.code):
                rows.append(dict(scope_id=f"Gclean|{m}", side=side, exact_id=cid, target_id=m, **pair_score(cid, m, mat.db, mat.q, code, conf, hard)))
    cells = card_cells()
    for (f, r), cards in d.batches().items():
        keys = defaultdict(set)
        for x in cards:
            keys[x["mutant_id"]].add((x["db_id"], x["q_idx"]))
        for m, ks in keys.items():
            ks = sorted(ks)
            for cid in d.batch_pool(f, r):
                code = np.array([c.CODE[cells[cid, m, b, q]] for b, q in ks])
                rows.append(dict(scope_id=f"A|f{f}r{r}|{m}", side="A", exact_id=cid, target_id=m,
                                 **pair_score(cid, m, [b for b, _ in ks], [q for _, q in ks], code, conf, hard)))
    return pd.DataFrame(rows)


def score_index(side: str) -> dict:
    s = pair_scores()
    s = s[s.side == side]
    key = zip(s.exact_id, s.target_id) if side != "A" else zip(s.exact_id, s.scope_id)
    return dict(zip(key, zip(s.covers, s.n_hit > 0, s.n_ref_alarm > 0)))


# ---------------------------------------------------------------- A: cards
def card_rows() -> pd.DataFrame:
    """One row per arm and card. `direct` looks at the template the batch was shown as a success."""
    cells, scores = card_cells(), score_index("A")
    rows = []
    for (f, r), cards in d.batches().items():
        tables = d.exposure_tables(cards)
        for arm in c.ARMS:
            ids = d.portfolios()[f, r, arm]
            role = {e: d.exposure(e, *tables["exact_id"]) for e in ids}
            srole = {e: d.exposure(d.structs()[e], *tables["struct_id"]) for e in ids}
            for x in cards:
                k = x["mutant_id"], x["db_id"], x["q_idx"]
                got = {e: cells[(e, *k)] for e in ids}
                hit = [e for e in ids if got[e] == "Hit"]
                cov = {e: scores[e, f"A|f{f}r{r}|{k[0]}"] for e in ids}
                row = dict(fold=f, rep=r, arm=arm, card=x["card"], function=x["function"], target_id=k[0], label=x["miss"]["outcome"],
                           n_eligible=len(ids), defined=any(got[e] in ("F1", "F2", "Hit") for e in ids),
                           changed=any(got[e] in ("F2", "Hit") for e in ids), raw_hit=bool(hit),
                           raw_hit_no_alarm=any(not cov[e][2] for e in hit), strict=any(cov[e][0] for e in hit),
                           own_success_in_portfolio=x["hit"]["exact_id"] in ids,
                           hit_after_removal=any(not role[e].startswith("success") for e in hit),
                           hit_after_struct_removal=any(not srole[e].startswith("success") for e in hit))
                for name in ("success_only", "success_and_failure", "failure_only", "other_old", "new", "unknown"):
                    row[f"hit_by_{name}"] = any(role[e] == name for e in hit)
                    row[f"hit_by_struct_{name}"] = any(srole[e] == name for e in hit)
                rows.append(row)
    return pd.DataFrame(rows)


def label_check() -> dict:
    """240 archived labels: first from the archive itself, then from two fresh executions."""
    t = c.read_table(c.BUILD / "cards.parquet")
    got = c.read_table(REPLAY / "cards.parquet")
    archive = []
    for db, g in t.groupby("db_id"):
        a = c.read_table(c.B3 / f"shards/{db}/attempts.parquet", ["q_idx", "oracle", "sub_idx", "pair_key", "orientation", "instantiated"])
        e = c.read_table(c.B3 / f"shards/{db}/events.parquet", ["mutant_id", "pair_key", "outcome", "tier"])
        j = g.merge(a, on=["q_idx", "oracle", "sub_idx"], how="left", validate="m:1").merge(
            e, on=["mutant_id", "pair_key"], how="left", suffixes=("", "_archive"), validate="m:1")
        archive.append(j)
    j = pd.concat(archive)
    k = t.merge(got, on=["exact_id", "mutant_id", "db_id", "q_idx"], validate="m:1")
    same = k.batched == k.alone
    return dict(labels=len(t), success_labels=int((t.side == "hit").sum()), failure_labels=dict(Counter(t[t.side == "miss"].outcome)),
                archive_outcome_equal=int((j.outcome == j.outcome_archive).sum()), archive_tier_equal=int((j.tier == j.tier_archive).sum()),
                reversed_orientation=int((j.orientation == 1).sum()),
                remeasured_equal=int(((k.outcome == k.batched) & same).sum()), remeasured_different=int(((k.outcome != k.batched) | ~same).sum()),
                success_remeasured_equal=int(((k.outcome == k.batched) & same & (k.side == "hit")).sum()),
                different_by_mutant=dict(Counter(k[(k.outcome != k.batched) | ~same].mutant_id)))


def context_dependent() -> set:
    """Card mutants whose archived label depends on the queries run before it (label_probe)."""
    return set(c.read_json(c.RESULTS / "d1_label_probe.json")["mutants_differing"])


def card_controls(rows: pd.DataFrame) -> pd.DataFrame:
    drop = context_dependent()
    parts = (("all", rows), ("without_context_dependent_mutant", rows[~rows.target_id.isin(drop)]))
    return pd.concat([card_table(x).assign(subset=name) for name, x in parts], ignore_index=True)


def card_table(rows: pd.DataFrame) -> pd.DataFrame:
    flags = [x for x in rows.columns if rows[x].dtype == bool]
    out = []
    groups = [(a, g) for a, g in rows.groupby("arm")] + [("history_mean", rows[rows.arm.isin(c.HIST)])]
    for arm, g in groups:
        n = len(g) / (len(c.HIST) if arm == "history_mean" else 1)
        scale = len(g) / n
        per = g.groupby(["arm", "fold", "rep"]).raw_hit.sum()
        out.append(dict(arm=arm, cards=int(n), **{x: g[x].sum() / scale for x in flags}, raw_hit_share=g.raw_hit.mean(),
                        strict_share=g.strict.mean(), after_removal_share=g.hit_after_removal.mean(),
                        hits_per_request_mean=per.mean(), hits_per_request_min=per.min(), hits_per_request_max=per.max(),
                        requests_without_hit=int((per == 0).sum())))
    return pd.DataFrame(out)


def rate(mat, ids, test) -> float:
    """P(at least one of the five slots satisfies `test`) per input: inputs equal within database, databases equal."""
    if not ids:
        return 0.0
    ok = test(mat.code[mat.rows(ids)]).any(0)
    return float(pd.Series(ok).groupby(mat.db).mean().mean())


def card_to_b1(rows: pd.DataFrame, bands: pd.DataFrame) -> pd.DataFrame:
    """Same batch, same mutant, same portfolio. Only the inputs change: cards against the clean inputs."""
    t = d.targets()
    out = []
    card = rows.set_index(["fold", "rep", "arm", "target_id"]).sort_index()
    for x in bands[bands.band == "B1"].itertuples():
        for arm in c.ARMS:
            ids = d.portfolios()[x.fold, x.rep, arm]
            g = card.loc[[(x.fold, x.rep, arm, x.target_id)]]
            out.append(dict(function=t.function[x.target_id], target_id=x.target_id, batch=f"{x.fold}-{x.rep}", arm=arm,
                            A_hit=g.raw_hit.mean(), A_changed=g.changed.mean(),
                            B1_hit=rate(bridge()[x.target_id], ids, lambda z: z == c.HIT),
                            B1_changed=rate(bridge()[x.target_id], ids, lambda z: z >= c.F2)))
    return pd.DataFrame(out)


# ---------------------------------------------------------------- comparison one: same target, other portfolio
def paired_rows(bands: pd.DataFrame) -> pd.DataFrame:
    sb, sc = score_index("B"), score_index("C")
    t = d.targets()
    rows = []
    for x in bands[bands.band != "alias"].itertuples():
        m = x.target_id
        for arm in c.ARMS:
            left, right = d.portfolios()[x.fold, x.rep, arm], d.portfolios()[int(t.fold[m]), x.rep, arm]
            row = dict(level=x.band, fold=x.fold, rep=x.rep, batch=f"{x.fold}-{x.rep}", arm=arm, target_id=m, function=t.function[m],
                       binary=t.binary[m], never_card_binary=bool(x.never_card_binary), n_left=len(left), n_right=len(right),
                       shared=len(set(left) & set(right)), same_set=set(left) == set(right))
            for i, name in ((0, "strict"), (1, "raw")):
                a, b = {e for e in left if sb[e, m][i]}, {e for e in right if sc[e, m][i]}
                row.update({f"{name}_B": int(bool(a)), f"{name}_C": int(bool(b)), f"{name}_B_own_only": int(bool(a) and not a & set(right)),
                            f"{name}_C_own_only": int(bool(b) and not b & set(left))})
            row["per_candidate_B"] = np.mean([sb[e, m][0] for e in left]) if left else np.nan
            row["per_candidate_C"] = np.mean([sc[e, m][0] for e in right]) if right else np.nan
            rows.append(row)
    return pd.DataFrame(rows)


def paired_summary(rows: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Delta per arm and for the five history arms, M0 drift, net difference, by function and leave-one-out."""
    main, by_fn, loo = [], [], []
    levels = [("B1", rows[rows.level == "B1"]), ("B2", rows[rows.level == "B2"]),
              ("B2_never_card_binary", rows[(rows.level == "B2") & rows.never_card_binary])]
    for level, g in levels:
        for metric in ("strict", "raw"):
            g = g.assign(diff=100.0 * (g[f"{metric}_B"] - g[f"{metric}_C"]))
            m0 = g[g.arm == "M0"].set_index(["batch", "target_id"])["diff"]
            hist = g[g.arm.isin(c.HIST)]
            net = hist.groupby(["function", "target_id", "binary", "rep", "batch"], as_index=False)["diff"].mean()
            net["diff"] -= m0.reindex(pd.MultiIndex.from_frame(net[["batch", "target_id"]])).to_numpy()
            for arm, x in [("history", hist), *((a, g[g.arm == a]) for a in c.ARMS), ("history_minus_M0", net)]:
                nest = [k for k in NEST if k in x]
                fn = stats.by_function(x, "diff", nest)
                s = stats.summarize(fn, "d1", level, metric, arm)
                row = dict(comparison="same_target", level=level, metric=metric, arm=arm, unit="batch x target x arm", pairs=len(x),
                           targets=x.target_id.nunique(), difference_pp=s.pop("estimate"), **s,
                           target_equal_pp=x.groupby("target_id")["diff"].mean().mean() if "arm" not in x else stats.nested_mean(x, "diff", nest[1:]),
                           binary_equal_pp=stats.nested_mean(x, "diff", ["function", "binary", *nest[1:]]),
                           rep_first_pp=stats.nested_mean(x, "diff", ["function", "target_id", "rep", *nest[2:]]))
                if arm != "history_minus_M0":
                    b, k = x[f"{metric}_B"], x[f"{metric}_C"]
                    row.update(left_numerator=int(b.sum()), right_numerator=int(k.sum()), denominator=len(x), both=int((b & k).sum()),
                               only_left=int((b > k).sum()), only_right=int((b < k).sum()), neither=int(((b == 0) & (k == 0)).sum()),
                               left_rate_pp=100 * stats.nested_mean(x, f"{metric}_B", nest), right_rate_pp=100 * stats.nested_mean(x, f"{metric}_C", nest),
                               left_from_unshared=int(x[f"{metric}_B_own_only"].sum()), right_from_unshared=int(x[f"{metric}_C_own_only"].sum()),
                               targets_with_difference=x[b != k].target_id.nunique(), identical_portfolios=int(x.same_set.sum()),
                               shared_candidates=int(x.shared.sum()), left_candidates=int(x.n_left.sum()), right_candidates=int(x.n_right.sum()))
                main.append(row)
                for f, v in fn.items():
                    y = x[x.function == f]
                    by_fn.append(dict(comparison="same_target", level=level, metric=metric, arm=arm, function=f, difference_pp=v, targets=y.target_id.nunique(),
                                      pairs=len(y), **({} if arm == "history_minus_M0" else dict(left_numerator=int(y[f"{metric}_B"].sum()),
                                       right_numerator=int(y[f"{metric}_C"].sum()), targets_with_difference=y[y["diff"] != 0].target_id.nunique()))))
                if arm in ("history", "M0", "history_minus_M0"):
                    loo += [dict(comparison="same_target", level=level, metric=metric, arm=arm, dropped=f, functions_left=len(fn) - 1,
                                 difference_pp=fn.drop(f).mean() if len(fn) > 1 else np.nan) for f in fn.index]
    return pd.DataFrame(main), pd.DataFrame(by_fn), pd.DataFrame(loo)


# ---------------------------------------------------------------- comparison two: same portfolio, other target
def _slices(mat, ids) -> dict:
    code = mat.code[mat.rows(ids)]
    return {u: code[:, mat.db == u] for u in np.unique(mat.db)}


def _portfolio_rates(block: np.ndarray, member: np.ndarray) -> np.ndarray:
    """[arm, (defined, changed, hit)]: share of inputs where at least one slot of the arm reaches the state."""
    out = np.zeros((len(member), 3))
    for a, rows in enumerate(member):
        if rows.any():
            x = block[rows]
            out[a] = [(x >= c.F1).any(0).mean(), (x >= c.F2).any(0).mean(), (x == c.HIT).any(0).mean()]
    return out


def _codefined(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """[candidate, 5]: share of co-defined inputs, then changed and hit rates of x and y on those inputs."""
    both = (x >= c.F1) & (y >= c.F1)
    n = both.sum(1)
    with np.errstate(invalid="ignore", divide="ignore"):
        cols = [((z >= k) & both).sum(1) / n for z, k in ((x, c.F2), (x, c.HIT), (y, c.F2), (y, c.HIT))]
    return np.column_stack([both.mean(1), *cols])


def _nanmean(x: np.ndarray) -> np.ndarray:
    n = (~np.isnan(x)).sum(0)
    return np.where(n > 0, np.nansum(x, axis=0) / np.maximum(n, 1), np.nan)


PORT = ["defined", "changed", "hit"]
CAND = ["share_codefined", "cand_changed_left", "cand_hit_left", "cand_changed_right", "cand_hit_right"]


def candidate_rows(bands: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(one row per batch, arm, source target t, held-out target u; transitions per level)."""
    t = d.targets()
    rows, moves = [], defaultdict(lambda: np.zeros((3, 3), dtype=np.int64))
    old = {m: {u: mat.code[:, mat.db == u] for u in np.unique(mat.db)} for m, mat in
           ((m, x.inputs(d.clean_mask(x))) for m, x in d.old_mats().items())}
    for (f, r), g in bands[bands.band != "alias"].groupby(["fold", "rep"]):
        ids = d.batch_pool(f, r)
        member = np.array([[e in set(d.portfolios()[f, r, a]) for e in ids] for a in c.ARMS])
        hist = member[[c.ARMS.index(a) for a in c.HIST]].any(0)
        right = {u: _slices(clean(u), ids) for u in t.index[t.fold == f]}
        right_rate = {u: {b: _portfolio_rates(x, member) for b, x in s.items()} for u, s in right.items()}
        for x in g.itertuples():
            left = _slices(bridge()[x.target_id], ids)
            left_rate = {b: _portfolio_rates(y, member) for b, y in left.items()}
            for u in right:
                shared = sorted(set(left) & set(right[u]))
                if not shared:
                    continue
                port = np.stack([np.concatenate([left_rate[b], right_rate[u][b]], axis=1) for b in shared]).mean(0)
                co = _nanmean(np.stack([_codefined(left[b], right[u][b]) for b in shared]))
                for b in shared:
                    y, z = left[b][hist], right[u][b][hist]
                    both = (y >= c.F1) & (z >= c.F1)
                    np.add.at(moves[x.band], (z[both].astype(int) - c.F1, y[both].astype(int) - c.F1), 1)
                base = dict(level=x.band, fold=f, rep=r, batch=f"{f}-{r}", target_id=x.target_id, function=t.function[x.target_id],
                            never_card_binary=bool(x.never_card_binary), other_id=u, other_function=t.function[u], shared_dbs=len(shared),
                            shared_inputs=sum(left[b].shape[1] for b in shared))
                for a, arm in enumerate(c.ARMS):
                    sel = co[member[a]]
                    rows.append(dict(base, arm=arm, **{f"{k}_left": port[a, i] for i, k in enumerate(PORT)},
                                     **{f"{k}_right": port[a, i + 3] for i, k in enumerate(PORT)},
                                     n_candidates=len(sel), n_codefined=int((~np.isnan(sel[:, 2])).sum()) if len(sel) else 0,
                                     **dict(zip(CAND, _nanmean(sel) if len(sel) else [np.nan] * 5))))
                o = [(old[x.target_id][b], old[u][b]) for b in shared]
                co = _nanmean(_nanmean(np.stack([_codefined(y, z) for y, z in o])))
                only = np.mean([(((y >= c.F1).any(0)) & ((z >= c.F1).any(0)) & (y <= c.F1).all(0) & (z <= c.F1).all(0)).mean() for y, z in o])
                anyhit = np.mean([[(y == c.HIT).any(0).mean(), (z == c.HIT).any(0).mean(), (y >= c.F2).any(0).mean(), (z >= c.F2).any(0).mean(),
                                   (y >= c.F1).any(0).mean(), (z >= c.F1).any(0).mean()] for y, z in o], axis=0)
                rows.append(dict(base, arm="old32", hit_left=anyhit[0], hit_right=anyhit[1], changed_left=anyhit[2], changed_right=anyhit[3],
                                 defined_left=anyhit[4], defined_right=anyhit[5], n_candidates=32, n_codefined=32, both_only_F1=only, **dict(zip(CAND, co))))
    table = pd.DataFrame(rows)
    out = [dict(level=lv, from_right=c.LABELS[i + c.F1], to_left=c.LABELS[j + c.F1], cells=int(m[i, j]))
           for lv, m in sorted(moves.items()) for i in range(3) for j in range(3)]
    return table, pd.DataFrame(out)


def candidate_summary(rows: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Nested means: other target, other function, arm, batch, source target, source function (innermost first)."""
    nest = ["function", "target_id", "batch", "arm", "other_function", "other_id"]
    metrics = {"portfolio_hit": ("hit_left", "hit_right"), "portfolio_changed": ("changed_left", "changed_right"),
               "portfolio_defined": ("defined_left", "defined_right"), "candidate_hit": ("cand_hit_left", "cand_hit_right"),
               "candidate_changed": ("cand_changed_left", "cand_changed_right")}
    main, by_fn, loo = [], [], []
    for level in ("B1", "B2", "B2_never_card_binary"):
        base = rows[rows.level == level[:2]]
        if level.endswith("binary"):
            base = base[base.never_card_binary]
        for support in ("all", "two_shared_dbs"):
            g = base if support == "all" else base[base.shared_dbs >= 2]
            arms = [("history", c.HIST), ("M0", ["M0"]), ("old32", ["old32"]), *((a, [a]) for a in c.ARMS[1:])]
            for arm, names in arms if support == "all" else arms[:3]:
                x = g[g.arm.isin(names)]
                for metric, (a, b) in metrics.items():
                    x = x.assign(diff=x[a] - x[b])
                    y = x.dropna(subset=["diff"])
                    fn = stats.by_function(y, "diff", nest)
                    s = stats.summarize(fn, "d1-candidate", level, support, arm, metric)
                    main.append(dict(comparison="same_candidate", level=level, support=support, arm=arm, metric=metric, unit="batch x arm x t x u",
                                     pairs=len(y), pairs_dropped=len(x) - len(y), targets=y.target_id.nunique(), others=y.other_id.nunique(),
                                     left_per_1000=1000 * stats.nested_mean(y, a, nest), right_per_1000=1000 * stats.nested_mean(y, b, nest),
                                     **{f"{k}_per_1000" if k not in ("n_functions", "n_nonzero_functions", "loo_min_drops", "loo_max_drops") else k:
                                        v * 1000 if isinstance(v, float) else v for k, v in s.items()},
                                     codefined_share=stats.nested_mean(y, "share_codefined", nest),
                                     both_only_F1_share=stats.nested_mean(y, "both_only_F1", nest) if arm == "old32" else np.nan))
                    if support == "all" and arm in ("history", "M0", "old32"):
                        by_fn += [dict(comparison="same_candidate", level=level, metric=metric, arm=arm, function=f, difference_pp=100 * v,
                                       targets=y[y.function == f].target_id.nunique(), pairs=int((y.function == f).sum())) for f, v in fn.items()]
                        loo += [dict(comparison="same_candidate", level=level, metric=metric, arm=arm, dropped=f, functions_left=len(fn) - 1,
                                     difference_pp=100 * fn.drop(f).mean() if len(fn) > 1 else np.nan) for f in fn.index]
    return pd.DataFrame(main), pd.DataFrame(by_fn), pd.DataFrame(loo)


# ---------------------------------------------------------------- support and the shrink to Gclean
def clean_shift() -> pd.DataFrame:
    """Full G122 against Gclean for the original portfolios: targets lost and gained when card databases go."""
    full = c.read_table(c.R35 / "target_scores.parquet")
    full = full[(full.cohort == "G122") & (full.variant == "main") & (full.eligibility == "main")]
    sc = score_index("C")
    pairs = c.read_table(c.R35 / "candidate_target.parquet")
    pairs = pairs[(pairs.cohort == "G122") & (pairs.variant == "main")]
    raw = {(e, m) for e, m, n in zip(pairs.exact_id, pairs.target_id, pairs.n_hit) if n}
    rows = []
    for x in full.itertuples():
        ids = d.portfolios()[x.fold, x.rep, x.arm]
        rows.append((x.arm, x.target_id, x.any_strict, int(any(sc[e, x.target_id][0] for e in ids)),
                     int(any((e, x.target_id) in raw for e in ids)), int(any(sc[e, x.target_id][1] for e in ids))))
    t = pd.DataFrame(rows, columns=["arm", "target_id", "strict_full", "strict_clean", "raw_full", "raw_clean"])
    out = []
    for arm, g in [*t.groupby("arm"), ("all_arms_union", t.groupby("target_id", as_index=False)[["strict_full", "strict_clean", "raw_full", "raw_clean"]].max())]:
        out.append(dict(arm=arm, denominator=len(g), **{k: int(g[k].sum()) for k in ("strict_full", "strict_clean", "raw_full", "raw_clean")},
                        strict_lost=int((g.strict_full > g.strict_clean).sum()), strict_gained=int((g.strict_full < g.strict_clean).sum()),
                        raw_lost=int((g.raw_full > g.raw_clean).sum())))
    return pd.DataFrame(out)


def support_table(bands: pd.DataFrame, paired: pd.DataFrame) -> pd.DataFrame:
    sizes = {m: len(clean(m).q) for m in d.g122()}
    rows = []
    b = bands.assign(level=bands.band)
    strict = b[(b.band == "B2") & b.never_card_binary].assign(level="B2_never_card_binary")
    for level, g in pd.concat([b, strict]).groupby("level"):
        p = paired[paired.level == level[:2]] if level != "alias" else paired[:0]
        used = g.groupby(["target_id", "rep"]).size()
        rows.append(dict(level=level, batch_targets=len(g), targets=g.target_id.nunique(), binaries=g.binary.nunique(), functions=g.function.nunique(),
                         targets_by_function=";".join(f"{f}={n}" for f, n in sorted(g.groupby("function").target_id.nunique().items())),
                         min_inputs=min(sizes[m] for m in g.target_id), C_results=len(used), C_reused_by_batches_max=int(used.max()),
                         C_reused_by_batches_mean=used.mean(), identical_portfolio_share=p.same_set.mean() if len(p) else np.nan,
                         shared_candidate_share=p.shared.sum() / p.n_left.sum() if len(p) else np.nan))
    return pd.DataFrame(rows)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m phase3.exp35de d1", description=__doc__)
    ap.add_argument("--out", type=Path, default=c.RESULTS)
    args = ap.parse_args(argv)
    out = args.out
    bands = c.read_table(c.BUILD / "bands.parquet")
    cards = card_rows()
    paired = paired_rows(bands)
    main1, fn1, loo1 = paired_summary(paired)
    rows, moves = candidate_rows(bands)
    main2, fn2, loo2 = candidate_summary(rows)
    link = card_to_b1(cards, bands)
    link_rows = []
    for arm, g in [("history", link[link.arm.isin(c.HIST)]), *link.groupby("arm")]:
        for z in ("hit", "changed"):
            g = g.assign(diff=g[f"B1_{z}"] - g[f"A_{z}"])
            s = stats.summarize(stats.by_function(g, "diff", NEST), "a-b1", arm, z)
            link_rows.append(dict(arm=arm, metric=z, batch_targets=len(g[["batch", "target_id"]].drop_duplicates()), targets=g.target_id.nunique(),
                                  A_rate=stats.nested_mean(g, f"A_{z}", NEST), B1_rate=stats.nested_mean(g, f"B1_{z}", NEST), **s))
    c.write_csv(out / "d1_support.csv", support_table(bands, paired), ["level"])
    c.write_csv(out / "d1_card_controls.csv", card_controls(cards))
    c.write_csv(out / "d1_card_to_b1.csv", pd.DataFrame(link_rows))
    c.write_csv(out / "d1_target_paired.csv", main1)
    c.write_csv(out / "d1_candidate_paired.csv", main2)
    c.write_csv(out / "d1_transitions.csv", moves)
    c.write_csv(out / "d1_by_function.csv", pd.concat([fn1, fn2], ignore_index=True))
    c.write_csv(out / "d1_leave_one_out.csv", pd.concat([loo1, loo2], ignore_index=True))
    c.write_csv(out / "d1_clean_shift.csv", clean_shift())
    c.write_json(out / "d1_label_check.json", label_check())
    if out == c.RESULTS:
        c.write_table(c.BUILD / "pair_scores.parquet", pair_scores(), ["scope_id", "side", "exact_id"])
        c.write_table(c.BUILD / "d1_card_rows.parquet", cards, ["fold", "rep", "arm", "card"])
    print(main1[(main1.arm.isin(["history", "M0", "history_minus_M0"]))][["level", "metric", "arm", "left_numerator", "right_numerator", "denominator", "difference_pp", "n_functions"]].to_string())
    print(main2[(main2.support == "all") & main2.arm.isin(["history", "M0", "old32"])][["level", "arm", "metric", "left_per_1000", "right_per_1000", "estimate_per_1000"]].to_string())
    return 0
