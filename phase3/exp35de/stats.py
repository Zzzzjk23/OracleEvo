"""Nested equal-weight means, function-cluster bootstrap and leave-one-function-out (design 5.1)."""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import common as c


def nested_mean(frame: pd.DataFrame, value: str, levels: list[str]) -> float:
    """levels run from outermost to innermost. Average the innermost first; NaN rows are dropped up front."""
    d = frame[[*levels, value]].dropna(subset=[value])
    if d.empty:
        return float("nan")
    for i in range(len(levels), 0, -1):
        d = d.groupby(levels[:i], observed=True, sort=True)[value].mean().reset_index()
    return float(d[value].mean())


def by_function(frame: pd.DataFrame, value: str, levels: list[str]) -> pd.Series:
    """Function-level means with the same nesting; levels[0] must be the function column."""
    d = frame[[*levels, value]].dropna(subset=[value])
    for i in range(len(levels), 0, -1):
        d = d.groupby(levels[:i], observed=True, sort=True)[value].mean().reset_index()
    return d.set_index(levels[0])[value] if len(d) else pd.Series(dtype=float)


def summarize(values: pd.Series, *key) -> dict:
    """Mean over functions, percentile interval if at least five functions, and the leave-one-out range."""
    v = values.dropna().sort_index()
    n = len(v)
    a = v.to_numpy(dtype=float)
    out = dict(estimate=float(a.mean()) if n else np.nan, n_functions=n, n_nonzero_functions=int((np.abs(a) > 1e-12).sum()),
               ci_low=np.nan, ci_high=np.nan, loo_min=np.nan, loo_max=np.nan, loo_min_drops="NA", loo_max_drops="NA")
    if n >= 2:
        loo = (a.sum() - a) / (n - 1)
        out.update(loo_min=float(loo.min()), loo_max=float(loo.max()),
                   loo_min_drops=str(v.index[loo.argmin()]), loo_max_drops=str(v.index[loo.argmax()]))
    if n >= c.FROZEN["min_functions"]:
        idx = c.rng("bootstrap", *key).integers(0, n, (c.FROZEN["bootstrap"], n))
        out["ci_low"], out["ci_high"] = (float(x) for x in np.percentile(a[idx].mean(1), [2.5, 97.5]))
    return out
