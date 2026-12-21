"""3.5F/G/H portfolio layer against plain enumeration, and the single-run evidence rules of F."""
from itertools import combinations

import numpy as np
import pandas as pd
import pytest

from phase3.exp35fgh import common as c, f_eval, portfolio as pf, rules

T = "t"


def make(seed: int, rows=6, cols=8):
    rng = np.random.default_rng(seed)
    code = rng.choice(8, (rows, cols), p=[.1, .05, .1, .02, .08, .35, .18, .12]).astype(np.uint8)
    tier = rng.integers(0, 5, code.shape).astype(np.uint8)
    tier[code < c.F1] = c.NOT_MEASURED
    db = np.array(sorted(rng.choice(["a", "b", "c"], cols)))
    return pf.View(T, [f"e{i}" for i in range(rows)], db, np.arange(cols), code, tier), rng


def plans(v, rng):
    """Two groups: one single set per repeat, and one with several weighted subsets per repeat."""
    pick = lambda n: list(rng.choice(v.ids, n, replace=False))  # noqa: E731
    left = [("A", r, 0, 1 / 3, pick(int(rng.integers(0, 5)))) for r in range(3)]
    right = [("B", r, i, 1 / 3 / 4, pick(int(rng.integers(0, 5)))) for r in range(3) for i in range(4)]
    return left, right


def weight(v, j):
    return 1 / len(set(v.db)) / (v.db == v.db[j]).sum()


@pytest.mark.parametrize("seed", range(40))
def test_common_support_equals_enumeration(seed):
    v, rng = make(seed)
    left, right = plans(v, rng)
    want = dict.fromkeys(["D_both", "R_left_only", "O_both", "O_right_only", "Y_left_in_common_O", "n_O_both"], 0.0)
    hit = lambda s, flags, j: any(flags[v.pos[e], j] for e in s[4])  # noqa: E731
    for a in left:
        for b in right:
            if a[1] == b[1]:
                w = a[3] * b[3] * 3
                for j in range(len(v.q)):
                    x = w * weight(v, j)
                    want["D_both"] += x * (hit(a, v.D, j) and hit(b, v.D, j))
                    want["R_left_only"] += x * (hit(a, v.reached, j) and not hit(b, v.reached, j))
                    want["O_both"] += x * (hit(a, v.O, j) and hit(b, v.O, j))
                    want["O_right_only"] += x * (not hit(a, v.O, j) and hit(b, v.O, j))
                    want["Y_left_in_common_O"] += x * (hit(a, v.Y, j) and hit(b, v.O, j))
                    want["n_O_both"] += w * (hit(a, v.O, j) and hit(b, v.O, j))
    got = pf.shared(v, left, right)
    assert all(got[k] == pytest.approx(x, abs=1e-12) for k, x in want.items())


@pytest.mark.parametrize("seed", range(40))
def test_equal_slots_equals_enumeration(seed):
    v, rng = make(seed)
    left, right = plans(v, rng)
    strict = {e: (int(rng.random() < .3),) * 2 for e in v.ids}
    total, used = dict.fromkeys(["S_left", "S_right", "O_left", "O_right"], 0.0), 0.0
    for a in left:
        for b in right:
            k = min(len(a[4]), len(b[4]))
            if a[1] != b[1] or not k:
                continue
            w = a[3] * b[3] * 3
            used += w
            for name, s in (("left", a), ("right", b)):
                subs = list(combinations(s[4], k))
                total[f"S_{name}"] += w * np.mean([any(strict[e][0] for e in x) for x in subs])
                total[f"O_{name}"] += w * np.mean([sum(weight(v, j) for j in range(len(v.q)) if any(v.O[v.pos[e], j] for e in x)) for x in subs])
    got = pf.matched(v, left, right, strict)
    if used == 0:
        assert got is None
    else:
        assert got["comparable_share"] == pytest.approx(used)
        assert all(got[k] == pytest.approx(x / used, abs=1e-12) for k, x in total.items())


@pytest.mark.parametrize("seed", range(40))
def test_budget_prefix_is_scored_again(seed):
    """The dearer side is cut by score.budget_prefix and judged only on the cells it kept."""
    v, rng = make(seed)
    left, right = plans(v, rng)
    conf = {(e, T, *k): bool(rng.random() < .7) for e in v.ids for k in v.keys}
    neut = {(e, T): bool(rng.random() < .2) for e in v.ids}
    strict = {}
    for e, code in zip(v.ids, v.code):
        got = rules.decide(code, v.keys, {k: conf[(e, T, *k)] for k in v.keys}, neut[e, T])
        strict[e] = got["low"], got["high"]
    order = rng.permutation(len(v.q))
    total = dict.fromkeys(["S_left", "S_right", "zero_budget"], 0.0)
    for a in left:
        for b in right:
            if a[1] != b[1]:
                continue
            w, sides = a[3] * b[3] * 3, (("left", a), ("right", b))
            cap = min(sum(int(v.usable[v.pos[e]].sum()) for e in s[4]) for _, s in sides)
            total["zero_budget"] += w * (cap == 0)
            for name, s in sides:
                if not cap:
                    continue
                kept, n = {e: [] for e in s[4]}, 0
                for j in order:
                    for e in s[4]:
                        if v.usable[v.pos[e], j] and n < cap:
                            kept[e].append(int(j))
                            n += 1
                ok = False
                for e, js in kept.items():
                    code = {v.keys[j]: v.code[v.pos[e], j] for j in js}
                    first = sorted(k for k, x in code.items() if x == c.HIT)[:5]
                    ok |= c.ALARM not in code.values() and any(conf[(e, T, *k)] for k in first) and not neut[e, T]
                total[f"S_{name}"] += w * ok
    got = pf.budget(v, left, right, order, conf, neut, strict)
    assert all(got[k] == pytest.approx(x, abs=1e-12) for k, x in total.items())


def test_reach_of_one_template_is_not_lent_to_another():
    """e0 is reached but unchanged, e1 changed with an unknown location: no reached change, only an upper bound."""
    v = pf.View(T, ["e0", "e1"], np.array(["a"]), np.array([0]), np.array([[c.F1], [c.F2]], np.uint8), np.array([[c.TIER_CODE["S"]], [c.TIER_CODE["U"]]], np.uint8))
    row = pf.measure(v, [("A", 0, 0, 1.0, ["e0", "e1"])], {"e0": (0, 0), "e1": (0, 0)})[0]
    assert (row["R"], row["O"], row["OR"]) == (1, 1, 0)
    assert pf.conditional(pd.DataFrame([row])[["D", "R", "R_high", "O", "OR", "Y"]])["O|R"] == 0


def test_empty_set_is_a_zero_and_its_ratio_is_missing():
    v, _ = make(0)
    row = pf.measure(v, [("A", 0, 0, 1.0, [])], {})[0]
    assert (row["S"], row["S_high"], row["O"], row["slots"]) == (0, 0, 0, 0)
    assert np.isnan(pf.conditional(pd.DataFrame([row])[["D", "R", "R_high", "O", "OR", "Y"]])["R|D"])


def test_weights_must_sum_to_one():
    row = dict.fromkeys(pf.METRICS, 1.0)
    half = pd.DataFrame([dict(row, target_id=T, arm="M0", weight=0.5)])
    with pytest.raises(ValueError):
        pf.side(half, "M0")


def run(outcome="F2", ref="r", mut="m", order="forward"):
    return dict(order=order, outcome=outcome, hash_ref_l=ref, hash_ref_r=ref, hash_mut_l=mut, hash_mut_r=mut)


def test_start_needs_two_equal_forward_runs():
    assert f_eval.stable([run(), run(), run(order="backward")], "F2")
    assert not f_eval.stable([run(), run("F1"), run(order="backward")], "F2")
    assert not f_eval.stable([run(), run(mut="x"), run(order="backward")], "F2")
    assert f_eval.stable([run(), run(), run("F1", order="backward")], "F2")
    assert not f_eval.backward_same([run(), run(), run("F1", order="backward")], "F2")


def test_shared_side_must_stay_the_same_and_deviate():
    start, hit = [run(), run()], [dict(run("Hit"), hash_ref_r="r2", hash_mut_r="x")] * 2
    assert f_eval.fixed_side(start, 0, hit, 0) == dict(shared_stable=True, shared_deviates=True)
    assert f_eval.fixed_side(start, 0, hit, 1) == dict(shared_stable=False, shared_deviates=False)
    calm = [dict(run("Hit"), hash_mut_l="r")] * 2
    assert not f_eval.fixed_side([dict(run(), hash_mut_l="r")] * 2, 0, calm, 0)["shared_deviates"]
