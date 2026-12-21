"""Host-side checks for failure distributions, paired denominators and fold isolation."""
import json

import numpy as np
import pytest

from phase3 import common, exp34, replay


@pytest.mark.parametrize("a,b,x,y,expected,kind", [
    (None, 3, 3, 3, "REF_UNKNOWN", None),
    (3, 4, None, 4, "REF_MISMATCH", None),
    (3, 3, None, 3, "MUT_UNKNOWN", None),
    (3, 3, 3, 4, "Hit", "one_side"),
    (3, 3, 4, 5, "Hit", "both_differ"),
    (3, 3, 3, 3, "F1", None),
    (3, 3, 4, 4, "F2", None),
    ((), (), ((None,),), ((None,),), "F2", None),
    (((None,),), ((None,),), (("",),), (("",),), "F2", None),
    (((1,),), ((1,),), ((1,), (1,)), ((1,),), "Hit", "one_side"),
])
def test_four_outputs(a, b, x, y, expected, kind):
    for l0, r0, l1, r1 in ((a, b, x, y), (b, a, y, x)):
        ref = replay.ref_state(l0, r0)
        if ref == "holds":
            assert replay.outcome(l0, l1, r1) == (expected, kind)
        else:
            assert {"ref_unknown": "REF_UNKNOWN", "mismatch": "REF_MISMATCH"}[ref] == expected


def test_counts_macro_and_overlap():
    counts = np.array([[2, 0, 1], [0, 1, 0], [0, 1, 0]])
    masses = np.array([[1., 0, 1], [0, 1, 0], [0, 1, 0]])
    r = exp34.outcome_counts(np.array([1, 1, 2]), np.array([1, 1, 1]), counts, masses)
    assert (r["F1"], r["F2"], r["Hit"], r["defined"]) == (2, 2, 1, 5)
    assert r["F1_mutants"] == 1
    assert r["mutants"] == r["F2_mutants"] == 2
    assert r["Hit_over_defined"] == .2
    assert r["F2_given_miss"] == .5
    assert r["F2_over_defined"] == .4
    assert r["macro_Hit_over_defined"] == .125
    assert r["macro_F2_given_miss"] == .75
    for n in (0, 1):
        arr = np.array([[0, 0, n]])
        info = exp34.outcome_counts(np.array([1]), np.array([1]), arr, arr)
        assert info["F2_given_miss"] is info["macro_F2_given_miss"] is None
        assert info["Hit_over_defined"] == (1 if n else None)


def test_archive_reference_valid_and_setup(tmp_path):
    o = common.BASELINES[0]
    data = {"base": [[o, "x", "C", 2, 0, 0], [o, "x", "P", 1, 1, 0],
                     [o, "y", "P", 1, 1, 0], [o, "z", "C", 1, 0, 0],
                     [o, "s", "S", 1, 1, 0], ["other", "s", "P", 1, 1, 0]],
            "setup_flag": {"x": True, "y": False, "z": True}}
    (tmp_path / "db.json").write_text(json.dumps(data))
    assert exp34.archive_gaps({"x", "y", "z", "s"}, tmp_path) == ({"x", "y", "z"}, {"y"})
    assert exp34.archive_gaps({"y"}, tmp_path) == ({"y"}, {"y"})


def test_query_denominator_includes_historical_setup_only_asymmetry():
    counts = {
        "all": {"gap_historical_pc": dict(mutants=3)},
        "query": {
            "gap_historical_pc": dict(mutants=2, F1=2, F2=1, Hit=1),
            "gap_historical_query_pc": dict(mutants=1, F1=2, F2=0, Hit=0),
            "gap_observed_pc": dict(mutants=0),
        },
    }
    result = exp34.slice1_coverage(counts)
    assert result["query_only"] == result["covered_query_defined"] == 2
    assert result["query_only_counts"] == dict(F1=2, F2=1, Hit=1)
    assert result["historical_query_pc_defined"] == 1
    assert result["historical_query_pc_counts"] == dict(F1=2, F2=0, Hit=0)


def test_common_misses_and_peer_hit():
    def codes(missing, labels):
        status = np.full(len(labels), "defined")
        status[missing] = "unknown"
        return exp34.opportunity_codes(status, np.array(labels))

    a = codes(5, ["F2", "F2", "F1", "F2", "Hit", "F2", "F1"])
    b = codes(6, ["F1", "F2", "F1", "Hit", "F1", "F1", "F2"])
    mid = np.array([1, 2, 2, 2, 2, 3, 4])
    db = np.ones_like(mid)
    r = exp34.paired_rates(a, b, mid, db)
    assert (r["common"], r["both_F1"], r["both_F2"], r["mixed"]) == (3, 1, 1, 1)
    assert r["F2_diff"] == exp34.paired_gap(a, b, mid, db) == .5
    assert r["raw_diff"] == pytest.approx(1 / 3)
    assert r["a_F2_peer_hit_rate"] == pytest.approx(1 / 3)
    assert r["b_F1_peer_hit_rate"] == pytest.approx(1 / 3)
    assert exp34.paired_rates(a[:1], b[3:4], mid[:1], db[:1])["F2_diff"] is None
    _, hits = exp34.common_misses(dict(mutant_id=mid, db_id=db), {"a": a, "b": b})
    assert hits["any_oracle"]["F2"]["hits"] == 1
    assert hits["any_oracle"]["F2"]["comparable"] == 5
    assert hits["any_oracle"]["F1"]["denominator"] == 3


def test_train_only_selection_and_frozen_opponents():
    train = np.arange(12) < 10
    data = dict(g=np.repeat("g1", 12), function=np.arange(12) % 3,
                mutant_id=np.arange(12), db_id=np.arange(12) % 5)
    codes = dict(A=np.full(12, 2), B=np.ones(12, int), C=np.ones(12, int),
                 D=np.where(train, 0, 1))
    cfg = common.load_config()["34"]
    selected = exp34.select_cells(data, codes, train, cfg)
    cell = next(x for x in selected if x["oracle"] == "A")
    assert cell["opponents"] == ("B", "C")
    assert exp34.check_cell(data, codes, ~train, cell)["same_direction"]
    for v in codes.values():
        v[~train] = 3 - v[~train]
    assert exp34.select_cells(data, codes, train, cfg) == selected
    assert not exp34.check_cell(data, codes, ~train, cell)["same_direction"]
    codes["B"][~train] = 0
    result = exp34.check_cell(data, codes, ~train, cell)
    assert result["test_opponents"] == 1
    assert result["test_gap"] == -1
    assert result["same_direction"] is False
    codes["C"][~train] = 3
    result = exp34.check_cell(data, codes, ~train, cell)
    assert result["test_opponents"] == 0  # D was never selected in training.
    assert result["test_gap"] is result["same_direction"] is None
    assert not exp34.select_cells(data, codes, np.arange(12) < 9, cfg)


def test_partly_observed_cell_weights_opponents_equally():
    data = dict(g=np.repeat("g", 3), mutant_id=np.arange(3), db_id=np.zeros(3, int))
    codes = dict(A=np.array([2, 2, 2]), B=np.array([1, 1, 1]),
                 C=np.array([2, 0, 3]), D=np.array([3, 0, 0]))
    cell = dict(oracle="A", g="g", opponents=("B", "C", "D"), train_gap=.4)
    result = exp34.check_cell(data, codes, np.ones(3, bool), cell)
    assert result["test_opponents"] == 2
    assert result["test_gap"] == .5
    assert result["same_direction"] is True


def test_strict_uses_neither_axis_for_training_and_both_for_prediction(monkeypatch):
    blocks = dict(fn_fold=np.array([0, 0, 1, 1]), db_fold=np.array([0, 1, 0, 1]),
                  function=np.array(["a", "a", "b", "b"]), mass=np.ones(4),
                  mutant_id=np.array([0, 0, 1, 1]), db_id=np.array([0, 1, 0, 1]))
    rows = dict(bid=np.arange(4), xid=np.arange(4), mass=np.ones(4), z=np.array([1, 0, 1, 0]),
                n=np.array([2, 3, 4, 5]))
    observed = []

    def fake_fit(patterns, rows, w, test_ids, cfg):
        observed.append((np.flatnonzero(w).tolist(), test_ids.tolist()))
        return {k: np.full(len(test_ids), .5) for k in exp34.FEATURES}, {}

    monkeypatch.setattr(exp34, "fit_fold", fake_fit)
    result = exp34.evaluate(({}, blocks, rows), "strict", "H", common.load_config())
    assert observed == [([3], [0]), ([0], [3])]
    assert result["n"] == 7
    assert result["n_functions"] == 2
    assert result["ll"]["additive"] == result["ll"]["interaction"] == pytest.approx(np.log(2))
    assert result["primary"] == 0


def test_model_inputs_and_fold_predictions():
    allowed = set("g source projection null_check collate cast in between like subquery n_tables "
                  "ast_bin db_tables db_index db_view db_collation oracle oracle_g".split())
    assert set(exp34.FEATURES["interaction"]) == allowed
    assert set(exp34.FEATURES["scene"]) == allowed - {"oracle", "oracle_g"}
    assert set(exp34.FEATURES["additive"]) == allowed - {"oracle_g"}
    patterns = {c: np.array(["a", "b", "new"]) for c in allowed}
    patterns["xid"] = np.arange(3)
    rows = dict(bid=np.arange(6), xid=np.array([0, 1, 0, 1, 2, 2]),
                mass=np.ones(6), z=np.array([1, 0, 0, 1, 1, 1]))
    blocks = dict(fn_fold=np.arange(6) // 2, db_id=np.arange(6), mutant_id=np.arange(6),
                  mass=rows["mass"])
    args = (patterns, blocks, rows, "function", common.load_config())
    pred, _, fits, _ = exp34.crossfit(*args)
    assert fits[3]["skipped"] == "empty test"
    rows["z"][-2:] = 0
    flipped = exp34.crossfit(*args)[0]
    for name in exp34.FEATURES:
        np.testing.assert_allclose(pred[name][-2:], .5)
        np.testing.assert_allclose(pred[name][-2:], flipped[name][-2:])


def test_hierarchical_weights():
    mid = np.array([1, 1, 1, 2])
    db = np.array([1, 1, 2, 1])
    mass = np.array([.5, 1, 2, 1])
    np.testing.assert_allclose(exp34.group_weights(mid, db, mass) * mass, [.25, .25, .5, 1])


def test_empty_clusters_and_memory_gate():
    cfg = common.load_config()
    info = exp34.compare_clusters(np.empty((0, 5)), {}, cfg, "H", "function", {})
    info["replication"] = dict(test_folds=0, verifiable=0, agreement=None)
    assert info["primary"]["verdict"]["label"] == "insufficient"
    assert not exp34.conclusions(info, cfg)["oracle_stable"]
    assert exp34.conclusions(info, cfg)["memory_candidate"] is False
    info["primary"]["verdict"]["label"] = "support"
    info["replication"] = dict(test_folds=3, verifiable=10, agreement=.7)
    assert exp34.conclusions(info, cfg)["memory_candidate"]
    info["replication"]["test_folds"] = 2
    assert not exp34.conclusions(info, cfg)["memory_candidate"]


@pytest.mark.parametrize("h,p,h_oracle,p_oracle,interaction_only,oracle_only", [
    ("insufficient", "insufficient", False, False, None, None),
    ("not_practical", "support", True, False, None, True),
    ("support", "insufficient", False, True, True, None),
    ("strong_support", "support", True, True, False, False),
    ("support", "strong_support", True, False, False, True),
    ("strong_support", None, True, None, None, None),
])
def test_baseline_only_requires_stability_in_h_and_a_panel_comparison(
        h, p, h_oracle, p_oracle, interaction_only, oracle_only):
    def cohort(label, stable):
        info = dict(primary=dict(point=.03, verdict=dict(label=label)),
                    oracle_effect=dict(converged=True, lo=.01 if stable else -.01,
                                       positive_folds=5, n_clusters=12, positive_clusters=8,
                                       negative_clusters=8, valid_fraction=1.),
                    replication=dict(test_folds=0, verifiable=0, agreement=None))
        info.update(exp34.conclusions(info, common.load_config()))
        return {"function": info}

    summary = {"H": cohort(h, h_oracle)}
    if p is not None:
        summary["P"] = cohort(p, p_oracle)
    exp34.scope(summary)
    assert summary["baseline_only"] is interaction_only
    assert summary["oracle_baseline_only"] is oracle_only

