import random

from prover.adapters.cli import load_schema
from prover.sqlite_check import (TEXT_POOL, check_constraints, insert_statements, pair_equal,
                                 random_databases, random_table, run_duckdb_db, CheckRun, sql_literal)
from prover.instantiate import Instance, schema_ddl


def test_random_dbs_respect_constraints_and_are_deterministic():
    for name in ("nullable", "pk_notnull"):
        schema = load_schema(name)
        a = random_databases(schema, 200, 7)
        b = random_databases(schema, 200, 7)
        assert a == b
        for db in a:
            assert check_constraints(schema, db) == []
            assert all(len(rows) <= 5 for rows in db.values())
    dbs = random_databases(load_schema("nullable"), 200, 7)
    vals = [v for db in dbs for rows in db.values() for r in rows for v in r]
    assert None in vals                                   # 含 NULL
    assert any(v in ("1", "01", "1.0", " 2") for v in vals)  # TEXT 列混入数字串
    assert any(len(rows) == 0 for db in dbs for rows in db.values())  # 有空表


def test_pk_values_unique():
    schema = load_schema("pk_notnull")
    rng = random.Random(1)
    for _ in range(100):
        rows = random_table(rng, schema["tables"]["t0"])
        keys = [r[0] for r in rows]
        assert len(keys) == len(set(keys)) and None not in keys


def test_check_constraints_detects_violation():
    schema = load_schema("pk_notnull")
    assert check_constraints(schema, {"t0": [(1, 1, "a"), (1, 2, "b")], "t1": [(None, 1, "a")]})


def test_literals_and_inserts():
    assert sql_literal(None) == "NULL" and sql_literal(3) == "3" and sql_literal("a'b") == "'a''b'"
    assert insert_statements({"t0": [(1, None, "x")]}) == ["INSERT INTO t0 VALUES (1, NULL, 'x')"]
    assert "" in TEXT_POOL


def test_pair_equal_multiset_vs_list():
    assert pair_equal("SELECT c0 FROM t0", "SELECT c0 FROM t0", "1\n2\n", "2\n1\n")
    assert not pair_equal("SELECT c0 FROM t0", "SELECT DISTINCT c0 FROM t0", "1\n1\n", "1\n")
    ob = "SELECT c0 FROM t0 ORDER BY c0"
    assert not pair_equal(ob, ob, "1\n2\n", "2\n1\n")
    # 只有一边有 ORDER BY：按多重集比
    assert pair_equal(ob, "SELECT c0 FROM t0", "1\n2\n", "2\n1\n")


def test_duckdb_engine_finds_witness_for_count_trap():
    schema = load_schema("nullable")
    inst = Instance("x", "TRAP", "trap_count_col", "-", "-", "nullable", "negative", False,
                    "SELECT COUNT(c0) FROM t0", "SELECT COUNT(*) FROM t0", schema_ddl(schema))
    run = CheckRun()
    run_duckdb_db(schema_ddl(schema), {"t0": [(None, 1, "a")], "t1": []}, [inst], 0, run)
    c = run.get("x", "duckdb")
    assert c.differs == 1 and c.witness["q1_out"] != c.witness["q2_out"]
