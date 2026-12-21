"""3.5E layers 2 and 3: weighted trace tables, unknown ranges, the 87 F1-only targets, matched C against S.

Also writes coverage_check.json, costs.csv and limitations.json. Every sampled unit keeps weight N/n; a sampled unit
without a reliable trace keeps its weight as U and is never replaced.
"""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd

from . import common as c
from . import d1
from . import data as d
from . import stats, trace

DOMAINS = ["A", "B1", "B2", "Cclean", "C"]
OUT = ["F1", "F2", "Hit"]
REACHED = ["S", "C", "P"]
NEST = ["function", "target_id"]


def load_sample(save: bool = True) -> pd.DataFrame:
    f = trace.merge(save)
    f["weight"] = f.N / f.n
    meta = c.read_table(c.B3 / "tables/mutants.parquet", ["mutant_id", "function"]).set_index("mutant_id").function
    return f.assign(function=f.target_id.map(meta), reached=f.trace_tier.isin(REACHED))


def multiplicity() -> pd.DataFrame:
    """How many (batch, arm, slot, card) references of the five history arms point at one physical unit."""
    m = c.read_table(c.BUILD / "membership.parquet")
    m = m[m.eligible.astype(bool) & m.arm.isin(c.HIST)]
    s = c.read_table(c.BUILD / "scope_inputs.parquet", ["scope_id", "db_id", "q_idx", "source"])
    cards = c.read_table(c.BUILD / "cards.parquet")
    cards = cards[cards.side == "hit"][["fold", "rep", "card", "db_id", "q_idx"]]
    a = m[m.band == "A"].merge(cards, left_on=["origin_fold", "rep", "card"], right_on=["fold", "rep", "card"], validate="m:1")
    a = a.groupby(["exact_id", "target_id", "db_id", "q_idx"]).size().rename("times").reset_index().assign(domain="A")
    if s[s.source == "A"].empty:
        raise ValueError("A scopes missing")
    b = m[m.band != "A"].groupby(["band", "exact_id", "target_id"]).size().rename("times").reset_index()
    b = pd.concat([b[b.band != "C"].rename(columns={"band": "domain"}), *(b[b.band == "C"].drop(columns="band").assign(domain=x) for x in ("C", "Cclean"))])
    return a, b


def add_times(f: pd.DataFrame) -> pd.DataFrame:
    a, b = multiplicity()
    x = f[f.domain == "A"].merge(a, on=["domain", "exact_id", "target_id", "db_id", "q_idx"], how="left", validate="m:1")
    y = f[f.domain != "A"].merge(b, on=["domain", "exact_id", "target_id"], how="left", validate="m:1")
    return pd.concat([x, y]).assign(times=lambda z: z.times.fillna(0))


def support_table(f: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for dom in DOMAINS:
        g = f[f.domain == dom]
        for scope, x in [("all", g), *((f"function:{k}", v) for k, v in g.groupby("function"))]:
            u = x[x.trace_tier == "U"]
            rows.append(dict(domain=dom, scope=scope, sampled_units=len(x), represented_units=x.weight.sum(), targets=x.target_id.nunique(),
                             functions=x.function.nunique(), reliable_units=len(x) - len(u), reliable_weight_share=1 - u.weight.sum() / x.weight.sum(),
                             unknown_cont_logic=int((u.unknown_reason == "cont_logic").sum()), unknown_missing=int((u.unknown_reason == "missing_trace").sum()),
                             unknown_order=int((u.unknown_reason == "order_unstable").sum()), unknown_no_slots=int((u.unknown_reason == "no_slots").sum()),
                             from_archive=int((x.trace_source == "archive").sum()), from_new=int((x.trace_source == "new").sum()),
                             from_both=int((x.trace_source == "mixed").sum()), targets_fully_unknown=int((x.groupby("target_id").trace_tier.agg(lambda v: (v == "U").all())).sum())))
    return pd.DataFrame(rows)


def target_shares(x: pd.DataFrame, col: str, values: list, weight="weight") -> pd.DataFrame:
    """Weighted share of each value inside every target, one column per value."""
    total = x.groupby(NEST)[weight].sum()
    out = pd.DataFrame({v: x[weight].where(x[col] == v, 0.0).groupby([x[k] for k in NEST]).sum() / total for v in values})
    return out[total > 0].reset_index()


def function_equal(x: pd.DataFrame, col: str, value: str) -> float:
    return stats.nested_mean(target_shares(x, col, [value]), value, NEST)


def outcome_table(f: pd.DataFrame) -> pd.DataFrame:
    """trace_tier x outcome. Events weighted by N/n, then the same with every portfolio reference counted."""
    rows = []
    for dom in DOMAINS:
        g = f[f.domain == dom].assign(expanded=lambda z: z.weight * z.times)
        for tier in c.TIERS:
            for o in OUT:
                x = g[(g.trace_tier == tier) & (g.outcome == o)]
                whole = g[g.outcome == o]
                shares = target_shares(whole, "trace_tier", [tier]) if len(whole) else pd.DataFrame()
                rows.append(dict(domain=dom, trace_tier=tier, outcome=o, sampled=len(x), weighted=x.weight.sum(),
                                 share_of_outcome=x.weight.sum() / whole.weight.sum() if len(whole) else np.nan,
                                 share_of_defined=x.weight.sum() / g.weight.sum(), targets=x.target_id.nunique(), functions=x.function.nunique(),
                                 function_equal_share_of_outcome=stats.nested_mean(shares, tier, NEST) if len(shares) else np.nan,
                                 function_equal_functions=shares.function.nunique() if len(shares) else 0,
                                 portfolio_expanded=x.expanded.sum(),
                                 portfolio_expanded_share_of_outcome=x.expanded.sum() / whole.expanded.sum() if whole.expanded.sum() else np.nan))
    return pd.DataFrame(rows)


def rates_by_tier(f: pd.DataFrame) -> pd.DataFrame:
    """Given the tier: how often output changes, and how often a change separates the two sides."""
    rows = []
    for dom in DOMAINS:
        g = f[f.domain == dom]
        for name, tiers in [*((t, [t]) for t in c.TIERS), ("reached", REACHED), ("all", c.TIERS)]:
            x = g[g.trace_tier.isin(tiers)]
            n = {o: x[x.outcome == o].weight.sum() for o in OUT}
            total, moved = sum(n.values()), n["F2"] + n["Hit"]
            rows.append(dict(domain=dom, trace_tier=name, sampled=len(x), weighted=total, F1=n["F1"], F2=n["F2"], Hit=n["Hit"],
                             unchanged_rate=n["F1"] / total if total else np.nan, changed_rate=moved / total if total else np.nan,
                             hit_rate=n["Hit"] / total if total else np.nan, F2_share_of_changed=n["F2"] / moved if moved else np.nan,
                             hit_share_of_changed=n["Hit"] / moved if moved else np.nan, changed_targets=x[x.outcome != "F1"].target_id.nunique(),
                             changed_functions=x[x.outcome != "F1"].function.nunique()))
    return pd.DataFrame(rows)


def sampling_se(x: pd.DataFrame, flag: str) -> float:
    """Standard error of a weighted share with fixed denominator: sum of N^2 (1 - n/N) s^2 / n over F1 strata."""
    total, var = x.weight.sum(), 0.0
    for (_, _, _), g in x.groupby(["target_id", "exact_id", "outcome"]):
        big, n = g.N.iloc[0], len(g)
        if n < big:
            var += big ** 2 * (1 - n / big) * (g[flag].astype(float).var(ddof=1) if n > 1 else 0.25) / n
    return float(np.sqrt(var) / total)


def interval(total: float, reached: float, unknown: float) -> tuple[float, float]:
    """Reach share if every unknown were unreached, and if every unknown were reached."""
    return reached / total, (reached + unknown) / total


def bounds_table(f: pd.DataFrame) -> pd.DataFrame:
    rows = []
    binary = c.read_json(c.R3 / "freeze.json")["mutants_sha256"]
    keep = {}
    for dom in DOMAINS:
        for what in ("F1", "defined"):
            g = f[f.domain == dom] if what == "defined" else f[(f.domain == dom) & (f.outcome == "F1")]
            t, r, u = g.weight.sum(), g[g.reached].weight.sum(), g[g.trace_tier == "U"].weight.sum()
            low, high = interval(t, r, u)
            x = g.assign(state=np.where(g.reached, "R", np.where(g.trace_tier == "U", "U", "N")))
            s = target_shares(x, "state", ["R", "U", "N"])
            f_r, f_u = (stats.nested_mean(s, k, NEST) for k in ("R", "U"))
            s = s.assign(binary=s.target_id.map(binary))
            fn = stats.summarize(stats.by_function(s, "R", NEST), "reach", dom, what)
            keep[dom, what] = (low, high, f_r, f_r + f_u)
            rows.append(dict(comparison=dom, events=what, kind="share", sampled=len(g), weighted_total=t, reached=r, unknown=u, not_reached=t - r - u,
                             low=low, high=high, se_reached=sampling_se(g, "reached"), reliable_only=r / (t - u) if t > u else np.nan,
                             se_not_reached=sampling_se(g.assign(none=g.trace_tier == "N"), "none"),
                             function_equal_low=f_r, function_equal_high=f_r + f_u, functions=fn["n_functions"],
                             target_equal_low=s.R.mean(), target_equal_high=(s.R + s.U).mean(),
                             binary_equal_low=stats.nested_mean(s, "R", ["function", "binary", "target_id"]),
                             binary_equal_high=stats.nested_mean(s.assign(top=s.R + s.U), "top", ["function", "binary", "target_id"]),
                             function_ci_low=fn["ci_low"], function_ci_high=fn["ci_high"]))
    for a, b in (("B2", "Cclean"), ("B1", "Cclean"), ("B1", "B2"), ("A", "B1"), ("A", "Cclean")):
        for what in ("F1", "defined"):
            x, y = keep[a, what], keep[b, what]
            rows.append(dict(comparison=f"{a} - {b}", events=what, kind="difference", low=x[0] - y[1], high=x[1] - y[0],
                             function_equal_low=x[2] - y[3], function_equal_high=x[3] - y[2],
                             direction="positive" if x[0] > y[1] else "negative" if x[1] < y[0] else "undetermined",
                             function_equal_direction="positive" if x[2] > y[3] else "negative" if x[3] < y[2] else "undetermined"))
    return pd.DataFrame(rows)


def f1_targets(f: pd.DataFrame) -> pd.DataFrame:
    """One row per F1-only target: what the sample saw, then the full scan for those without a reached record."""
    t = d.targets()
    names = sorted(m for m, x in d.g122().items() if x.code.max() == c.F1)
    if len(names) != 87:
        raise ValueError("F1-only targets")
    g = f[(f.domain == "C") & f.target_id.isin(names)]
    scan = c.read_table(c.BUILD / "trace/supplement.parquet").set_index("target_id")
    rows = []
    for m in names:
        x = g[g.target_id == m]
        w = {k: x[x.trace_tier == k].weight.sum() for k in c.TIERS}
        total = sum(w.values())
        n = Counter(x.trace_tier)
        seen = any(n[k] for k in REACHED)
        s = scan.loc[m] if m in scan.index else None
        hit = s is not None and bool(s[REACHED].sum())
        if t.cont_logic[m]:
            state = "unknown_mapping"
        elif seen:
            state = "reached_in_sample"
        elif hit:
            state = "reached_in_full_scan"
        else:
            state = "never_reached_full_scan" if s is not None and s.U == 0 else "no_reach_seen_some_unknown"
        rows.append(dict(target_id=m, function=t.function[m], state=state, defined_cells=int((d.g122()[m].code == c.F1).sum()), sampled=len(x),
                         reliable_sampled=len(x) - n["U"], **{f"sampled_{k}": n[k] for k in c.TIERS}, **{f"share_{k}": w[k] / total for k in c.TIERS},
                         reach_low=sum(w[k] for k in REACHED) / total, reach_high=(sum(w[k] for k in REACHED) + w["U"]) / total,
                         scanned_cells=0 if s is None else int(s.cells), **{f"scan_{k}": 0 if s is None else int(s[k]) for k in c.TIERS}))
    return pd.DataFrame(rows)


def matched_tiers(f: pd.DataFrame) -> pd.DataFrame:
    """C against S inside one (target, input). `cluster` measured every candidate on inputs drawn without outcomes;
    `sample` uses the stratified records and only describes their shared support."""
    rows = []
    for source, dom in (("cluster_full", "cluster"), ("sampled_support", "C")):
        for a, b in (("C", "S"), ("P", "S"), ("P", "C")):
            g = f[(f.domain == dom) & f.trace_tier.isin([a, b])]
            per = g.assign(changed=g.outcome != "F1", hit=g.outcome == "Hit").groupby([*NEST, "db_id", "q_idx", "trace_tier"])[["changed", "hit"]].agg(["mean", "size"])
            z = per.unstack("trace_tier")
            base = dict(source=source, left=a, right=b)
            if ("changed", "size", a) not in z or ("changed", "size", b) not in z:
                rows.append(dict(base, inputs=0))
                continue
            z = z.dropna()
            row = dict(base, inputs=len(z), targets=z.index.get_level_values("target_id").nunique(), functions=z.index.get_level_values("function").nunique())
            for k in ("changed", "hit"):
                y = (z[k, "mean", a] - z[k, "mean", b]).rename("diff").reset_index()
                s = stats.summarize(stats.by_function(y, "diff", NEST), "matched", source, a, b, k)
                row.update({f"{k}_left_mean": z[k, "mean", a].mean(), f"{k}_right_mean": z[k, "mean", b].mean(), f"{k}_difference": s["estimate"],
                            f"{k}_ci_low": s["ci_low"], f"{k}_ci_high": s["ci_high"], f"{k}_inputs_positive": int((y["diff"] > 0).sum()),
                            f"{k}_inputs_negative": int((y["diff"] < 0).sum())})
            rows.append(row)
    return pd.DataFrame(rows)


def pair_exits() -> pd.DataFrame:
    """Candidate x target pairs by exit, per domain. One pair can serve several batches but counts once per domain."""
    s = c.read_table(c.BUILD / "pair_scores.parquet")
    function = c.read_table(c.B3 / "tables/mutants.parquet", ["mutant_id", "function"]).set_index("mutant_id").function
    m = c.read_table(c.BUILD / "membership.parquet", ["band", "target_id", "exact_id", "eligible"])
    m = m[m.eligible.astype(bool)]
    rows = []
    for dom in ("A", "B1", "B2", "Cclean"):
        if dom == "A":
            g = s[s.side == "A"]
        elif dom == "Cclean":
            g = s[s.side == "C"]
        else:
            g = s[s.side == "B"].merge(m[m.band == dom][["target_id", "exact_id"]].drop_duplicates(), on=["target_id", "exact_id"])
        g = g.assign(function=g.target_id.map(function))
        for scope, x in [("all", g), *g[g.n_hit > 0].groupby("function")]:
            rows.append(exit_row(dom, scope, g if scope == "all" else g[g.function == scope]))
    return pd.DataFrame(rows)


def exit_row(dom: str, scope: str, g: pd.DataFrame) -> dict:
    raw = g[g.n_hit > 0]
    exits = np.select([raw.covers, raw.n_ref_alarm > 0, ~raw.confirmed, raw.hardcoded], ["strict", "alarm_veto", "not_confirmed", "neutral_rule"], "other")
    n = Counter(exits)
    return dict(domain=dom, scope=scope, pairs=len(g), pairs_with_alarm=int((g.n_ref_alarm > 0).sum()), raw_hit=len(raw), alarm_veto=n["alarm_veto"],
                not_confirmed=n["not_confirmed"], neutral_rule=n["neutral_rule"], strict=n["strict"], raw_targets=raw.target_id.nunique(),
                strict_targets=g[g.covers].target_id.nunique(), strict_share_of_raw=n["strict"] / len(raw) if len(raw) else np.nan)


def background_reach(targets: pd.DataFrame) -> pd.DataFrame:
    """Background only. In each F1-only target's own databases, how many archived side texts of the 38 tracked old
    Oracles passed its location. Says whether the input pool can get there with some other template."""
    from phase2.divergence import SITES_JSON
    sites = {m: v["slots"] for m, v in c.read_json(SITES_JSON)["mutants"].items()}
    need = {}
    for m in targets.target_id:
        for b in sorted(set(d.g122()[m].db)):
            need.setdefault(str(b), []).append(m)
    total, hit, dbs, same = Counter(), Counter(), Counter(), Counter()
    for b, names in need.items():
        setup = c.read_table(c.B3 / "shards" / b / "mutants.parquet", ["mutant_id", "setup_flag", "setup_stable_mut", "mut_vs_ref_setup_equal"]).set_index("mutant_id")
        t = c.read_table(c.B3 / "shards" / b / "texts.parquet", ["cov_fwd", "cov_bwd"]).dropna()
        wanted, seen = {s for m in names for s in sites[m]}, {m: 0 for m in names}
        for text in t.cov_fwd:
            here = wanted & {int(p.split(":")[0]) for p in text.split(",")} if text else set()
            for m in names:
                seen[m] += bool(here.intersection(sites[m]))
        for m in names:
            r = setup.loc[m]
            dbs[m] += 1
            same[m] += bool(not r.setup_flag and r.setup_stable_mut and r.mut_vs_ref_setup_equal)
            total[m] += len(t)
            hit[m] += seen[m]
    out = targets[["target_id", "function", "state"]].assign(old_texts=lambda z: z.target_id.map(total), old_texts_reaching=lambda z: z.target_id.map(hit),
                                                               dbs=lambda z: z.target_id.map(dbs), dbs_with_identical_setup=lambda z: z.target_id.map(same))
    return out.assign(old_reached=out.old_texts_reaching > 0)


def weight_check(f: pd.DataFrame) -> dict:
    """Weighted totals must give back the exact full counts of F1, F2 and Hit in every domain."""
    truth = Counter()
    for m, mat in d.g122().items():
        for dom, x in (("C", mat), ("Cclean", d1.clean(m))):
            for o in OUT:
                truth[dom, o] += int((x.code == c.CODE[o]).sum())
    mem = c.read_table(c.BUILD / "membership.parquet", ["band", "target_id", "exact_id", "eligible"])
    mem = mem[mem.eligible.astype(bool) & mem.band.isin(["B1", "B2"])].drop_duplicates()
    for (band, m), g in mem.groupby(["band", "target_id"]):
        x = d1.bridge()[m]
        code = x.code[x.rows(sorted(g.exact_id))]
        for o in OUT:
            truth[band, o] += int((code == c.CODE[o]).sum())
    truth.update(("A", o) for o in d1.card_cells().values() if o in OUT)
    got = f[f.domain != "cluster"].groupby(["domain", "outcome"]).weight.sum()
    bad = {f"{k[0]}|{k[1]}": (v, got.get(k, 0)) for k, v in truth.items() if abs(v - got.get(k, 0)) > 1e-6 * max(v, 1)}
    if bad:
        raise ValueError(f"sample weights do not restore the totals: {bad}")
    return {f"{a}|{b}": v for (a, b), v in sorted(truth.items())}


def missing_table(f: pd.DataFrame) -> pd.DataFrame:
    """Expected against observed per stage. An unmeasured cell would be listed here, never counted as no hit."""
    lock = c.read_json(c.RESULTS / "plan_lock.json")["denominators"]
    r = c.read_json(c.RESULTS / "replay_summary.json")
    e = d1.new_events()
    on_cards = e.db_id.isin(d.card_dbs())
    z = c.read_json(c.RESULTS / "trace_summary.json")["measure"]
    u = f.unknown_reason
    return pd.DataFrame([dict(stage="A_cells", expected=lock["A_missing"], observed=int(on_cards.sum())),
                         dict(stage="B_cells", expected=lock["B_missing"], observed=int((~on_cards).sum())),
                         dict(stage="overlap_recheck", expected=c.FROZEN["overlap_units"], observed=r["overlap"]["units"]),
                         dict(stage="card_labels", expected=240, observed=r["cards"]["labels"]),
                         dict(stage="trace_texts", expected=z["texts_needed"], observed=z["texts_archived"] + z["texts_measured"]),
                         dict(stage="trace_units_with_record", expected=len(u), observed=int((u != "missing_trace").fillna(True).sum()))])


def gap_rows(stages: pd.DataFrame, f: pd.DataFrame) -> pd.DataFrame:
    """Every unit that stayed unknown after sampling, plus any stage whose counts do not match."""
    cols = ["stage", "scope_id", "unit_key_hash", "expected", "observed", "reason", "resume_key"]
    a = stages[stages.expected != stages.observed].assign(scope_id="all", unit_key_hash="", reason="incomplete_stage", resume_key=lambda z: z.stage)
    u = f[f.trace_tier == "U"]
    keys = [c.digest(e, t, b, int(q)) for e, t, b, q in u[["exact_id", "target_id", "db_id", "q_idx"]].itertuples(index=False, name=None)]
    b = pd.DataFrame(dict(stage="trace", scope_id=u.domain.to_numpy(), unit_key_hash=keys, expected=1, observed=0, reason=u.unknown_reason.to_numpy(), resume_key=keys))
    return pd.concat([a[cols], b[cols]], ignore_index=True)


def costs() -> pd.DataFrame:
    r, z = (c.read_json(c.RESULTS / f"{n}_summary.json") for n in ("replay", "trace"))
    rows = [dict(stage=f"replay:{k}", wall_seconds=v["wall_seconds"], worker_seconds=v.get("worker_seconds", np.nan),
                 units=v.get("observed", v.get("units", v.get("labels", v.get("alarm_events", np.nan)))), cached_units=v.get("confirm_v1", np.nan),
                 peak_rss_kib=v.get("peak_rss_kib", np.nan), retries=v.get("retried_shards", np.nan)) for k, v in r.items()]
    rows += [dict(stage=f"trace:{k}", wall_seconds=v["wall_seconds"], worker_seconds=v.get("checks", {}).get("worker_seconds", np.nan),
                  units=v.get("texts_measured", v.get("scanned_cells", v.get("units", np.nan))), cached_units=v.get("texts_archived", np.nan)) for k, v in z.items()]
    rows.append(dict(stage="model_requests", wall_seconds=0, units=0))
    return pd.DataFrame(rows)


def limitations(f: pd.DataFrame, support: pd.DataFrame) -> dict:
    s = pd.read_csv(c.RESULTS / "d1_support.csv")
    unreliable = support[(support.scope != "all") & (support.reliable_units == 0)]
    return dict(protocol=c.SPEC, retrospective="all questions were asked after the 3.5 A/B/C results were known",
                model_requests=0, functions_per_level={r.level: int(r.functions) for r in s.itertuples()},
                functions_without_reliable_trace={k: sorted(x.split(":", 1)[1] for x in g.scope) for k, g in unreliable.groupby("domain")},
                internal_state="not observed: no measurement point inside the mutated programs",
                reach="location counts on the reference build, a proxy for Reach",
                unresolved=["model sampling and history redraws are not in any interval", "B1 and B2 cover different functions",
                            "G122 excludes mutants already hit by the six baselines"])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m phase3.exp35de analyze", description=__doc__)
    ap.add_argument("--out", type=Path, default=c.RESULTS)
    out = ap.parse_args(argv).out
    f = add_times(load_sample(save=out == c.RESULTS))
    totals = weight_check(f)
    support = support_table(f)
    c.write_csv(out / "e_trace_support.csv", support)
    c.write_csv(out / "e_trace_outcomes.csv", outcome_table(f))
    c.write_csv(out / "e_rates_by_tier.csv", rates_by_tier(f))
    bounds = bounds_table(f)
    c.write_csv(out / "e_bounds.csv", bounds)
    f1 = f1_targets(f)
    c.write_csv(out / "e_f1_targets.csv", f1, ["state", "target_id"])
    c.write_csv(out / "e_background_reach.csv", background_reach(f1), ["state", "target_id"])
    c.write_csv(out / "e_matched_tiers.csv", matched_tiers(f))
    c.write_csv(out / "e_pair_exits.csv", pair_exits())
    missing = missing_table(f)
    c.write_csv(out / "costs.csv", costs())
    c.write_json(out / "limitations.json", limitations(f, support))
    c.write_json(out / "coverage_check.json", dict(stages={r.stage: dict(expected=int(r.expected), observed=int(r.observed)) for r in missing.itertuples()},
                                                  complete=bool((missing.expected == missing.observed).all()), weighted_totals_match_full_counts=totals))
    if out == c.RESULTS:
        c.write_table(c.BUILD / "missing.parquet", gap_rows(missing, f), ["stage", "scope_id", "unit_key_hash"])
    print(bounds[["comparison", "events", "low", "high", "se_reached", "function_equal_low", "function_equal_high"]].to_string())
    return 0
