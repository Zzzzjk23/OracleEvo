import json

from tools import collect_candidates, collect_gitlog, collect_papers, collect_sqlancer, fossil_index, tcltest

TCL = """
do_execsql_test 1.0 {
  CREATE TABLE t1(a, b);
  INSERT INTO t1 VALUES(1, '{x}');
}
do_execsql_test -db db2 1.1 { SELECT a FROM t1 WHERE b IS NOT NULL } {1}
do_execsql_test 1.2 {
  SELECT * FROM t1 WHERE 0;
} {}
do_catchsql_test 1.3 { SELECT x } {1 {no such column: x}}
do_execsql_test 1.4 {SELECT 'a'} \\
  [list a]
"""


def test_extract_cases():
    cases = {c.name: c for c in tcltest.extract_cases(TCL)}
    assert list(cases) == ["1.0", "1.1", "1.2", "1.4"]
    assert cases["1.0"].expected == ""
    assert cases["1.1"].sql == "SELECT a FROM t1 WHERE b IS NOT NULL"
    assert cases["1.1"].expected == "1"
    assert cases["1.4"].expected == "[list a]"


def test_new_cases_includes_changed_expectation():
    before = "do_execsql_test a {SELECT 1} {1}\n"
    after = "do_execsql_test a {SELECT 1} {2}\ndo_execsql_test b {SELECT 3} {3}\n"
    assert [c.name for c in tcltest.new_cases(before, after)] == ["a", "b"]
    assert tcltest.new_cases(after, after) == []


def test_is_query_ignores_strings_and_comments():
    assert tcltest.is_query("SELECT 1")
    assert tcltest.is_query("INSERT INTO t VALUES(1); VALUES(2)")
    assert not tcltest.is_query("INSERT INTO t VALUES('select') -- select")


def test_report_refs():
    msg = ("Fix it. [forum:/forumpost/6b5e9188f0|forum post 6b5e9188f0] Ticket [a6408d42b9f44462] "
           "[bugs:/info/2026-10-20T20:31:49Z | 2026-10-20T20:31:49Z] check-in [32befb224b254639]")
    refs = {(r["kind"], r["ref"]): r["url"] for r in collect_gitlog.report_refs(msg)}
    assert refs == {
        ("forum", "6b5e9188f0"): "https://sqlite.org/forum/forumpost/6b5e9188f0",
        ("ticket", "a6408d42b9f44462"): "https://www.sqlite.org/src/tktview?name=a6408d42b9f44462",
        ("bugs", "2026-10-20T20:31:49Z"): None,
    }


def test_message_signal_and_exclusion():
    assert collect_gitlog.message_signal("This can lead to incorrect results.") == "explicit"
    assert collect_gitlog.message_signal("Fix for ticket [abcdef123456].") == "report-link"
    assert collect_gitlog.message_signal("Tidy up comments.") is None
    assert collect_gitlog.exclusion_reason("Fix a NULL pointer dereference") == "crash/memory"
    assert collect_gitlog.exclusion_reason("Handle a corrupt database") == "corrupt-database"
    assert collect_gitlog.exclusion_reason("Make the query faster") == "hang/performance"
    assert collect_gitlog.exclusion_reason("LEFT JOIN returns the wrong answer") is None


def test_touches_engine():
    assert collect_gitlog.touches_engine(["src/where.c", "test/a.test"])
    assert collect_gitlog.touches_engine(["ext/fts5/fts5_main.c"])
    assert not collect_gitlog.touches_engine(["src/shell.c.in", "src/test1.c", "ext/wasm/a.js", "test/a.test"])
    assert not collect_gitlog.touches_engine(["ext/fts5/test/a.test"])


def _bug(**kw):
    base = {"dbms": "SQLite", "oracle": "PQS", "status": "fixed", "title": "t",
            "links": {"fix": "https://www.sqlite.org/src/info/aaaaaaaaaaaa"}, "test": ["SELECT 1; -- expected: 1"]}
    return {**base, **kw}


def test_sqlancer_eligibility():
    assert collect_sqlancer.is_eligible(_bug())
    assert collect_sqlancer.is_eligible(_bug(oracle="TLP (aggregate)"))
    assert not collect_sqlancer.is_eligible(_bug(oracle="crash"))
    assert not collect_sqlancer.is_eligible(_bug(status="fixed (in documentation)"))
    assert not collect_sqlancer.is_eligible(_bug(status="closed (not a bug)"))
    assert not collect_sqlancer.is_eligible(_bug(links={"bugtracker": "x"}))


def test_sqlancer_collect_maps_fix_and_drops_unresolved():
    index = fossil_index.FossilIndex([fossil_index.Entry("a" * 40, "1" * 40, "2019-05-01T00:00:00Z", "")])
    bugs = [_bug(oracle="TLP (DISTINCT)"), _bug(links={"fix": "https://www.sqlite.org/src/info/bbbbbbbbbbbb"})]
    records, dropped = collect_sqlancer.collect(bugs, index, "https://example.test/bugs.json")
    assert [r["found_by"] for r in records] == ["TLP"]
    assert records[0]["fix"]["git"] == ["1" * 40]
    assert records[0]["expected_hint"] == "SELECT 1; -- expected: 1"
    assert len(dropped) == 1 and dropped[0]["entry"] == 1


def _rec(kind, shas, found_by="unknown", title="t"):
    return {"title": title, "source": [{"kind": kind, "url": f"https://x/{kind}/{shas[0]}"}],
            "found_by": found_by, "report_url": None,
            "fix": {"fossil": ["f" + s for s in shas], "git": list(shas),
                    "dates": [f"2020-01-0{i + 1}" for i in range(len(shas))]},
            "test": [{"statements": [f"SELECT '{kind}{title}'"]}], "expected_hint": None}


def test_dedupe_merges_transitively_and_prefers_sqlancer():
    records = [_rec("git-log", ["a"], title="commit"), _rec("sqlancer-bugs", ["a", "b"], "NoREC", "bug"),
               _rec("git-log", ["b"], title="followup"), _rec("git-log", ["c"], title="other")]
    out = collect_candidates.dedupe(records)
    assert len(out) == 2
    merged = next(c for c in out if c["variants"] == 3)
    assert merged["title"] == "bug" and merged["found_by"] == "NoREC"
    assert sorted(merged["fix"]["git"]) == ["a", "b"]
    assert len(merged["test"]) == 3
    assert collect_candidates.primary_source(merged) == "sqlancer-bugs"
    assert [c["candidate_id"] for c in out] == ["cand-0001", "cand-0002"]


def test_validate():
    good = collect_candidates.dedupe([_rec("git-log", ["a"])])[0]
    assert collect_candidates.validate(good) == []
    assert collect_candidates.validate({**good, "test": []}) == ["no test case or location"]
    assert collect_candidates.validate({**good, "source": []}) == ["no source URL"]


def test_paper_cache_check_and_report_matching(tmp_path):
    (tmp_path / "list.txt").write_text("bug https://sqlite.org/forum/forumpost/abcdef1234", encoding="utf-8")
    entry = {"cache_file": "list.txt", "report_urls": ["https://sqlite.org/forum/forumpost/abcdef1234"]}
    assert collect_papers.missing_from_cache(entry, tmp_path) == []
    assert collect_papers.missing_from_cache({**entry, "fix_refs": ["deadbeef00"]}, tmp_path) == ["deadbeef00"]
    assert collect_papers.missing_from_cache({**entry, "cache_file": "nope"}, tmp_path) is None
    ids = collect_papers.report_ids(entry["report_urls"])
    assert collect_papers.commits_citing(ids, {"c1": {"abcdef12"}, "c2": {"999999"}}) == ["c1"]


def test_resolve_fix_accepts_unique_seven_char_prefix():
    e = fossil_index.Entry("abcdef1" + "0" * 33, "1" * 40, "2021-01-01", "")
    index = fossil_index.FossilIndex([e])
    assert collect_papers.resolve_fix("abcdef1", index, {}) == e
    assert collect_papers.resolve_fix("https://www.sqlite.org/src/info/abcdef1", index, {}) == e
    assert collect_papers.resolve_fix("https://github.com/sqlite/sqlite/commit/1111111", index, {e.git: e}) == e


def test_paper_found_by():
    assert collect_papers.found_by({"found_by": "SQLRight", "oracle": "NoREC"}) == "NoREC"
    assert collect_papers.found_by({"found_by": "SQLRight", "oracle": "ROWID"}) == "unknown"
    assert collect_papers.found_by({"found_by": "EET"}) == "EET"
    assert collect_papers.found_by({"found_by": None}) == "unknown"


def test_uncorroborated_records_are_dropped():
    lone = {**_rec("paper", ["x"]), "needs_corroboration": True}
    backed = {**_rec("paper", ["a"]), "needs_corroboration": True}
    kept, dropped = collect_candidates.split_uncorroborated([lone, backed, _rec("git-log", ["a"])])
    assert len(kept) == 2 and backed in kept
    assert len(dropped) == 1 and "x" in dropped[0]["reason"]


def test_drop_unacceptable_renumbers():
    cands = collect_candidates.dedupe([_rec("git-log", ["a"]), _rec("git-log", ["b"])])
    cands[0]["test"] = []
    kept, dropped = collect_candidates.drop_unacceptable(cands)
    assert [c["candidate_id"] for c in kept] == ["cand-0001"]
    assert len(dropped) == 1 and "no test case" in dropped[0]["reason"]
