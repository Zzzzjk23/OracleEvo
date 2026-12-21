from tools import expect, reproduce, run_sql, testcases


def _run(statements, outputs, errors=None, rc=0, timed_out=False):
    return run_sql.RunResult("", "", rc, timed_out, statements, outputs, "", errors or [""] * len(statements))


def test_parse_quote_output():
    assert expect.parse_quote_output("1,'a''b',NULL\n2.5,'x\ny',X'41'") == [["1", "a'b", None], ["2.5", "x\ny", "A"]]
    assert expect.parse_quote_output("unistr('\\u000aA'),x'41'") == [["\nA", "A"]]
    assert expect.parse_quote_output("") == []
    assert expect.parse_quote_output("'unterminated") is None


def test_parse_tcl_list():
    assert expect.parse_tcl_list("1 {} {a b} \"c d\"") == ["1", "", "a b", "c d"]
    assert expect.parse_tcl_list("[list 1 {x y}]") == ["1", "x y"]
    assert expect.parse_tcl_list("$x 1") is None
    assert expect.parse_tcl_list("[string repeat a 3]") is None


def test_check_tcl():
    assert expect.check_tcl(["1,'a'", "NULL"], "1 a {}") is True
    assert expect.check_tcl(["NULL"], "NULL", nullvalue="NULL") is True
    assert expect.check_tcl(["0.10000000000000000555"], "0.1") is True
    assert expect.check_tcl(["1.0"], "1") is False
    assert expect.check_tcl([""], "") is True
    assert expect.check_tcl(["'abc'"], "/b/") is True
    assert expect.check_tcl(["'abc'"], "~/b/") is False
    assert expect.check_tcl(["1"], "$v") is None


def test_check_comment_expected_actual():
    assert expect.check_comment("expected: 0, actual: 1", "0", "1") is True
    assert expect.check_comment("expected: 0, actual: 1", "1", "0") is False
    assert expect.check_comment("actual: 1, expected: 0", "0", "1") is True
    assert expect.check_comment("expected: NULL | 1, actual: NULL | NULL", "NULL,1", "NULL,NULL") is True
    assert expect.check_comment("expected: row is fetched, actual: no row is fetched", "1", "") is True
    assert expect.check_comment("expected: something odd happens, actual: x", "1", "") is None


def test_check_comment_describes_buggy_behaviour():
    assert expect.check_comment("unexpected: row is not fetched", "1", "") is True
    assert expect.check_comment("unexpected: row is fetched", "", "1") is True
    assert expect.check_comment("fetches no row", "1", "") is True
    # 修复版才是「没有行」时无法判断注释说的是哪一边
    assert expect.check_comment("fetches no row", "", "1") is None
    assert expect.check_comment("some prose", "1", "") is None


def test_statement_errors_attribution():
    script = run_sql.build_script(["SELECT 1;", "SELECT\n nosuch;", "SELECT 2"])
    lines = script.split("\n")
    second = lines.index("SELECT") + 1
    for fmt in ("Error: near line {}: boom", "Parse error near line {}: boom", "Runtime error near line {}: boom",
                "Error near line {}: boom"):
        assert run_sql.statement_errors(fmt.format(second), script, 3) == ["", "boom", ""]
    assert lines[-2] == ";"  # 缺分号的语句被补上


def test_differences_ignores_consequences_of_buggy_only_errors():
    s = ["INSERT 1;", "SELECT 1;"]
    buggy = _run(s, ["", "0"], ["boom", ""])
    fixed = _run(s, ["", "1"])
    assert reproduce.differences(buggy, fixed) == ([], [0], [])
    assert reproduce.differences(_run(s, ["", "0"]), fixed) == ([1], [], [])


def test_norec_query():
    q = reproduce.norec_query("SELECT * FROM t0, t1 WHERE t0.c0 = 'WHERE' ORDER BY 1;")
    assert q == "SELECT TOTAL((t0.c0 = 'WHERE'\n) IS TRUE) FROM t0, t1\n;"
    assert reproduce.norec_query("SELECT DISTINCT * FROM t0 WHERE c0;") is None
    assert reproduce.norec_query("SELECT COUNT(*) FROM t0 WHERE c0;") is None
    assert reproduce.norec_query("SELECT * FROM t0;") is None


def test_classify_statuses():
    s = ["SELECT x;"]
    v = testcases.from_statements("sqlancer-bugs", "e", ["SELECT x; -- expected: 1, actual: 0"])
    good, bad = _run(s, ["1"]), _run(s, ["0"])
    assert reproduce.classify(v, [bad] * 3, [good] * 3, ("", "")).status == "reproduced"
    assert reproduce.classify(v, [good] * 3, [good] * 3, ("", "")).status == "not_reproduced"
    assert reproduce.classify(v, [bad, good, bad], [good] * 3, ("", "")).status == "not_reproduced"
    crash = _run(s, [""], rc=-11)
    assert reproduce.classify(v, [crash] * 3, [good] * 3, ("", "")).status == "excluded"
    error = _run(s, [""], ["boom"])
    assert reproduce.classify(v, [error] * 3, [good] * 3, ("", "")).status == "excluded"


def test_from_statements_attaches_comments():
    v = testcases.from_statements("sqlancer-bugs", "e", [
        "CREATE TABLE t0(c0 DEFAULT '--x');", "SELECT 1; -- expected: 1, actual: 0"])
    assert v.comments == {1: "expected: 1, actual: 0"} and v.targets == [1]


def test_from_regression_uses_setup_since_reset():
    text = """
do_execsql_test 1.0 { CREATE TABLE old(a); }
reset_db
do_test 2.0 {
  execsql { CREATE TABLE t(a); INSERT INTO t VALUES(NULL) }
} {}
db nullvalue NULL
do_execsql_test 2.1 { SELECT a FROM t } {NULL}
"""
    case = {"name": "2.1", "sql": "SELECT a FROM t", "expected": "NULL"}
    v = testcases.from_regression("test/x.test", text, case)
    assert [s.split()[0] for s in v.statements] == ["CREATE", "INSERT", "SELECT"]
    assert v.targets == [2] and v.nullvalue == "NULL"
    wide = testcases.from_regression("test/x.test", text, case, full_prefix=True)
    assert len(wide.statements) == 4


def test_summarize_and_render():
    cands = {"c1": {"source": [{"kind": "git-log"}], "found_by": "unknown", "fix": {"date": "2020-01-01"}}}
    s = reproduce.summarize([{"candidate_id": "c1", "status": "reproduced", "expected_from": "source"}], cands)
    assert s["reproduced"] == 1 and s["reproduced_non_sqlancer"] == 1
    assert "按来源" in reproduce.render_markdown(s)
