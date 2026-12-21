"""Pure-Python checks for experiment 3.1 selection, coverage and the verdict rule."""
from phase3 import exp31
from phase3.common import tie_key
from phase3.exp31 import (
    coverage,
    expected_hit_count,
    exclusive_counts,
    judge,
    oof_covered,
    paired_cluster_deltas,
    representatives,
    select_cost,
    select_order,
    strategy_delta,
    VERDICT_INSUFFICIENT,
    VERDICT_REVERSE,
    VERDICT_SCOPED,
    VERDICT_SHORT,
    VERDICT_STRONG,
    VERDICT_SUPPORT,
)


def _toy(extra=None):
    cols = [1, 2, 3, 4, 5, 6]
    if extra:
        cols = cols + list(extra)
    recs = [
        {"key": "A", "template_id": "A", "hits": {1, 2, 3, 4}},
        {"key": "B", "template_id": "B", "hits": {1, 2, 3}},
        {"key": "C", "template_id": "C", "hits": {5, 6}},
    ]
    return recs, cols


def _hit_counts(recs, cols):
    return [sum(c in rec["hits"] for rec in recs) for c in cols]


def test_k1_agrees_and_k2_counts_match_the_closed_form():
    recs, cols = _toy()
    top = select_order(recs, cols, "top")
    greedy = select_order(recs, cols, "greedy")
    assert [r["key"] for r in top] == ["A", "B", "C"]
    assert [r["key"] for r in greedy] == ["A", "C", "B"]
    assert top[0]["key"] == greedy[0]["key"] == "A"
    assert coverage(top, cols, 2)[:2] == (4, 6)
    assert coverage(greedy, cols, 2)[:2] == (6, 6)
    assert expected_hit_count(3, _hit_counts(recs, cols), 2) == 5


def test_uncovered_column_increases_the_denominator_only():
    recs, cols = _toy(extra=[7])
    top = select_order(recs, cols, "top")
    greedy = select_order(recs, cols, "greedy")
    assert coverage(top, cols, 2)[:2] == (4, 7)
    assert coverage(greedy, cols, 2)[:2] == (6, 7)
    assert expected_hit_count(3, _hit_counts(recs, cols), 2) == 5


def test_zero_matrix_identical_candidates_duplicate_keys_and_zero_delta():
    cols = ["w", "x", "y", "z"]
    blank = [
        {"key": "K1", "template_id": "alpha", "hits": set()},
        {"key": "K2", "template_id": "beta", "hits": set()},
    ]
    winner = min(blank, key=lambda r: (tie_key(r["template_id"]), r["key"]))["key"]
    top = select_order(blank, cols, "top")
    greedy = select_order(blank, cols, "greedy")
    assert top[0]["key"] == greedy[0]["key"] == winner
    assert coverage(top, cols, 1)[:2] == (0, 4)

    same = [
        {"key": "A", "template_id": "ta", "hits": {1, 2, 3}},
        {"key": "B", "template_id": "tb", "hits": {1, 2, 3}},
        {"key": "C", "template_id": "tc", "hits": {1, 2, 3}},
    ]
    same_cols = [1, 2, 3, 4]
    expect = min(same, key=lambda r: (tie_key(r["template_id"]), r["key"]))["key"]
    assert select_order(same, same_cols, "top")[0]["key"] == expect
    assert select_order(same, same_cols, "greedy")[0]["key"] == expect
    num_top, den, _ = coverage(select_order(same, same_cols, "top"), same_cols, 2)
    num_greedy, den_g, _ = coverage(select_order(same, same_cols, "greedy"), same_cols, 2)
    assert den == den_g == 4
    assert strategy_delta(num_top, num_greedy, den) == 0

    dup_cols = [1, 2, 3, 4]
    dup = [
        {"key": "A", "template_id": "t", "hits": {1}},
        {"key": "A", "template_id": "t", "hits": {1, 2}},
    ]
    num, den, _ = coverage(select_order(dup, dup_cols, "top"), dup_cols, 2)
    assert (num, den) == (2, 4)
    again = select_order(same, same_cols, "top")
    n1, d1, _ = coverage(again, same_cols, 3)
    n2, _, _ = coverage(again, same_cols, 3)
    assert strategy_delta(n1, n2, d1) == 0


def test_flipping_the_test_fold_does_not_change_its_training_order():
    t1, t2, s1, s2 = "t1", "t2", "s1", "s2"
    recs = [
        {"key": "A", "template_id": "A", "hits": {t1, s1, s2}},
        {"key": "B", "template_id": "B", "hits": {t1, t2}},
    ]
    columns = [t1, t2, s1, s2]
    fold_of = {t1: 0, t2: 0, s1: 1, s2: 1}

    def orders(records, strategy):
        return {
            f: select_order(records, [c for c in columns if fold_of[c] != f], strategy)
            for f in (0, 1)
        }

    before = orders(recs, "top")
    before_g = orders(recs, "greedy")
    # Fold 1 is trained only on t1, t2, where B covers more than A.
    assert [r["key"] for r in before[1]] == ["B", "A"]
    assert [r["key"] for r in before_g[1]] == ["B", "A"]
    # Using the test fold as well would have ranked A first.
    assert [r["key"] for r in select_order(recs, columns, "top")][0] == "A"
    flipped = []
    for rec in recs:
        hits = set(rec["hits"])
        for col in (s1, s2):
            hits.remove(col) if col in hits else hits.add(col)
        flipped.append({**rec, "hits": hits})
    after = orders(flipped, "top")
    after_g = orders(flipped, "greedy")
    assert [r["key"] for r in after[1]] == [r["key"] for r in before[1]]
    assert [r["key"] for r in after_g[1]] == [r["key"] for r in before_g[1]]
    # The flipped columns are fold 0's training data, so that fold's order moves.
    assert [r["key"] for r in before[0]][0] == "A"
    assert [r["key"] for r in after[0]][0] == "B"
    # Fold 1's order is unchanged, but B's hits on the test fold did change.
    assert "s1" not in oof_covered(before, columns, fold_of, 1)
    assert "s1" in oof_covered(after, columns, fold_of, 1)


def test_representative_keeps_the_smallest_key_and_not_the_union():
    candidates = [
        {"key": "b", "pairs": [["x", "y"]], "hardcoded_own": False},
        {"key": "a", "pairs": [["y", "x"]], "hardcoded_own": False},
        {"key": "c", "pairs": [["p", "q"], ["q", "p"]], "hardcoded_own": False},
    ]
    hits = {"b": {"m1", "m2"}, "a": {"m1"}, "c": {"m9"}}
    reps, diffs, stats = representatives(candidates, hits)
    by_key = {r["key"]: r for r in reps}
    assert set(by_key) == {"a", "c"}
    assert by_key["a"]["hits"] == {"m1"}
    assert by_key["a"]["cost"] == 1
    assert by_key["c"]["cost"] == 1
    assert stats["different_hit_groups"] == 1
    assert diffs[0]["representative"] == "a"
    assert diffs[0]["compared_to_representative"][0]["only_other"] == ["m2"]


def test_cost_pack_skips_an_item_that_does_not_fit():
    cols = [1, 2, 3, 4, 5]
    recs = [
        {"key": "A", "template_id": "A", "hits": {1, 2, 3}, "cost": 4},
        {"key": "B", "template_id": "B", "hits": {4}, "cost": 8},
        {"key": "C", "template_id": "C", "hits": {5}, "cost": 4},
    ]
    packed = [r["key"] for r in select_cost(recs, cols, "cost_individual", 10)]
    assert packed == ["A", "C"]


def test_cluster_weights_and_identical_strategies():
    # Cluster 0 is drawn twice and cluster 1 is not drawn: delta = 1 - 0.5 = 0.5.
    deltas = paired_cluster_deltas([0, 0, 1], [1, 1, 0], [0, 1, 0], [[0, 0]])
    assert deltas == [0.5]
    same = paired_cluster_deltas([0, 0, 1, 1], [1, 0, 1, 0], [1, 0, 1, 0], [[0, 1], [1, 1]])
    assert same == [0.0, 0.0]


def test_verdict_vocabulary():
    common = dict(computable_folds=5, effective_clusters=20, valid_fraction=1.0, lofo_sign_flip=False)
    strong = judge(delta=0.05, lo=0.04, hi=0.08, positive_folds=5, diff_clusters=8, **common)
    assert strong["verdict"] == VERDICT_STRONG
    support = judge(delta=0.03, lo=0.001, hi=0.05, positive_folds=4, diff_clusters=8, **common)
    assert support["verdict"] == VERDICT_SUPPORT
    short = judge(delta=0.01, lo=-0.02, hi=0.02, positive_folds=5, diff_clusters=8, **common)
    assert short["verdict"] == VERDICT_SHORT
    reverse = judge(delta=-0.02, lo=-0.04, hi=-0.001, positive_folds=0, diff_clusters=8, **common)
    assert reverse["verdict"] == VERDICT_REVERSE
    insufficient = judge(delta=0.04, lo=-0.01, hi=0.08, positive_folds=5, diff_clusters=8, **common)
    assert insufficient["verdict"] == VERDICT_INSUFFICIENT
    blocked = judge(delta=0.05, lo=0.04, hi=0.08, positive_folds=5, diff_clusters=4, **common)
    assert blocked["verdict"] == VERDICT_INSUFFICIENT
    scoped = judge(delta=0.03, lo=0.001, hi=0.05, positive_folds=4, diff_clusters=8,
                   lofo_sign_flip=True, computable_folds=5, effective_clusters=20, valid_fraction=1.0)
    assert scoped["verdict"] == VERDICT_SCOPED
    small = judge(delta=0.05, lo=0.04, hi=0.08, positive_folds=5, diff_clusters=8,
                  computable_folds=5, effective_clusters=9, valid_fraction=1.0, lofo_sign_flip=False)
    assert small["verdict"] == VERDICT_INSUFFICIENT


def test_lofo_flip_changes_only_supportive_verdicts():
    common = dict(computable_folds=5, effective_clusters=20, valid_fraction=1.0,
                  lofo_sign_flip=True, positive_folds=5)
    for delta, lo, hi, diff_clusters, base, final in (
        (0.05, 0.04, 0.08, 8, VERDICT_STRONG, VERDICT_SCOPED),
        (0.05, 0.04, 0.08, 4, VERDICT_INSUFFICIENT, VERDICT_INSUFFICIENT),
        (0.01, -0.02, 0.02, 8, VERDICT_SHORT, VERDICT_SHORT),
        (-0.02, -0.04, -0.001, 8, VERDICT_REVERSE, VERDICT_REVERSE),
    ):
        result = judge(delta=delta, lo=lo, hi=hi, diff_clusters=diff_clusters, **common)
        assert result["base_verdict"] == base
        assert result["verdict"] == final
        assert any("重新排序后方向反转" in reason for reason in result["reasons"])


def test_lofo_outputs_refit_and_drop_only_when_they_differ():
    fn_of = dict.fromkeys(range(1, 5), "f") | {5: "g", 6: "g", 7: "h", 8: "h", 9: "h"}
    columns = list(fn_of)
    folds = {"f": 0, "g": 2, "h": 4}
    fold_of = {col: folds[fn] for col, fn in fn_of.items()}
    records = [
        {"key": key, "template_id": key, "tie": key, "hits": hits}
        for key, hits in (("A", {1, 2, 3, 4}), ("B", {1, 2, 3}), ("C", {5, 7, 8}), ("D", {6, 9}))
    ]
    k = 2
    covered = {
        strategy: set(oof_covered(exp31._orders_for_folds(records, columns, fold_of, strategy),
                                  columns, fold_of, k))
        for strategy in exp31.COUNT_STRATEGIES
    }
    delta = strategy_delta(len(covered["greedy"]), len(covered["top"]), len(columns))
    result = exp31._lofo_sensitivity(records, columns, fold_of, fn_of, covered, k, delta)

    # Removing f lets both strategies select C and D in each remaining fold.
    refit = {row["function"]: row for row in result["lofo"]}
    drop_only = {row["function"]: row for row in result["lofo_drop_only"]}
    assert refit["f"]["delta"] == 0
    assert drop_only["f"]["delta"] == 3 / 5
    assert result["lofo_most_influential"] == refit["f"]
    assert result["lofo_refit"] is True
    assert result["lofo_zero"] is True
    assert result["lofo_sign_flip"] is False


def test_exclusive_count_is_the_objects_lost_when_one_key_is_removed():
    recs = [
        {"key": "A", "template_id": "A", "hits": {1, 2}},
        {"key": "B", "template_id": "B", "hits": {2, 3}},
    ]
    order = {"all": select_order(recs, [1, 2, 3], "top")}
    exc = exclusive_counts(order, [1, 2, 3], {1: "all", 2: "all", 3: "all"}, 2)
    assert exc["A"] == 1
    assert exc["B"] == 1
