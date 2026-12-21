"""Synthetic checks for OracleEvo 3.5 analyze (design 7, spec section 8)."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from phase3.exp35 import analyze, common


def _scores(rows):
    return pd.DataFrame(rows)


def _pair(target, rep, arm, value, cluster, function, fold=0):
    return {"target_id": target, "fold": fold, "rep": rep, "arm": arm, "value": value,
            "cluster_id": cluster, "function": function}


def test_identical_arms_are_zero():
    rows = []
    for rep in range(3):
        for target, cluster in (("a", "c0"), ("b", "c1")):
            value = 1 if target == "a" else 0
            rows.append(_pair(target, rep, "X", value, cluster, cluster))
            rows.append(_pair(target, rep, "Y", value, cluster, cluster))
    scores = _scores(rows)
    delta = analyze.paired(scores, "X", "Y")
    cells = analyze.four_cells(scores, "X", "Y")
    assert list(delta) == [0.0, 0.0]
    assert cells["n10"] == 0 and cells["n01"] == 0
    assert cells["n11"] + cells["n00"] == 6


def test_swap_changes_sign_and_interval():
    rows = []
    for rep in range(3):
        rows.append(_pair("a", rep, "X", 1, "c0", "c0"))
        rows.append(_pair("a", rep, "Y", 0, "c0", "c0"))
        rows.append(_pair("b", rep, "X", 0, "c1", "c1"))
        rows.append(_pair("b", rep, "Y", 0, "c1", "c1"))
    scores = _scores(rows)
    names = ["c0", "c1"]
    idx = analyze.bootstrap_indices(2, 40, 20261216)
    left = analyze.summarize(scores, "X", "Y", idx, names)
    right = analyze.summarize(scores, "Y", "X", idx, names)
    assert left["delta_pp"] == pytest.approx(-right["delta_pp"])
    assert left["n10"] == right["n01"] and left["n01"] == right["n10"]
    assert left["ci_low_pp"] == pytest.approx(-right["ci_high_pp"])
    assert left["ci_high_pp"] == pytest.approx(-right["ci_low_pp"])


def test_four_cells_match_paired_difference():
    rows = []
    for rep, (x, y) in enumerate(((1, 0), (0, 1), (1, 1))):
        rows.append(_pair("a", rep, "X", x, "c0", "c0"))
        rows.append(_pair("a", rep, "Y", y, "c0", "c0"))
    scores = _scores(rows)
    delta = analyze.paired(scores, "X", "Y")
    cells = analyze.four_cells(scores, "X", "Y")
    assert cells["n10"] - cells["n01"] == pytest.approx(float(delta.sum()) * 3)


def test_hand_example_17_against_6():
    wins = {(0, i) for i in range(10)} | {(1, i) for i in range(7)}
    losses = {(2, i) for i in range(6)}
    rows = []
    for rep in range(3):
        for i in range(122):
            cluster = f"f{i % 21:02d}"
            x = 1 if (rep, i) in wins else 0
            y = 1 if (rep, i) in losses else 0
            rows.append(_pair(f"t{i:03d}", rep, "X", x, cluster, cluster, fold=i % 5))
            rows.append(_pair(f"t{i:03d}", rep, "Y", y, cluster, cluster, fold=i % 5))
    scores = _scores(rows)
    delta = analyze.paired(scores, "X", "Y")
    cells = analyze.four_cells(scores, "X", "Y")
    assert cells["n10"] == 17 and cells["n01"] == 6
    assert cells["n11"] + cells["n10"] + cells["n01"] + cells["n00"] == 366
    assert sum(item["n11"] + item["n10"] + item["n01"] + item["n00"] for item in cells["per_rep"]) == 366
    assert round(100 * float(delta.sum()) / 122, 4) == 3.0055
    assert round((cells["n10"] - cells["n01"]) / 3, 2) == 3.67
    names = [f"f{i:02d}" for i in range(21)]
    summary = analyze.summarize(scores, "X", "Y", analyze.bootstrap_indices(21, 20, 20261216), names)
    assert round(summary["delta_pp"], 4) == 3.0055
    assert round(summary["mean_targets_per_round"], 2) == 3.67


def test_duplicate_target_rows_do_not_change_the_result():
    rows = [_pair("a", 0, "X", 1, "c", "c"), _pair("a", 0, "Y", 0, "c", "c")]
    once = _scores(rows)
    twice = pd.concat([once, once], ignore_index=True)
    assert analyze.paired(once, "X", "Y").tolist() == analyze.paired(twice, "X", "Y").tolist()
    assert analyze.four_cells(once, "X", "Y")["n_obs"] == analyze.four_cells(twice, "X", "Y")["n_obs"] == 1
    clash = pd.concat([once, once.assign(value=1 - once["value"])], ignore_index=True)
    with pytest.raises(ValueError, match="conflicting"):
        analyze.paired(clash, "X", "Y")


def test_bootstrap_keeps_whole_clusters_and_weights_targets():
    # P has two targets, N has one. Drawing both clusters must keep every target:
    # (-10 + 1 + 3) / 3 = -2. Equal cluster weights would give (-10 + 2) / 2 = -4.
    values = np.array([1.0, 3.0, -10.0])
    clusters = np.array(["P", "P", "N"])
    both = np.array([[0, 1]])
    lo, hi = analyze.cluster_ci(values, clusters, both, ["N", "P"])
    assert lo == pytest.approx(-2) and hi == pytest.approx(-2)
    twice = np.array([[1, 1]])
    lo, hi = analyze.cluster_ci(values, clusters, twice, ["N", "P"])
    assert lo == pytest.approx(2) and hi == pytest.approx(2)
    # Same-size clusters only produce whole-cluster mixtures.
    paired = np.array([1.0, 1.0, -1.0, -1.0])
    labels = np.array(["P", "P", "N", "N"])
    idx = analyze.bootstrap_indices(2, 30, 7)
    draws = analyze.bootstrap_deltas(paired, labels, idx, ["N", "P"])
    assert set(np.round(draws, 6)).issubset({-1.0, 0.0, 1.0})


def test_bootstrap_seed_is_repeatable():
    first = analyze.bootstrap_indices(21, 15, 20261216)
    second = analyze.bootstrap_indices(21, 15, 20261216)
    other = analyze.bootstrap_indices(21, 15, 20261217)
    assert first.shape == (15, 21)
    assert np.array_equal(first, second)
    assert not np.array_equal(first, other)


def _view(**kw):
    base = dict(delta_pp=5, ci_low_pp=1, ci_high_pp=8, positive_folds=5, positive_reps=3,
                drop_top_pp=2, n_functions_net=6, all_zero=False)
    base.update(kw)
    return analyze.ContrastView(**base)


def test_decide_four_levels_and_controls():
    strong = analyze.decide("A", _view(), new_increment_delta=0.02, budget_delta_pp=1)
    assert strong["level"] == "strong" and strong["tags"] == []
    expand = analyze.decide("A", _view(ci_low_pp=-0.1), new_increment_delta=0.02, budget_delta_pp=1)
    assert expand["level"] == "expand"
    hold = analyze.decide(
        "A", _view(delta_pp=1, ci_low_pp=0.2, ci_high_pp=2.5, drop_top_pp=0.4),
        new_increment_delta=0.01, budget_delta_pp=0.5)
    assert hold["level"] == "hold"
    insufficient = analyze.decide(
        "A", _view(delta_pp=4, ci_low_pp=-1, ci_high_pp=9, positive_folds=2, positive_reps=1,
                   drop_top_pp=1, n_functions_net=6),
        new_increment_delta=0.02, budget_delta_pp=1)
    assert insufficient["level"] == "insufficient"
    # B needs the shuffled arm to be positive, and strong also needs that arm's interval above 0.
    blocked = analyze.decide(
        "B", _view(), new_increment_delta=0.02, budget_delta_pp=1,
        control=_view(delta_pp=0, ci_low_pp=-1, ci_high_pp=1))
    assert blocked["level"] == "insufficient"
    almost = analyze.decide(
        "C", _view(), new_increment_delta=0.02, budget_delta_pp=1,
        control=_view(delta_pp=1, ci_low_pp=-0.2))
    assert almost["level"] == "expand"
    with pytest.raises(ValueError, match="negative control"):
        analyze.decide("B", _view(), new_increment_delta=0.02)


def test_decide_reuse_budget_and_sparse_tags():
    reuse = analyze.decide("A", _view(), new_increment_delta=0, budget_delta_pp=1)
    assert reuse["level"] == "hold" and "reuse_only" in reuse["tags"]
    vanished = analyze.decide(
        "A", _view(), new_increment_delta=0.02, budget_delta_pp=0, cost_ratio=2)
    assert vanished["level"] == "hold" and "budget_vanishes" in vanished["tags"]
    assert "cost" in vanished["warnings"] and vanished["level"] != "strong"
    zeros = analyze.decide(
        "A", _view(delta_pp=0, ci_low_pp=0, ci_high_pp=0, positive_folds=0, positive_reps=0,
                   drop_top_pp=0, n_functions_net=0, all_zero=True),
        new_increment_delta=0, budget_delta_pp=0)
    assert "sparse" in zeros["tags"]
    thin = analyze.decide(
        "A", _view(delta_pp=4, ci_low_pp=-2, ci_high_pp=10, positive_folds=2, positive_reps=1,
                   n_functions_net=2),
        new_increment_delta=0.01, budget_delta_pp=1)
    assert thin["level"] == "insufficient" and "sparse" in thin["tags"]
    flagged = analyze.decide("A", _view(), new_increment_delta=0.02, budget_delta_pp=1,
                             mechanism_ok=False, alarm_diff_pp=0.8)
    assert flagged["level"] == "strong"
    assert "weak_control" in flagged["tags"] and "alarm" in flagged["warnings"]


def _pattern_stats(**overrides):
    def cell(delta=0, lo=0, folds=0, reps=0):
        return {"delta_pp": delta, "ci_low_pp": lo, "positive_folds": folds, "positive_reps": reps}

    stats = {"G122": {}, "D25": {}, "effective_new": 4, "eligible_reuse": 1,
             "coverage": {arm: 0.2 for arm in common.ARMS}}
    for cohort in ("G122", "D25"):
        for contrast in ("M2-M1", "M3-M2", "M3-M3S", "M4-M3", "M5-M4", "M5-M5S"):
            stats[cohort][contrast] = {"any_strict": cell(), "new_increment": cell()}
    for key, value in overrides.items():
        cohort, contrast, metric = key.split("|")
        stats[cohort][contrast][metric].update(value)
    return stats


def test_patterns_match_table_rows():
    quiet = analyze.patterns(_pattern_stats())
    assert [row["matched"] for row in quiet] == [False] * 9
    assert [row["id"] for row in quiet if row["id"].startswith("g122_not_d25")] == [
        "g122_not_d25_A", "g122_not_d25_B", "g122_not_d25_C"]
    assert all(row["definition"] for row in quiet)
    paired = _pattern_stats(**{
        "G122|M3-M2|any_strict": {"delta_pp": 4, "ci_low_pp": 1, "positive_folds": 4, "positive_reps": 3},
        "G122|M3-M3S|any_strict": {"delta_pp": 2, "ci_low_pp": 0.5, "positive_folds": 4, "positive_reps": 2},
        "G122|M3-M2|new_increment": {"delta_pp": 1, "ci_low_pp": 0.2},
    })
    hit = {row["id"]: row["matched"] for row in analyze.patterns(paired)}
    assert hit["verify_pairing"] and not hit["keep_simple_list"]
    real = _pattern_stats(**{
        "G122|M3-M2|any_strict": {"delta_pp": 4, "ci_low_pp": 1},
        "D25|M3-M2|any_strict": {"delta_pp": -1, "ci_low_pp": -2},
    })
    hit = {row["id"]: row["matched"] for row in analyze.patterns(real)}
    assert hit["g122_not_d25_B"]
    assert not hit["g122_not_d25_A"] and not hit["g122_not_d25_C"]
    empty = _pattern_stats()
    empty["effective_new"] = 0
    empty["eligible_reuse"] = 3
    hit = {row["id"]: row["matched"] for row in analyze.patterns(empty)}
    assert hit["all_hard_or_reuse"]


def test_help_exits_zero():
    assert analyze.main(["--help"]) == 0


# ---------------------------------------------------------------- synthetic results tree


COVERED = {
    "M0": set(), "M1": {"T1"}, "M2": {"T1", "T2"}, "M3": {"T1", "T2", "T3"},
    "M3S": {"T1"}, "M4": {"T1", "T2", "T3"}, "M5": {"T1", "T2", "T3", "T4"},
    "M5S": {"T1", "T2", "T3"},
}
G122 = {"T1": ("fnA", 0), "T2": ("fnA", 0), "T3": ("fnB", 1), "T4": ("fnB", 1)}
D25 = {"R1": ("fnX", "c1"), "R2": ("fnY", "c2")}


def _metric_block(y):
    return {
        "any_strict": y, "new_only": y, "reuse_only": 0, "old_or_unknown_only": 0, "new_increment": y,
        "new_only_exact": y, "old_or_unknown_only_exact": 0, "new_increment_exact": y, "unstable_only": 0,
        "n_unknown": 0, "n_ref_defined": 0, "n_ref_alarm": 0, "cost_units": 0,
    }


def build_synth(root):
    """A tiny complete results directory. Not a real 3.5 run."""
    root.mkdir(parents=True, exist_ok=True)
    score_rows = []
    for variant in ("main", "six_def", "excl_card_db", "budget"):
        for eligibility in ("main", "half"):
            for target, (function, fold) in G122.items():
                for rep in range(3):
                    for arm in common.ARMS:
                        y = int(target in COVERED[arm])
                        n_inputs, n_app = 10, 8
                        if variant == "six_def" and target == "T4":
                            y, n_inputs, n_app = 0, 0, 0
                        if variant == "excl_card_db" and target == "T4":
                            n_inputs, n_app = 0, 0
                        score_rows.append({
                            "cohort": "G122", "variant": variant, "eligibility": eligibility,
                            "fold": fold, "rep": rep, "arm": arm, "target_id": target,
                            "cluster_id": function, "n_inputs": n_inputs, "n_applicable": n_app,
                            **_metric_block(y),
                        })
    for eligibility in ("main", "half"):
        for target, (function, cluster) in D25.items():
            for fold in range(5):
                for rep in range(3):
                    for arm in common.ARMS:
                        score_rows.append({
                            "cohort": "D25", "variant": "main", "eligibility": eligibility,
                            "fold": fold, "rep": rep, "arm": arm, "target_id": target,
                            "cluster_id": cluster, "n_inputs": 4, "n_applicable": 4,
                            **_metric_block(0),
                        })
    pd.DataFrame(score_rows).to_parquet(root / "target_scores.parquet", index=False)

    budget = []
    for eligibility in ("main", "half"):
        for target, (function, fold) in G122.items():
            for rep in range(3):
                for arm in common.ARMS:
                    budget.append({
                        "fold": fold, "rep": rep, "arm": arm, "eligibility": eligibility,
                        "target_id": target, "units_used": 4, "cap": 40,
                        "covered": int(target in COVERED[arm]), "n_ref_alarm_prefix": 0,
                    })
    pd.DataFrame(budget).to_parquet(root / "budget_target.parquet", index=False)

    requests = []
    slots = []
    for fold in (0, 1):
        for rep in range(3):
            for arm in common.ARMS:
                rid = common.request_id(fold, rep, arm)
                requests.append({
                    "protocol": common.PROTOCOL, "fold": fold, "rep": rep, "arm": arm,
                    "request_id": rid, "input_tokens": 100, "output_tokens": 50,
                    "latency_ms": 10, "cost_usd": 0.01, "status": "received",
                })
                for slot in range(1, 6):
                    bad = arm == "M0" and slot == 5
                    slots.append({
                        "request_id": rid, "fold": fold, "rep": rep, "arm": arm, "slot": slot,
                        "parse_status": "bad_schema" if bad else "ok",
                        "novelty": "" if bad else "new",
                        "duplicate_of": "",
                        "verdict": "" if bad else "passed",
                        "eligible": not bad,
                        "exact_id": "" if bad else f"{arm}-{slot}",
                        "reason": "bad_schema" if bad else "",
                    })
    common.write_jsonl(root / "requests.jsonl", requests)
    pd.DataFrame(slots).to_parquet(root / "validation.parquet", index=False)

    candidates = []
    exact_ids = sorted({row["exact_id"] for row in slots if row["eligible"]})
    for cohort, targets in (("G122", list(G122)), ("D25", list(D25))):
        for exact_id in exact_ids:
            alarm = 1 if exact_id == "M5-1" else 0
            for target in targets:
                candidates.append({
                    "cohort": cohort, "variant": "main", "batch": "", "exact_id": exact_id,
                    "target_id": target, "n_ref_defined": 10, "n_ref_alarm": alarm,
                    "covers": False,
                })
    pd.DataFrame(candidates).to_parquet(root / "candidate_target.parquet", index=False)

    elig = []
    for target, (function, fold) in G122.items():
        elig.append({"cohort": "G122", "target_id": target, "function": function, "fold": fold,
                     "cluster_id": function, "status": "G122", "old_zero56": target == "T1"})
    for target, (function, cluster) in D25.items():
        elig.append({"cohort": "D25", "target_id": target, "function": function, "fold": "",
                     "cluster_id": cluster, "status": "D25", "old_zero56": False})
    pd.DataFrame(elig).to_csv(root / "eligibility.csv", index=False)
    checks = [{"fold": fold, "rep": rep, "mechanism_ok": True} for fold in (0, 1) for rep in range(3)]
    pd.DataFrame(checks).to_csv(root / "shuffle_checks.csv", index=False)
    pd.DataFrame([{"fold": 0, "n_eval_targets": 2}]).to_csv(root / "folds.csv", index=False)
    common.atomic_write_json(root / "manifest.json", {"protocol": common.PROTOCOL})
    per_arm = sum(1 for row in requests if row["arm"] == "M0")
    cost_rows = []
    for arm in common.ARMS:
        cost_rows.append({
            "arm": arm, "n_requests": per_arm, "input_tokens": per_arm * 100,
            "output_tokens": per_arm * 50, "gen_seconds": float(per_arm),
            "validation_cases": 10, "logical_checks": 120, "n_query_texts": 8,
            "cache_hits": 2, "n_timeout": 0, "n_crash": 0, "n_budget": 0,
            "peak_memory_mb": 64, "wall_seconds": float(per_arm),
        })
    pd.DataFrame(cost_rows).to_csv(root / "costs.csv", index=False)


def test_cancelled_integer_net_is_not_strong():
    # Nets +3, -2, -1. The float sum of the three means is about 5.55e-17.
    plan = {
        "a": ((1, 0), (1, 0), (1, 0)),
        "b": ((0, 1), (0, 1), (0, 0)),
        "c": ((0, 1), (0, 0), (0, 0)),
    }
    rows = []
    for target, pairs in plan.items():
        for rep, (x, y) in enumerate(pairs):
            rows.append(_pair(target, rep, "X", x, target, target))
            rows.append(_pair(target, rep, "Y", y, target, target))
    scores = _scores(rows)
    assert float(analyze.paired(scores, "X", "Y").sum()) > 0
    summary = analyze.summarize(
        scores, "X", "Y", analyze.bootstrap_indices(3, 20, 20261216), ["a", "b", "c"])
    assert summary["delta"] == 0.0
    assert summary["n10"] - summary["n01"] == 0
    decided = analyze.decide(
        "A", _view(), new_increment_delta=summary["delta_pp"], budget_delta_pp=1)
    assert decided["level"] == "hold"
    assert "reuse_only" in decided["tags"]


def test_alarm_counts_only_the_slot_fold_and_empty_requests():
    elig = pd.DataFrame([
        {"cohort": "G122", "status": "G122", "target_id": "t0", "fold": 0,
         "function": "f0", "cluster_id": "f0", "old_zero56": False},
        {"cohort": "G122", "status": "G122", "target_id": "t2", "fold": 2,
         "function": "f2", "cluster_id": "f2", "old_zero56": False},
        {"cohort": "G122", "status": "G122", "target_id": "t4", "fold": 4,
         "function": "f4", "cluster_id": "f4", "old_zero56": False},
        {"cohort": "D25", "status": "D25", "target_id": "r1", "fold": "",
         "function": None, "cluster_id": "c1", "old_zero56": False},
        {"cohort": "D25", "status": "D25", "target_id": "r2", "fold": "",
         "function": None, "cluster_id": "c2", "old_zero56": False},
    ])
    cand = []
    for target, alarm in (("t0", 5), ("t2", 1), ("t4", 0)):
        cand.append({"cohort": "G122", "variant": "main", "exact_id": "E", "target_id": target,
                     "n_ref_defined": 10, "n_ref_alarm": alarm})
    for target, alarm in (("r1", 3), ("r2", 4)):
        cand.append({"cohort": "D25", "variant": "main", "exact_id": "E", "target_id": target,
                     "n_ref_defined": 10, "n_ref_alarm": alarm})
    slots = []

    def add(rid, fold, arm, exact, eligible_slot):
        for slot in range(1, 6):
            on = eligible_slot and slot == 1
            slots.append({"request_id": rid, "fold": fold, "arm": arm, "slot": slot,
                          "exact_id": exact if on else "", "eligible": on})

    add("m0-0", 0, "M0", "", False)
    add("m0-1", 0, "M0", "", False)
    add("m1-0", 0, "M1", "", False)
    add("m1-2", 2, "M1", "E", True)
    add("m1-4", 4, "M1", "E", True)
    rows = analyze._candidate_alarm(pd.DataFrame(slots), pd.DataFrame(cand), elig)

    def one(cohort, arm, stat):
        found = [row for row in rows if row["cohort"] == cohort and row["arm"] == arm and row["stat"] == stat]
        assert len(found) == 1
        return found[0]

    g122 = one("G122", "M1", "alarms_per_5slots")
    assert g122["numerator"] == 1
    assert g122["denominator"] == 3
    m0 = one("G122", "M0", "alarms_per_5slots")
    assert m0["numerator"] == 0 and m0["denominator"] == 2 and m0["value"] == 0
    one("D25", "M0", "alarms_per_5slots")
    d25 = one("D25", "M1", "alarms_per_5slots")
    assert d25["numerator"] == 14
    assert d25["denominator"] == 3


def test_incomplete_g122_and_d25_grids_raise():
    fold_of = pd.Series({"t": 0})
    rows = [{"target_id": "t", "fold": 0, "rep": rep, "arm": arm}
            for rep in range(3) for arm in common.ARMS]
    full = pd.DataFrame(rows)
    analyze._assert_grid(full, "G122", fold_of)
    with pytest.raises(ValueError, match="incomplete"):
        analyze._assert_grid(full[full["rep"] != 2], "G122", fold_of)
    d25 = pd.DataFrame([
        {"target_id": "r", "fold": fold, "rep": rep, "arm": arm}
        for fold in range(5) for rep in range(3) for arm in common.ARMS
    ])
    analyze._assert_grid(d25, "D25")
    with pytest.raises(ValueError, match="incomplete"):
        analyze._assert_grid(d25.iloc[:-1], "D25")


def test_tampered_budget_coverage_raises():
    rows = []
    for eligibility in ("main", "half"):
        for rep in range(3):
            for arm in common.ARMS:
                rows.append({"fold": 0, "rep": rep, "arm": arm, "eligibility": eligibility,
                             "target_id": "t", "covered": 1, "n_ref_alarm_prefix": 2,
                             "cohort": "G122", "variant": "budget", "any_strict": 1, "n_ref_alarm": 2})
    frame = pd.DataFrame(rows)
    analyze._check_budget_scores(frame, frame)
    tampered = frame.copy()
    tampered.loc[0, "covered"] = 0
    with pytest.raises(ValueError, match="covered"):
        analyze._check_budget_scores(tampered, frame)


def test_shared_wall_clock_does_not_change_the_cost_ratio():
    requests = {
        "M1": {"n": 2, "input_tokens": 10.0, "output_tokens": 30.0, "cost_usd": 0.0},
        "M2": {"n": 2, "input_tokens": 10.0, "output_tokens": 10.0, "cost_usd": 0.0},
    }
    for wall_name in ("wall_seconds", "wall_seconds_shared"):
        costs = pd.DataFrame([
            {"arm": "M1", "n_requests": 2, "logical_sides": 200, wall_name: 50,
             "output_tokens": 30, "input_tokens": 10},
            {"arm": "M2", "n_requests": 2, "logical_sides": 100, wall_name: 50,
             "output_tokens": 10, "input_tokens": 10},
        ])
        rows = analyze._cost_rows(costs, requests)
        assert analyze._pair_ratio(rows, "logical_sides_per_5slots", "M1", "M2") == pytest.approx(2)
        assert analyze._pair_ratio(rows, "wall_per_5slots", "M1", "M2") == pytest.approx(1)
        assert analyze._pair_ratio(rows, "output_tokens_per_5slots", "M1", "M2") == pytest.approx(3)


def test_lofo_all_zero_and_positive_to_zero():
    labels = pd.Series({"a": "f", "b": "g"})
    zero = analyze.lofo(pd.Series({"a": 0.0, "b": 0.0}), labels)
    assert zero["min"] == 0 and zero["max"] == 0 and zero["drop_top_flips"] is False
    faded = analyze.lofo(pd.Series({"a": 1.0, "b": 0.0}), labels)
    assert faded["drop_top"] == 0
    assert faded["drop_top_flips"] is False
    assert faded["dropped"] == "f"


def test_d25_lofo_uses_fix_clusters():
    elig = pd.DataFrame([
        {"cohort": "D25", "target_id": "a", "function": None, "cluster_id": "fix1", "old_zero56": False},
        {"cohort": "D25", "target_id": "b", "function": None, "cluster_id": "fix2", "old_zero56": False},
    ])
    frame = pd.DataFrame([
        {"target_id": "a", "cluster_id": "fix1"},
        {"target_id": "b", "cluster_id": "fix2"},
    ])
    labeled = analyze._attach_labels(frame, elig, "D25")
    assert set(labeled["function"]) == {"fix1", "fix2"}
    grouped = labeled.drop_duplicates("target_id").set_index("target_id")["function"]
    left = analyze.lofo(pd.Series({"a": 1.0, "b": -1.0}), grouped)
    assert set(left["rows"]["function"]) == {"fix1", "fix2"}
    broken = elig.copy()
    broken.loc[0, "cluster_id"] = None
    with pytest.raises(ValueError, match="cluster_id"):
        analyze._attach_labels(frame, broken, "D25")


def test_half_point_alarm_residual_does_not_warn():
    diff = 100 * (2 / 100 - 15 / 1000)
    assert diff > analyze.ALARM_WARN_PP
    quiet = analyze.decide("A", _view(), new_increment_delta=1, budget_delta_pp=1, alarm_diff_pp=diff)
    assert "alarm" not in quiet["warnings"]
    loud = analyze.decide("A", _view(), new_increment_delta=1, budget_delta_pp=1, alarm_diff_pp=0.6)
    assert "alarm" in loud["warnings"]


def test_unknown_eligible_and_rejected_reuse_is_not_only_reuse():
    slots = []
    for slot, novelty, eligible in (
        (1, "unknown", True), (2, "unknown", True), (3, "unknown", True),
        (4, "unknown", True), (5, "reuse", False),
    ):
        slots.append({
            "request_id": "r", "arm": "M1", "slot": slot, "parse_status": "ok",
            "novelty": novelty, "duplicate_of": "", "verdict": "passed" if eligible else "rejected",
            "eligible": eligible, "exact_id": f"e{slot}", "reason": "" if eligible else "rejected",
        })
    prod = analyze._production_generation(pd.DataFrame(slots))
    assert sum(row["numerator"] for row in prod if row["stat"] == "effective_new") == 0
    assert sum(row["numerator"] for row in prod if row["stat"] == "eligible_reuse") == 0
    assert sum(row["numerator"] for row in prod if row["stat"] == "reuse") == 1
    stats = _pattern_stats()
    stats["effective_new"] = 0
    stats["eligible_reuse"] = 0
    hit = {row["id"]: row["matched"] for row in analyze.patterns(stats)}
    assert not hit["all_hard_or_reuse"]


def test_prefix_defined_count_missing_is_na():
    budget = pd.DataFrame([{"arm": "M1", "eligibility": "main", "n_ref_alarm_prefix": 2}])
    rows = analyze._prefix_alarm_rate(budget, pd.DataFrame())
    assert rows[0]["value"] is None
    assert rows[0]["note"].startswith("NA")
