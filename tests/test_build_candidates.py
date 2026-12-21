from types import SimpleNamespace

from tools import build_candidates as bc


def _cand(sql="SELECT 1", title="t", test_file=None):
    test = {"cases": [{"sql": sql}]}
    if test_file:
        test["file"] = test_file
    return {"candidate_id": "cand-0001", "title": title, "test": [test], "expected_hint": None}


def test_detect_flags_defaults_to_none():
    assert bc.detect_flags(_cand(), ["Fix a bug in the planner."], ["src/where.c"]) == {}


def test_detect_flags_from_mentions_and_features():
    flags = bc.detect_flags(_cand("CREATE VIRTUAL TABLE t USING fts5(a)"),
                            ["Only with -DSQLITE_ENABLE_STAT4."], [])
    assert set(flags) == {"SQLITE_ENABLE_STAT4", "SQLITE_ENABLE_FTS5"}
    assert flags["SQLITE_ENABLE_STAT4"] == "mentioned in commit message"


def test_detect_flags_from_paths():
    assert set(bc.detect_flags(_cand(), [], ["ext/rtree/geopoly.c"])) == {
        "SQLITE_ENABLE_RTREE", "SQLITE_ENABLE_GEOPOLY"}
    assert set(bc.detect_flags(_cand(test_file="ext/fts5/test/a.test"), [], [])) == {"SQLITE_ENABLE_FTS5"}


def test_build_with_retry():
    calls = []

    def flaky(sha, flags, force, **kw):
        calls.append(force)
        ok = len(calls) == 2
        return SimpleNamespace(status="ok" if ok else "failed", key=sha, error=None if ok else "boom")

    r = bc.build_with_retry("abc", [], builder=flaky)
    assert r["status"] == "ok" and r["attempts"] == 2 and calls == [False, True]


def test_build_with_retry_gives_up_after_two_attempts():
    def broken(sha, flags, force, **kw):
        raise RuntimeError("no such commit")

    r = bc.build_with_retry("abc", [], builder=broken)
    assert r["status"] == "failed" and r["attempts"] == 2 and "no such commit" in r["error"]


def test_candidate_record_and_summary():
    plan = {"candidate_id": "cand-0001", "git_buggy": "b", "git_fixed": "f", "flags": [], "notes": []}
    ok = {"status": "ok", "key": "k", "attempts": 1, "error": None}
    bad = {"status": "failed", "key": "k2", "attempts": 2, "error": "make failed"}
    rec = bc.candidate_record(plan, {("b", ()): ok, ("f", ()): bad})
    assert rec["build_status"] == "build_failed" and rec["errors"] == {"fixed": "make failed"}
    s = bc.summarize([rec], {("b", ()): ok, ("f", ()): bad}, {"cand-0001": "2020"})
    assert s["candidate_failure_rate"] == 1.0 and s["versions_failed"] == 1
    assert "build_failed" in bc.render_markdown(s)


def test_fts5_gets_extra_configure_variant():
    from tools import build_sqlite
    assert build_sqlite.configure_variants([]) == build_sqlite.CONFIGURE_VARIANTS
    assert build_sqlite.configure_variants(["SQLITE_ENABLE_FTS5"])[-1] == ["--enable-fts5"]
