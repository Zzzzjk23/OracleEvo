"""Numerical and fold-isolation checks for the shared Phase 3 statistics."""
import numpy as np
import pytest

from phase3 import common, stats


def test_constant_scores_and_zero_weight():
    y = [1, 0, 1, 0]
    w = [1, 4, 3, 2]
    assert stats.log_loss(y, [0.5] * 4, w) == pytest.approx(np.log(2))
    assert stats.average_precision(y, [7] * 4, w) == pytest.approx(4 / 10)
    assert np.isnan(stats.log_loss(y, [0.5] * 4, [0] * 4))
    assert np.isnan(stats.brier(y, [0.5] * 4, [0] * 4))
    assert stats.log_loss([1], [0], [2]) == pytest.approx(-np.log(1e-12))


def test_weighted_ties_brier_and_bins():
    y = [0, 1, 1, 0]
    w = [2, 1, 3, 0]
    # Top tie contributes 1/4 of recall at precision 1/3, then 3/4 at 4/6.
    ap = stats.average_precision(y, [2, 2, 1, 3], w)
    assert ap == pytest.approx(1 / 4 * 1 / 3 + 3 / 4 * 4 / 6)
    p = [0, 0.25, 1, 0.5]
    assert stats.brier(y, p, w) == pytest.approx(0.75 ** 2 / 6)
    bins = stats.calibration_bins(y, p, w, bins=4)
    np.testing.assert_equal(bins["weight"], [2, 1, 0, 3])
    np.testing.assert_equal(bins["mean_pred"], [0, 0.25, np.nan, 1])
    np.testing.assert_equal(bins["positive_rate"], [0, 1, np.nan, 1])
    mixed = stats.calibration_bins(y, p, w, bins=1)
    assert mixed["positive_rate"][0] == pytest.approx(4 / 6)
    assert mixed["mean_pred"][0] == pytest.approx(3.25 / 6)


@pytest.mark.parametrize("label", [0, 1])
def test_single_class(label):
    X = np.array([[0], [2], [5]])
    y, w = [label, label, 1 - label], [2, 5, 0]
    assert np.isnan(stats.average_precision(y, [3, 2, 1], w))
    for data in ((X, y, w), stats.aggregate(X, y, w)):
        fit = stats.fit_logistic(*data)
        assert fit.single_class and fit.steps == 0
        np.testing.assert_allclose(fit.predict_proba(X), (7 * label + 0.5) / 8)


@pytest.fixture
def sample():
    X = np.array([[-1, 0], [0, 1], [1, 1], [2, -1], [-1, 0], [0, 1], [2, -1]])
    y = np.array([0, 1, 0, 1, 1, 0, 0])
    w = np.array([3, 1, 2, 4, 0.25, 2, 1])
    return X, y, w


def _gradient_descent(X, y, w, l2):
    A = np.column_stack((X, np.ones(len(X))))
    beta = np.zeros(A.shape[1])
    for _ in range(10000):
        p = 1 / (1 + np.exp(-(A @ beta)))
        gradient = ((p - y) * w) @ A / w.sum()
        gradient[:-1] += l2 * beta[:-1]
        if np.max(np.abs(gradient)) < 1e-11:
            return beta
        beta -= 0.5 * gradient
    pytest.fail("reference descent did not converge")


def test_fit_matches_independent_descent(sample):
    X, y, w = sample
    for l2 in (1e-4, 0.4):
        fit = stats.fit_logistic(X, y, w, l2=l2, tol=1e-9)
        assert fit.converged and not fit.single_class and fit.grad_norm < 1e-9
        assert 0 < fit.steps <= 300 and fit.optimizer
        np.testing.assert_allclose(np.r_[fit.coef, fit.intercept],
                                   _gradient_descent(X, y, w, l2), atol=1e-5, rtol=0)
    assert np.linalg.norm(fit.coef) < np.linalg.norm(stats.fit_logistic(*sample).coef)
    intercept_only = stats.fit_logistic(np.zeros((len(X), 1)), y, w, l2=1000)
    np.testing.assert_allclose(intercept_only.predict_proba(X[:, :1]), np.average(y, weights=w))


def test_aggregate_and_step_limit(sample):
    X, y, w = sample
    grouped = stats.aggregate(*sample)
    np.testing.assert_equal(grouped[0], [[-1, 0], [0, 1], [1, 1], [2, -1]])
    np.testing.assert_equal(grouped[2], [[0.25, 3], [1, 2], [0, 2], [4, 1]])
    raw = stats.fit_logistic(*sample)
    compact = stats.fit_logistic(*grouped)
    assert raw.converged and compact.converged
    np.testing.assert_allclose(raw.coef, compact.coef, atol=1e-10)
    assert raw.intercept == pytest.approx(compact.intercept, abs=1e-10)
    first = stats.fit_logistic(X, y, w, max_steps=1)
    assert not first.converged and first.steps == 1 and first.grad_norm >= 1e-6


def test_backtracking_decreases_penalized_loss_on_imbalanced_data():
    X, y, w = [[0], [1], [1]], [0, 0, 1], [1000, 1, 1]
    final = stats.fit_logistic(X, y, w)
    assert final.converged and final.steps > 0
    losses = []
    for steps in range(final.steps + 1):
        fit = stats.fit_logistic(X, y, w, max_steps=steps)
        loss = stats.log_loss(y, fit.predict_proba(X), w)
        losses.append(loss + 1e-4 * (fit.coef @ fit.coef) / 2)
    assert np.all(np.diff(losses) < 0)


def test_mismatched_columns_cannot_broadcast():
    design = stats.Design(categorical=["a", "b"])
    design.fit({"a": [1, 2], "b": [0, 1]})
    with pytest.raises(ValueError):
        design.transform({"a": [1, 2], "b": [0]})


def test_design_training_only_and_label_flip():
    rows = {"group": np.array(["b", "a", "a", "b", "c", "b"]),
            "x": np.array([1, 3, 1, 3, 5, 1]), "fixed": np.array([2, 2, 2, 2, 9, 2]),
            "y": np.array([0, 1, 0, 1, 1, 0])}

    def refit():
        train = {k: v[:4] for k, v in rows.items()}
        test = {k: v[4:] for k, v in rows.items()}
        design = stats.Design(categorical=["group"], continuous=["x", "fixed"]).fit(train)
        X = design.transform(train)
        before = design.vocab["group"].copy()
        Xt = design.transform(test)
        assert design.vocab["group"] == before == {"a": 0, "b": 1, "__unknown__": 2}
        np.testing.assert_equal(Xt, [[0, 0, 1, 3, 0], [0, 1, 0, -1, 0]])
        np.testing.assert_equal(design.transform(train), X)
        fit = stats.fit_logistic(X, train["y"], np.ones(4))
        scores = Xt @ fit.coef + fit.intercept
        return X, fit.coef, scores, np.argsort(-scores), fit.predict_proba(Xt)

    original = refit()
    rows["y"][4:] = 1 - rows["y"][4:]
    for a, b in zip(original, refit(), strict=True):
        np.testing.assert_array_equal(a, b)


def test_hierarchical_weights():
    mutant = np.array([0, 0, 0, 0, 0, 1, 1])
    db = ["a", "a", "a", "b", "b", "a", "a"]
    unit = [1, 1, 2, 1, 1, 1, 1]
    w = stats.hierarchical_weights(mutant, db, unit)
    np.testing.assert_allclose(w, [1/8, 1/8, 1/4, 1/4, 1/4, 1/2, 1/2])
    np.testing.assert_allclose(np.bincount(mutant, weights=w), [1, 1])
    np.testing.assert_allclose(stats.hierarchical_weights(mutant, db),
                               [1/6, 1/6, 1/6, 1/4, 1/4, 1/2, 1/2])


def test_cluster_resampling_and_percentiles():
    clusters = ["a", "b", "a", "c"]

    def score(mult):
        assert mult[0] == mult[2] and mult[:2].sum() + mult[3] == 3
        return np.average([0, 3, 1, 2], weights=mult)

    args = dict(reps=80, seed_parts=("3.3", "H", "fn", 0), level=0.8)
    result = stats.cluster_bootstrap(clusters, score, **args)
    replay = stats.cluster_bootstrap(clusters, score, **args)
    np.testing.assert_array_equal(result.values, replay.values)
    assert result.point == 1.5 and result.valid_fraction == 1
    assert result.values.std() > 0
    np.testing.assert_allclose([result.lo, result.hi], np.percentile(result.values, [10, 90]))
    const = stats.cluster_bootstrap(clusters, lambda m: np.average([2] * 4, weights=m), **args)
    assert const.lo == const.hi == const.point == 2
    paired = stats.cluster_bootstrap(clusters, lambda m: score(m) - score(m), **args)
    np.testing.assert_equal(paired.values, 0)


def test_nonfinite_replicates():
    def statistic(mult):
        return (np.nan, 5.0, np.inf)[mult[0]]

    result = stats.cluster_bootstrap([0, 1], statistic, reps=100)
    assert 0 < result.valid_fraction == np.isfinite(result.values).mean() < 1
    assert result.lo == result.hi == 5
    failed = stats.cluster_bootstrap([0], lambda m: np.nan, reps=2)
    assert failed.valid_fraction == 0 and np.isnan([failed.lo, failed.hi]).all()


@pytest.mark.parametrize(("change", "label"), [
    ({}, "strong_support"),
    (dict(lo=0.02), "support"),
    (dict(point=0.02, lo=0.01), "support"),
    (dict(point=0.01, lo=-0.01, hi=0.019), "not_practical"),
    (dict(point=-0.02, lo=-0.03, hi=-0.01), "reverse"),
    (dict(point=0.01, lo=0, hi=0.02), "insufficient"),
    (dict(lo=0), "insufficient"),
    (dict(fold_diffs=[1, 1, 1, 0, -1]), "insufficient"),
    (dict(n_clusters=9), "insufficient"),
    (dict(n_pos_clusters=4), "insufficient"),
    (dict(n_neg_clusters=4), "insufficient"),
    (dict(valid_fraction=0.949), "insufficient"),
    (dict(point=-0.02, lo=-0.03, hi=-0.01, fold_diffs=[0, 0, 0, np.nan, np.inf]), "insufficient"),
    (dict(point=np.nan), "insufficient"),
])
def test_verdict(change, label):
    cfg = common.load_config()
    args = dict(point=0.04, lo=0.03, hi=0.05, delta=cfg["delta"]["33_relative_ll"],
                fold_diffs=[1, 1, 1, 1, np.nan], n_clusters=10, n_pos_clusters=5,
                n_neg_clusters=5, valid_fraction=0.95, cfg=cfg)
    result = stats.verdict(**(args | change))
    assert result["label"] == label
    assert any(not reason.isascii() for reason in result["reasons"])


def test_absolute_ll_changes_telescope_even_with_regression():
    diffs, total = stats.ll_decomposition([0.7, 0.55, 0.6, 0.4])
    np.testing.assert_allclose(diffs, [0.15, -0.05, 0.2])
    assert total == pytest.approx(0.3, abs=1e-12)
