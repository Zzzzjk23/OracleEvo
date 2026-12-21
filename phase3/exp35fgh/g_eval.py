"""3.5G analysis from finished tables only. Strategy names are joined here, after the blind scoring is complete."""
from __future__ import annotations

from collections import Counter, defaultdict
from functools import lru_cache

import numpy as np
import pandas as pd

from . import cohorts as h
from . import common as c
from . import g as run
from . import portfolio as pf
from . import rules

KEEP = ["S", "S_low", "S_high", "D", "R", "R_high", "O", "OR", "Y", "ever_D", "ever_R", "ever_O", "ever_Y", "slots", "sides", "alarms", "judged"]
SCALE = {"S": 100, "D": 100, "R": 100, "R_high": 100, "O": 100, "Y": 100, "ever_D": 100, "ever_R": 100, "ever_O": 100, "ever_Y": 100, "sides": 1, "alarms": 1}
CONTRASTS = [("L", "R"), ("L", "V"), ("V", "R")]


@lru_cache(maxsize=1)
def groups() -> dict:
    return run.groups()


@lru_cache(maxsize=1)
def info() -> tuple[dict, dict]:
    p = h.population().set_index("target_id")
    return p.function.to_dict(), p.binary_sha.to_dict()


@lru_cache(maxsize=1)
def sets() -> dict:
    return run.candidate_sets()


@lru_cache(maxsize=1)
def bad_setups() -> frozenset:
    """(target, db) whose loaded schema or data is not the reference's. Dropped for every strategy alike."""
    x = c.read_table(run.ROOT / "setup_state.parquet")
    return frozenset((t, b) for t, b, s in x[["target_id", "db_id", "setup_state"]].itertuples(index=False, name=None) if s != "equal")


@lru_cache(maxsize=1)
def features() -> pd.DataFrame:
    return c.read_table(run.ROOT / "ref_features.parquet").astype({"q_idx": int})


@lru_cache(maxsize=1)
def views() -> dict:
    """target -> View over the whole pool. Cells no strategy chose stay NOT_MEASURED and are never read."""
    from . import engine
    ev = engine.events(run.ROOT / "cells", [*c.CELL, "outcome"])
    ev = {t: g for t, g in ev.groupby("target_id")}
    ref = features()
    ref = {t: g for t, g in ref[~ref.db_id.str.contains("twin")].groupby("target_id")}
    out = {}
    for t, s in sets().items():
        ids = sorted({*s["E"], *s["copy"], *s["old"]})
        keys = sorted(set(zip(ref[t].db_id, ref[t].q_idx)))
        col, row = {k: j for j, k in enumerate(keys)}, {e: i for i, e in enumerate(ids)}
        code, tier = np.full((2, len(ids), len(keys)), c.NOT_MEASURED, dtype=np.uint8)
        for e, b, q, o in ev[t][["exact_id", "db_id", "q_idx", "outcome"]].itertuples(index=False, name=None):
            code[row[e], col[b, int(q)]] = c.CODE[o]
        for e, b, q, k, state in ref[t][["exact_id", "db_id", "q_idx", "tier", "ref_state"]].itertuples(index=False, name=None):
            i, j = row[e], col[b, q]
            tier[i, j] = c.TIER_CODE[k]
            if code[i, j] != c.NOT_MEASURED and (state == "holds") != (code[i, j] >= c.TARGET_UNKNOWN):
                raise ValueError(f"scoring and reference stage disagree on {t} {e} {b} {q}")
        v = pf.View(t, ids, np.array([k[0] for k in keys]), np.array([k[1] for k in keys]), code, tier)
        out[t] = v.only(np.array([(t, b) not in bad_setups() for b, _ in keys]))
    return out


@lru_cache(maxsize=1)
def chosen() -> dict:
    """(target, strategy, draw) -> set of inputs"""
    x = c.read_table(run.ROOT / "selections.parquet")
    x = x[x.selected]
    shared, own = defaultdict(set), defaultdict(set)
    for env, t, s, d, b, q in x[["env", "target_id", "strategy", "draw", "db_id", "q_idx"]].itertuples(index=False, name=None):
        (shared[env, s, int(d)] if t == "*" else own[t, s, int(d)]).add((b, int(q)))
    for t, (_, _, env) in groups().items():
        for (e, s, d), ks in shared.items():
            if e == env:
                own[t, s, d] = ks
    return dict(own)


@lru_cache(maxsize=1)
def answers() -> tuple[dict, dict]:
    conf = {tuple(r[k] for k in c.CELL): r["ok"] for r in c.read_jsonl(run.ROOT / "confirm.jsonl")}
    neut = {(r["exact_id"], r["target_id"]): r["ok"] for r in c.read_jsonl(run.ROOT / "neutral.jsonl")}
    return conf, neut


@lru_cache(maxsize=1)
def pool_alarms() -> frozenset:
    """(target, exact) with a reference alarm anywhere in the target's whole pool, chosen or not."""
    x = features()
    x = x[(x.ref_state == "ref_alarm") & ~x.db_id.str.contains("twin")]
    x = x[[(t, b) not in bad_setups() for t, b in zip(x.target_id, x.db_id)]]
    return frozenset(x[["target_id", "exact_id"]].drop_duplicates().itertuples(index=False, name=None))


def strict(v: pf.View, veto: bool = False) -> tuple[dict, list]:
    conf, neut = answers()
    out, rows = {}, []
    for e, code in zip(v.ids, v.code):
        if veto and (v.target, e) in pool_alarms():
            out[e] = 0, 0
            continue
        first = rules.first_hits(code, v.keys)
        got = rules.decide(code, v.keys, {k: conf[(e, v.target, *k)] for k in first}, neut.get((e, v.target)))
        out[e] = got["low"], got["high"]
        rows.append(dict(target_id=v.target, exact_id=e, **{k: x for k, x in got.items() if k != "first"}, first_keys=str(got["first"])))
    return out, rows


STRATEGIES = [("L", 0), ("V", 0), *(("R", j) for j in range(c.FROZEN["g"]["random_draws"]))]


@lru_cache(maxsize=1)
def scored() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Portfolio rows, pair decisions and old-relation rows for every target, strategy, draw and block range."""
    rows, pairs, old = [], [], []
    pre = c.read_table(run.ROOT / "preselect.parquet").dropna(subset=["exact_id"])
    pre = {(b, int(q)): set(g.exact_id) for (b, q), g in pre.groupby(["db_id", "q_idx"])}
    conf, _ = answers()
    for t, v in views().items():
        plan = pf.sets_of(groups()[t][1], set(sets()[t]["copy"]))
        block = np.array([int(b.split("-")[2]) for b in v.db])
        for s, d in STRATEGIES:
            take = np.array([k in chosen()[t, s, d] for k in v.keys])
            broken = {int(b.split("-")[2]) for x, b in bad_setups() if x == t}
            whole = [("whole_blocks", take & ~np.isin(block, sorted(broken)))] if bad_setups() else []
            for scope, mask in (("all", take), ("block0", take & (block == 0)), ("block1", take & (block == 1)), *whole):
                w = v.only(mask)
                good, found = strict(w)
                veto = strict(w, True)[0] if scope == "all" else None
                tag = dict(scope=scope, strategy=s, draw=d, databases=len(set(w.db)))
                got = pf.measure(w, plan, good)
                if not len(w.db):                                   # no usable database: unmeasured, not a zero
                    for r in got:
                        r["S_high"] = r["any_slot"]
                if veto is not None:
                    for r, (_, _, _, _, ids) in zip(got, plan):
                        r["S_veto"] = max((veto[e][0] for e in ids), default=0)
                    pairs += [dict(tag, **r) for r in found]
                rows += [dict(tag, **r) for r in got]
                atoms = [e for e in sets()[t]["old"] if good[e][0]]
                hit = {e: [w.keys[j] for j in np.nonzero(w.code[w.pos[e]] == c.HIT)[0]] for e in atoms}
                old.append(dict(tag, target_id=t, old_any=int(bool(atoms)), old_relations=len(atoms),
                                old_preselected=int(any(e in pre.get(k, ()) and conf[(e, t, *k)] for e in atoms for k in hit[e]))))
    return pd.DataFrame(rows), pd.DataFrame(pairs), pd.DataFrame(old)


@lru_cache(maxsize=8)
def values(scope: str, group: str) -> dict:
    """strategy -> table target x metric. R is the mean over its 20 separately scored draws."""
    x = scored()[0]
    x = x[x.scope == scope].fillna({"S_veto": 0})
    out = {}
    for s in ("L", "V", "R"):
        g = x[(x.strategy == s) & x.arm.isin(pf.GROUPS[group])]
        w = g.weight / len(pf.GROUPS[group]) / g.draw.nunique()
        out[s] = g[[*KEEP, "S_veto"]].mul(w, axis=0).groupby(g.target_id).sum()
    return out


def cohort(name: str) -> list:
    return sorted(t for t, (g, _, _) in groups().items() if g == name)


def effects() -> pd.DataFrame:
    """All contrasts. The primary row is history L minus R on G14, scope all, metric S."""
    function, binary = info()
    rows = []
    for name in ("G14", "G5V", "G7T"):
        for group in pf.GROUPS:
            for a, b in CONTRASTS:
                for m in (*SCALE, "S_veto"):
                    v = values("all", group)
                    d = (SCALE.get(m, 100) * (v[a][m] - v[b][m])).reindex(cohort(name)).to_dict()
                    got = rules.cluster_interval(d, function, "G.bootstrap", name, group, a, b, m)
                    rows.append(dict(cohort=name, group=group, left=a, right=b, metric=m, left_value=SCALE.get(m, 100) * v[a][m].reindex(cohort(name)).mean(),
                                     right_value=SCALE.get(m, 100) * v[b][m].reindex(cohort(name)).mean(), difference=got["estimate"], n_targets=got["n_targets"],
                                     n_functions=got["n_functions"], n_nonzero_targets=got["n_nonzero_targets"], n_nonzero_functions=got["n_nonzero_functions"],
                                     loo_min=got["loo_min"], loo_max=got["loo_max"], loo_min_drops=got["loo_min_drops"], loo_max_drops=got["loo_max_drops"],
                                     function_equal=got["function_equal"], binary_equal=rules.binary_mean(d, binary),
                                     missing_low=100 * (v[a].S_low - v[b].S_high).reindex(cohort(name)).mean() if m == "S" else np.nan,
                                     missing_high=100 * (v[a].S_high - v[b].S_low).reindex(cohort(name)).mean() if m == "S" else np.nan,
                                     unit="per 100 inputs" if m in ("D", "R", "R_high", "O", "Y") else "count" if m in ("sides", "alarms") else "pp",
                                     primary=(name, group, a, b, m) == ("G14", "Hist", "L", "R", "S")))
            o = scored()[2]
            o = o[(o.scope == "all") & o.target_id.isin(cohort(name))]
            if group == "Hist":
                for m in ("old_any", "old_preselected"):
                    z = {s: 100 * g.groupby("target_id")[m].mean() for s, g in o.groupby("strategy")}
                    for a, b in CONTRASTS:
                        d = (z[a] - z[b]).to_dict()
                        rows.append(dict(cohort=name, group="Old59", left=a, right=b, metric=m, left_value=z[a].mean(), right_value=z[b].mean(), difference=float(np.mean(list(d.values()))),
                                         n_targets=len(d), n_functions=len({function[t] for t in d}), n_nonzero_targets=sum(x != 0 for x in d.values()),
                                         n_nonzero_functions=len({function[t] for t, x in d.items() if x}), function_equal=rules.function_mean(d, function),
                                         binary_equal=rules.binary_mean(d, binary), unit="pp, union of 59 single relations, not comparable with five slots", primary=False))
    return pd.DataFrame(rows)


def between() -> pd.DataFrame:
    """Groups against each other on the same new inputs (5.5), and how much more history gains from L than copying does."""
    function, _ = info()
    rows = []
    for name in ("G14", "G5V", "G7T"):
        for a, b in (("Hist", "Copy5"), ("Hist", "M0"), ("Copy5", "M0")):
            x, y = values("all", a), values("all", b)
            for m in ("S", "R", "O", "Y"):
                d = {s: (100 * (x[s][m] - y[s][m])).reindex(cohort(name)) for s in ("R", "L", "V")}
                for s, v in [*d.items(), ("L_minus_R", d["L"] - d["R"])]:
                    rows.append(dict(cohort=name, left=a, right=b, strategy=s, metric=m, difference=v.mean(), n_targets=len(v), n_nonzero_targets=int((v.abs() > 1e-12).sum()),
                                     function_equal=rules.function_mean(v.to_dict(), function)))
    return pd.DataFrame(rows)


def unreached_changes() -> int:
    return int(sum((v.O & (v.tier == c.TIER_CODE["N"])).sum() for v in views().values()))


def conditionals() -> pd.DataFrame:
    """Stage ratios per cohort, group and strategy. Numerators and denominators are averaged before dividing."""
    rows = []
    for name in ("G14", "G5V", "G7T"):
        for group in pf.GROUPS:
            for s, v in values("all", group).items():
                x = v.reindex(cohort(name))
                rows.append(dict(cohort=name, group=group, strategy=s, **{f"{k}_per_100": 100 * x[k].mean() for k in ("D", "R", "R_high", "O", "OR", "Y")},
                                 **{f"ever_{k}_pct": 100 * x["ever_" + k].mean() for k in pf.STAGES}, strict_pct=100 * x.S.mean(), **pf.conditional(x),
                                 alarm_rate=rules.ratio(x.alarms.sum(), x.judged.sum()), sides=x.sides.mean(), strict_low_pct=100 * x.S_low.mean(), strict_high_pct=100 * x.S_high.mean()))
    return pd.DataFrame(rows)


def by_target() -> pd.DataFrame:
    function, binary = info()
    sel = selection().set_index("target_id")
    rows = []
    for group in ("Hist", "M0", "Copy5"):
        v = values("all", group)
        for t, (g, f, env) in sorted(groups().items()):
            rows.append(dict(cohort=g, group=group, target_id=t, function=function[t], binary=binary[t][:12], databases=8 - sum(x[0] == t for x in bad_setups()),
                             pool_reach_inputs=int(sel.at[t, "pool_inputs_reached"]), **{f"{s}_{m}": v[s].at[t, m] for s in ("L", "R", "V") for m in ("R", "O", "Y", "S")},
                             L_minus_R_pp=100 * (v["L"].at[t, "S"] - v["R"].at[t, "S"]), L_minus_V_pp=100 * (v["L"].at[t, "S"] - v["V"].at[t, "S"])))
    return pd.DataFrame(rows)


def by_block() -> pd.DataFrame:
    """Blocks are scored on their own: own alarms, own first five Hits, own strict verdict."""
    rows = []
    for name in ("G14", "G5V", "G7T"):
        for group in ("Hist", "M0", "Copy5"):
            for scope in ("block0", "block1"):
                v = values(scope, group)
                x = {s: v[s].reindex(cohort(name)) for s in v}
                rows.append(dict(cohort=name, group=group, block=scope, targets=int(x["L"].S.notna().sum()), **{f"{s}_{m}": 100 * x[s][m].mean() for s in x for m in ("R", "O", "Y", "S")},
                                 L_minus_R_pp=100 * (x["L"].S - x["R"].S).mean(), L_minus_V_pp=100 * (x["L"].S - x["V"].S).mean(),
                                 strict_targets_L=";".join(sorted(x["L"].index[x["L"].S > 0])), strict_targets_R_any_draw=";".join(sorted(x["R"].index[x["R"].S > 0]))))
            a, b = (values(s, group) for s in ("block0", "block1"))
            both = [t for t in cohort(name) if t in a["L"].index and t in b["L"].index and a["L"].at[t, "S"] > 0 and b["L"].at[t, "S"] > 0]
            rows.append(dict(cohort=name, group=group, block="both", targets=len(cohort(name)), strict_targets_L=";".join(both)))
    return pd.DataFrame(rows)


def random_draws() -> pd.DataFrame:
    """Every draw on its own. Draw 0 is an example only, the estimate is the mean of all twenty."""
    x = scored()[0]
    x = x[x.scope == "all"]
    rows = []
    for name in ("G14", "G5V", "G7T"):
        for group in ("Hist", "M0", "Copy5"):
            g = x[x.arm.isin(pf.GROUPS[group]) & x.target_id.isin(cohort(name))]
            w = g.weight / len(pf.GROUPS[group])
            z = {k: v for k, v in g[["S", "R", "O", "Y"]].mul(w, axis=0).groupby([g.strategy, g.draw, g.target_id]).sum().groupby(level=[0, 1])}
            left = z["L", 0].droplevel([0, 1])
            for j in range(c.FROZEN["g"]["random_draws"]):
                right = z["R", j].droplevel([0, 1])
                a, b = set(left.index[left.S > 0]), set(right.index[right.S > 0])
                rows.append(dict(cohort=name, group=group, draw=j, **{f"R_{m}": 100 * right[m].mean() for m in ("R", "O", "Y", "S")}, L_minus_R_pp=100 * (left.S - right.S).mean(),
                                 both=len(a & b), only_L=";".join(sorted(a - b)), only_R=";".join(sorted(b - a)), neither=len(left) - len(a | b)))
    return pd.DataFrame(rows)


def paths() -> pd.DataFrame:
    """Full cross table of what a five-slot set ever did under L and under R, averaged over the draws. No causal reading."""
    x = scored()[0]
    x = x[(x.scope == "all") & x.arm.isin(c.HIST)].copy()
    x["reach"] = np.where(x.ever_R > 0, "reached", np.where(x.R_high > 0, "unknown", "not_reached"))
    x["change"], x["pass"] = np.where(x.ever_O > 0, "changed", "unchanged"), np.where(x.S > 0, "strict", "none")
    key = ["target_id", "arm", "rep"]
    left = x[x.strategy == "L"].set_index(key)[["reach", "change", "pass"]]
    n = Counter()
    for r in x[x.strategy == "R"][[*key, "reach", "change", "pass"]].itertuples(index=False, name=None):
        n[(groups()[r[0]][0], *left.loc[r[:3]], *r[3:])] += 1 / c.FROZEN["g"]["random_draws"]
    return pd.DataFrame([(*k, v) for k, v in sorted(n.items())], columns=["cohort", "L_reach", "L_change", "L_strict", "R_reach", "R_change", "R_strict", "sets"])


# ---------------------------------------------------------------- pool, selection and validity
@lru_cache(maxsize=1)
def selection() -> pd.DataFrame:
    """Did the ranking have anything to rank? Reference data only."""
    s = c.read_table(run.ROOT / "ref_scores.parquet")
    x = c.read_table(run.ROOT / "selections.parquet")
    twin = s[s.db_id.str.contains("twin")]
    s = s[~s.db_id.str.contains("twin")]
    own = {t: g.set_index(["db_id", "q_idx"]) for t, g in s.groupby("target_id")}
    lay = {t: g for t, g in x[x.strategy == "L"].groupby("target_id")}
    rows = []
    for t, (g, f, env) in sorted(groups().items()):
        v = own[t]
        mean = lambda keys, k: float(np.mean([v.at[q, k] / v.at[q, "n_e"] for q in keys]))  # noqa: E731
        pick = {(n, d): chosen()[t, n, d] for n, d in STRATEGIES}
        draws = [pick["R", j] for j in range(c.FROZEN["g"]["random_draws"])]
        first = lay[t][lay[t]["rank"] == 0]
        flat = [bool(z.n_reach.nunique() == 1) for _, z in lay[t].merge(s[s.target_id == t], on=c.K).groupby(["db_id", "family"])]
        w = twin[twin.target_id == t]
        rows.append(dict(cohort=g, target_id=t, env=env, templates=int(v.n_e.iloc[0]), pool_inputs=len(v), pool_inputs_reached=int((v.n_reach > 0).sum()), pool_reach_score=float((v.n_reach / v.n_e).mean()),
                         pool_valid_score=float((v.n_valid / v.n_e).mean()), pool_unknown_share=rules.ratio(float(v.n_unknown.sum()), float(v.n_valid.sum())),
                         **{f"{k}_reach_score": mean(pick[k, 0], "n_reach") for k in "LV"}, R_reach_score=float(np.mean([mean(d, "n_reach") for d in draws])),
                         **{f"{k}_valid_score": mean(pick[k, 0], "n_valid") for k in "LV"}, R_valid_score=float(np.mean([mean(d, "n_valid") for d in draws])),
                         inputs_per_strategy=len(pick["L", 0]), overlap_L_V=len(pick["L", 0] & pick["V", 0]), overlap_L_R_mean=float(np.mean([len(pick["L", 0] & d) for d in draws])),
                         layers=len(first), zero_layers=int(first.all_zero_layer.sum()), flat_layers=sum(flat), tie_at_edge_layers=int(first.tie_at_edge.sum()),
                         L_differs_from_every_R=all(pick["L", 0] != d for d in draws), equal_budget=len({len(p) for p in pick.values()}) == 1,
                         twin_inputs_reached=int((w.n_reach > 0).sum()) if len(w) else None, twin_reach_score=float((w.n_reach / w.n_e).mean()) if len(w) else None))
    return pd.DataFrame(rows)


def pool_table() -> pd.DataFrame:
    p = c.read_table(run.ROOT / "pool.parquet")
    return pd.DataFrame([dict(env=env, db_id=b, scene=g.scene.iloc[0], block=int(g.block.iloc[0]), family=int(f), attempts=len(g), chosen=int(g.q_idx.notna().sum()),
                              empty_base=int((g[g.q_idx.notna()].base_rows == 0).sum()), **{f"drop_{k}": int((g.reason == k).sum()) for k in
                              ("repeat_in_family", "repeat_of_earlier_family", "slot_form", "base_undefined", "not_deterministic", "too_many_rows", "beyond_quota")})
                         for (env, b, f), g in p.groupby(["env", "db_id", "family"])])


def halves() -> pd.DataFrame:
    """Inputs ranked with one half of the structures, judged on the other half's templates. Atoms only, no five slots."""
    side = {e: run.half_of(e, s) for e, s in h.structs().items()}
    rows = []
    for t, v in views().items():
        own = set(sets()[t]["E"])
        for k in (0, 1):
            rest = [i for i, e in enumerate(v.ids) if e in own and side[e] != k]
            rank = [e for e in own if side[e] == k]
            if not rest or not rank:
                rows.append(dict(cohort=groups()[t][0], target_id=t, ranked_by=k, note="one half is empty"))
                continue

            def rate(keys):
                w = v.only(np.array([q in keys for q in v.keys]))
                return float((w.reached[rest] @ w.weight).mean()), float((w.O[rest] @ w.weight).mean()), float((w.OR[rest] @ w.weight).mean())
            a, b = rate(chosen()[t, f"H{k}", 0]), np.mean([rate(chosen()[t, "R", j]) for j in range(c.FROZEN["g"]["random_draws"])], axis=0)
            rows.append(dict(cohort=groups()[t][0], target_id=t, ranked_by=k, ranking_templates=len(rank), judged_templates=len(rest), guided_reach=a[0], random_reach=b[0],
                             guided_change=a[1], random_change=b[1], guided_change_after_reach=rules.ratio(a[2], a[0]), random_change_after_reach=rules.ratio(b[2], b[0]),
                             note="" if a[0] or b[0] else "no reach on either side"))
    return pd.DataFrame(rows)


def validity(half: pd.DataFrame) -> pd.DataFrame:
    """Every check that decides whether the comparison can be read at all."""
    state = c.read_table(run.ROOT / "setup_state.parquet")
    old = c.read_table(run.ROOT / "archive_recheck.parquet")
    s = selection()
    rows = [dict(check="setup_state", cohort="all", item=k, n=int(v)) for k, v in state.setup_state.value_counts().items()]
    for t, g in state[state.setup_state != "equal"].groupby("target_id"):
        rows.append(dict(check="dropped_databases", cohort=groups()[t][0], item=t, n=len(g), note=";".join(sorted(g.db_id))))
    if bad_setups():                                     # stricter reading of 4.2: one bad database voids its whole block of four
        for name in ("G14", "G5V", "G7T"):
            v = values("whole_blocks", "Hist")
            rows.append(dict(check="whole_block_dropped", cohort=name, item="history L minus R, pp", n=len(cohort(name)), value=float(100 * (v["L"].S - v["R"].S).reindex(cohort(name)).mean())))
    for t, g in old.groupby("target_id"):
        rows.append(dict(check="g7t_archived_texts", cohort="G7T", item=t, n=len(g), value=float(g.equal.mean()), note=f"reached {int(g.reached.sum())}, defined {int((g.status == 'ok').sum())}"))
    for name, g in s.groupby("cohort"):
        rows += [dict(check=k, cohort=name, item="targets", n=int(v)) for k, v in (
            ("never_reached_in_pool", (g.pool_inputs_reached == 0).sum()), ("ranking_flat_everywhere", (g.flat_layers == g.layers).sum()), ("equal_budget", g.equal_budget.sum()),
            ("L_differs_from_every_R", g.L_differs_from_every_R.sum()), ("targets", len(g)))]
        rows.append(dict(check="zero_layers", cohort=name, item="layers", n=int(g.zero_layers.sum()), value=float(g.zero_layers.sum() / g.layers.sum())))
    v = s[s.env == "virtual"]
    rows.append(dict(check="virtual_against_plain_table", cohort="G5V", item="targets reached on virtual / on plain twin", n=int((v.pool_inputs_reached > 0).sum()),
                     value=float((v.twin_inputs_reached > 0).sum()), note=f"mean reach score {v.pool_reach_score.mean():.4f} / {v.twin_reach_score.mean():.4f}"))
    alarm = pool_alarms()
    for name in ("G14", "G5V", "G7T"):
        used = [(t, e) for t in cohort(name) for e in sorted({e for a, _, _, _, ids in pf.sets_of(groups()[t][1], set(sets()[t]["copy"])) if a in c.HIST for e in ids})]
        rows.append(dict(check="alarm_anywhere_in_pool", cohort=name, item="history (target, template) pairs", n=sum(k in alarm for k in used), value=rules.ratio(sum(k in alarm for k in used), len(used))))
        q = half[(half.cohort == name) & half.guided_reach.notna()]
        for m in ("reach", "change"):
            rows.append(dict(check=f"split_halves_{m}", cohort=name, item="guided / random", n=q.target_id.nunique(), value=float(q[f"guided_{m}"].mean()), note=f"random {q[f'random_{m}'].mean():.6f}"))
    return pd.DataFrame(rows)


@lru_cache(maxsize=1)
def judged() -> pd.DataFrame:
    """Every scored cell whose two reference sides hold, with its reach tier. Databases with a different setup state are left out, as everywhere."""
    from . import engine
    x = engine.events(run.ROOT / "cells", [*c.CELL, "outcome"])
    x["q_idx"] = x.q_idx.astype(int)
    f = features()[[*c.CELL, "tier", "ref_state"]]
    x = x.merge(f[f.ref_state == "holds"], on=c.CELL)
    x = x[[k not in bad_setups() for k in zip(x.target_id, x.db_id)]]
    return x.assign(cohort=x.target_id.map(lambda t: groups()[t][0]))


def reached_outcomes() -> pd.DataFrame:
    """What the mutant did on cells that pass the mutated position on the reference build."""
    x = judged()
    out = x.groupby(["cohort", "target_id", "tier", "outcome"]).size().unstack(fill_value=0).reindex(columns=["F1", "F2", "Hit", "target_unknown"], fill_value=0)
    return out.reset_index().rename_axis(None, axis=1)


def followup() -> pd.DataFrame:
    """Selected new inputs where a template moves both sides: cases for a later same-input study, never added to the F queue of this run."""
    x = judged()
    x = x[x.outcome.isin(["F2", "Hit"])]
    rows = []
    for (name, t), g in x.groupby(["cohort", "target_id"]):
        moved, hit = (set(g[g.outcome == k][c.K[1:]].itertuples(index=False, name=None)) for k in ("F2", "Hit"))
        rows.append(dict(cohort=name, target_id=t, inputs_with_f2=len(moved), databases=len({b for b, _ in moved}), templates_with_f2=g[g.outcome == "F2"].exact_id.nunique(), f2_cells=int((g.outcome == "F2").sum()),
                         inputs_with_f2_and_hit=len(moved & hit), inputs_with_f2_no_hit=len(moved - hit)))
    return pd.DataFrame(rows)


def hits() -> pd.DataFrame:
    """Every relation with a raw Hit on the new inputs."""
    conf, neut = answers()
    cat = c.read_table(c.BUILD / "catalog.parquet").set_index("exact_id")
    x = judged()
    rows = []
    for (name, e), g in x[x.outcome == "Hit"].groupby(["cohort", "exact_id"]):
        used = sorted({a for t in set(g.target_id) for a, _, _, _, ids in pf.sets_of(groups()[t][1], set(sets()[t]["copy"])) if e in ids})
        rows.append(dict(cohort=name, relation=e, targets=g.target_id.nunique(), databases=g.db_id.nunique(), hit_cells=len(g), confirmed_cells=sum(bool(conf.get(k)) for k in g[c.CELL].itertuples(index=False, name=None)),
                         neutral_targets=sum(bool(neut.get((e, t))) for t in set(g.target_id)), alarm_targets=sum((t, e) in pool_alarms() for t in set(g.target_id)), in_five_slot_sets_of=";".join(used), source=cat.sources[e], lhs=cat.lhs[e], rhs=cat.rhs[e]))
    return pd.DataFrame(rows, columns=["cohort", "relation", "targets", "databases", "hit_cells", "confirmed_cells", "neutral_targets", "alarm_targets", "in_five_slot_sets_of", "source", "lhs", "rhs"])


def common_support() -> pd.DataFrame:
    """Inside one strategy's own inputs: history against copying and against M0, as in section 5."""
    rows = defaultdict(Counter)
    for t, v in views().items():
        plan = pf.sets_of(groups()[t][1], set(sets()[t]["copy"]))
        for s, d in STRATEGIES:
            w = v.only(np.array([k in chosen()[t, s, d] for k in v.keys]))
            for b in ("Copy5", "M0"):
                left = [(x[0], x[1], x[2], x[3] / len(c.HIST), x[4]) for x in plan if x[0] in c.HIST]
                got = pf.shared(w, left, [x for x in plan if x[0] == b])
                weight = 1 / (c.FROZEN["g"]["random_draws"] if s == "R" else 1) / len(cohort(groups()[t][0]))
                for k, x in got.items():
                    rows[groups()[t][0], s, b][k] += weight * x
    return pd.DataFrame([dict(cohort=g, strategy=s, left="Hist", right=b, **{f"{k}_per_100": 100 * x[k] for k in x if not k.startswith("n_")}, **{k: x[k] for k in x if k.startswith("n_")},
                              Y_rate_left=rules.ratio(x["Y_left_in_common_O"], x["O_both"]), Y_rate_right=rules.ratio(x["Y_right_in_common_O"], x["O_both"])) for (g, s, b), x in sorted(rows.items())])


def result(table: pd.DataFrame, draws: pd.DataFrame, blocks: pd.DataFrame) -> dict:
    """Facts for the decision table."""
    def pick(name, group, a, b, m):
        r = table[(table.cohort == name) & (table.group == group) & (table.left == a) & (table.right == b) & (table.metric == m)].iloc[0]
        return {k: c.plain(r[k]) for k in ("left_value", "right_value", "difference", "missing_low", "missing_high", "n_nonzero_targets", "n_nonzero_functions", "loo_min", "loo_max", "function_equal", "binary_equal")}
    z = draws[(draws.cohort == "G14") & (draws.group == "Hist")]
    out = {f"{n}_{g}_{a}-{b}": {m: pick(n, g, a, b, m) for m in ("S", "R", "O", "Y", "S_veto")} for n in ("G14", "G5V", "G7T") for g in ("Hist", "M0", "Copy5") for a, b in CONTRASTS}
    gain = {r.cohort: [] for r in blocks.itertuples()}
    for r in blocks[(blocks.group == "Hist") & (blocks.block != "both")].itertuples():
        gain[r.cohort].append(float(r.L_minus_R_pp))
    return dict(effects=out, block_gain_pp=gain, undecided_pairs=int((scored()[1].low < scored()[1].high).sum()), draws=dict(mean=float(z.L_minus_R_pp.mean()), sd=float(z.L_minus_R_pp.std(ddof=1)), low=float(z.L_minus_R_pp.min()), high=float(z.L_minus_R_pp.max())),
                both_blocks={r.cohort: [x for x in r.strict_targets_L.split(";") if x] for r in blocks[(blocks.block == "both") & (blocks.group == "Hist")].itertuples()})
