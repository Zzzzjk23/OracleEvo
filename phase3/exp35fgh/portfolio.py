"""Five-slot sets on one target's inputs: stage rates, strict coverage, alarms and cost. Shared by G and H analysis."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from math import comb

import numpy as np
import pandas as pd

from . import cohorts as h
from . import common as c
from . import rules

STAGES = ["D", "R", "O", "Y"]
REACHED = tuple(c.TIER_CODE[x] for x in "SCP")
GROUPS = {"Hist": c.HIST, **{a: [a] for a in [*c.ARMS, "Copy5"]}}
METRICS = ["slots", "any_slot", "D", "R", "R_high", "O", "OR", "Y", "S", "S_low", "S_high", "ever_D", "ever_R", "ever_O", "ever_Y", "sides", "alarms", "judged",
           "n_D", "n_R", "n_O", "n_Y"]


@dataclass
class View:
    """One target restricted to one set of inputs. Rows are templates, columns are inputs."""
    target: str
    ids: list
    db: np.ndarray
    q: np.ndarray
    code: np.ndarray
    tier: np.ndarray

    def __post_init__(self):
        self.pos = {e: i for i, e in enumerate(self.ids)}
        self.keys = [(str(b), int(q)) for b, q in zip(self.db, self.q)]
        self.weight = rules.input_weights(self.db) if len(self.db) else np.zeros(0)
        measured = self.code != c.NOT_MEASURED
        self.D = (self.code >= c.F1) & measured
        self.reached = self.D & np.isin(self.tier, REACHED)
        self.maybe = self.reached | (self.D & (self.tier == c.TIER_CODE["U"]))
        self.O = (self.code >= c.F2) & measured
        self.OR = self.O & self.reached
        self.Y = self.code == c.HIT
        self.usable = measured & ~np.isin(self.code, c.INVALID)

    def only(self, mask: np.ndarray) -> "View":
        return View(self.target, self.ids, self.db[mask], self.q[mask], self.code[:, mask], self.tier[:, mask])

    def rows(self, ids) -> list:
        return [self.pos[e] for e in ids]


def sets_of(fold: int, admitted=None, keep=None) -> list:
    """[(arm, rep, subset, weight inside the arm, exact ids)]. `keep(arm, fold, rep, exact)` removes slots without refill."""
    keep = keep or (lambda *_: True)
    out = [(a, r, 0, 1 / 3, [e for e in h.portfolios()[fold, r, a] if keep(a, fold, r, e)]) for a in c.ARMS for r in range(3)]
    for f, r, i, ids, w in h.copy_subsets():
        if f == fold:
            out.append(("Copy5", r, i, w / 3, [e for e in ids if (admitted is None or e in admitted) and keep("Copy5", f, r, e)]))
    return out


def measure(v: View, sets: list, strict: dict) -> list:
    """strict: exact id -> (low, high). Set coverage is the maximum over its slots, separately for both bounds."""
    out = []
    names = (("D", v.D), ("R", v.reached), ("R_high", v.maybe), ("O", v.O), ("OR", v.OR), ("Y", v.Y))
    alarms = (v.code == c.ALARM).sum(1)
    judged = alarms + ((v.code >= c.TARGET_UNKNOWN) & (v.code != c.NOT_MEASURED)).sum(1)
    sides = c.FROZEN["units_per_check"] * v.usable.sum(1)
    for arm, rep, subset, weight, ids in sets:
        rows = v.rows(ids)
        row = dict(target_id=v.target, arm=arm, rep=rep, subset=subset, weight=weight, slots=len(ids), any_slot=int(bool(ids)))
        for name, flags in names:
            got = rules.any_of(flags, rows)
            row[name] = float(got @ v.weight)
            if name in ("D", "R", "O", "Y"):
                row["n_" + name], row["ever_" + name] = int(got.sum()), int(got.any())
        row["S_low"] = max((strict[e][0] for e in ids), default=0)
        row["S_high"] = max((strict[e][1] for e in ids), default=0)
        row["S"] = row["S_low"]
        row.update(alarms=int(alarms[rows].sum()), judged=int(judged[rows].sum()), sides=int(sides[rows].sum()), n_inputs=len(v.q))
        out.append(row)
    return out


def side(table: pd.DataFrame, group: str) -> pd.DataFrame:
    """Per target: the group's expected value of every metric. Arms equal, repeats equal, subsets by their probability."""
    arms = GROUPS[group]
    x = table[table.arm.isin(arms)]
    w = x.weight.to_numpy() / len(arms)
    y = x[METRICS].to_numpy(dtype=float) * w[:, None]
    out = pd.DataFrame(y, columns=METRICS).groupby(x.target_id.to_numpy()).sum()
    total = pd.Series(w).groupby(x.target_id.to_numpy()).sum()
    if not np.allclose(total, 1):
        raise ValueError(f"{group}: weights do not sum to one")
    return out


def conditional(s: pd.DataFrame) -> dict:
    """Ratios of target means. Same-template reach and change (OR), so no set mixes one template's reach with another's change."""
    m = s.mean()
    return {"R|D": rules.ratio(m.R, m.D), "R_high|D": rules.ratio(m.R_high, m.D), "O|R": rules.ratio(m.OR, m.R), "Y|O": rules.ratio(m.Y, m.O)}


# ---------------------------------------------------------------- pairs of sets on the same inputs
def shared(v: View, left: list, right: list) -> dict:
    """Expected common support of two groups. Every (left set, right set) pair of the same repeat carries its weight.

    The expectation of a product over independently enumerated sets factorizes per input, so means per input are enough.
    """
    out = defaultdict(float)
    for rep in range(3):
        a, b = [s for s in left if s[1] == rep], [s for s in right if s[1] == rep]
        wa, wb = np.array([s[3] for s in a]), np.array([s[3] for s in b])
        wa, wb = wa / wa.sum(), wb / wb.sum()

        def mean(sets, w, flags):
            return w @ np.array([rules.any_of(flags, v.rows(s[4])) for s in sets], dtype=float)
        for name, flags in (("D", v.D), ("R", v.reached), ("O", v.O)):
            x, y = mean(a, wa, flags), mean(b, wb, flags)
            for key, value in (("both", x * y), ("left_only", x * (1 - y)), ("right_only", (1 - x) * y)):
                out[f"{name}_{key}"] += float(value @ v.weight) / 3
                out[f"n_{name}_{key}"] += float(value.sum()) / 3
        oa, ob, ya, yb = mean(a, wa, v.O), mean(b, wb, v.O), mean(a, wa, v.Y), mean(b, wb, v.Y)
        for key, value in (("Y_left_in_common_O", ya * ob), ("Y_right_in_common_O", oa * yb)):      # a Hit is also a change
            out[key] += float(value @ v.weight) / 3
            out["n_" + key] += float(value.sum()) / 3
    return dict(out)


def chosen_any(n: int, k: int) -> np.ndarray:
    """P(at least one of k drawn slots is true | j of n are true), j = 0..n."""
    return np.array([1 - comb(n - j, k) / comb(n, k) for j in range(n + 1)])


def matched(v: View, left: list, right: list, strict: dict) -> dict | None:
    """Equal numbers of valid slots: k = min of both, all k-subsets averaged. None when no pair has k > 0."""
    got, used = defaultdict(float), 0.0
    for a in left:
        for b in right:
            if a[1] != b[1]:
                continue
            w, k = a[3] * b[3] * 3, min(len(a[4]), len(b[4]))
            if k == 0:
                continue
            used += w
            for name, s in (("left", a), ("right", b)):
                table = chosen_any(len(s[4]), k)
                rows = v.rows(s[4])
                got[f"S_{name}"] += w * table[sum(strict[e][0] for e in s[4])]
                for m, flags in (("D", v.D), ("R", v.reached), ("O", v.O), ("Y", v.Y)):
                    got[f"{m}_{name}"] += w * float(table[flags[rows].sum(0)] @ v.weight)
            got["k"] += w * k
    return dict({x: y / used for x, y in got.items()}, comparable_share=used) if used else None


def prefix_strict(v: View, rows: list, mask: np.ndarray, confirmed: dict, neutral: dict, alarm_anywhere: np.ndarray | None = None) -> int:
    """Strict rule on the cells inside one budget prefix. Optional veto by an alarm anywhere in the full range."""
    for r, i in enumerate(rows):
        code = v.code[i][mask[r]]
        if not (code == c.HIT).any() or (code == c.ALARM).any() or (alarm_anywhere is not None and alarm_anywhere[i]):
            continue
        e = v.ids[i]
        keys = [v.keys[j] for j in np.nonzero(mask[r])[0]]
        first = rules.first_hits(code, keys)
        if any(confirmed[(e, v.target, *k)] for k in first) and not neutral[e, v.target]:
            return 1
    return 0


def budget(v: View, left: list, right: list, order: np.ndarray, confirmed: dict, neutral: dict, strict: dict) -> dict:
    """Both sides get the smaller full cost, walking the same input order. Only the dearer side is really cut."""
    unit = c.FROZEN["units_per_check"]
    cost = v.usable.sum(1)
    alarm = (v.code == c.ALARM).any(1)
    cache = {}

    def cut(ids, checks):
        key = tuple(ids), checks
        if key not in cache:
            rows = v.rows(ids)
            mask = rules.prefix_mask(v.usable[rows], order, checks)
            cache[key] = (prefix_strict(v, rows, mask, confirmed, neutral), prefix_strict(v, rows, mask, confirmed, neutral, alarm), mask.any(0))
        return cache[key]
    out = defaultdict(float)
    for a in left:
        for b in right:
            if a[1] != b[1]:
                continue
            w = a[3] * b[3] * 3
            full = [int(cost[v.rows(s[4])].sum()) for s in (a, b)]
            cap = min(full)
            out["zero_budget"] += w * (cap == 0)
            out["cap_sides"] += w * cap * unit
            touched = []
            for name, s, n in (("left", a, full[0]), ("right", b, full[1])):
                if cap == 0:
                    got = 0, 0, np.zeros(len(v.q), dtype=bool)
                elif n == cap:
                    got = (max((strict[e][0] for e in s[4]), default=0),) * 2 + (v.usable[v.rows(s[4])].any(0),)
                else:
                    got = cut(s[4], cap)
                out[f"S_{name}"] += w * got[0]
                out[f"S_veto_{name}"] += w * got[1]
                out[f"inputs_{name}"] += w * float(got[2].sum())
                touched.append(got[2])
            out["inputs_common"] += w * float((touched[0] & touched[1]).sum())
    return dict(out)
