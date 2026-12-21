"""Conditional-oracle checks that do not need DuckDB or the analysis tables."""
import numpy as np
import pytest

from phase3 import common, exp32


def _table(pattern):
    """Twelve mutants, two folds, three databases and two scenarios."""
    mutant, db, q, g, fold = [], [], [], [], []
    y0, y1 = [], []
    for fold_id, mutants in ((0, range(6)), (1, range(6, 12))):
        for m in mutants:
            for database in range(3):
                for scene in (0, 1):
                    mutant.append(m)
                    db.append(database)
                    q.append(scene)
                    g.append(scene)
                    fold.append(fold_id)
                    if pattern == "split":
                        y0.append(1.0 if scene == 0 else 0.0)
                        y1.append(0.0 if scene == 0 else 1.0)
                    else:
                        y0.append(1.0)
                        y1.append(0.0)
    y = np.column_stack((y0, y1))
    return {
        "mutant": np.array(mutant, dtype=np.int32),
        "db": np.array(db, dtype=np.int32),
        "q": np.array(q, dtype=np.int32),
        "g": np.array(g, dtype=np.int32),
        "fold": np.array(fold, dtype=np.int32),
        "y": y,
    }


def _score(table, y=None):
    y = table["y"] if y is None else y
    permitted = np.ones(y.shape, dtype=bool)
    folds = exp32.standard_folds(table["fold"], 5)
    return exp32.cross_validate(
        table["mutant"], table["db"], table["q"], table["g"], None, table["fold"],
        y, permitted, np.array([0, 1], dtype=np.int32), folds, [10], 5, 3)


def _delta(scored):
    block = scored[10]
    return exp32.weighted_delta(block["y_c"], block["y_g"], scored["weight"])


def test_conditional_beats_global_only_when_scenarios_disagree():
    split = _score(_table("split"))
    block = split[10]
    assert len(split["index"]) == 72
    assert np.all(block["choice_g"] == 0)
    assert np.all(block["choice_c"][split["g"] == 0] == 0)
    assert np.all(block["choice_c"][split["g"] == 1] == 1)
    assert not block["fallback"].any()
    assert _delta(split) == pytest.approx(500)
    model = split["models"][10][0]
    assert model["p_o"] == pytest.approx([0.5, 0.5])
    assert model["p_og"][:, 0] == pytest.approx([0.6875, 0.3125])
    assert model["p_og"][:, 1] == pytest.approx([0.3125, 0.6875])
    for mutant in np.unique(split["mutant"]):
        assert split["weight"][split["mutant"] == mutant].sum() == pytest.approx(1)

    agreed = _score(_table("all_a"))
    assert np.array_equal(agreed[10]["choice_g"], agreed[10]["choice_c"])
    assert _delta(agreed) == pytest.approx(0)


def test_expandable_only_rows_do_not_change_the_intersection():
    base = _table("split")
    extra = 6
    n_extra = extra * 3 * 2
    mutant = np.concatenate([base["mutant"], np.repeat(np.arange(100, 100 + extra), 6)])
    db = np.concatenate([base["db"], np.tile(np.repeat(np.arange(3), 2), extra)])
    q = np.concatenate([base["q"], np.tile(np.arange(2), n_extra // 2)])
    g = np.concatenate([base["g"], np.tile(np.arange(2), n_extra // 2)])
    fold = np.concatenate([base["fold"], np.zeros(n_extra, dtype=np.int32)])
    # A misses on the extra rows. B is expandable but reference-unknown.
    y = np.vstack([base["y"], np.tile([0.0, 1.0], (n_extra, 1))])
    status = np.zeros((len(mutant), 2), dtype=np.int8)
    status[len(base["mutant"]):, 1] = exp32.REF_UNKNOWN
    y[len(base["mutant"]):, 1] = np.nan
    mask, permitted = exp32.prepare_comparison(status, "intersection")
    assert int(mask.sum()) == 72
    available, _ = exp32.prepare_comparison(status, "availability")
    assert int(available.sum()) == 72 + n_extra
    folds = exp32.standard_folds(fold[mask], 5)
    scored = exp32.cross_validate(
        mutant[mask], db[mask], q[mask], g[mask], None, fold[mask], y[mask], permitted[mask],
        np.array([0, 1], dtype=np.int32), folds, [10], 5, 3)
    clean = _score(base)
    assert len(scored["index"]) == 72
    assert _delta(scored) == pytest.approx(_delta(clean))
    assert np.array_equal(scored[10]["choice_g"], clean[10]["choice_g"])
    assert np.array_equal(scored[10]["choice_c"], clean[10]["choice_c"])


def test_flipping_the_test_fold_does_not_change_its_training():
    table = _table("split")
    original = _score(table)
    flipped = table["y"].copy()
    flipped[table["fold"] == 0] = 1 - flipped[table["fold"] == 0]
    changed = _score(table, flipped)
    left, right = original["models"][10][0], changed["models"][10][0]
    assert left["p_o"] == pytest.approx(right["p_o"])
    assert left["p_og"] == pytest.approx(right["p_og"])
    assert np.array_equal(left["fallback"], right["fallback"])
    at = original["fold"] == 0
    for key in ("choice_g", "choice_c", "score_g", "score_c"):
        assert np.allclose(original[10][key][at], changed[10][key][at])
    assert np.allclose(original[10]["y_c"][at], 1 - changed[10]["y_c"][at])


def test_fallback_and_tie_break():
    def stats_for(n_mutants, n_db, ys):
        mutant, db, y = [], [], []
        for m in range(n_mutants):
            for database, labels in enumerate(ys[:n_db]):
                for label in labels:
                    mutant.append(m)
                    db.append(database)
                    y.append(label)
        y = np.asarray(y, dtype=np.float64)[:, None]
        raw = exp32.prior_stats(np.array(mutant), np.array(db), np.zeros(len(y), dtype=np.int32),
                                 y, 5, 3, 1)
        p_og, fallback = exp32.apply_mass(raw, 10)
        return raw["p_o"][0], p_og[0, 0], bool(fallback[0, 0])

    p_o, p_og, fell = stats_for(4, 3, [[1], [1], [1]])
    assert p_o == pytest.approx(4.5 / 5)
    assert p_og == pytest.approx(p_o)
    assert fell

    p_o, p_og, fell = stats_for(5, 2, [[1], [1]])
    assert p_o == pytest.approx(5.5 / 6)
    assert p_og == pytest.approx(p_o)
    assert fell

    p_o, p_og, fell = stats_for(5, 3, [[1], [1], [1]])
    assert p_o == pytest.approx(5.5 / 6)
    assert p_og == pytest.approx(17 / 18)
    assert not fell
    raw = exp32.prior_stats(
        np.repeat(np.arange(5), 3), np.tile(np.arange(3), 5), np.zeros(15, dtype=np.int32),
        np.ones((15, 1)), 5, 3, 1)
    shrunk = [exp32.apply_mass(raw, mass) for mass in (5, 20)]
    assert np.array_equal(shrunk[0][1], shrunk[1][1])
    assert not np.allclose(shrunk[0][0], shrunk[1][0])

    p_o, p_og, fell = stats_for(5, 3, [[1, 0], [1], [1]])
    assert p_o == pytest.approx(7 / 9)
    assert p_og == pytest.approx(43 / 54)
    assert not fell

    scores = np.array([[0.2, 0.2], [0.1, 0.4]])
    permitted = np.ones((2, 2), dtype=bool)
    assert exp32.select_oracle(scores, permitted, [0, 1]).tolist() == [0, 1]
    assert exp32.select_oracle(scores, permitted, [1, 0]).tolist() == [1, 1]


def test_each_mutant_weighs_one():
    weight = exp32.opportunity_weights(
        np.array([0, 0, 0, 1]), np.array([0, 0, 1, 2]), np.array([0, 1, 0, 0]))
    assert weight == pytest.approx([0.25, 0.25, 0.5, 1.0])
    assert weight[np.array([0, 0, 0, 1]) == 0].sum() == pytest.approx(1)
    assert weight[np.array([0, 0, 0, 1]) == 1].sum() == pytest.approx(1)


def test_dropping_one_function_refits_the_remaining_rows():
    table = _table("split")
    function = (table["mutant"] % 2).astype(np.int32)
    pop = {
        "mutant": table["mutant"], "db": table["db"], "q": table["q"], "g": table["g"],
        "function": function, "cluster": function,
        "tie_rank": np.array([0, 1], dtype=np.int32),
    }
    use = np.ones(len(function), dtype=bool)
    allow = np.ones(table["y"].shape, dtype=bool)
    folds = exp32.standard_folds(table["fold"], 5)
    kept = exp32._most_influential_rebuild(pop, use, table["y"], allow, folds, [10],
                                           common.load_config(), 0)
    assert len(kept["index"]) == 36
    assert np.all(kept["cluster"] == 1)
    assert set(kept["mutant"].tolist()).isdisjoint(set(range(0, 12, 2)))


def _interaction(table, max_steps=300):
    pop = {
        "mutant": table["mutant"], "db": table["db"], "q": table["q"], "g": table["g"],
        "y": table["y"], "function": np.zeros(len(table["fold"]), dtype=np.int32),
        "oracle_names": ["A", "B"], "g_names": ["g0", "g1"],
        "tie_rank": np.array([0, 1], dtype=np.int32),
    }
    cfg = common.load_config()
    cfg["logistic"]["max_steps"] = max_steps
    return exp32.interaction_rows(
        pop, np.ones(len(table["fold"]), dtype=bool), "H", "function", "false",
        exp32.standard_folds(table["fold"], 5), cfg,
        ("32", "H", "function", "interaction"), 5, 20, 0.95, 5, 3)


def test_interaction_scores_test_rows_without_using_their_labels_for_selection():
    table = _table("split")
    rows = _interaction(table)
    oof = rows[-1]
    assert oof["row_type"] == "oof"
    assert oof["n_opportunities"] == 72
    assert np.isfinite(oof["ll_additive"])
    assert np.isfinite(oof["relative_reduction"])
    assert oof["relative_reduction"] > 0
    assert oof["converged_interaction"] and oof["n_nonconverged_folds"] == 0
    at = table["fold"] == 0
    table["y"][at] = 1 - table["y"][at]
    changed = _interaction(table)
    for key in ("cell1_oracle", "cell2_oracle", "cell1_g", "cell2_g", "train_advantage_diff"):
        assert changed[0][key] == rows[0][key]
    assert changed[0]["ll_interaction"] > rows[0]["ll_interaction"]
    assert changed[0]["test_advantage_diff"] == pytest.approx(-rows[0]["test_advantage_diff"])


def test_single_class_counts_for_ll_but_optimizer_failure_precludes_support():
    table = _table("split")
    failed = _interaction(table, max_steps=0)[-1]
    assert failed["n_nonconverged_folds"] == 2
    assert failed["n_single_class_folds"] == 0
    assert failed["label"] == "insufficient"
    assert "未收敛" in "".join(failed["reasons"])
    table["y"][:] = 0
    constant = _interaction(table, max_steps=0)[-1]
    assert constant["n_single_class_folds"] == 2
    assert constant["n_nonconverged_folds"] == 0
    assert constant["n_opportunities"] == len(table["y"])
    assert constant["ll_interaction"] == pytest.approx(-np.log1p(-0.5 / 7))
    assert constant["relative_reduction"] == pytest.approx(0)


@pytest.mark.parametrize("label,panel,expected", [
    ("insufficient", "support", None), ("reverse", "insufficient", None),
    ("support", "not_practical", True), ("strong_support", "support", False),
])
def test_scope_checks_are_independent_of_verdict(label, panel, expected):
    primary = {"label": label, "delta": -2 if label == "reverse" else 2}
    summary = {"cohorts": {
        "H": {"function": {"intersection": primary}},
        "P": {"function": {"availability": {"label": panel}, "intersection": {"label": "support"}}},
    }}
    exp32._apply_scope(summary, {"H": {"db": 0, "lofo_flip": True},
                                 "R": {"function": -primary["delta"]}})
    assert primary["scope_checks"] == {"R": True, "db": False, "leave_one_function": True}
    assert primary["label"] == label
    assert primary["baseline_only"] is expected
    assert primary["conclusion"] == ("依赖样本范围" if expected is not None else label)


def test_defined_subset_reselects_and_reweights_for_each_mass():
    table = _table("split")
    scored = _score(table)
    scored["status"] = np.zeros_like(scored["y"], dtype=np.int8)
    scored["status"][:7, 1] = exp32.MUT_UNKNOWN
    for mass, count in ((5, 7), (10, 0), (20, 3)):
        scored[mass] = {key: arr.copy() for key, arr in scored[10].items()}
        scored[mass]["choice_c"][:] = 0
        scored[mass]["choice_c"][:count] = 1
        scored[mass]["y_c"] = scored[mass]["y_g"].copy()
        scored[mass]["y_c"][:count] = 0
        sub = exp32.both_defined_subset(scored, mass)
        assert sub["index"].tolist() == list(range(count, 72))
        for m in np.unique(sub["mutant"]):
            assert sub["weight"][sub["mutant"] == m].sum() == pytest.approx(1)
    rec = exp32.attach_sensitivity({}, scored, [10, 5, 20], 10, common.load_config(),
                                   ("32", "test"), 5, 20, 0.95, 1, both_defined=True)
    for mass, n, den in (("5", 65, 11), ("20", 69, 12)):
        item = rec["sensitivity"][mass]
        assert item["n_opportunities"] == n
        assert item["denominator"] == pytest.approx(den)
        assert item["n_clusters"] == 2
        assert item["delta"] == 0


def test_no_training_labels_is_a_coverage_loss_not_a_prediction():
    table = _table("split")
    table["y"][table["fold"] == 1] = np.nan
    scored = _score(table)
    assert scored["models"][10][0] is None
    assert np.all(scored["fold"] == 1)
    loss = scored["no_history_loss"]
    assert loss["n_opportunities"] == 36 and loss["weight"] == pytest.approx(6)
    assert loss["reason"]
    table["y"][:] = np.nan
    empty = _score(table)
    assert empty["index"].size == 0
    assert empty["no_history_loss"]["weight"] == pytest.approx(12)
    rec = exp32.effect_record(empty, 10, common.load_config(), ("32",), 5, 20, .95, 1)
    assert np.isnan(rec["delta"]) and rec["na_reasons"]["delta"]


def test_y_any_failure_reason_comes_from_all_subtemplates():
    """Any defined pair clears the preselected reason. Otherwise use the modal one."""
    preselected = np.array([
        [exp32.REF_UNKNOWN, exp32.REF_UNKNOWN, exp32.REF_UNKNOWN],
        [exp32.DEFINED, exp32.MUT_UNKNOWN, exp32.NO_SLOT],
    ], dtype=np.int8)
    n_valid = np.array([[1, 2, 3], [0, 0, 0]])
    modal = np.array([
        [exp32.REF_UNKNOWN, exp32.REF_UNKNOWN, exp32.MUT_UNKNOWN],
        [exp32.MUT_UNKNOWN, exp32.REF_MISMATCH, exp32.REF_UNKNOWN],
    ])
    got = exp32.all_pair_status(preselected, n_valid, modal)
    # Three hits previously stayed marked with the preselected ref_unknown.
    assert got[0].tolist() == [exp32.DEFINED, exp32.DEFINED, exp32.DEFINED]
    assert [exp32.REASONS.get(int(code), "") for code in got[0]] == ["", "", ""]
    # No defined pair: replace the preselected reason with the most common undefined one.
    assert got[1, 0] == exp32.MUT_UNKNOWN
    assert exp32.REASONS[int(got[1, 0])] == "mut_unknown"
    assert got[1, 1] == exp32.REF_MISMATCH
    assert exp32.REASONS[int(got[1, 1])] == "ref_mismatch"
    # A pair that was never expanded does not inherit another pair's failure.
    assert got[1, 2] == exp32.NO_SLOT
    with pytest.raises(ValueError, match="failure reason"):
        exp32.all_pair_status(np.array([[exp32.REF_UNKNOWN]]), np.array([[0]]), np.array([[exp32.ABSENT]]))


def test_strict_folds_exclude_both_training_axes():
    fn, db = np.repeat(np.arange(3), 3), np.tile(np.arange(3), 3)
    for i, train, test in exp32.strict_folds(fn, db, 3):
        assert np.flatnonzero(test).tolist() == [4 * i]
        assert train.sum() == 4
        assert i not in fn[train] and i not in db[train]
