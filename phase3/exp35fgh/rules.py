"""Pure scoring, selection and averaging rules of 3.5F/G/H. No file access, so every rule is testable on toy matrices.

Codes follow common.CODE: 0 missing_slot, 1 invalid_sql, 2 ref_unknown, 3 ref_alarm, 4 target_unknown, 5 F1, 6 F2, 7 Hit.
255 marks a cell that was never executed. It is missing data, never an executed unknown.
"""
from __future__ import annotations

from itertools import combinations
from math import comb

import numpy as np

from . import common as c

EXITS = ["no_raw_hit", "ref_veto", "not_confirmed", "neutral", "undecided", "strict"]


# ---------------------------------------------------------------- strict score of one (target, template) pair
def first_hits(code: np.ndarray, keys: list, tries: int = 5) -> list:
    """The first raw Hits in (db_id, q_idx) order. A single reference alarm in the scope removes all of them."""
    if (code == c.ALARM).any():
        return []
    return sorted(keys[j] for j in np.nonzero(code == c.HIT)[0])[:tries]


def decide(code: np.ndarray, keys: list, confirmed: dict, neutral, tries: int = 5) -> dict:
    """The 3.5 `covers` rule on exactly this scope, with bounds when something was not measured.

    `confirmed` maps an input key to True, False or None (not run). `neutral` is True, False or None.
    """
    n = np.bincount(code[code != c.NOT_MEASURED], minlength=len(c.LABELS))
    holes = int((code == c.NOT_MEASURED).sum())
    hits = int(n[c.HIT])
    first = first_hits(code, keys, tries)
    answers = [confirmed.get(k) for k in first]
    yes = any(a is True for a in answers)
    open_answer = any(a is None for a in answers)
    out = dict(n_inputs=len(code), n_missing=holes, **{a: int(x) for a, x in zip(c.COUNT_NAMES, n)}, first=first,
               n_confirm_tried=len(first), confirmed=yes, neutral=bool(neutral) if hits else False)
    if n[c.ALARM] or neutral is True:                    # known vetoes settle the pair even with missing cells
        low = high = 0
    elif holes:
        low, high = 0, 1
    elif not hits:
        low = high = 0
    elif yes:
        low, high = (1, 1) if neutral is False else (0, 1)
    else:
        low, high = 0, int(open_answer)
    out["exit"] = ("ref_veto" if hits and n[c.ALARM] else "undecided" if low < high else "no_raw_hit" if not hits else
                   "not_confirmed" if not yes else "neutral" if neutral else "strict")
    return dict(out, covers=low == 1, low=low, high=high)


# ---------------------------------------------------------------- F: same input, other relation
def shared_side(first: tuple, second: tuple):
    """(side of the first pair, side of the second pair) when exactly one full SQL text is shared, else None.

    Texts are compared character by character. Order inside a pair does not matter, so a swapped pair is the same pair.
    """
    a, b = set(first), set(second)
    common = a & b
    if a == b or len(common) != 1:
        return None
    t = common.pop()
    return first.index(t), second.index(t)


def same_pair(first: tuple, second: tuple) -> bool:
    return set(first) == set(second)


RESCUE_ORDER = ["rescued", "undecided", "start_unstable", "confirm_failed_here", "neutral", "not_confirmed", "ref_veto",
                "other_input_only", "other_input_raw_only", "compared_no_hit", "no_comparable"]


def rescue_status(e1_code: int, exit_: str, confirmed_here, start_stable: bool, comparable: bool) -> str:
    """Verdict for one (start e0, K, other relation e1). `exit_` is the pair verdict on the target's whole range."""
    if not comparable:
        return "no_comparable"
    if e1_code == c.NOT_MEASURED:
        return "undecided"
    if e1_code != c.HIT:
        return "other_input_only" if exit_ == "strict" else "other_input_raw_only" if exit_ != "no_raw_hit" else "compared_no_hit"
    if exit_ == "ref_veto":
        return "ref_veto"
    if exit_ in ("neutral", "not_confirmed"):
        return exit_
    if exit_ != "strict" or confirmed_here is None:      # something was not measured: never in the numerator
        return "undecided"
    if confirmed_here is not True:
        return "confirm_failed_here"
    return "rescued" if start_stable else "start_unstable"


def best_status(statuses) -> str:
    got = set(statuses)
    return next((s for s in RESCUE_ORDER if s in got), "no_comparable")


# ---------------------------------------------------------------- G: choosing inputs
def ranked(scores: dict, ties: dict, k: int) -> list:
    """Highest score first, ties by digest, then by key. Always min(k, n) items, zero scores included."""
    return sorted(scores, key=lambda q: (-scores[q], ties[q], q))[:k]


def drawn(ties: dict, k: int) -> list:
    return sorted(ties, key=lambda q: (ties[q], q))[:k]


# ---------------------------------------------------------------- portfolios
def any_of(flags: np.ndarray, rows: list) -> np.ndarray:
    """flags: candidates x inputs. An empty portfolio gives all False."""
    return flags[rows].any(0) if len(rows) else np.zeros(flags.shape[1], dtype=bool)


def input_weights(dbs) -> np.ndarray:
    """Inputs equal within a database, databases equal. Sums to one."""
    dbs = np.asarray(dbs)
    names, inv, n = np.unique(dbs, return_inverse=True, return_counts=True)
    return 1.0 / (len(names) * n[inv])


def ratio(num: float, den: float) -> float:
    return num / den if den else float("nan")


def k_subset_any(flags: list, k: int) -> float:
    """Mean over all k-subsets of 'at least one true'. Exact enumeration, NaN when k is zero."""
    if k == 0:
        return float("nan")
    sets = list(combinations(range(len(flags)), k))
    got = sum(any(flags[i] for i in s) for s in sets) / len(sets)
    h = sum(map(bool, flags))
    closed = 1 - comb(len(flags) - h, k) / comb(len(flags), k)
    if abs(got - closed) > 1e-12:
        raise AssertionError("subset enumeration")
    return got


def prefix_mask(instantiable: np.ndarray, order: np.ndarray, checks: int) -> np.ndarray:
    """First `checks` instantiable cells, walking inputs in `order` and slots top to bottom (score.budget_prefix)."""
    out = np.zeros_like(instantiable, dtype=bool)
    walk = instantiable[:, order].T.ravel()
    keep = walk & (np.cumsum(walk) <= checks)
    out[:, order] = keep.reshape(len(order), -1).T
    return out


# ---------------------------------------------------------------- averages and intervals
def target_mean(values: dict) -> float:
    v = list(values.values())
    return float(np.mean(v)) if v else float("nan")


def function_mean(values: dict, function: dict) -> float:
    groups = {}
    for t, v in values.items():
        groups.setdefault(function[t], []).append(v)
    return float(np.mean([np.mean(v) for v in groups.values()])) if groups else float("nan")


def cluster_interval(values: dict, function: dict, stage: str, *key) -> dict:
    """Target-equal mean. Whole functions are redrawn and the mean is re-weighted by the targets drawn (design 6.1)."""
    names = sorted({function[t] for t in values})
    total = np.array([sum(v for t, v in values.items() if function[t] == f) for f in names], dtype=float)
    size = np.array([sum(function[t] == f for t in values) for f in names], dtype=float)
    n = len(names)
    out = dict(estimate=float(total.sum() / size.sum()) if n else np.nan, n_targets=len(values), n_functions=n,
               n_nonzero_targets=int(sum(abs(v) > 1e-12 for v in values.values())),
               n_nonzero_functions=int((np.abs(total) > 1e-12).sum()), ci_low=np.nan, ci_high=np.nan,
               loo_min=np.nan, loo_max=np.nan, loo_min_drops="NA", loo_max_drops="NA", function_equal=function_mean(values, function))
    if n >= 2:
        loo = (total.sum() - total) / (size.sum() - size)
        out.update(loo_min=float(loo.min()), loo_max=float(loo.max()), loo_min_drops=names[int(loo.argmin())],
                   loo_max_drops=names[int(loo.argmax())])
    if n >= c.FROZEN["stats"]["min_functions"]:
        pick = c.rng(stage, *key).integers(0, n, (c.FROZEN["stats"]["bootstrap"], n))
        means = total[pick].sum(1) / size[pick].sum(1)
        out["ci_low"], out["ci_high"] = (float(x) for x in np.percentile(means, [2.5, 97.5]))
    return out


def binary_mean(values: dict, binary: dict) -> float:
    return function_mean(values, binary)


def difference_bounds(a: tuple, b: tuple) -> tuple:
    """Lowest and highest A minus B from their own bounds."""
    return a[0] - b[1], a[1] - b[0]
