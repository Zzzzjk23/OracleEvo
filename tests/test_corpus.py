import pytest

from tools import build_corpus, features, patches, run_sql


def test_is_fix_file():
    assert patches.is_fix_file("src/where.c")
    assert patches.is_fix_file("ext/fts5/fts5_main.c")
    for path in ("test/a.test", "src/test1.c", "ext/fts5/test/x.test", "manifest", "manifest.uuid",
                 "doc/a.md", "tool/x.c"):
        assert not patches.is_fix_file(path)


def test_functions_in_diff():
    diff = ("+++ b/src/where.c\n@@ -1 +1 @@ static int whereLoopAdd(\n@@ -5 +5 @@ struct Foo {\n"
            "@@ -9 +9 @@ static int whereLoopAdd(\n+++ b/src/expr.c\n@@ -2,0 +3 @@ void sqlite3ExprCode(Parse *p){\n"
            "+++ b/ext/x.tcl\n@@ -1 +1 @@ proc foo(\n")
    assert patches.functions_in_diff(diff) == ["src/where.c:whereLoopAdd", "src/expr.c:sqlite3ExprCode"]


def test_case_features():
    tags, failed = features.case_features([
        "CREATE TABLE t0(c0 TEXT COLLATE NOCASE PRIMARY KEY) WITHOUT ROWID;",
        "CREATE UNIQUE INDEX i0 ON t0(c0) WHERE c0 > 1;",
        "SELECT DISTINCT CAST(abs(c0) AS TEXT) FROM t0 LEFT JOIN t0 AS b ON 1 "
        "WHERE EXISTS (SELECT 1) AND c0 LIKE 'GROUP BY' ORDER BY 1;",
    ])
    for tag in ("without_rowid", "collate_nocase", "index", "partial_index", "distinct", "cast", "fn:abs",
                "join_left", "subquery", "exists", "like", "order_by"):
        assert tag in tags, tag
    assert "group_by" not in tags  # 字符串里的内容不算
    assert [t for t in tags if t.startswith("fn:")] == ["fn:abs"]  # 表名、关键字、CAST 不算函数
    assert failed >= 0


def test_split_halves_by_order():
    assert [build_corpus.split_of(i, 5) for i in range(5)] == ["dev"] * 3 + ["heldout"] * 2


def test_select_orders_by_date_and_limits_human():
    cands = {f"c{i}": {"fix": {"date": f"20{30 - i:02d}-01-01"}} for i in range(12)}
    repro = {c: {"status": "reproduced"} for c in cands}
    repro["c0"] = {"status": "needs_human"}
    assert build_corpus.select(cands, repro, [])[0] == "c11"
    assert "c0" in build_corpus.select(cands, repro, ["c0"])
    with pytest.raises(ValueError):
        build_corpus.select(cands, repro, ["c1"])
    few = {c: repro[c] for c in ("c0", "c1")}
    with pytest.raises(ValueError):
        build_corpus.select(cands, few, ["c0"])


def test_test_sql_round_trips_statement_count():
    statements = ["CREATE TABLE t(a)", "INSERT INTO t VALUES(';');", "SELECT a FROM t"]
    assert len(run_sql.split_statements(build_corpus.render_test_sql(statements))) == 3


def test_render_output_sorts_without_order_by():
    text = build_corpus.render_output(["SELECT a FROM t;", "SELECT a FROM t ORDER BY a DESC;"],
                                      ["2\n1", "2\n1"], {})
    assert text == "## statement 1\n1\n2\n## statement 2\n2\n1\n"


def test_shared_reports():
    ref = {"kind": "forum", "ref": "abcdef1234"}
    refs = {"a": [ref], "b": [ref], "c": [{"kind": "forum", "ref": "9999999999"}], "d": []}
    assert build_corpus.shared_reports(refs) == (2, 1)
