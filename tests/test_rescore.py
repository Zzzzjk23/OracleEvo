import shutil

import pytest

from phase2 import oracle as oracle_mod
from phase2.query_parts import Parts
from phase2.query_pool import build_pool, constants, referenced_columns
from phase2 import rescore

RELATIONS = {"t0": ["c0", "c1"], "t1": ["a"]}
SETUP = ["CREATE TABLE t0(c0, c1)", "INSERT INTO t0 VALUES(5, 'xy')", "CREATE TABLE t1(a)"]


def test_pool_starts_with_original_and_is_deterministic():
    original = Parts("c0", "t0", "c1 IS NULL")
    a = build_pool(original, SETUP, RELATIONS, "seed")
    assert (a[0].source, a[0].cols, a[0].from_, a[0].p) == ("original", "c0", "t0", "c1 IS NULL")
    assert a == build_pool(original, SETUP, RELATIONS, "seed")
    assert {q.source for q in a} == {"original", "variant", "random"}
    assert len({(q.cols, q.from_, q.p) for q in a}) == len(a)
    assert all(q.from_ == "t0" for q in a if q.source == "variant")


def test_pool_without_relations_keeps_original_variants():
    pool = build_pool(Parts("1", "(SELECT 1)", None), [], {}, "seed")
    assert pool[0].source == "original"
    assert not [q for q in pool if q.source == "random"]


def test_constants_and_referenced_columns():
    assert constants(SETUP)[:2] == ["5", "'xy'"]
    assert referenced_columns("t0 LEFT JOIN t1 ON 1", RELATIONS) == ['"c0"', '"c1"', '"a"']
    assert referenced_columns("t10", RELATIONS) == []


def test_new_baselines_are_valid_and_need_no_where():
    oracles = oracle_mod.load_oracles(rescore.NOWHERE)
    assert [o.name for o in oracles] == ["SubqueryBarrier", "DistinctUnion", "CountWrap"]
    for o in oracles:
        assert oracle_mod.instantiate(o, {"cols": "*", "from": "t0"})


def test_catches_filters_hardcoded_original_and_strict():
    data = {"targets": [
        {"id": "b1", "results": {"k": {"caught": ["random"], "hardcoded": False, "false_alarms": 0}}},
        {"id": "b2", "results": {"k": {"caught": ["original"], "hardcoded": False, "false_alarms": 2}}},
        {"id": "b3", "results": {"k": {"caught": ["original"], "hardcoded": True, "false_alarms": 0}}},
    ]}
    assert rescore.catches(data)["k"] == {"b1", "b2"}
    assert rescore.catches(data, original_only=True)["k"] == {"b2"}
    assert rescore.catches(data, strict=True)["k"] == {"b1"}


def test_union_permutation_p():
    strong = [("c", {f"b{i}"}) for i in range(8)]
    empty = [("c", set())] * 8
    assert rescore.union_permutation_p(strong, empty, rounds=500) < 0.05
    assert rescore.union_permutation_p(empty, empty, rounds=100) == 1.0


@pytest.mark.skipif(shutil.which("sqlite3") is None, reason="needs a sqlite3 CLI")
def test_run_queries_reports_errors_per_query():
    out = rescore.run_queries(shutil.which("sqlite3"), ["CREATE TABLE t(a)", "INSERT INTO t VALUES(1)"],
                              ["SELECT a FROM t", "SELECT nope FROM t", "SELECT a+1 FROM t"])
    assert out["SELECT a FROM t"] is not None
    assert out["SELECT nope FROM t"] is None
    assert out["SELECT a+1 FROM t"] != out["SELECT a FROM t"]


@pytest.mark.skipif(shutil.which("sqlite3") is None, reason="needs a sqlite3 CLI")
def test_relations_of():
    got = rescore.relations_of(shutil.which("sqlite3"),
                               ["CREATE TABLE t(a, b)", "CREATE VIEW v AS SELECT a AS z FROM t"])
    assert got == {"t": ["a", "b"], "v": ["z"]}
