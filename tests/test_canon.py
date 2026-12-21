import pytest

from tools import canon


@pytest.mark.parametrize("sql,expected", [
    ("SELECT a FROM t ORDER BY a", True),
    ("SELECT a FROM t", False),
    ("SELECT a FROM t UNION SELECT b FROM u ORDER BY 1", True),
    ("SELECT a FROM t UNION SELECT b FROM u", False),
    ("SELECT * FROM (SELECT a FROM t ORDER BY a)", False),
    ("SELECT a FROM t WHERE a IN (SELECT b FROM u ORDER BY b)", False),
    ("SELECT row_number() OVER (ORDER BY a) FROM t", False),
    ("SELECT row_number() OVER (ORDER BY a) FROM t ORDER BY a", True),
    ("SELECT 'ORDER BY x' FROM t", False),
    ("SELECT a FROM t -- ORDER BY a", False),
    ("SELECT a /* ORDER BY a */ FROM t", False),
    ("INSERT INTO t VALUES (1)", False),
])
def test_order_by(sql, expected):
    assert canon.has_top_level_order_by(sql) is expected


@pytest.mark.parametrize("sql,expected", [
    ("SELECT a FROM t ORDER BY a", True),
    ("SELECT * FROM (SELECT a FROM t ORDER BY a)", False),
    ("SELECT 'ORDER BY' FROM t", False),
    ("SELECT row_number() OVER (ORDER BY a) FROM t", False),
])
def test_fallback_scan(sql, expected):
    assert canon._scan_order_by(sql) is expected


def test_rows():
    assert canon.rows("1\n2\n") == ["1", "2"]
    assert canon.rows("") == []
    assert canon.rows("NULL\n\n") == ["NULL"]


def test_multiset_vs_list():
    assert canon.equal("SELECT a FROM t", "1\n2\n", "2\n1\n")
    assert not canon.equal("SELECT a FROM t ORDER BY a", "1\n2\n", "2\n1\n")
    assert not canon.equal("SELECT a FROM t", "1\n1\n", "1\n")  # multiplicity matters
    c = canon.canonicalize("SELECT a FROM t", "b\na")
    assert c.mode == "multiset" and c.rows == ("a", "b")
    assert canon.canonicalize("SELECT a FROM t ORDER BY a", "b\na").mode == "list"


def test_compare_runs():
    stmts = ["CREATE TABLE t(a)", "SELECT a FROM t", "SELECT a FROM t ORDER BY a"]
    a = ["", "1\n2", "1\n2"]
    b = ["", "2\n1", "2\n1"]
    assert canon.compare_runs(stmts, a, b) == [2]
