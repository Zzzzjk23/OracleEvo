"""阶段 3.2A 场景特征。数字和类别都由 query_features / db_features 与 sqlglot 节点数比较得出。"""
import json
import subprocess
import sys

import sqlglot

from phase3.features import FEATURE_VERSION, db_features, query_features


def test_feature_version():
    assert FEATURE_VERSION == "3.2A-1"


def test_single_table_no_predicate():
    got = query_features("original", "*", "t", None)
    assert got == {
        "parse_ok": True,
        "from_struct": "single",
        "pred": "none",
        "g": "single|none",
        "source": "original",
        "projection": "star",
        "null_check": False,
        "collate": False,
        "cast": False,
        "in": False,
        "between": False,
        "like": False,
        "subquery": False,
        "n_tables": 1,
        "ast_bin": "1-15",
    }
    assert query_features("original", "*", "t", None) == got


def test_comma_join_compound_predicate():
    got = query_features("variant", "a, b", '"t0", "t1"', "(x = 1) OR (y = 2)")
    assert got["parse_ok"] is True
    assert got["from_struct"] == "multi_join"
    assert got["pred"] == "compound"
    assert got["g"] == "multi_join|compound"
    assert got["projection"] == "column"
    assert got["source"] == "variant"
    assert got["n_tables"] == 2
    assert got["subquery"] is False


def test_outer_join_beats_multi_and_subquery():
    left = query_features("random", "*", "a LEFT JOIN b ON a.x = b.y", None)
    assert left["from_struct"] == "outer_join"
    assert left["g"] == "outer_join|none"
    assert left["n_tables"] == 2
    mixed = query_features("random", "*", "a INNER JOIN b ON 1 LEFT JOIN c ON 1", None)
    assert mixed["from_struct"] == "outer_join"
    derived = query_features("random", "*", "a LEFT JOIN (SELECT * FROM b) AS s ON 1", None)
    assert derived["from_struct"] == "outer_join"
    assert derived["subquery"] is True
    assert derived["n_tables"] == 3
    for sql_from, kind in (
        ("a RIGHT OUTER JOIN b ON 1", "outer_join"),
        ("a FULL JOIN b ON 1", "outer_join"),
        ("a JOIN b ON 1", "multi_join"),
        ("a CROSS JOIN b", "multi_join"),
        ("a NATURAL JOIN b", "multi_join"),
    ):
        assert query_features("random", "*", sql_from, None)["from_struct"] == kind


def test_from_subquery_ignores_where_subquery():
    derived = query_features("random", "*", "(SELECT * FROM a) AS s", None)
    assert derived["from_struct"] == "from_subquery"
    assert derived["g"] == "from_subquery|none"
    assert derived["subquery"] is True
    assert derived["n_tables"] == 2
    where = query_features("random", "*", "t", "x IN (SELECT * FROM a JOIN b ON 1)")
    assert where["from_struct"] == "single"
    assert where["subquery"] is True
    assert where["in"] is True
    assert where["n_tables"] == 1
    exists = query_features("original", "*", "t", "EXISTS (SELECT 1)")
    assert exists["from_struct"] == "single"
    assert exists["subquery"] is True


def test_between_and_is_not_compound():
    simple = query_features("original", "*", "t", "x BETWEEN 1 AND 2")
    assert simple["pred"] == "simple"
    assert simple["g"] == "single|simple"
    assert simple["between"] is True
    compound = query_features("original", "*", "t", "x BETWEEN 1 AND 2 AND y = 1")
    assert compound["pred"] == "compound"
    assert compound["g"] == "single|compound"
    assert compound["between"] is True


def test_pool_predicate_wrappers():
    negated = query_features("variant", "*", "t", "NOT (x = 1)")
    assert negated["pred"] == "simple"
    assert negated["null_check"] is False
    wrapped = query_features("variant", "a", "t", "(x = 1) IS NULL")
    assert wrapped["pred"] == "simple"
    assert wrapped["null_check"] is True
    assert wrapped["projection"] == "column"
    still = query_features("variant", "*", "t", "NOT (x = 1 AND y = 2)")
    assert still["pred"] == "compound"


def test_predicate_and_projection_flags():
    flags = query_features(
        "variant",
        "CAST(a AS TEXT)",
        "t",
        "a IS NOT NULL AND a IN (1, 2) AND a LIKE 'a' AND a COLLATE NOCASE = 1",
    )
    assert flags["null_check"] is True
    assert flags["collate"] is True
    assert flags["cast"] is True
    assert flags["in"] is True
    assert flags["like"] is True
    assert flags["projection"] == "expression"
    assert flags["pred"] == "compound"
    glob = query_features("original", "*", "t", "x GLOB 'a'")
    assert glob["like"] is False
    assert glob["pred"] == "simple"
    for pred in ("x IS NULL", "x ISNULL", "x NOTNULL", "ISNULL(x)"):
        assert query_features("original", "*", "t", pred)["null_check"] is True
    assert query_features("original", "t0.*", "t AS t0", None)["projection"] == "star"
    assert query_features("original", "t0.*, t1.*", "t AS t0", None)["projection"] == "star"
    assert query_features("original", "*, a", "t", None)["projection"] == "expression"
    assert query_features("random", "qa.\"c\"", "\"t\" AS qa", None)["projection"] == "column"


def test_ast_bin_boundaries():
    cases = (
        ("x = 1 AND y = 2", 15, "1-15"),
        ("x = 1 AND (x = 1)", 16, "16-40"),
        ("x = 1 AND (x = 1) AND (x = 1) AND (x = 1) AND (x = 1) AND (x = 1)", 40, "16-40"),
        ("(x = 1) AND (x = 1) AND (x = 1) AND (x = 1) AND (x = 1) AND (x = 1)", 41, "41+"),
    )
    for pred, nodes, bin_ in cases:
        sql = f"SELECT * FROM t WHERE {pred}"
        got_nodes = sum(1 for _ in sqlglot.parse_one(sql, read="sqlite").walk())
        assert got_nodes == nodes
        assert query_features("original", "*", "t", pred)["ast_bin"] == bin_


def test_parse_failure_is_unknown():
    got = query_features("original", "*", "t", "!!!")
    assert got["parse_ok"] is False
    assert got["from_struct"] == "unknown"
    assert got["pred"] == "unknown"
    assert got["g"] == "unknown|unknown"
    assert got["projection"] == "unknown"
    assert got["n_tables"] == "unknown"
    assert got["ast_bin"] == "unknown"
    assert got["source"] == "original"
    for key in ("null_check", "collate", "cast", "in", "between", "like", "subquery"):
        assert got[key] is False
    missing_p = query_features("random", "*", "(", None)
    assert missing_p["parse_ok"] is False
    assert missing_p["pred"] == "none"
    assert missing_p["g"] == "unknown|none"


def test_db_features_branches():
    assert db_features(None) == {
        "db_tables": "missing",
        "db_index": "missing",
        "db_view": "missing",
        "db_collation": "missing",
    }
    assert db_features([]) == {
        "db_tables": "0",
        "db_index": False,
        "db_view": False,
        "db_collation": False,
    }
    internal = [
        ("table", "sqlite_sequence", "sqlite_sequence", "CREATE TABLE sqlite_sequence(name,seq)"),
        ("table", "t", "t", "CREATE TABLE t(a TEXT)"),
        ("index", "sqlite_autoindex_t_1", "t", None),
        ("index", "sqlite_autoindex_t_1", "t", "CREATE INDEX sqlite_autoindex_t_1 ON t(a)"),
        ("index", "empty_idx", "t", "  "),
    ]
    one = db_features(internal)
    assert one["db_tables"] == "1"
    assert one["db_index"] is False
    assert one["db_view"] is False
    assert one["db_collation"] is False
    rich = [
        {"type": "table", "name": "t", "tbl_name": "t", "sql": "CREATE TABLE t(a TEXT COLLATE NOCASE)"},
        {"type": "table", "name": "u", "tbl_name": "u", "sql": "CREATE TABLE u(b INT)"},
        {"type": "table", "name": "w", "tbl_name": "w", "sql": "CREATE TABLE w(c INT)"},
        {"type": "index", "name": "idx", "tbl_name": "t", "sql": "CREATE INDEX idx ON t(a)"},
        {"type": "view", "name": "v", "tbl_name": "v", "sql": "CREATE VIEW v AS SELECT * FROM t"},
    ]
    many = db_features(rich)
    assert many["db_tables"] == "2+"
    assert many["db_index"] is True
    assert many["db_view"] is True
    assert many["db_collation"] is True
    literal = [("table", "t", "t", "CREATE TABLE t(a TEXT DEFAULT 'COLLATE NOCASE')")]
    assert db_features(literal)["db_collation"] is False
    trigger = [(
        "trigger", "tr", "t",
        "CREATE TRIGGER tr AFTER INSERT ON t BEGIN SELECT a COLLATE NOCASE; END",
    )]
    trig = db_features(trigger)
    assert trig["db_tables"] == "0"
    assert trig["db_view"] is False
    assert trig["db_collation"] is True


def test_cli_help_and_demo():
    help_run = subprocess.run(
        [sys.executable, "phase3/features.py", "--help"],
        capture_output=True, text=True, check=False,
    )
    assert help_run.returncode == 0
    assert "demo" in help_run.stdout
    demo = subprocess.run(
        [sys.executable, "phase3/features.py", "demo", "*", "t"],
        capture_output=True, text=True, check=False,
    )
    assert demo.returncode == 0
    assert json.loads(demo.stdout)["g"] == "single|none"
