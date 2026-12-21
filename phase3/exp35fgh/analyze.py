"""analyze (host): every public table, missing.json, costs.csv and decision.json from finished shards. No program is run here.

`--part` limits the work to some routes, `--out` writes to another folder so the tables can be compared byte by byte.
"""
from __future__ import annotations

import argparse
import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

from . import common as c

FLOATS = 10
# Measured once and machine dependent. Kept out of the byte comparison.
VOLATILE = ("costs.csv",)


def save(out: Path, name: str, frame: pd.DataFrame, unit: str, weighting: str) -> None:
    """Fixed column order and precision. The schema row for every table goes to schema.json."""
    path = out / name
    c.write_csv(path, frame.round(FLOATS))
    (out / "schema").mkdir(exist_ok=True)
    c.write_json(out / "schema" / f"{path.stem}.json", dict(protocol=c.SPEC, scope=name.split("_")[0].upper(), unit=unit, weighting=weighting, rows=len(frame), columns=list(frame.columns)))


def part_f(out: Path, private: Path) -> dict:
    from . import f_eval as e
    save(out, "f_support.csv", e.support(), "counts of keys, targets and relations", "each key and each target once")
    save(out, "f_replay.csv", e.replay(), "one row per old preselected relation and target", "none")
    save(out, "f_rescue_by_target.csv", e.by_target(), "keys by best status", "each key once")
    save(out, "f_shared_side.csv", e.shared(), "keys and triples with one common SQL text", "each key once")
    save(out, "f_controls.csv", e.controls(), "pairs or matched inputs", "none")
    save(out, "f_expansion.csv", e.expansion(), "keys and targets", "each key once")
    save(out, "f_relations.csv", e.relations(), "targets and keys per relation", "none")
    save(out, "f_exits.csv", e.exits(), "(relation, target) pairs", "none")
    r = e.all_rescue()
    c.write_table(private / "rescue.parquet", r, ["catalog", "scope", *c.K, "e0", "e1"])
    c.write_table(private / "f_pair_decisions.parquet", e.decisions(), ["scope", *c.X])
    x, _ = e.background()
    c.write_table(private / "f_background.parquet", x, c.K)
    return dict(e.result(), undecided_pairs=int((e.decisions().low < e.decisions().high).sum()), holes={s: int(sum((m.code == c.NOT_MEASURED).sum() for m in g.values())) for s, g in e.mats().items()})


def part_g(out: Path, private: Path) -> dict:
    from . import g_eval as e
    rows, pairs, old = e.scored()
    c.write_table(private / "g_portfolio_scores.parquet", rows, ["scope", "strategy", "draw", "target_id", "arm", "rep", "subset"])
    c.write_table(private / "g_pair_decisions.parquet", pairs, ["strategy", "draw", *c.X])
    table, draws, blocks, half = e.effects(), e.random_draws(), e.by_block(), e.halves()
    save(out, "g_pool.csv", e.pool_table(), "generated inputs", "none")
    save(out, "g_selection.csv", e.selection(), "reference scores of pools and selections", "inputs equal within a target")
    save(out, "g_effects.csv", table, "see the unit column", "arms, repeats, then targets equal; R is the mean of 20 separately scored draws")
    save(out, "g_between.csv", e.between(), "per 100 and pp", "arms, repeats, then targets equal")
    save(out, "g_conditionals.csv", e.conditionals(), "per 100 inputs and ratios of means", "numerator and denominator averaged first")
    save(out, "g_by_target.csv", e.by_target(), "fractions, differences in pp", "arms and repeats equal")
    save(out, "g_by_block.csv", blocks, "per 100 and pp", "targets equal")
    save(out, "g_random_draws.csv", draws, "per 100 and pp", "targets equal, one row per draw")
    save(out, "g_paths.csv", e.paths(), "expected number of (target, arm, repeat) sets", "draws equal")
    save(out, "g_validity.csv", e.validity(half), "see the item column", "none")
    save(out, "g_halves.csv", half, "fractions of templates x inputs", "databases equal")
    save(out, "g_support.csv", e.common_support(), "per 100 inputs and expected inputs", "targets equal")
    save(out, "g_reached_outcomes.csv", e.reached_outcomes(), "template x input cells where the reference relation holds", "none")
    save(out, "g_followup_f2.csv", e.followup(), "selected new inputs", "none")
    save(out, "g_hits.csv", e.hits(), "relations", "none")
    save(out, "g_old_relations.csv", old[old.scope == "all"].groupby(["target_id", "strategy"], as_index=False)[["old_any", "old_relations", "old_preselected"]].mean(),
         "fraction of draws", "draws equal")
    return dict(e.result(table, draws, blocks), dropped_databases=len(e.bad_setups()), changed_but_not_reached=e.unreached_changes(), selection=c.plain(e.selection().groupby("cohort")[["pool_inputs_reached", "pool_reach_score", "L_reach_score",
                "V_reach_score", "R_reach_score"]].mean().to_dict("index")), never_reached=sorted(e.selection().query("pool_inputs_reached == 0").target_id))


def part_h(out: Path, private: Path) -> dict:
    from . import h_eval as e
    scores = pd.concat([e.scores("G122"), e.scores("Gclean")] + [e.scores("G122", v) for v in e.VARIANTS], ignore_index=True)
    c.write_table(private / "h_portfolio_scores.parquet", scores, ["scope", "variant", "target_id", "arm", "rep", "subset"])
    c.write_table(private / "h_pair_decisions.parquet", pd.concat([e.decisions("G122"), e.decisions("Gclean")], ignore_index=True), ["scope", *c.X])
    common, matched, budget = e.pairwise()
    rates, paired = e.stage_rates(), pd.concat([e.paired("G122"), e.paired("Gclean"), e.paired("G122", "no_copy_exact"), e.paired("G122", "no_copy_struct"), e.paired("G122", "new_only")], ignore_index=True)
    sources, roles = e.coverage_sources()
    novelty, sens, b2 = e.novelty(), e.sensitivity(matched, budget), e.b2_table()
    save(out, "h_stage_rates.csv", rates, "per 1000 inputs, percent of targets", "inputs within a database, databases, targets, repeats, arms equal")
    save(out, "h_paired.csv", paired, "see the unit column", "per-target differences, targets equal")
    save(out, "h_shared_support.csv", e.support_table(common), "per 1000 inputs and expected inputs", "targets equal")
    save(out, "h_novelty.csv", novelty, "see columns", "as h_stage_rates")
    save(out, "h_b2_cases.csv", b2, "comparisons of one batch, target and arm", "none")
    save(out, "h_b2_pairs.csv", e.b2_cases(), "one row per template and target", "none")
    save(out, "h_sensitivity.csv", sens, "pp, per 1000 for matched O and Y", "see the check column")
    save(out, "h_sources.csv", sources, "strictly covered targets", "none")
    save(out, "h_roles.csv", roles, "slots", "none")
    save(out, "h_cells.csv", e.cell_rates(), "template cells", "slots weighted by their set")
    save(out, "h_exits.csv", e.pair_exits(), "(template, target) pairs", "each pair once")
    save(out, "h_by_target.csv", e.by_target(), "fractions, differences in pp", "arms and repeats equal")

    def line(left, right, metric, scope="G122", variant="all"):
        r = paired[(paired.left == left) & (paired.right == right) & (paired.metric == metric) & (paired.scope == scope) & (paired.variant == variant)].iloc[0]
        return {k: c.plain(r[k]) for k in ("left_value", "right_value", "difference", "missing_low", "missing_high", "ci_low", "ci_high", "loo_min", "loo_max", "loo_max_drops", "loo_min_drops", "function_equal", "binary_equal",
                                           "n_nonzero_targets", "n_nonzero_functions", "sparse")}
    odd = e.unreached_changes()
    c.write_table(private / "h_changed_but_not_reached.parquet", odd, c.CELL)
    holes = int(sum((v.code == c.NOT_MEASURED).sum() for v in e.views().values()))
    unknown = int(sum(((v.tier == c.TIER_CODE["U"]) & v.D).sum() for v in e.views().values()))
    return dict({f"{a}-{b}": {m: line(a, b, m) for m in e.PAIR_METRICS} for a, b in e.COMPARISONS}, changed_but_not_reached=len(odd), holes=holes, unknown_tier_cells=unknown,
                definable_cells=int(sum(v.D.sum() for v in e.views().values())), only_new_no_copy=sorted(sources[(sources.source == "new_only") & sources.no_copy_subset].target_id),
                new_and_no_copy=sorted(sources[sources.new_and_no_copy_subset].target_id), undecided_pairs=int((e.decisions("G122").low < e.decisions("G122").high).sum()),
                minus_copy5_after={r.variant: r.minus_copy5_pp for r in novelty[novelty.group == "Hist"].itertuples()},
                equal_slots={r.left + "-" + r.right: r.estimate for r in sens[sens.check == "matched_slots_S"].itertuples()}, strict_sources=sources.source.value_counts().to_dict())


PARTS = dict(f=part_f, g=part_g, h=part_h)


def _run(job):
    name, out, private = job
    return name, PARTS[name](Path(out), Path(private))


# ---------------------------------------------------------------- cost, missing data, decision
def costs() -> pd.DataFrame:
    """What was really executed, from the shard markers and the stage logs."""
    from . import engine
    rows = []
    for step, folder in (("pilot", "pilot/cells"), ("f_controls", "f/cells/controls"), ("f_f59", "f/cells/f59"), ("f_expand", "f/cells/expand"), ("f_f5b", "f/cells/f5b"), ("g_score", "g/cells"),
                         ("h_copy5", "h/cells")):
        s = engine.summary(c.BUILD / folder)
        rows.append(dict(step=step, logical_cells=s["observed"], reference_texts=s["ref_texts"], target_texts=s["mut_texts"], worker_seconds=s["worker_seconds"],
                         peak_rss_mib=round(s["peak_rss_kib"] / 1024), retried=s["retried"]))
    for step, name in (("g_reference", "g_reference_run.json"), ("h_trace", "h_trace_run.json")):
        s = c.read_json(c.RESULTS / name)
        s = s.get("reference", s)
        rows.append(dict(step=step, reference_texts=s.get("measured", s.get("texts")), reused_texts=s.get("reused", 0), worker_seconds=s["worker_seconds"], peak_rss_mib=round(s["peak_rss_kib"] / 1024),
                         note="each text once for rows and twice for counts"))
    for step, name in (("f", "f_score_run.json"), ("g", "g_score_run.json"), ("h", "h_score_run.json")):
        s = c.read_json(c.RESULTS / name)
        for kind in ("confirm", "neutral"):
            rows.append(dict(step=f"{step}_{kind}", logical_cells=s[kind]["asked"], new_runs=s[kind]["ran"], yes=s[kind]["yes"]))
    s = c.read_json(c.RESULTS / "f_score_run.json")["details"]
    rows.append(dict(step="f_details", logical_cells=s["start"] + s["control"] + s["other"], note="three runs each"))
    rows.append(dict(step="model_requests", logical_cells=0, note="no model was called"))
    return pd.DataFrame(rows)


def strategy_costs(out: Path) -> pd.DataFrame:
    """What each strategy would pay on its own: the same scoring budget, plus the ranking it needs. NA when nothing was gained."""
    g, effect = pd.read_csv(out / "g_conditionals.csv"), pd.read_csv(out / "g_effects.csv")
    effect = effect[(effect.group == "Hist") & (effect.metric == "S") & (effect.right == "R")].set_index(["cohort", "left"])
    ref = c.read_json(c.RESULTS / "g_reference_run.json")["reference"]
    x = g[g.group == "Hist"][["cohort", "strategy", "sides"]].rename(columns={"sides": "scoring_sides_per_target"})
    x["pool_texts_run_for_ranking_all_targets"] = [0 if s == "R" else ref["texts"] for s in x.strategy]
    x["count_runs_per_text"] = [2 if s == "L" else 0 for s in x.strategy]
    gain = [0.0 if s == "R" else effect.difference[k, s] * effect.n_targets[k, s] / 100 for k, s in zip(x.cohort, x.strategy)]
    x["extra_strict_targets_over_R"] = gain
    runs = x.pool_texts_run_for_ranking_all_targets * (1 + x.count_runs_per_text)
    x["ranking_runs_per_extra_target"] = [r / k if k > 0 else np.nan for r, k in zip(runs, gain)]
    return x


def missing(facts: dict) -> dict:
    """Every hole, with what it can and cannot change."""
    runs = {p.stem: c.read_json(p) for p in sorted(c.RESULTS.glob("*_run.json"))}
    trace = runs["h_trace_run"]
    return dict(protocol=c.SPEC, f_cells_not_measured=facts["f"]["holes"], h_cells_not_measured=facts["h"]["holes"], g_target_databases_dropped=facts["g"]["dropped_databases"],
                h_unknown_tier=dict(cells=facts["h"]["unknown_tier_cells"], definable=facts["h"]["definable_cells"], meaning="reach rates get an upper value that counts these as reached"),
                h_count_shards=dict(expected=trace["expected"], observed=trace["observed"]),
                unfinished_shards=[p.relative_to(c.BUILD).as_posix() for d in ("f/cells", "g/cells", "g/ref", "h/cells", "h/trace") for p in sorted((c.BUILD / d).rglob("*"))
                                   if p.suffix in (".parquet", ".npz") and not p.with_suffix(".done").exists()],
                changed_but_not_reached=dict(g=facts["g"]["changed_but_not_reached"], h=facts["h"]["changed_but_not_reached"]),
                undecided_pairs={k: facts[k]["undecided_pairs"] for k in ("f", "g", "h")},
                groups_not_run=[k for k, d in (("F", "f/cells/f59"), ("F_expand", "f/cells/expand"), ("F5B", "f/cells/f5b"), ("G", "g/cells"), ("H", "h/cells")) if not list((c.BUILD / d).glob("*.done"))])


def decision(facts: dict) -> dict:
    """The decision table of section 10, evaluated by rule. Words are fixed here, numbers come from the tables."""
    s = c.FROZEN["stats"]
    f, g, h = facts["f"], facts["g"], facts["h"]
    copy, none = h["Hist-Copy5"]["S"], h["Hist-M0"]["S"]
    main, v, m0 = (g["effects"][k]["S"] for k in ("G14_Hist_L-R", "G14_Hist_L-V", "G14_M0_L-R"))
    reach, change = g["effects"]["G14_Hist_L-R"]["R"], g["effects"]["G14_Hist_L-R"]["O"]
    fixed = max(f["main"]["fixed_side_functions"], f["expand"]["fixed_side_functions"])
    after, equal = h["minus_copy5_after"], h["equal_slots"]
    exits = f["raw_hit_pair_exits"]
    lost, blocks = exits.get("ref_veto", 0) + exits.get("neutral", 0), g["block_gain_pp"]["G14"]
    rows = [
        dict(row="history_generation", met=bool(min(copy["difference"], copy["missing_low"]) >= s["practical_pp"] and none["difference"] > 0 and (copy["ci_low"] or 0) > 0 and copy["n_nonzero_functions"] >= s["min_functions"]
                                                and copy["loo_min"] > 0 and h["only_new_no_copy"]),
             facts=dict(hist_minus_copy5_pp=copy["difference"], ci=[copy["ci_low"], copy["ci_high"]], functions=copy["n_nonzero_functions"], loo=[copy["loo_min"], copy["loo_max"]],
                        hist_minus_m0_pp=none["difference"], targets_only_by_new=h["only_new_no_copy"])),
        dict(row="light_history_or_copy", met=bool(after["no_copy_struct"] <= 0 or (none["difference"] > 0 and equal["Hist-M0"] <= 0)),
             facts=dict(hist_without_copies_minus_copy5_pp=after["no_copy_struct"], hist_minus_m0_equal_slots_pp=equal["Hist-M0"], valid_slots_hist=h["Hist-M0"]["slots"]["left_value"], valid_slots_m0=h["Hist-M0"]["slots"]["right_value"], hist_minus_copy5_pp=copy["difference"])),
        dict(row="keep_the_deviating_side", met=bool(fixed >= 2 and not copy["difference"] > 0), facts=dict(rescued_targets=f["main"]["rescued_targets"], fixed_side_functions=fixed,
                                                                                                         expand_rescued=f["expand"]["rescued_targets"])),
        dict(row="input_conditions", met=bool(main["difference"] > 0 and v["difference"] > 0 and main["missing_low"] > 0 and m0["difference"] > 0 and len(blocks) == 2 and min(blocks) > 0),
             facts=dict(L_minus_R_pp=main["difference"], L_minus_V_pp=v["difference"], m0_L_minus_R_pp=m0["difference"], block_gain_pp=blocks, strict_in_both_blocks=g["both_blocks"]["G14"])),
        dict(row="split_transmission_and_library", met=bool(reach["difference"] > 0 and change["difference"] <= 0 and f["main"]["comparable_keys"] == 0),
             facts=dict(comparable_keys=f["main"]["comparable_keys"], reach_per_100=reach["difference"], change_per_100=change["difference"], shared_keys=f["main"]["shared_keys"])),
        dict(row="check_validator_and_preconditions", met=bool(f["F"] < 0.05 and lost > sum(exits.values()) / 2),
             facts=dict(raw_hit_pair_exits=exits, raw_hit_targets=f["main"]["raw_hit_targets"], rescued_targets=f["main"]["rescued_targets"])),
        dict(row="more_independent_cases", met=bool(copy["sparse"] or f["main"]["rescued_functions"] < s["min_functions"] or main["n_nonzero_functions"] < 2),
             facts=dict(h_functions_with_difference=copy["n_nonzero_functions"], f_rescued_functions=f["main"]["rescued_functions"], g_functions_with_difference=main["n_nonzero_functions"])),
    ]
    warn = dict(alarm_rate=None, cost=None)
    t = pd.read_csv(facts["out"] + "/h_stage_rates.csv")
    t = t[(t.scope == "G122") & (t.variant == "all")].set_index("group")
    warn["alarm_rate"] = {k: bool(100 * (t.alarm_rate[k] - t.alarm_rate["Copy5"]) > s["alarm_warn_pp"]) for k in ("Hist", *c.HIST)}
    warn["cost"] = {k: bool(t.sides[k] / t.sides["Copy5"] > s["cost_warn_ratio"]) for k in ("Hist", *c.HIST)}
    return dict(protocol=c.SPEC, primary=dict(F=f["F"], G_pp=main["difference"], H_pp=copy["difference"]), rows=rows, warnings=warn, f=f["main"], f_expand=f["expand"], f_expand_never_misfires=f["expand_never_misfires"], f4=f["f4"], f_gclean=f["gclean"],
                f5b=f["f5b"], background=f["background"], old_panel=f["old_panel"], g_draws=g["draws"], g_both_blocks=g["both_blocks"], g_never_reached=g["never_reached"], h_new_and_no_copy=h["new_and_no_copy"],
                h_strict_sources=h["strict_sources"])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m phase3.exp35fgh analyze", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--part", choices=[*PARTS, "all"], default="all")
    ap.add_argument("--out", default=str(c.RESULTS), help="folder for public tables (default: the results folder)")
    ap.add_argument("--private", default=str(c.BUILD / "analysis"), help="folder for private tables")
    a = ap.parse_args(argv)
    c.need_lock("design"), c.need_lock("selection")
    out, private = Path(a.out), Path(a.private)
    out.mkdir(parents=True, exist_ok=True), private.mkdir(parents=True, exist_ok=True)
    names = list(PARTS) if a.part == "all" else [a.part]
    with ProcessPoolExecutor(len(names)) as pool:
        facts = dict(pool.map(_run, [(n, str(out), str(private)) for n in names]))
    for n, x in facts.items():
        c.write_json(private / f"facts_{n}.json", x)
    if a.part == "all":
        save(out, "costs.csv", costs(), "executions", "none")
        save(out, "g_strategy_costs.csv", strategy_costs(out), "query executions", "targets equal")
        c.write_json(out / "missing.json", missing(facts))
        c.write_json(out / "decision.json", decision(dict(facts, out=str(out))))
        print(json.dumps(c.read_json(out / "decision.json")["primary"]))
    return 0
