"""Synthetic tests for Phase 3.3. No database engine or replay needed."""
import numpy as np
import pytest

from phase3 import common, exp33, stats


def sample():
    # Each fold has identical tier supports and identical reached hit rates.
    m, db, tier, rep = np.indices((10, 5, 4, 10)).reshape(4, -1)
    d = {k: np.zeros(len(m), dtype=int) for k in exp33.SCENE}
    d.update(mutant=m, function=m, fn_fold=m % 5, db=db, db_fold=db,
             pair_key=tier * 10 + rep, oracle=db % 2, tier=tier, r=tier > 0,
             a=tier >= 2, y=(rep < np.where(tier > 0, 7, 1)).astype(int),
             attr_w=np.ones(len(m)), scene=db % 2, g=db % 2)
    return d


def test_reach_only():
    d = sample()
    w = exp33.weights(d)
    cfg = common.load_config()
    preds, fits, _, _ = exp33.predict(d, w, "function", exp33.MODELS, cfg)
    report, _ = exp33.summarize(d, w, preds, fits, "H", "function", "main", cfg)
    assert report["verdict"]["label"] in {"support", "strong_support"}
    assert report["comparisons"]["C->D"]["relative"] > .1
    assert abs(report["comparisons"]["Reach->D"]["absolute"]) < 1e-5
    assert abs(report["decomposition"]["Reach->Asym"]) < 1e-5
    assert sum(report["decomposition"].values()) == pytest.approx(
        report["comparisons"]["C->D"]["absolute"], abs=1e-12)


@pytest.mark.parametrize("axis", ["function", "db"])
def test_nested_history_and_label_flip(axis):
    d = sample()
    d["oracle"][:] = 0
    cfg = common.load_config()
    fold = exp33.AXES[axis]
    test, inner = d[fold] == 0, d[fold] == 1
    d["y"] = (test | inner).astype(int)
    w = exp33.weights(d)

    def compute():
        h = exp33.cross_history(exp33.history_cells(d), d, fold, 0, cfg["32"])
        pred, fits, _, _ = exp33.predict(d, w, axis, exp33.MODELS, cfg, only_fold=0)
        return h, pred, fits

    h, pred, fits = compute()
    n = len(np.unique(d["mutant"][~(test | inner)]))
    assert np.allclose(h["p_o"][inner], .5 / (n + 1))
    assert np.allclose(h["log_n_o"][inner], np.log1p(n))
    for g in (0, 1):
        use = d["g"] == g
        db_count = len(np.unique(d["db"][use & ~(test | inner)]))
        prior = .5 / (n + 1)
        expected = 10 * prior / (10 + n) if db_count >= 3 else prior
        assert np.allclose(h["p_og"][inner & use], expected)
    assert (h["p_o"][test] > h["p_o"][inner][0]).all()
    d["y"][test] ^= 1
    h2, pred2, fits2 = compute()
    for k in h:
        np.testing.assert_array_equal(h[k], h2[k])
    for k in pred:
        np.testing.assert_array_equal(pred[k][test], pred2[k][test])
    assert fits == fits2


def test_constants_and_decomposition():
    y, w, p = [0, 1], [3, 1], [.5, .5]
    assert stats.log_loss(y, p, w) == pytest.approx(np.log(2))
    assert stats.average_precision(y, p, w) == pytest.approx(.25)
    assert np.isnan(stats.average_precision([1, 1], p, w))
    parts, total = stats.ll_decomposition([.45, .3, .33, .25])
    assert sum(parts) == pytest.approx(total, abs=1e-12)
    assert total == pytest.approx(.2)


def test_permutation_is_group_local():
    d = sample()
    code, valid = exp33.exchangeable(d)
    assert np.array_equal(valid, d["r"])
    train = d["pair_key"] % 2 == 0
    y, r = d["y"].copy(), d["r"].copy()
    shuffled = exp33.shuffle_tier(d["tier"], code, train, ~train,
                                  common.rng("33", "H", "function", "neg", 0))
    assert np.any(shuffled != d["tier"])
    for key in np.unique(code):
        for mask in (train, ~train):
            use = mask & (code == key)
            assert sorted(shuffled[use]) == sorted(d["tier"][use])
    np.testing.assert_array_equal(d["y"], y)
    np.testing.assert_array_equal(d["r"], r)
    np.testing.assert_array_equal(shuffled > 0, r)


def test_weights_and_missing_history():
    d = dict(mutant=np.array([0, 0, 0, 0, 0, 1]), db=np.array([0, 0, 0, 0, 1, 1]),
             oracle=np.array([0, 0, 0, 1, 0, 1]), pair_key=np.array([0, 0, 1, 0, 0, 0]),
             attr_w=np.array([.25, .75, 1, 1, 1, 1]), y=np.zeros(6))
    np.testing.assert_allclose(exp33.weights(d), [.03125, .09375, .125, .25, .5, 1])
    d = sample()
    d = exp33.select(d, d["fn_fold"] < 2)
    h = exp33.cross_history(exp33.history_cells(d), d, "fn_fold", 0, common.load_config()["32"])
    assert np.all(h["missing"] == d["fn_fold"])
    assert np.all(h["p_o"][d["fn_fold"] == 1] == .5)



def test_blind_features_only_affect_blind_model():
    d = sample()
    d["blind_empty"] = d["pair_key"] == 0
    for k in exp33.BLIND:
        d[k] = d["pair_key"] / 40
    cfg = common.load_config()
    w = exp33.weights(d)
    p, _, _, _ = exp33.predict(d, w, "function", ("C", "Blind"), cfg)
    ref, _, _, _ = exp33.predict(d, w, "function", ("C",), cfg)
    np.testing.assert_allclose(p["C"], ref["C"], atol=1e-12)
    assert not np.allclose(p["C"], p["Blind"])


def test_single_class_and_no_training_rows():
    d = sample()
    d["y"][:] = 0
    cfg = common.load_config()
    for mask in (d["fn_fold"] >= 0, d["fn_fold"] == 0):
        data = exp33.select(d, mask)
        w = exp33.weights(data)
        p, fits, _, _ = exp33.predict(data, w, "function", ("C", "D"), cfg)
        report, _ = exp33.summarize(data, w, p, fits, "H", "function", "main", cfg)
        assert report["verdict"]["label"] == "insufficient"
        if mask.all():
            assert all(f["single_class"] for f in fits["C"].values())
            assert report["single_class_folds"] == 5
            assert report["scored"] == len(w)
            assert report["comparisons"]["C->D"]["reliable"]
            assert report["models"]["C"]["ll"] == pytest.approx(-np.log1p(-.5 / 9))
            assert np.isnan(report["models"]["C"]["ap"])
        else:
            assert report["scored"] == 0


def test_single_class_fallback_and_failed_optimization():
    d = sample()
    d["y"][d["fn_fold"] != 0] = 0
    cfg = common.load_config()
    w = exp33.weights(d)
    p, fits, _, _ = exp33.predict(d, w, "function", ("C", "D"), cfg)
    report, _ = exp33.summarize(d, w, p, fits, "H", "function", "main", cfg)
    assert report["single_class_folds"] == 1
    assert report["single_class_fold_ids"] == ["0"]
    assert report["comparisons"]["C->D"]["reliable"]
    for model in p:
        np.testing.assert_allclose(p[model][d["fn_fold"] == 0], .5 / 9)
        assert report["models"][model]["ll"] == pytest.approx(stats.log_loss(d["y"], p[model], w))

    # A genuine optimizer failure must veto otherwise positive evidence.
    d = sample()
    p, fits, _, _ = exp33.predict(d, w, "function", ("C", "D"), cfg)
    fits["D"]["1"]["converged"] = False
    report, _ = exp33.summarize(d, w, p, fits, "H", "function", "main", cfg)
    assert report["verdict"]["label"] == "insufficient"
    assert "未收敛" in report["verdict"]["reasons"][0]


def conclusion_runs(h_label="strong_support", p_label="support"):
    def main(label, relative=.1):
        return dict(verdict=dict(label=label, reasons=[]),
                    comparisons={"C->D": dict(relative=relative)})

    reports = {name: dict(comparisons={}) for name in
               ("reach_only", "interaction", "blind", "both_reached")}
    reports.update(main=main(h_label), drop_function=main("insufficient"))
    return {"H": {"function": reports, "db": {"main": main("insufficient")}},
            "R": {"function": {"main": main("support")}},
            "P": {"function": {"main": main(p_label)}}}


@pytest.mark.parametrize("check", ["R", "db", "drop_function"])
def test_scope_reversal_preserves_primary_verdict(check):
    runs = conclusion_runs()
    h = runs["H"]["function"]
    target = {"R": runs["R"]["function"]["main"], "db": runs["H"]["db"]["main"],
              "drop_function": h["drop_function"]}[check]
    target["comparisons"]["C->D"]["relative"] = -.01
    result = exp33.conclusions(runs, "H", "function")
    assert result["verdict"] == h["main"]["verdict"]
    assert result["d_better_than_c"] and result["scope_dependent"]
    assert [k for k, v in result["reversals"].items() if v] == [check]
    assert "依赖样本范围" in result["conclusion"] and check in result["conclusion"]


@pytest.mark.parametrize("h,p,expected", [
    ("support", "insufficient", True), ("strong_support", "not_practical", True),
    ("support", "strong_support", False), ("strong_support", "support", False),
    ("insufficient", "support", None), ("support", None, None),
])
def test_panel_replication(h, p, expected):
    runs = conclusion_runs(h, p)
    if p is None:
        del runs["P"]
    result = exp33.conclusions(runs, "H", "function")
    assert result["baseline_only"] is expected
    assert ("P 不复现，结论限制在手写基线" in result["conclusion"]) == bool(expected)
    assert not result["scope_dependent"]


def test_panel_main_models_and_decomposition(monkeypatch):
    d = sample()
    d["oracle"] = np.minimum(d["pair_key"], 31)
    d["cont_logic"] = d["pair_key"] == 39
    written = {}

    def capture(con, temp, keys, rows, w, preds):
        written[keys] = rows, w, preds

    monkeypatch.setattr(exp33, "write_part", capture)
    reports = exp33.analyze(None, None, "P", "function", d, {}, common.load_config(), ([], [], []))
    rows, w, preds = written["P", "function", "main"]
    assert not rows["cont_logic"].any()
    assert len(np.unique(rows["oracle"])) == 32
    assert set(preds) == set(exp33.MODELS)
    assert all(len(p) == len(w) and np.isfinite(p).all() for p in preds.values())
    main = reports["main"]
    assert sum(main["decomposition"].values()) == pytest.approx(exp33.effect(main)["absolute"])


def test_strict_intersection_excludes_both_axes_from_history_and_fit():
    d = sample()
    d["oracle"][:] = 0
    w = exp33.weights(d)
    cfg = common.load_config()
    test = (d["fn_fold"] == 0) & (d["db_fold"] == 0)
    excluded = (d["fn_fold"] == 0) | (d["db_fold"] == 0)

    def compute():
        h = exp33.cross_history(exp33.history_cells(d), d, "fn_fold", 0, cfg["32"], strict=True)
        p, _, _, _ = exp33.predict(d, w, "function", ("C", "D"), cfg, strict=True, only_fold=0)
        return h, p

    history, pred = compute()
    d["y"][excluded] ^= 1
    history2, pred2 = compute()
    for name in history:
        np.testing.assert_array_equal(history[name], history2[name])
    for model in pred:
        np.testing.assert_array_equal(np.isfinite(pred[model]), test)
        np.testing.assert_array_equal(pred[model][test], pred2[model][test])

    # A training cell also excludes its own function fold and database fold.
    inner = (d["fn_fold"] == 1) & (d["db_fold"] == 2)
    d["y"][(d["fn_fold"] == 1) | (d["db_fold"] == 2)] ^= 1
    history3 = exp33.cross_history(exp33.history_cells(d), d, "fn_fold", 0, cfg["32"], strict=True)
    for name in history:
        np.testing.assert_array_equal(history[name][inner], history3[name][inner])

