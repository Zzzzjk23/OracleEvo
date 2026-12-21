"""Database-free checks derived from OracleEvo_Phase35_FGH.md, §9.1 (rows numbered from 1)."""

import hashlib
import inspect
import json
import math
from collections import Counter
from itertools import product
from statistics import mean

import numpy as np
import pandas as pd
import pytest

from phase3.exp35 import score
from phase3.exp35de import d1
from phase3.exp35fgh import cohorts, common, engine, g, rules


STATES = ("missing_slot", "invalid_sql", "ref_unknown", "ref_alarm", "target_unknown", "F1", "F2", "Hit")
SEED = 20261218


def _digest(stage, *parts):
    payload = json.dumps([SEED, stage, *parts], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def test_protocol():
    """§9.1 rows 1–4, 10–11 and supplement — state codes and frozen digest/random order (§1)."""
    assert common.CODE == dict(zip(STATES, range(8)))
    assert common.NOT_MEASURED == 255
    assert common.FROZEN["confirm_tries"] == 5
    assert common.FROZEN["confirm_repeats"] == 2
    assert common.FROZEN["stats"]["bootstrap"] == 10_000
    key = ("G.random", "库", "db", 3, 1, "q")
    h = _digest(*key)
    assert common.digest(*key) == h
    generator = np.random.Generator(np.random.PCG64(int(h[:16], 16)))
    np.testing.assert_array_equal(common.rng(*key).random(10), generator.random(10))


@pytest.fixture(scope="module")
def matrices():
    gen = np.random.default_rng(SEED)
    cases = []
    for _ in range(112):
        n, m = map(int, gen.integers(2, 9, size=2))
        codes = gen.integers(0, 8, size=(n, m), dtype=np.uint8)
        incomplete = codes.copy()
        incomplete.flat[gen.choice(codes.size, size=2, replace=False)] = 255
        keys = [(f"d{j % 3}", int(j // 3)) for j in gen.permutation(m)]
        cases.append((codes, incomplete, keys))
    return cases


def _complete(row, keys, answers, neutral):
    """§2.2 on fully observed data, in key order, independent of matrix column order."""
    events = dict(zip(keys, row))
    hits = [key for key in sorted(events) if events[key] == 7]
    if not hits:
        return [], "no_raw_hit"
    if 3 in row:
        return [], "ref_veto"
    if not any(answers[key] for key in hits[:5]):
        return hits[:5], "not_confirmed"
    return hits[:5], "neutral" if neutral else "strict"


def _possible(row, keys, answers, neutral):
    """Complete every 255 and every unknown decision, including confirmations for new Hits."""
    holes = [j for j, value in enumerate(row) if value == 255]
    outcomes = set()
    for states in product(range(8), repeat=len(holes)):
        filled = list(row)
        for j, value in zip(holes, states):
            filled[j] = value
        unknown = [key for key, value in zip(keys, filled) if value == 7 and answers.get(key) is None]
        for bits in product((False, True), repeat=len(unknown)):
            evidence = answers | dict(zip(unknown, bits))
            for veto in (False, True) if neutral is None else (neutral,):
                _, reason = _complete(filled, keys, evidence, veto)
                outcomes.add(int(reason == "strict"))
    return min(outcomes), max(outcomes)


def test_complete_pairs_and_local_rescue(matrices):
    """§9.1 rows 1–4 and supplement — compare whole-pair decisions and rescue at each K."""
    gen = np.random.default_rng(17)
    for codes, _, keys in matrices:
        order = sorted(range(len(keys)), key=keys.__getitem__)
        db, q = zip(*(keys[j] for j in order))
        for row in codes:
            answers = dict(zip(keys, gen.integers(2, size=len(keys)).astype(bool).tolist()))
            veto = bool(gen.integers(2))
            first, reason = _complete(row, keys, answers, veto)
            got = rules.decide(row, keys, answers, veto)
            assert got["first"] == rules.first_hits(row, keys) == first
            assert got["exit"] == reason
            strict = int(reason == "strict")
            assert (got["low"], got["high"], got["covers"]) == (strict, strict, bool(strict))

            events = {k: STATES[v] for k, v in zip(keys, row)}
            old = score.covers(events, lambda b, i: answers[b, i], lambda: veto)
            conf = {("e", "t", *key): answer for key, answer in answers.items()}
            de = d1.pair_score("e", "t", db, q, row[order], conf, {("e", "t"): veto})
            for field in ("covers", "confirmed", "n_hit", "n_ref_alarm", "n_confirm_tried"):
                assert got[field] == old[field] == de[field]
            for k, state in zip(keys, row):
                status = rules.rescue_status(state, got["exit"], answers[k], True, True)
                assert (status == "rescued") == (strict and state == 7 and answers[k])
                if strict and state != 7:
                    assert status == "other_input_only"


def test_completion_bounds(matrices):
    """§9.1 rows 1–4 and supplement — §6.2 completion extrema, OR and paired differences."""
    gen = np.random.default_rng(31)
    for _, codes, keys in matrices:
        estimates, exact = [], []
        for row in codes:
            answers = {k: (False, True, None)[gen.integers(3)] for k, v in zip(keys, row) if v == 7}
            veto = (False, None, True)[gen.integers(3)]
            lo, hi = _possible(row, keys, answers, veto)
            got = rules.decide(row, keys, answers, veto)
            assert got["n_missing"] == list(row).count(255)
            assert got["n_ref_unknown"] == list(row).count(2)
            assert got["n_target_unknown"] == list(row).count(4)
            assert 0 <= got["low"] <= lo <= hi <= got["high"] <= 1
            assert got["covers"] == (got["low"] == 1)
            if 255 not in row or 3 in row or (veto and 7 in row):
                assert (got["low"], got["high"]) == (lo, hi)
            estimates.append((got["low"], got["high"]))
            exact.append((lo, hi))

        # Candidates can be completed independently. Compare disjoint portfolios.
        bounds = []
        for ids in (list(range(0, len(codes), 2)), list(range(1, len(codes), 2))):
            interval = tuple(map(int, rules.any_of(np.array(estimates, dtype=bool), ids)))
            possibilities = [int(any(bits)) for bits in product(*(exact[i] for i in ids))]
            assert interval[0] <= min(possibilities) <= max(possibilities) <= interval[1]
            bounds.append(interval)
        differences = [a - b for a, b in product(*bounds)]
        assert rules.difference_bounds(*bounds) == (min(differences), max(differences))


@pytest.mark.parametrize("row, answers, veto, expected", [
    ([7, 255], {0: True}, False, (0, 1)),  # possible veto outside the Hit
    ([255, 7, 7, 7, 7, 7], {i: i == 5 for i in range(1, 6)}, False, (0, 1)),
    ([7], {}, False, (0, 1)),
    ([7], {0: True}, None, (0, 1)),
    ([7, 255], {0: None}, True, (0, 0)),
    pytest.param([255, 5], {}, True, (0, 0), id="known-neutral-no-observed-hit"),
    ([3, 255], {}, None, (0, 0)),
])
def test_missing_evidence(row, answers, veto, expected):
    """§9.1 rows 1, 3 and supplement — possible reorder or veto, known veto always final (§6.2)."""
    keys = [("db", j) for j in range(len(row))]
    evidence = {keys[j]: answer for j, answer in answers.items()}
    assert _possible(row, keys, evidence, veto) == expected
    result = rules.decide(np.array(row), keys, evidence, veto)
    assert (result["low"], result["high"]) == expected


@pytest.mark.parametrize("states, confirmed, here, reason, local", [
    ([7, 3], {0}, 0, "ref_veto", "ref_veto"),
    ([6, 7], {1}, 0, "strict", "other_input_only"),
    ([7] * 6, {5}, 5, "not_confirmed", "not_confirmed"),
    ([7, 7], {1}, 0, "strict", "confirm_failed_here"),
])
def test_same_k(states, confirmed, here, reason, local):
    """§9.1 rows 1–4 — distant alarm, other input, sixth Hit and failed local confirmation."""
    keys = [("db", j) for j in range(len(states))]
    answers = {k: j in confirmed for j, k in enumerate(keys)}
    # Put the sixth Hit first in storage. Only a new scope can change the first five.
    result = rules.decide(np.array(states[::-1]), keys[::-1], answers, False)
    assert result["exit"] == reason
    assert result["covers"] == (reason == "strict")
    assert rules.rescue_status(states[here], result["exit"], here in confirmed, True, True) == local
    if len(states) == 6 or 3 in states:
        assert rules.decide(np.array([7]), [keys[here]], answers, False)["covers"]


def test_relation_identity():
    """§9.1 rows 5–6 — direction and duplicate text, exact shared SQL is only a prerequisite."""
    pair = ("SELECT 'a  b'", "SELECT 2")
    for other in (pair, pair[::-1]):
        assert rules.same_pair(pair, other)
        assert rules.shared_side(pair, other) is None
        assert rules.rescue_status(7, "strict", True, True, False) == "no_comparable"
    assert not rules.same_pair(pair, ("SELECT 3", pair[0]))
    assert rules.shared_side(pair, ("SELECT 3", pair[0])) == (0, 1)
    assert rules.shared_side(pair, ("SELECT 'a b'", "SELECT 3")) is None
    assert rules.rescue_status(7, "strict", True, False, True) == "start_unstable"


def test_rescue_or():
    """§9.1 row 7 — OR across two successful alternatives and three starts for one K."""
    starts = [rules.best_status(["rescued", "ref_veto", "rescued"]) for _ in range(3)]
    assert rules.best_status(starts) == "rescued"
    # Three starts by two inputs. No rescue at the second input.
    flags = np.array([[status == "rescued", False] for status in starts])
    per_input = rules.any_of(flags, [0, 1, 2])
    assert per_input.tolist() == [True, False]
    assert rules.any_of(per_input[:, None], [0, 1]).tolist() == [True]


def test_reference_vectors(monkeypatch):
    """§9.1 row 8 — missing, empty and order-unstable count vectors."""
    monkeypatch.setattr(common, "read_json", lambda _: {"mutants": {"t": {"slots": [1, 2]}}})
    tiers = engine.Tiers({"zero": ("", ""), "partial": (None, ""), "unstable": ("1:1", "2:1"),
                          "one": ("1:1", "1:1"), "two": ("1:2", "1:2")})
    for missing in ("absent", "partial", "unstable"):
        assert tiers("t", ("zero", missing), False)[0] == "U"
    for pair, expected in [(("zero", "zero"), "N"), (("one", "zero"), "P"),
                           (("one", "one"), "S"), (("one", "two"), "C")]:
        assert tiers("t", pair, False)[0] == expected
    assert tiers("t", ("one", "two"), True)[0] == "U"


def _pool(size):
    inputs, features = [], []
    who = {"a": ("G14", 0, "ordinary"), "b": ("G7T", 1, "ordinary")}
    for db, family, i in product(("db1", "db2"), range(4), range(size)):
        q = family * 10 + i
        inputs.append(("ordinary", db, family, q, f"{db}-q{q}"))
        for t in who:
            # Family 0 has no valid template. Elsewhere rank validity and reach differently.
            reach = (i if t == "a" else size - i) if family else 0
            valid = 2 * size - reach if family else 0
            features.append((t, db, q, reach, valid, reach // 2, reach - reach // 2))
    pool = pd.DataFrame(inputs, columns=["env", "db_id", "family", "q_idx", "q_id"])
    scores = pd.DataFrame(features, columns=["target_id", "db_id", "q_idx", "n_reach", "n_valid",
                                             "n_reach_0", "n_reach_1"])
    return pool, scores, who


@pytest.mark.parametrize("size", [10, 3, 1])
def test_selection_layers(size):
    """§9.1 rows 9–10 — equal quotas, pool membership, full frozen ordering even at zero."""
    pool, scores, who = _pool(size)
    layers = g.layers(pool)
    assert len(layers) == 2 * 4
    result = g.choose(pool, scores, who)
    by_score = scores.set_index(["target_id", "db_id", "q_idx"]).to_dict("index")
    by_strategy = {"L": "n_reach", "V": "n_valid", "H0": "n_reach_0", "H1": "n_reach_1"}
    expected = {("*", "R", j) for j in range(20)} | set(product(who, by_strategy, [0]))
    groups = result.groupby(["env", "db_id", "family", "target_id", "strategy", "draw"])
    assert set(groups.groups) == {layer + arm for layer in layers for arm in expected}
    for (env, db, family, t, strategy, j), part in groups:
        family, j = int(family), int(j)
        ids = layers[env, db, family]
        assert ids == {q: f"{db}-q{q}" for q in range(10 * family, 10 * family + size)}
        if strategy == "R":
            ties = {q: _digest("G.random", env, db, family, j, name) for q, name in ids.items()}
            points = dict.fromkeys(ids, 0)
        else:
            ties = {q: _digest("G.tie", env, db, family, name) for q, name in ids.items()}
            points = {q: by_score[t, db, q][by_strategy[strategy]] for q in ids}
            assert part.all_zero_layer.tolist() == [not any(points.values())] * size
        order = sorted(ids, key=lambda q: (-points[q], ties[q], q))
        k = min(size, 4)
        ranked = part.sort_values("rank")
        assert ranked.q_idx.tolist() == order
        assert ranked.q_id.tolist() == [ids[q] for q in order]
        assert ranked.tie_key.tolist() == [ties[q] for q in order]
        assert ranked.quota.tolist() == [k] * size
        assert ranked.loc[ranked.selected, "q_idx"].tolist() == order[:k]


def test_reference_only_selection():
    """§9.1 row 11 — no mutant result input, invariant manifest and shared R across targets."""
    assert list(inspect.signature(g.choose).parameters) == ["pool", "scores", "who"]
    pool, scores, who = _pool(10)
    # Only pool, reference numerators and target metadata enter choose. There is no outcome join.
    original = g.choose(pool, scores, who)
    shuffled = g.choose(pool.sample(frac=1, random_state=1), scores.sample(frac=1, random_state=2), who)
    pd.testing.assert_frame_equal(original, shuffled)
    assert hashlib.sha256(original.to_csv(index=False).encode()).digest() == hashlib.sha256(
        shuffled.to_csv(index=False).encode()).digest()
    for t in who:
        single = g.choose(pool, scores[scores.target_id == t], {t: who[t]})
        pd.testing.assert_frame_equal(single[single.strategy == "R"], original[original.strategy == "R"])


def test_identical_inputs():
    """§9.1 row 9 — L and every R select the same inputs, hence the same strict score."""
    pool, scores, who = _pool(3)
    choices = g.choose(pool, scores, who)
    events = {(r.db_id, r.q_idx): 7 if r.q_idx % 10 == 0 else 6 for r in pool.itertuples()}
    evidence = {key: key == sorted(events)[0] for key in events}

    def evaluate(frame):
        keys = list(zip(frame.db_id, frame.q_idx))
        assert set(keys) == events.keys()
        return rules.decide(np.array([events[k] for k in keys]), keys, evidence, False)

    selected = choices[choices.selected]
    local = evaluate(selected[(selected.strategy == "L") & (selected.target_id == "a")])
    random = [evaluate(part) for _, part in selected[selected.strategy == "R"].groupby("draw")]
    assert local["covers"] and all(result == local for result in random)
    assert int(local["covers"]) - mean(r["covers"] for r in random) == 0


def test_fold_scores_and_halves():
    """§9.1 rows 8, 10–11 — count only valid S/C/P on a fixed fold and split by structure."""
    for struct in ("shared", None):
        for exact in ("a", "b"):
            assert g.half_of(exact, struct) == int(_digest("G.half", struct or exact), 16) % 2
    rows = []
    for i, tier in enumerate(["S", "C", "P", "N", "U", "S", "P"]):
        rows.append(("t", "db", 0, str(i), i != 6, "holds" if i != 5 else "alarm", tier, f"L{i}", "R"))
    ref = pd.DataFrame(rows, columns=["target_id", "db_id", "q_idx", "exact_id", "in_e_fold",
                                      "ref_state", "tier", "text_l", "text_r"])
    result = g.score_table(ref, {str(i): i % 2 for i in range(7)})
    assert len(result) == 1
    row = result.iloc[0]
    assert (row.n_e, row.n_valid, row.n_reach, row.n_unknown) == (6, 5, 3, 1)
    assert (row.n_reach_0, row.n_reach_1) == (2, 1)


def test_repeated_exact():
    """§9.1 row 15 — repeated reference cell counts only once per exact (§4.3)."""
    cell = dict(target_id="t", db_id="d", q_idx=0, exact_id="e", in_e_fold=True,
                ref_state="holds", tier="S", text_l="L", text_r="R")
    other = dict(cell, exact_id="f", tier="N", text_l="F")
    row = g.score_table(pd.DataFrame([cell, other, cell]), {"e": 0, "f": 1}).iloc[0]
    assert (int(row.n_e), int(row.n_valid), int(row.n_reach)) == (2, 2, 1)


def test_copy_five(monkeypatch):
    """§9.1 row 12 — the six possible omissions are equally likely, only one loses the Hit."""
    candidates = list("abcdef")
    cards = pd.DataFrame({"fold": 1, "rep": 0, "exact_id": candidates})
    monkeypatch.setattr(cohorts, "copy_templates", lambda: cards)
    draws = cohorts.copy_subsets()
    assert len(draws) == 6
    assert {frozenset(group) for _, _, _, group, _ in draws} == {
        frozenset(candidates) - {e} for e in candidates
    }
    assert all((f, r, len(group)) == (1, 0, 5) and weight == pytest.approx(1 / 6)
               for f, r, _, group, weight in draws)
    assert sum(w for _, _, _, group, w in draws if "a" in group) == pytest.approx(5 / 6)
    assert rules.k_subset_any([True] + [False] * 5, 5) == pytest.approx(5 / 6)


def test_empty_slots():
    """§9.1 row 13 — empty five-slot portfolio, no conditional support."""
    empty = np.zeros((5, 4), dtype=np.uint8)
    pairs = [rules.decide(row, [("d", j) for j in range(4)], {}, False) for row in empty]
    assert rules.k_subset_any([p["covers"] for p in pairs], 5) == 0
    assert not rules.any_of(empty == 7, list(range(5))).any()
    assert not rules.any_of(empty == 7, []).any()
    assert math.isnan(rules.ratio(0, 0))
    assert math.isnan(rules.k_subset_any([], 0))


def test_joint_event():
    """§9.1 row 14 — reliable reach and output change must belong to the same candidate."""
    codes = np.array([[5], [6]])
    tiers = np.array([["S"], ["U"]])
    changed = np.isin(codes, [6, 7])
    reached = np.isin(tiers, ["S", "C", "P"])
    rows = [0, 1]
    assert rules.any_of(changed, rows)[0] and rules.any_of(reached, rows)[0]
    assert not rules.any_of(changed & reached, rows)[0]
    assert rules.any_of(changed & (reached | (tiers == "U")), rows)[0]


def _subset_probability(flags, k):
    # Walk bit masks, so the oracle never uses the production combinations helper.
    selections = [mask for mask in range(1 << len(flags)) if mask.bit_count() == k]
    return mean(any(hit and mask & (1 << i) for i, hit in enumerate(flags)) for mask in selections)


def _db_mean(keys, flags):
    return mean(mean(int(flags[j]) for j, k in enumerate(keys) if k[0] == db)
                for db in {k[0] for k in keys})


def test_portfolio_enumeration(matrices):
    """§9.1 rows 12–14 and supplement — subset OR, DB weights, joint support and denominators."""
    gen = np.random.default_rng(42)
    for codes, _, keys in matrices:
        n, m = codes.shape
        tiers = gen.choice(["S", "C", "P", "N", "U"], codes.shape)
        dbs = [db for db, _ in keys]
        weights = rules.input_weights(dbs)
        for j in range(m):
            assert weights[j] == pytest.approx(_db_mean(keys, [i == j for i in range(m)]))

        defined = np.isin(codes, [5, 6, 7])
        reached = defined & np.isin(tiers, ["S", "C", "P"])
        changed = np.isin(codes, [6, 7])
        masks = (defined, reached, changed, codes == 7, changed & reached)
        a, b = list(range(0, n, 2)), list(range(1, n, 2))
        events = []
        for i, row in enumerate(codes):
            events.append([])
            for j, state in enumerate(row):
                r = state in (5, 6, 7) and tiers[i, j] in ("S", "C", "P")
                events[i].append((state in (5, 6, 7), r, state in (6, 7), state == 7, r and state in (6, 7)))

        for index, mask in enumerate(masks):
            left, right = rules.any_of(mask, a), rules.any_of(mask, b)
            expected = [[any(events[i][j][index] for i in group) for j in range(m)] for group in (a, b)]
            assert left.tolist() == expected[0] and right.tolist() == expected[1]
            shared = [x and y for x, y in zip(*expected)]
            assert weights @ (left & right) == pytest.approx(_db_mean(keys, shared))
        for num, den in [(1, 0), (4, 1), (3, 2)]:
            def rate(stage):
                flags = [any(events[i][j][stage] for i in a) for j in range(m)]
                return _db_mean(keys, flags)

            actual = rules.ratio(weights @ rules.any_of(masks[num], a), weights @ rules.any_of(masks[den], a))
            if rate(den):
                assert actual == pytest.approx(rate(num) / rate(den))
            else:
                assert math.isnan(actual)
        for j in range(m):
            flags = [row[j] == 7 for row in codes]
            for k in range(1, n + 1):
                assert rules.k_subset_any(flags, k) == pytest.approx(_subset_probability(flags, k))


def test_shared_budget(matrices):
    """§9.1 supplement and row 13 — §5.3 shared cap, digest order and zero support."""
    for codes, _, keys in matrices:
        n, m = codes.shape
        order = np.array(sorted(range(m), key=lambda j: _digest("budget", *keys[j])))
        mask = codes >= 2
        common_cap = min(int(mask[::2].sum()), int(mask[1::2].sum()))
        for side in (mask[::2], mask[1::2], mask):
            walk = [(i, j) for j in order for i in range(len(side)) if side[i, j]]
            for cap in (0, common_cap, n * m):
                expected = set(walk[:cap])
                legacy = score.budget_prefix(order, range(len(side)), lambda i, j: side[i, j], 4 * cap)
                got = rules.prefix_mask(side, order, cap)
                assert got.shape == side.shape
                assert set(zip(*np.nonzero(got))) == legacy == expected


def test_draws_and_ranks(matrices):
    """§9.1 row 10 and supplement — rank by counting predecessors, including digest collisions."""
    gen = np.random.default_rng(123)
    for codes, _, keys in matrices:
        points = {key: int((column == 7).sum()) for key, column in zip(keys, codes.T)}
        ties = {key: str(gen.integers(3)) for key in keys}
        for use_score in (False, True):
            priority = {k: (-points[k] if use_score else 0, ties[k], k) for k in keys}
            rank = {k: sum(priority[x] < priority[k] for x in keys) for k in keys}
            order = [next(k for k in keys if rank[k] == j) for j in range(len(keys))]
            for quota in (0, 1, 4, len(keys) + 1):
                got = rules.ranked(points, ties, quota) if use_score else rules.drawn(ties, quota)
                assert got == order[:quota]


def test_weighting_and_aliases():
    """§9.1 row 15 — three targets in the large function, one in the small, two binary aliases."""
    values = {"a": 1, "b": 1, "c": 1, "d": -1}
    functions = dict(a="large", b="large", c="large", d="small")
    binaries = dict(a="same", b="same", c="second", d="third")
    assert rules.target_mean(values) == (3 - 1) / 4
    assert rules.function_mean(values, functions) == (1 - 1) / 2
    assert rules.binary_mean(values, binaries) == pytest.approx((1 + 1 - 1) / 3)
    stats = rules.cluster_interval(values, functions, "H")
    assert stats["estimate"] == 0.5 and stats["function_equal"] == 0
    assert (stats["loo_min"], stats["loo_max"]) == (-1, 1)
    assert (stats["loo_min_drops"], stats["loo_max_drops"]) == ("large", "small")
    assert math.isnan(stats["ci_low"]) and math.isnan(stats["ci_high"])


def test_cluster_deletions(matrices):
    """§9.1 row 15 and supplement — delete all targets of each function, then recompute."""
    for codes, _, keys in matrices:
        values = {k: int(a == 7) - int(b == 7) for k, a, b in zip(keys, codes[0], codes[1])}
        functions = {k: k[0] for k in keys}
        stats = rules.cluster_interval(values, functions, "H")
        names = set(functions.values())
        loo = {f: mean(values[k] for k in keys if functions[k] != f) for f in names}
        grouped = [mean(values[k] for k in keys if functions[k] == f) for f in names]
        assert stats["estimate"] == pytest.approx(mean(values.values()))
        assert stats["function_equal"] == pytest.approx(mean(grouped))
        assert stats["loo_min"] == loo[stats["loo_min_drops"]] == min(loo.values())
        assert stats["loo_max"] == loo[stats["loo_max_drops"]] == max(loo.values())


def test_bootstrap_clusters():
    """§9.1 row 15 — §6.1 redraw whole functions with replacement, reweight by drawn targets."""
    functions = dict(enumerate("aaaabbcde"))
    values = dict(enumerate([1, 1, 1, 0, -1, 0, 1, -1, -1]))
    groups = [[values[t] for t in values if functions[t] == name] for name in "abcde"]
    generator = np.random.Generator(np.random.PCG64(int(_digest("H", "main")[:16], 16)))
    draws = generator.integers(0, 5, size=(10_000, 5))
    means = [mean(x for j in draw for x in groups[j]) for draw in draws]
    stats = rules.cluster_interval(values, functions, "H", "main")
    assert (stats["ci_low"], stats["ci_high"]) == pytest.approx(np.percentile(means, [2.5, 97.5]))


def test_unique_cells():
    """§9.1 row 15 — repeated inputs must schedule each logical cell exactly once (§6.2)."""
    cells = [("d", "t", "e", 2), ("d", "t", "e", 1), ("d", "t", "e", 2),
             ("d", "t", "f", 1), ("d", "t", "f", 2), ("d", "u", "e", 1), ("b", "t", "e", 1)]
    frame = pd.DataFrame(cells, columns=["db_id", "target_id", "exact_id", "q_idx"])
    jobs = engine.blocks_from(frame)
    scheduled = Counter((db, t, e, q) for db, work in jobs.items() for t, blocks in work.items()
                        for ids, qs in blocks for e, q in product(ids, qs))
    assert scheduled == Counter(set(cells))


def test_shard_resume(tmp_path):
    """§9.1 row 16 — only the deleted shard is pending, a changed input byte invalidates reuse."""
    def fingerprint(db, text):
        return engine.shard_stamp(db, ["setup"], {"t": [(["e"], [1])]}, {"e": ("l", "r")},
                                  {(db, 1): {"slot": text}}, env={})

    files = {db: tmp_path / f"{db}.parquet" for db in ("a", "b")}
    for db, path in files.items():
        path.write_bytes(b"mock shard")
        mark = dict(stamp=fingerprint(db, "A"), sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                    expected=1, observed=1)
        path.with_suffix(".done").write_text(json.dumps(mark), encoding="utf-8")
        assert engine.finished(path, fingerprint(db, "A"))
    files["b"].unlink()
    assert [db for db, p in files.items() if not engine.finished(p, fingerprint(db, "A"))] == ["b"]
    with pytest.raises(ValueError):
        engine.finished(files["a"], fingerprint("a", "B"))
    files["a"].write_bytes(b"Mock shard")
    with pytest.raises(ValueError):
        engine.finished(files["a"], fingerprint("a", "A"))

