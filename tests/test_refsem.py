"""R2 和覆盖率框架的测试。

类型亲和、比较、排序规则的用例取自 https://www.sqlite.org/datatype3.html 的示例
（第 3.4、4.2、7.2 节）。每个预期值同时用 Python 自带的 sqlite3 核对。
"""
import sqlite3

import pytest

from refsem import run_coverage
from refsem.common import SqlError, Unsupported, canon_rows, cell, parse_cli_rows
from refsem.engine import Database
from refsem.engine import values as V

STORAGE = ["CREATE TABLE t1(t TEXT, nu NUMERIC, i INTEGER, r REAL, no BLOB)"]
TYPEOF = "SELECT typeof(t), typeof(nu), typeof(i), typeof(r), typeof(no) FROM t1"
COMPARE = ["CREATE TABLE t1(a TEXT, b NUMERIC, c BLOB, d)",
           "INSERT INTO t1 VALUES('500', '500', '500', 500)"]
COLLATE = [
    "CREATE TABLE t1(x INTEGER PRIMARY KEY, a, b COLLATE BINARY, c COLLATE RTRIM, d COLLATE NOCASE)",
    "INSERT INTO t1 VALUES(1,'abc','abc', 'abc  ','abc')",
    "INSERT INTO t1 VALUES(2,'abc','abc', 'abc','ABC')",
    "INSERT INTO t1 VALUES(3,'abc','abc', 'abc ', 'Abc')",
    "INSERT INTO t1 VALUES(4,'abc','abc ','ABC', 'abc')",
]


def check(setup, query, expected):
    reference = sqlite3.connect(":memory:")
    engine = Database()
    for s in setup:
        reference.execute(s)
        engine.execute(s)
    want = [tuple(cell(v) for v in row) for row in expected]
    assert [tuple(cell(v) for v in row) for row in reference.execute(query)] == want, "expectation is wrong"
    assert engine.execute(query) == want


@pytest.mark.parametrize("value,types", [
    ("'500.0'", ("text", "integer", "integer", "real", "text")),
    ("500.0", ("text", "integer", "integer", "real", "real")),
    ("500", ("text", "integer", "integer", "real", "integer")),
    ("x'0500'", ("blob",) * 5),
    ("NULL", ("null",) * 5),
])
def test_column_affinity_on_insert(value, types):
    check(STORAGE + [f"INSERT INTO t1 VALUES({', '.join([value] * 5)})"], TYPEOF, [types])


@pytest.mark.parametrize("query,expected", [
    ("SELECT a < 40, a < 60, a < 600 FROM t1", (0, 1, 1)),
    ("SELECT a < '40', a < '60', a < '600' FROM t1", (0, 1, 1)),
    ("SELECT b < 40, b < 60, b < 600 FROM t1", (0, 0, 1)),
    ("SELECT b < '40', b < '60', b < '600' FROM t1", (0, 0, 1)),
    ("SELECT c < 40, c < 60, c < 600 FROM t1", (0, 0, 0)),
    ("SELECT c < '40', c < '60', c < '600' FROM t1", (0, 1, 1)),
    ("SELECT d < 40, d < 60, d < 600 FROM t1", (0, 0, 1)),
    ("SELECT d < '40', d < '60', d < '600' FROM t1", (1, 1, 1)),
])
def test_comparison_affinity(query, expected):
    check(COMPARE, query, [expected])


@pytest.mark.parametrize("query,expected", [
    ("SELECT x FROM t1 WHERE a = b ORDER BY x", [1, 2, 3]),
    ("SELECT x FROM t1 WHERE a = b COLLATE RTRIM ORDER BY x", [1, 2, 3, 4]),
    ("SELECT x FROM t1 WHERE d = a ORDER BY x", [1, 2, 3, 4]),
    ("SELECT x FROM t1 WHERE a = d ORDER BY x", [1, 4]),
    ("SELECT x FROM t1 WHERE 'abc' = c ORDER BY x", [1, 2, 3]),
    ("SELECT x FROM t1 WHERE c = 'abc' ORDER BY x", [1, 2, 3]),
    ("SELECT count(*) FROM t1 GROUP BY d ORDER BY 1", [4]),
    ("SELECT count(*) FROM t1 GROUP BY (d || '') ORDER BY 1", [1, 1, 2]),
    ("SELECT x FROM t1 ORDER BY c, x", [4, 1, 2, 3]),
    ("SELECT x FROM t1 ORDER BY (c||''), x", [4, 2, 3, 1]),
    ("SELECT x FROM t1 ORDER BY c COLLATE NOCASE, x", [2, 4, 3, 1]),
])
def test_collation(query, expected):
    check(COLLATE, query, [(v,) for v in expected])


T = ["CREATE TABLE t0(c0 INT, c1 TEXT)", "INSERT INTO t0 VALUES(1,'a'), (2,'B'), (NULL, NULL), (3, '3')",
     "CREATE TABLE t1(c0 INT, x)", "INSERT INTO t1 VALUES(1, 10), (4, 40)"]


@pytest.mark.parametrize("query", [
    "SELECT c0 FROM t0 WHERE NOT (c0 > 1)",
    "SELECT c0 > 1 OR c1 IS NULL, c0 IN (1, NULL), c0 NOT IN (), c0 BETWEEN 1 AND NULL FROM t0",
    "SELECT * FROM t0 LEFT JOIN t1 USING (c0)",
    "SELECT * FROM t0 FULL JOIN t1 ON t0.c0 = t1.c0",
    "SELECT * FROM t0 NATURAL RIGHT JOIN t1",
    "SELECT count(*), count(c0), sum(c0), avg(c0), total(c0), max(c1), group_concat(c1) FROM t0",
    "SELECT max(c0), c1 FROM t0",
    "SELECT sum(c0), max(c0) FROM t0 WHERE 0",
    "SELECT c0 % 2 AS k, count(*) FROM t0 GROUP BY k HAVING count(*) > 0 ORDER BY k DESC",
    "SELECT DISTINCT c0 > 1 FROM t0 ORDER BY 1",
    "SELECT c0 FROM t0 UNION SELECT c0 FROM t1 INTERSECT SELECT 1",
    "SELECT c0, (SELECT x FROM t1 WHERE t1.c0 = t0.c0) FROM t0",
    "SELECT * FROM t0 WHERE EXISTS (SELECT 1 FROM t1 WHERE t1.c0 = t0.c0)",
    "WITH RECURSIVE n(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM n WHERE i < 5) SELECT * FROM n",
    "SELECT * FROM t0 WHERE (c0, c1) > (1, 'a')",
    "SELECT 7/2, -7/2, 7%-2, 1/0, '3abc'+1, '1.5'*2, 9223372036854775807+1, 5 & 3, 1 << 3, ~5",
    "SELECT CAST('12abc' AS INTEGER), CAST(3.9 AS INTEGER), CAST(5 AS TEXT), CAST('1.0' AS NUMERIC)",
    "SELECT substr('hello', -3, 2), substr('hello', 0, 3), instr('hello', 'll'), quote(x'0a'), quote(1.5)",
    "SELECT 'ABC' LIKE 'a%', 'ABC' GLOB 'a*', 'a_c' LIKE 'a!_c' ESCAPE '!', 'x' NOT LIKE NULL",
    "SELECT 0.5 IS TRUE, 0 IS NOT FALSE, NULL IS NOT TRUE",
])
def test_matches_sqlite(query):
    reference = sqlite3.connect(":memory:")
    engine = Database()
    for s in T:
        reference.execute(s)
        engine.execute(s)
    want = [tuple(cell(v) for v in row) for row in reference.execute(query)]
    assert canon_rows(query, engine.execute(query)) == canon_rows(query, want)


def test_constraints_and_rowid():
    db = Database()
    db.execute("CREATE TABLE t(a INTEGER PRIMARY KEY, b UNIQUE NOT NULL)")
    db.execute("INSERT INTO t(b) VALUES ('x'), ('y')")
    with pytest.raises(SqlError):
        db.execute("INSERT INTO t(b) VALUES ('z'), ('x')")
    assert len(db.execute("SELECT * FROM t")) == 2  # 整条语句回滚
    db.execute("INSERT OR REPLACE INTO t(b) VALUES ('x')")
    assert db.execute("SELECT a, b FROM t ORDER BY a") == [(("i", 2), ("t", "y")), (("i", 3), ("t", "x"))]


@pytest.mark.parametrize("stmt", [
    "CREATE VIRTUAL TABLE f USING fts5(a)",
    "SELECT row_number() OVER () FROM t",
    "SELECT json_extract('{}', '$.a')",
    "PRAGMA encoding = 'UTF-16'",
])
def test_unsupported_features_are_reported_not_guessed(stmt):
    db = Database()
    db.execute("CREATE TABLE t(a)")
    with pytest.raises(Unsupported):
        db.execute(stmt)


def test_real_to_text_and_numeric_conversion():
    assert V.real_to_text(1.0) == "1.0"
    assert V.real_to_text(1e100) == "1.0e+100"
    assert V.apply_affinity("3.0e+5", "NUMERIC") == 300000
    assert V.apply_affinity("0x10", "INTEGER") == "0x10"
    assert V.to_numeric("  12abc") == 12


def test_parse_cli_rows():
    assert parse_cli_rows("1,2.0,NULL,'a,''b\nc',X'AB'\n-1") == [
        (("i", 1), ("r", "2"), ("n",), ("t", "a,'b\nc"), ("b", "ab")), (("i", -1),)]
    assert parse_cli_rows("") == []
    assert parse_cli_rows("0.3000000000000000444") == parse_cli_rows("0.30000000000000004")
    assert parse_cli_rows("id  opcode") is None


def test_canon_rows_respects_order_by():
    a, b = [(("i", 1),), (("i", 2),)], [(("i", 2),), (("i", 1),)]
    assert canon_rows("SELECT x FROM t", a) == canon_rows("SELECT x FROM t", b)
    assert canon_rows("SELECT x FROM t ORDER BY x", a) != canon_rows("SELECT x FROM t ORDER BY x", b)


def test_heldout_requires_final_flag():
    with pytest.raises(SystemExit):
        run_coverage.main(["--evaluator", "R2", "--split", "heldout"])


def test_report_pass_line_uses_heldout_only():
    from refsem import report

    row = lambda status: {"status": status}
    data = {("R1", "heldout"): [row("wrong"), row("wrong")], ("R2", "heldout"): [row("covered"), row("wrong")]}
    assert report.passed(data)
    data[("R2", "heldout")] = [row("covered"), row("wrong"), row("unsupported")]
    assert not report.passed(data)


def test_report_groups_unsupported_reasons():
    from refsem import report

    assert report.feature_of("statement 3: virtual table") == "虚拟表（FTS、R-Tree 等）"
    assert report.feature_of("statement 1: function json_array()") == "JSON 函数"
