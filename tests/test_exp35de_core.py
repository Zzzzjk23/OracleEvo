"""Simulated acceptance tests for OracleEvo 3.5D1/D2/E (design section 7). No archived result is read here."""
import itertools
import math

import numpy as np
import pandas as pd
import pytest

from phase3.exp35 import score
from phase3.exp35de import analyze, common as c, d1, d2, data as d, replay, stats, trace

DB1 = np.array(["a"])


# ---------------------------------------------------------------- hashing
def test_digest_is_compact_utf8_json_and_rejects_other_types():
    import hashlib
    assert c.digest(1, "中", "x") == hashlib.sha256('[1,"中","x"]'.encode("utf-8")).hexdigest()
    for bad in (1.5, True, None):
        with pytest.raises(TypeError):
            c.digest("k", bad)


def test_prefix_hash_equals_digest():
    got = trace.hash_order("trace", ("cid", "mech2:fn#1"), ["sqlite-0001", "库"], [3, 4])
    assert got == [c.digest(c.SEED, "trace", "cid", "mech2:fn#1", b, q) for b, q in (("sqlite-0001", 3), ("库", 4))]


# ---------------------------------------------------------------- bands
def _targets(**kw):
    return pd.DataFrame([dict(target_id=k, function=f, binary=b) for k, (f, b) in kw.items()]).set_index("target_id")


def _card(m, f):
    return dict(mutant_id=m, function=f)


def test_same_binary_under_another_name_is_alias_not_b2():
    t = _targets(m1=("f", "x"), m2=("f", "x"), m3=("f", "y"))
    assert d.assign_bands([_card("m1", "f")], t, dict(m1="x", m2="x", m3="y")) == dict(m1="B1", m2="alias", m3="B2")
    assert len(t) == 3


def test_history_outside_this_batch_gives_no_role_and_many_cards_give_one():
    t = _targets(m1=("f", "x"), m2=("g", "y"))
    cards = [_card("m1", "f"), _card("m1", "f"), _card("m0", "f")]
    assert d.assign_bands(cards, t, dict(m0="w", m1="x", m2="y")) == dict(m1="B1")


def test_exposure_keeps_templates_seen_on_both_sides_apart():
    s, f, old = {"a", "b"}, {"b", "c"}, {"a", "b", "c", "o"}
    assert [d.exposure(x, s, f, old) for x in ("a", "b", "c", "o", "n", None)] == [
        "success_only", "success_and_failure", "failure_only", "other_old", "new", "unknown"]


# ---------------------------------------------------------------- cells
def _mat(cands=("p", "q"), keys=(("a", 0), ("a", 1), ("b", 0))):
    return d.empty_mat("t", list(cands), pd.DataFrame(keys, columns=["db_id", "q_idx"]))


def test_a_cell_is_stored_once_and_holes_are_refused():
    m = _mat()
    d.fill(m, ["p", "q"], ["a", "b"], [1, 0], ["Hit", "F1"])
    assert m.code[0, 1] == c.HIT and m.code[1, 2] == c.F1
    with pytest.raises(ValueError, match="twice"):
        d.fill(m, ["p"], ["a"], [1], ["F1"])
    with pytest.raises(ValueError, match="unmeasured"):
        d.complete(m)


# ---------------------------------------------------------------- strict rule
def _score(labels, dbs=None, conf=True, hard=False):
    n = len(labels)
    dbs = dbs or ["a"] * n
    conf = {("e", "t", dbs[j], j): conf for j in range(n)}
    return d1.pair_score("e", "t", dbs, list(range(n)), np.array([c.CODE[x] for x in labels]), conf, {("e", "t"): hard})


def test_alarm_anywhere_vetoes_the_pair_until_its_database_leaves_the_scope():
    s = _score(["Hit", "ref_alarm"], ["a", "b"])
    assert not s["confirmed"] and not s["covers"] and s["n_confirm_tried"] == 0 and s["n_hit"] == 1
    assert _score(["Hit"], ["a"])["covers"]


def test_neutral_rule_and_at_most_five_confirmations():
    assert not _score(["Hit"] * 7, hard=True)["covers"]
    s = _score(["Hit"] * 7, conf=False)
    assert s["n_confirm_tried"] == 5 and s["unstable_seen"] and not s["covers"]


def test_pair_score_equals_archived_covers_rule():
    gen = np.random.default_rng(1)
    for _ in range(200):
        p = gen.dirichlet(np.ones(8) * 0.3)
        code = gen.choice(8, size=12, p=p)
        dbs = [f"d{j // 4}" for j in range(12)]
        conf = {("e", "t", dbs[j], j): bool(gen.integers(2)) for j in range(12)}
        hard = {("e", "t"): bool(gen.integers(2))}
        got = d1.pair_score("e", "t", dbs, list(range(12)), code, conf, hard)
        want = score.covers({(dbs[j], j): c.LABELS[code[j]] for j in range(12)}, lambda b, q: conf["e", "t", b, q], lambda: hard["e", "t"])
        assert all(got[k] == want[k] for k in got)


# ---------------------------------------------------------------- comparison one
@pytest.fixture
def world(monkeypatch):
    """Target t sits in fold 0. Four history batches (folds 1-4, rep 0) all meet the same C portfolio (0, 0)."""
    table = pd.DataFrame(dict(function=["f", "g"], fold=[0, 0], binary=["x", "y"]), index=["t", "u"])
    port = {(f, 0, a): ["good"] if f else ["none"] for f in range(5) for a in c.ARMS}
    port[4, 0, "M1"] = []
    port[3, 0, "M1"] = ["neutral", "good"]
    ok = {"good": (True, True, False), "neutral": (False, True, False), "none": (False, False, False)}
    monkeypatch.setattr(d, "targets", lambda: table)
    monkeypatch.setattr(d, "portfolios", lambda: port)
    monkeypatch.setattr(d1, "score_index", lambda side: {(e, m): v for e, v in ok.items() for m in ("t", "u")})
    return pd.DataFrame([dict(fold=f, rep=0, target_id="t", band="B2", never_card_binary=True) for f in range(1, 5)]
                        + [dict(fold=1, rep=0, target_id="u", band="alias", never_card_binary=False)])


def test_empty_portfolio_neutral_candidate_and_shared_c_result(world):
    rows = d1.paired_rows(world)
    assert set(rows.target_id) == {"t"} and len(rows) == 4 * len(c.ARMS)      # alias row is gone
    m1 = rows[rows.arm == "M1"].set_index("fold")
    assert m1.strict_B.to_dict() == {1: 1, 2: 1, 3: 1, 4: 0}                  # neutral + good still covers once
    assert m1.strict_C.sum() == 0 and math.isnan(m1.per_candidate_B[4]) and m1.n_left[4] == 0
    main, by_fn, _ = d1.paired_summary(rows)
    h = main[(main.level == "B2") & (main.metric == "strict")].set_index("arm")
    assert h.denominator["history"] == 20 and h.left_numerator["history"] == 19
    assert h.difference_pp["history"] == pytest.approx(95.0) and h.difference_pp["M0"] == pytest.approx(100.0)
    assert h.difference_pp["history_minus_M0"] == pytest.approx(-5.0)
    assert h.n_functions["history"] == 1 and math.isnan(h.ci_low["history"])  # four references, still one function


# ---------------------------------------------------------------- D2 toy matrices
def _toy(h):
    """1 -> Hit, 0 -> F1, all co-defined, one database."""
    return np.where(np.array(h) == 1, c.HIT, c.F1).astype(np.uint8)


def _swap(h):
    code = _toy(h)
    r = d2.conditional(code, np.array(["a"] * code.shape[1]), (c.F1,), (c.HIT,))
    u = d2.unconditional(np.array(h))
    assert (r["swap_candidate"], r["swap_input"]) == (u["swap_candidate"], u["swap_input"])
    return u["swap_candidate"], u["swap_input"]


def test_input_decides():
    v = d2.components([[0, 1], [0, 1]])
    assert v["share_input"] == 1 and v["share_orc"] == 0 and _swap([[0, 1], [0, 1]]) == (0, 1)


def test_candidate_decides():
    v = d2.components([[0, 0], [1, 1]])
    assert v["share_orc"] == 1 and v["share_input"] == 0 and _swap([[0, 0], [1, 1]]) == (1, 0)


def test_interaction_only():
    v = d2.components([[1, 0], [0, 1]])
    assert v["share_joint"] == 1 and _swap([[1, 0], [0, 1]]) == (1, 1)
    assert d2.rectangle_counts(np.array([[1, 0], [0, 1]]), np.array([[0, 1, 0, 1]])) == (1, 1)
    assert d2.rectangle_counts(np.array([[1, 0], [1, 0]]), np.array([[0, 1, 0, 1]])) == (1, 0)


def test_constant_and_degenerate_matrices():
    v = d2.components(np.zeros((2, 3)))
    assert v["constant"] == "all_zero" and math.isnan(v["share_joint"])
    assert d2.components(np.ones((2, 2)))["constant"] == "all_one"
    u = d2.unconditional(np.zeros((2, 3)))
    assert (u["swap_candidate"], u["swap_input"]) == (0, 0)                    # legal zero
    assert math.isnan(d2.unconditional(np.zeros((1, 3)))["swap_candidate"])     # nothing to swap with
    assert math.isnan(d2.unconditional(np.ones((2, 2)))["swap_input"])          # no start
    none = d2.conditional(np.full((2, 2), c.REF_UNKNOWN), np.array(["a", "a"]), (c.F1,), (c.HIT,))
    assert none["n_start"] == 0 and math.isnan(none["diff"])


def _brute(code, db, start, end, w):
    """Every ordered replacement, written out."""
    n, m = code.shape
    ok = lambda x: x >= c.F1
    acc = {k: [] for k in ("c", "i", "s", "o", "uc", "ui", "w")}
    starts = common = 0
    for i, j in itertools.product(range(n), range(m)):
        if w[i] == 0 or code[i, j] not in start:
            continue
        starts += 1
        col = [(w[x], code[x, j] in end) for x in range(n) if x != i and w[x] > 0 and ok(code[x, j])]
        row = [(db[y], code[i, y] in end) for y in range(m) if y != j and ok(code[i, y])]
        if not col or not row:
            continue
        common += 1
        acc["w"].append(w[i])
        acc["c"].append(sum(a * b for a, b in col) / sum(a for a, _ in col))
        acc["i"].append(np.mean([g for _, g in row]))
        same = [g for b, g in row if b == db[j]]
        acc["s"].append(np.mean(same) if same else np.nan)
        other = sorted({b for b, _ in row if b != db[j]})
        acc["o"].append(np.mean([np.mean([g for b, g in row if b == k]) for k in other]) if other else np.nan)
        acc["uc"].append(any(g for _, g in col))
        acc["ui"].append(any(g for _, g in row))

    def avg(k):
        v, ww = np.array(acc[k], dtype=float), np.array(acc["w"], dtype=float)
        good = ~np.isnan(v)
        return np.average(v[good], weights=ww[good]) if good.any() else np.nan
    return starts, common, [avg(k) for k in ("c", "i", "s", "o", "uc", "ui")]


def test_replacement_formulas_against_enumeration():
    gen = np.random.default_rng(7)
    for k in range(150):
        n, m = gen.integers(2, 9, 2)
        z = gen.random((n, m)) < gen.random()
        u, f = d2.unconditional(z), [(i, j) for i, j in itertools.product(range(n), range(m)) if not z[i, j]]
        if f:
            assert u["swap_candidate"] == pytest.approx(np.mean([np.mean([z[x, j] for x in range(n) if x != i]) for i, j in f]))
            assert u["swap_input"] == pytest.approx(np.mean([np.mean([z[i, y] for y in range(m) if y != j]) for i, j in f]))
        code = gen.choice(8, size=(n, m), p=[.05, 0, .1, .05, .1, .4, .15, .15]).astype(np.uint8)
        db = np.sort(gen.choice(["a", "b", "c"], m))
        w = np.ones(n) if k % 2 else gen.integers(0, 4, n).astype(float)
        for start, end in d2.MOVES.values():
            starts, common, want = _brute(code, db, start, end, w)
            got = d2.conditional(code, db, start, end, w)
            assert (got["n_start"], got["n_common"], got["n_not_comparable"]) == (starts, common, starts - common)
            names = ("swap_candidate", "swap_input", "swap_same_db", "swap_other_db", "upper_candidate", "upper_input")
            assert [got[x] for x in names] == pytest.approx(want, nan_ok=True)
            if common:
                assert got["diff"] == pytest.approx(want[0] - want[1])


def test_variance_shares_and_exact_reversals_against_enumeration():
    gen = np.random.default_rng(3)
    for _ in range(120):
        n, m = gen.integers(2, 9, 2)
        code = gen.choice([2, 5, 6, 7], size=(n, m), p=[.2, .4, .2, .2])
        z, dd, db = code == c.HIT, code >= c.F1, np.sort(gen.choice(["a", "b"], m))
        v = d2.components(z)
        if v["constant"] == "NA":
            assert d2.shares(z) == pytest.approx((v["share_orc"], v["share_input"], v["share_joint"]), abs=1e-9)
        rects = [(i, x, j, y) for i, x in itertools.combinations(range(n), 2) for j, y in itertools.combinations(range(m), 2)
                 if db[j] == db[y] and dd[i, j] and dd[i, y] and dd[x, j] and dd[x, y]]
        rev = d2.rectangle_counts(z, np.array(rects, dtype=int).reshape(-1, 4))[1]
        assert d2.exact_reversals(z, dd, db) == (rev, len(rects))


def test_shuffle_keeps_mask_and_margins():
    gen = np.random.default_rng(5)
    code = gen.choice([0, 2, 5, 6, 7], size=(6, 30)).astype(np.uint8)
    for axis in (0, 1):
        s = d2.shuffle(code, gen, axis, d2.permutation_layout(code, axis))
        assert ((s >= c.F1) == (code >= c.F1)).all() and (s != code).any()
        for k in (c.F1, c.F2, c.HIT):
            assert ((s == k).sum(axis) == (code == k).sum(axis)).all()
    z = code == c.HIT
    rows = d2.permuted_shares(z, np.random.default_rng(1), 1, 5)
    assert all(r[0] == pytest.approx(d2.shares(z)[0]) for r in rows)           # row sums fixed
    cols = d2.permuted_shares(z, np.random.default_rng(1), 0, 5)
    assert all(r[1] == pytest.approx(d2.shares(z)[1]) for r in cols)           # column sums fixed
    assert not d2.movable(np.array([[5, 5], [2, 7]]), 1) and d2.movable(np.array([[5, 5], [2, 7]]), 0)


def test_rectangles_ignore_outcomes_and_never_repeat():
    db = np.array(["a"] * 5 + ["b"] * 4)
    ones = np.ones((6, 9), dtype=bool)
    r, drawn = d2.draw_rectangles("t", db, 6, ones)
    assert len(r) == len(set(r)) == drawn == 15 * (10 + 6)                     # the whole finite set, once each
    assert all(i < x and db[j] == db[y] and j < y for i, x, j, y in r)


# ---------------------------------------------------------------- trace
class _Rule(trace.Classifier):
    def __init__(self, vectors, slots, bad=()):
        from phase2 import divergence as dv
        self.rule, self.slots, self.bad_mapping = dv.classify, slots, set(bad)
        self.parsed = {k: tuple(None if x is None else trace.parse(x) for x in v) for k, v in vectors.items()}


def test_tiers_compare_slots_one_by_one_and_missing_is_unknown():
    v = {("b", "zero"): ("", ""), ("b", "x"): ("1:2,2:1", "1:2,2:1"), ("b", "y"): ("1:1,2:2", "1:1,2:2"),
         ("b", "gone"): (None, None), ("b", "flip"): ("1:1", "1:2")}
    r = _Rule(v, dict(t=[1, 2], e=[], k=[1]), ["k"])
    assert r("t", "b", ("zero", "zero")) == ("N", None)
    assert r("t", "b", ("x", "x")) == ("S", None)
    assert r("t", "b", ("x", "y")) == ("C", None)                              # equal sums, different vectors
    assert r("t", "b", ("zero", "x")) == ("P", None)
    assert r("t", "b", ("gone", "x")) == ("U", "missing_trace") == r("t", "b", ("nowhere", "x"))
    assert r("t", "b", ("flip", "x")) == ("U", "order_unstable")
    assert r("e", "b", ("x", "x")) == ("U", "no_slots") and r("k", "b", ("x", "x")) == ("U", "cont_logic")


def test_strata_take_changes_whole_and_cap_f1():
    code = np.array([c.F1] * 120 + [c.F2] * 3 + [c.HIT] * 20 + [c.REF_UNKNOWN, c.TARGET_UNKNOWN, 0, c.ALARM])
    order = trace.hash_order("trace", ("e", "t"), ["a"] * len(code), range(len(code)))
    got = {k: (n, len(p)) for k, n, p in trace.strata(code, order, 12)}
    assert got == {c.F1: (120, 12), c.F2: (3, 3), c.HIT: (20, 20)}              # unknowns, alarms, empty slots never enter
    f1 = trace.strata(code, order, 12)[0][2]
    assert f1 == sorted(range(120), key=lambda j: order[j])[:12]


def _f1_frame():
    tiers = ["S"] * 3 + ["N"] * 7 + ["U"] * 2
    f = pd.DataFrame(dict(domain="C", exact_id="e", target_id="t", function="f", outcome="F1", N=120, n=12, trace_tier=tiers))
    return f.assign(weight=f.N / f.n, reached=f.trace_tier.isin(analyze.REACHED))


def test_weighted_f1_stratum_and_unknown_range():
    f = _f1_frame()
    w = f.groupby("trace_tier").weight.sum()
    assert (f.weight == 10).all() and w.to_dict() == dict(N=70, S=30, U=20)
    assert analyze.interval(w.sum(), w["S"], w["U"]) == pytest.approx((0.25, 50 / 120))
    s2 = 3 * 9 / (12 * 11)
    assert analyze.sampling_se(f, "reached") == pytest.approx(math.sqrt(120 ** 2 * (1 - 12 / 120) * s2 / 12) / 120)
    assert analyze.sampling_se(f.assign(N=12), "reached") == 0                 # taken whole


# ---------------------------------------------------------------- statistics
def test_nested_mean_and_function_bootstrap():
    x = pd.DataFrame(dict(function=list("aab"), target_id=["1", "2", "3"], v=[0.0, 1.0, 1.0]))
    assert stats.nested_mean(x, "v", ["function", "target_id"]) == 0.75
    s = stats.summarize(pd.Series(dict(a=1.0, b=0.0, c=0.0, e=0.0)), "k")
    assert math.isnan(s["ci_low"]) and s["loo_min"] == 0 and s["loo_min_drops"] == "a" and s["n_nonzero_functions"] == 1
    v = pd.Series(range(6), index=list("abcdef"), dtype=float)
    assert stats.summarize(v, "k") == stats.summarize(v, "k") and stats.summarize(v, "k")["ci_low"] < 2.5 < stats.summarize(v, "k")["ci_high"]


# ---------------------------------------------------------------- shards
class FakeExecutor:
    calls = 0

    @staticmethod
    def instantiate(template, slots):
        return "missing_slot" if "p" in template[0] and "p" not in slots else tuple(s + str(slots["q"]) for s in template)

    def ref(self, db, texts):
        return {t: ("ok", (t[-1],)) for t in texts}

    def mut(self, target, db, texts):
        FakeExecutor.calls += 1
        return {t: ("timeout", None) if t == "a3" else ("ok", ("bad",) if t == "a1" else ("z",) if t in ("a2", "b2") else (t[-1],)) for t in texts}


class Inline:
    def __init__(self, *_):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def submit(self, fn, *a):
        from concurrent.futures import Future
        f = Future()
        f.set_result(fn(*a))
        return f


def _run(monkeypatch, tmp_path, stamp="fp"):
    from types import SimpleNamespace
    monkeypatch.setattr(replay, "ROOT", tmp_path)
    monkeypatch.setattr(replay, "ProcessPoolExecutor", Inline)
    slots = {(b, q): dict(q=q) for b in ("d1", "d2") for q in range(4)}
    jobs = {"d1": {"t": [(["e", "p"], [0, 1, 2, 3])]}, "d2": {"t": [(["e"], [0])], "u": [(["e"], [1])]}}
    FakeExecutor.calls = 0
    replay.run_shards("events", jobs, dict(e=("a", "b"), p=("{p}", "b")), slots, stamp, SimpleNamespace(jobs=1), FakeExecutor())
    return FakeExecutor.calls


def test_outcomes_resume_and_damage(monkeypatch, tmp_path):
    assert _run(monkeypatch, tmp_path) == 3
    e = c.read_table(tmp_path / "events/d1.parquet")
    got = {(x.exact_id, x.q_idx): x.outcome for x in e.itertuples()}
    assert [got["e", q] for q in range(4)] == ["F1", "Hit", "F2", "target_unknown"]      # a timeout is never F1
    assert {got["p", q] for q in range(4)} == {"missing_slot"}
    before = (tmp_path / "events/d1.parquet").read_bytes()
    assert _run(monkeypatch, tmp_path) == 0                                              # second run: all cached
    (tmp_path / "events/d2.parquet").write_bytes(b"truncated")
    assert _run(monkeypatch, tmp_path) == 2                                              # only d2 is rebuilt
    assert (tmp_path / "events/d1.parquet").read_bytes() == before
    assert _run(monkeypatch, tmp_path, "other fingerprint") == 3                          # stale dependency: rebuild


def test_overlap_separates_conflicts_from_availability(monkeypatch):
    monkeypatch.setattr(c, "read_json", lambda p: ["t2"])
    key = dict(exact_id="e", db_id="a")
    old = pd.DataFrame([dict(key, target_id=t, q_idx=q, outcome=o) for t, q, o in (("t1", 0, "F1"), ("t1", 1, "F2"), ("t2", 0, "F1"), ("t1", 2, "ref_unknown"))])
    new = old.assign(outcome=["F1", "target_unknown", "Hit", "ref_unknown"])
    r = replay.check_overlap(old, new)
    assert (r["equal"], r["defined_conflicts"], r["availability_drift"], r["conflict_targets_known_unstable"]) == (2, 1, 1, ["t2"])


def test_alarm_classes():
    a, b = (("1",),), (("1.0",),)
    assert replay.alarm_class([(a, b)] * 2) == "formatting_only"
    assert replay.alarm_class([(a, a + a)] * 2) == "relation_wrong_multiplicity"
    assert replay.alarm_class([(a, (("2",), ("3",)))] * 2) == "relation_wrong_row_count"
    assert replay.alarm_class([(a, (("2",),))] * 2) == "relation_wrong_values"
    assert replay.alarm_class([(a, b), (a, (("3",),))]) == "unstable_result"
    assert replay.alarm_class([(None, b)] * 2) == "unknown"


# ---- code added after the lock: merge, exits, reclassification, report guards

def _merge_files(tmp_path, monkeypatch, tiers):
    pytest.importorskip("pyarrow")
    monkeypatch.setattr(trace, "ROOT", tmp_path)
    key = {k: ["x", "y"] if k != "q_idx" else [0, 1] for k in trace.KEY}
    pd.DataFrame({**key, "outcome": ["F1", "Hit"], "N": [40, 1], "n": [4, 1]}).to_parquet(tmp_path / "sample.parquet")
    pd.DataFrame({**{k: v[:len(tiers)] for k, v in key.items()}, "trace_tier": tiers, "protocol": "p"}).to_parquet(tmp_path / "trace_tiers.parquet")


def test_merge_keeps_both_counts_and_only_writes_when_asked(tmp_path, monkeypatch):
    _merge_files(tmp_path, monkeypatch, ["N", "P"])
    out = trace.merge(save=False)
    assert not (tmp_path / "trace_sample.parquet").exists()
    assert list(out.N) == [40, 1] and list(out.n) == [4, 1] and list(out.pi) == [0.1, 1.0]
    trace.merge()
    assert list(pd.read_parquet(tmp_path / "trace_sample.parquet").trace_tier) == ["N", "P"]


def test_merge_refuses_a_missing_unit(tmp_path, monkeypatch):
    _merge_files(tmp_path, monkeypatch, ["N"])
    with pytest.raises(ValueError, match="locked sample"):
        trace.merge(save=False)


def test_pair_exits_are_exclusive_and_alarm_comes_first():
    g = pd.DataFrame([dict(target_id=t, n_hit=h, n_ref_alarm=a, confirmed=k, hardcoded=n, covers=v) for t, h, a, k, n, v in [
        ("s", 3, 0, True, False, True), ("a", 2, 1, False, True, False), ("u", 1, 0, False, False, False), ("n", 1, 0, True, True, False), ("z", 0, 5, False, False, False)]])
    r = analyze.exit_row("B1", "all", g)
    assert (r["pairs"], r["pairs_with_alarm"], r["raw_hit"]) == (5, 2, 4)
    assert (r["strict"], r["alarm_veto"], r["not_confirmed"], r["neutral_rule"]) == (1, 1, 1, 1)
    assert (r["raw_targets"], r["strict_targets"]) == (4, 1)
    assert math.isnan(analyze.exit_row("B1", "none", g[g.n_hit == 0])["strict_share_of_raw"])


def test_card_table_is_repeated_without_context_dependent_mutants(monkeypatch):
    monkeypatch.setattr(d1, "context_dependent", lambda: {"bad"})
    seen = []
    monkeypatch.setattr(d1, "card_table", lambda rows: seen.append(list(rows.target_id)) or pd.DataFrame(dict(cards=[len(rows)])))
    out = d1.card_controls(pd.DataFrame(dict(target_id=["bad", "ok", "ok"])))
    assert seen == [["bad", "ok", "ok"], ["ok", "ok"]]
    assert dict(zip(out.subset, out.cards)) == {"all": 3, "without_context_dependent_mutant": 2}


def test_report_helpers_and_stale_claims():
    from phase3.exp35de import report_d2 as r
    assert r.s(-0.5, 1) == "−0.5" and r.pc(0.1234) == "12.3%" and r.i(float("nan")) == r.NA
    assert r.table(["a", "b"], [["x|y", 1]]).splitlines()[1:] == ["|---|---:|", "| x\\|y | 1 |"]
    assert r.table(["a", "b", "c"], [], text=True).splitlines()[1] == "|---|---:|---|"
    with pytest.raises(ValueError, match="no longer matches"):
        r.need(np.bool_(False), "claim")


def test_second_tier_rule_agrees_with_the_first():
    from phase3.exp35de import retier
    assert retier.counts("3:2,10:1") == {3: 2, 10: 1} and retier.counts("") == {}
    for left, right, want in (([0, 0], [0, 0], "N"), ([1, 0], [0, 0], "P"), ([2, 1], [2, 1], "S"), ([2, 1], [1, 2], "C")):
        assert retier.tier(left, right) == want
