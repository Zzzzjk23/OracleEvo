"""NumPy statistics for Phase 3. Fit designs and models separately in each training fold."""
from __future__ import annotations

from dataclasses import dataclass
from typing import NamedTuple

import numpy as np

from phase3 import common


def _vectors(*arrays):
    vectors = tuple(np.asarray(a, dtype=np.float64) for a in arrays)
    if any(a.ndim != 1 or a.shape != vectors[0].shape for a in vectors):
        raise ValueError("expected equally sized vectors")
    return vectors


def _binary(y, w, *values):
    y, w, *values = _vectors(y, w, *values)
    if not np.all((y == 0) | (y == 1)):
        raise ValueError("expected binary labels")
    if not np.isfinite(w).all() or np.any(w < 0):
        raise ValueError("weights must be finite and nonnegative")
    return y, w, *values


def _matrix(X):
    X = np.asarray(X, dtype=np.float64)
    if X.ndim != 2 or not np.isfinite(X).all():
        raise ValueError("expected a finite 2D design matrix")
    return X


def aggregate(X, y, w):
    """Return (unique_X, None, counts) for fit_logistic(*aggregate(X, y, w)).

    counts[:, 0] and counts[:, 1] are positive and negative weight, respectively.
    Aggregate only within a single training fold and weighting scheme.
    """
    X = _matrix(X)
    y, w = _binary(y, w)
    if len(X) != len(y):
        raise ValueError("row count mismatch")
    unique, inverse = np.unique(X, axis=0, return_inverse=True)
    inverse = inverse.ravel()
    counts = np.column_stack([np.bincount(inverse, weights=w * label, minlength=len(unique))
                              for label in (y, 1 - y)])
    return unique, None, counts


def _sigmoid(z):
    return np.exp(-np.logaddexp(0.0, -z))


@dataclass(frozen=True)
class Fit:
    coef: np.ndarray
    intercept: float
    steps: int
    converged: bool
    grad_norm: float
    optimizer: str
    single_class: bool = False

    def predict_proba(self, X):
        """Positive-class probabilities, one per row."""
        return _sigmoid(_matrix(X) @ self.coef + self.intercept)


def fit_logistic(X, y, w, l2=1e-4, max_steps=300, tol=1e-6) -> Fit:
    """Minimize mean weighted log loss with an unpenalized intercept.

    Pass binary y and vector w, or y=None and a two-column w of positive,
    negative weights. A single-class fallback skips optimization. Check
    single_class and converged before drawing conclusions.
    """
    X = _matrix(X)
    if l2 < 0 or tol <= 0 or max_steps < 0:
        raise ValueError("invalid optimization parameters")
    if y is None:
        counts = np.asarray(w, dtype=np.float64)
        if counts.shape != (len(X), 2) or not np.isfinite(counts).all() or np.any(counts < 0):
            raise ValueError("expected nonnegative finite positive/negative weight pairs")
        pos, neg = counts.T
    else:
        y, w = _binary(y, w)
        if len(X) != len(y):
            raise ValueError("row count mismatch")
        pos, neg = w * y, w * (1 - y)

    n_pos, n_neg = pos.sum(), neg.sum()
    total = n_pos + n_neg
    if not np.isfinite(total) or total <= 0:
        raise ValueError("training requires positive finite total weight")
    if not n_pos or not n_neg:
        intercept = np.log(n_pos + 0.5) - np.log(n_neg + 0.5)
        return Fit(np.zeros(X.shape[1]), float(intercept), 0, False, np.nan,
                   "smoothed_constant", single_class=True)

    pos, neg = pos / total, neg / total
    A = np.column_stack((np.ones(len(X)), X))
    beta = np.zeros(A.shape[1])
    beta[0] = np.log(n_pos) - np.log(n_neg)
    penalty = np.full(len(beta), l2, dtype=np.float64)
    penalty[0] = 0.0

    for step in range(max_steps + 1):
        z = A @ beta
        p, q = _sigmoid(z), _sigmoid(-z)
        grad = A.T @ (neg * p - pos * q) + penalty * beta
        norm = float(np.linalg.norm(grad, ord=np.inf))
        if norm < tol or step == max_steps:
            break
        curvature = (pos + neg) * p * q
        hessian = A.T @ (curvature[:, None] * A) + np.diag(penalty)
        try:
            direction = np.linalg.solve(hessian, grad)
        except np.linalg.LinAlgError:
            direction = np.linalg.lstsq(hessian, grad, rcond=None)[0]
        slope = grad @ direction
        if not np.isfinite(slope) or slope <= 0:
            break
        # Armijo backtracking. A failed search leaves the last accepted fit flagged.
        dz = -(A @ direction)
        scale = 1.0
        while scale >= np.finfo(float).eps:
            shift = scale * dz
            if np.max(np.abs(shift)) < 0.5:
                # softplus(z+h) - softplus(z) without subtracting nearly equal losses.
                change = (neg @ np.log1p(p * np.expm1(shift))
                          + pos @ np.log1p(q * np.expm1(-shift)))
            else:
                change = (neg @ (np.logaddexp(0, z + shift) - np.logaddexp(0, z))
                          + pos @ (np.logaddexp(0, -z - shift) - np.logaddexp(0, -z)))
            delta = -scale * direction
            change += l2 * (delta[1:] @ (beta[1:] + 0.5 * delta[1:]))
            if change < 0 and change <= -1e-4 * scale * slope:
                beta += delta
                break
            scale *= 0.5
        else:
            break
    return Fit(beta[1:], float(beta[0]), step, norm < tol, norm, "newton_backtracking")


class Design:
    """Column dicts with 1D arrays. Supply precombined categorical fields for interactions.

    Columns follow the requested categorical fields (sorted levels then __unknown__)
    followed by the continuous fields. No intercept is included.
    """

    def __init__(self, categorical=(), continuous=()):
        self.categorical = tuple(categorical)
        self.continuous = tuple(continuous)

    def _row_count(self, rows):
        names = self.categorical + self.continuous
        n = len(rows[names[0]]) if names else len(next(iter(rows.values())))
        for name in names:
            if np.shape(rows[name]) != (n,):
                raise ValueError(f"expected {n} values in column {name}")
        return n

    def fit(self, rows):
        if not self._row_count(rows):
            raise ValueError("cannot fit a design without training rows")
        self.vocab = {}
        self.means = {}
        self.stds = {}
        for name in self.categorical:
            levels = np.unique(np.asarray(rows[name])).tolist()
            if "__unknown__" in levels:
                raise ValueError("__unknown__ is reserved")
            self.vocab[name] = {v: i for i, v in enumerate(levels + ["__unknown__"])}
        for name in self.continuous:
            values = np.asarray(rows[name], dtype=np.float64)
            if not np.isfinite(values).all():
                raise ValueError(f"nonfinite training values in {name}")
            self.means[name] = values.mean()
            self.stds[name] = 0.0 if np.ptp(values) == 0 else values.std()
        return self

    def transform(self, rows):
        n = self._row_count(rows)
        width = sum(map(len, self.vocab.values())) + len(self.continuous)
        X = np.zeros((n, width), dtype=np.float64)
        offset = 0
        for name, vocab in self.vocab.items():
            unknown = vocab["__unknown__"]
            indices = np.fromiter((vocab.get(v, unknown) for v in rows[name]), dtype=np.intp)
            X[np.arange(n), offset + indices] = 1
            offset += len(vocab)
        for j, name in enumerate(self.continuous, start=offset):
            if self.stds[name] > 0:
                values = np.asarray(rows[name], dtype=np.float64)
                X[:, j] = (values - self.means[name]) / self.stds[name]
        return X


def _mean(values, w):
    total = w.sum()
    return float(w @ values / total) if total else np.nan


def log_loss(y, p, w, clip=1e-12):
    """Weighted mean binary cross entropy in nats."""
    y, w, p = _binary(y, w, p)
    p = np.clip(p, clip, 1 - clip)
    return _mean(-y * np.log(p) - (1 - y) * np.log1p(-p), w)


def average_precision(y, s, w):
    """Weighted step AP at distinct thresholds. Undefined for either single class."""
    y, w, s = _binary(y, w, s)
    keep = w > 0
    y, s, w = y[keep], s[keep], w[keep]
    if not y.any() or y.all() or not np.isfinite(s).all():
        return np.nan
    order = np.argsort(-s, kind="stable")
    scores = s[order]
    starts = np.r_[0, np.flatnonzero(scores[1:] != scores[:-1]) + 1]
    positives = np.add.reduceat((y * w)[order], starts)
    totals = np.add.reduceat(w[order], starts)
    tp = positives.cumsum()
    return float(positives @ (tp / totals.cumsum()) / tp[-1])


def brier(y, p, w):
    """Weighted mean squared probability error."""
    y, w, p = _binary(y, w, p)
    return _mean((p - y) ** 2, w)


def calibration_bins(y, p, w, bins=10):
    """Return parallel arrays for equal-width bins on [0, 1], including 1 in the last.

    Empty bins have weight zero and NaN means.
    """
    y, w, p = _binary(y, w, p)
    if bins <= 0 or not np.all((0 <= p) & (p <= 1)):
        raise ValueError("expected positive bin count and probabilities in [0, 1]")
    idx = np.minimum((p * bins).astype(np.intp), bins - 1)
    weight = np.bincount(idx, weights=w, minlength=bins)

    def means(values):
        total = np.bincount(idx, weights=w * values, minlength=bins)
        return np.divide(total, weight, out=np.full(bins, np.nan), where=weight > 0)

    return {"weight": weight, "mean_pred": means(p), "positive_rate": means(y)}


class Bootstrap(NamedTuple):
    point: float
    values: np.ndarray
    valid_fraction: float
    lo: float
    hi: float


def _codes(ids):
    ids = np.asarray(ids)
    if ids.ndim != 1:
        raise ValueError("expected a vector of IDs")
    return np.unique(ids, return_inverse=True)[1].ravel()


def cluster_bootstrap(clusters, stat_fn, reps=2000, seed_parts=(), level=0.95) -> Bootstrap:
    """Resample whole clusters. Compute paired differences inside stat_fn(mult).

    The callback multiplies its own row weights by mult. Nonfinite replicates
    remain in values but are excluded from the percentile interval.
    """
    codes = _codes(clusters)
    if not codes.size or reps < 1 or not 0 < level < 1:
        raise ValueError("need clusters, positive reps and level in (0, 1)")
    n = codes.max() + 1
    rng = common.rng(*seed_parts)
    point = float(stat_fn(np.ones_like(codes)))
    values = np.empty(reps)
    for i in range(reps):
        counts = np.bincount(rng.integers(n, size=n), minlength=n)
        values[i] = stat_fn(counts[codes])
    valid = np.isfinite(values)
    tail = (1 - level) / 2
    lo, hi = np.quantile(values[valid], [tail, 1 - tail]) if valid.any() else (np.nan, np.nan)
    return Bootstrap(point, values, float(valid.mean()), float(lo), float(hi))


def hierarchical_weights(mutant, db, unit=None):
    """Divide one per mutant equally among databases, then units, then rows."""
    parent = _codes(mutant)
    weight = np.ones(len(parent))
    for ids in ((db,) if unit is None else (db, unit)):
        pairs = np.column_stack((parent, _codes(ids)))
        groups, inverse = np.unique(pairs, axis=0, return_inverse=True)
        children = np.bincount(groups[:, 0])
        weight /= children[parent]
        parent = inverse.ravel()
    return weight / np.bincount(parent)[parent]


def verdict(point, lo, hi, delta, fold_diffs, n_clusters, n_pos_clusters,
            n_neg_clusters, valid_fraction, cfg):
    """Apply the common primary-comparison rules to a full Phase 3 config."""
    stability = cfg["stability"]
    minimum = stability["positive_folds"]
    folds = np.asarray(fold_diffs, dtype=np.float64)
    folds = folds[np.isfinite(folds)]
    reasons = []
    if n_clusters < stability["min_clusters"]:
        reasons.append("有效簇数不足")
    if n_pos_clusters < stability["min_class_clusters"]:
        reasons.append("正例簇数不足")
    if n_neg_clusters < stability["min_class_clusters"]:
        reasons.append("负例簇数不足")
    if folds.size < minimum:
        reasons.append("可算主指标的折数不足")
    if not valid_fraction >= cfg["bootstrap"]["minimum_valid_fraction"]:
        reasons.append("有效 bootstrap 重复比例不足")
    if not np.isfinite([point, lo, hi]).all() or lo > hi:
        reasons.append("点估计或区间无效")
    if reasons:
        return {"label": "insufficient", "reasons": ["证据不足，仅报描述", *reasons]}
    if hi < 0:
        return {"label": "reverse", "reasons": ["反向，区间上界低于零"]}
    if hi < delta:
        return {"label": "not_practical", "reasons": ["未达到实用幅度，区间上界低于实用差值"]}
    if point < delta:
        reasons.append("点估计低于实用差值")
    if lo <= 0:
        reasons.append("区间下界未超过零")
    if np.count_nonzero(folds > 0) < minimum:
        reasons.append("方向为正的折数不足")
    if reasons:
        return {"label": "insufficient", "reasons": ["证据不足", *reasons]}
    if lo > delta:
        return {"label": "strong_support", "reasons": ["实用幅度有较强支持，区间下界超过实用差值"]}
    return {"label": "support", "reasons": ["支持继续，点估计达到实用差值且区间和折方向满足要求"]}


def ll_decomposition(ll_list):
    """Return adjacent loss reductions and their sum in nats, retaining signs."""
    (losses,) = _vectors(ll_list)
    if len(losses) < 2:
        raise ValueError("need at least two losses")
    diffs = losses[:-1] - losses[1:]
    total = float(diffs.sum())
    assert abs(total - (losses[0] - losses[-1])) <= 1e-12
    return diffs, total
