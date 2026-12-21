"""Offline tests for the pre-2019 collection and manifest."""
import hashlib

import pytest

from oracleevo import newbugs as nb
from tools import tcltest


@pytest.mark.parametrize("body", [
    "execsql {SELECT 1}",
    "db eval {SELECT 1}",
    "\n # comment\n ; db eval {SELECT 1}; # end\n",
    "execsql \\\n  {SELECT 1};",
])
def test_normalize(body):
    raw = "header\n  do_test t-1 {" + body + "} {{one} 2}\nfooter"
    text = nb.normalize(raw)
    assert text == "header\n  do_execsql_test t-1 {SELECT 1} {{one} 2}\nfooter"
    assert tcltest.extract_cases(text) == [tcltest.Case("t-1", "SELECT 1", "{one} 2")]
    assert nb.normalize(text) == text


def test_setup_order():
    raw = """do_test abc {
  db eval {CREATE TABLE t(x)}; execsql {INSERT INTO t VALUES ('{a}')}
  # Last command supplies the result
  execsql {
    SELECT * FROM t
  }
} {{a}}; # trailing
"""
    text = nb.normalize(raw)
    assert text.startswith("execsql {CREATE TABLE t(x)}\nexecsql {INSERT INTO t VALUES ('{a}')}\n")
    assert text.endswith("} {{a}}; # trailing\n")
    assert tcltest.extract_cases(text) == [tcltest.Case("abc", "SELECT * FROM t", "{a}")]


@pytest.mark.parametrize("body", [
    "set a 1; execsql {SELECT 1}", "lsort [execsql {SELECT 1}]",
    "catchsql {SELECT 1}", "foreach x {1 2} {execsql {SELECT 1}}",
    "execsql {SELECT 1} db2", "execsql {SELECT 1}; set x 1",
    'execsql "SELECT 1"', "execsql $sql", "execsql [get_sql]",
    "db eval {SELECT $x}", "execsql {SELECT [get_sql]}",
    "execsql {SELECT 1} execsql {SELECT 2}", "db eval {SELECT 1} {puts x}",
    "# comment\n", "",
])
def test_not_literal(body):
    raw = "do_test a {" + body + "} {1}"
    assert nb.normalize(raw) == raw


def test_untouched():
    raw = ("do_execsql_test a {SELECT 1} {1}\n"
           "do_test b {execsql {SELECT 1}} {1} extra\n"
           "do_test c {execsql {SELECT 2}} $expected\n"
           "do_test d {execsql {SELECT 1}")
    assert nb.normalize(raw) == raw


def test_collect_dates_forms_and_diff():
    def commits(repo, since):
        for day in ["2019-01-01", "2018-12-31", "2004-09-01", "2004-08-31"]:
            yield day, day + "T00:00:00+00:00", "Fix wrong results", day, ["src/a.c", "test/a.test"]

    def read(repo, command, rev):
        old = "do_test old {execsql {SELECT 42}} {42}\n"
        if "^1:" in rev:
            return old
        return old + ("do_test a {execsql {CREATE TABLE t(x)}} {}\n"
                      "do_test b {db eval {SELECT 1}} {1}\n"
                      "do_execsql_test c {SELECT 2} {2}\n")

    rows, report = nb.collect(nb.SINCE, nb.UNTIL, commits, read)
    assert [(x["candidate_id"], x["fix"]["date"][:10]) for x in rows] == [
        ("old-0001", "2004-09-01"), ("old-0002", "2018-12-31")]
    assert report["query_cases_by_form"] == {"do_test db eval": 2, "do_execsql_test": 2}
    assert report["steps"]["commits"] == report["steps"]["candidates"] == 2


def test_reproduce_fake_runner():
    def runner(row, build, read_file, builds):
        assert builds == nb.OLD_CLI
        assert read_file("sha", "file") == "do_execsql_test a {SELECT 1} {1}"
        return dict(candidate_id=row["candidate_id"], status="needs_human")

    rows = {k: dict(candidate_id=k) for k in ("a", "b")}
    builds = {"a": dict(build_status="ok"), "b": dict(build_status="build_failed")}
    results = nb.reproduce(rows, builds, 2, lambda *_: "do_test a {execsql {SELECT 1}} {1}", runner,
                           dict(a=dict(shell="oldshell"), b=dict(shell="none")))
    assert results == [dict(candidate_id="a", status="needs_human"),
                       dict(candidate_id="b", status="not_reproduced", reason="build_failed")]


def candidate(fix, *tickets):
    return dict(fix=dict(git=[fix], date="2017-12-31"), title="example", source=[dict(url="local")],
                report_url=None, report_refs=[dict(kind="ticket", ref=t) for t in tickets])


def test_families():
    groups = nb.families({"a": candidate("a", "123456"), "b": candidate("b", "abcdef"),
                          "c": candidate("c", "123456", "abcdef"), "d": candidate("d")})
    assert groups["a"] == groups["b"] == groups["c"]
    assert groups["d"] == "d"


@pytest.fixture
def sample(tmp_path):
    for side in ("buggy", "fixed"):
        (tmp_path / side).mkdir()
        (tmp_path / side / "sqlite3").write_bytes(side.encode())
    rows = {k: candidate(k) for k in "abcd"}
    rows["b"] = candidate("a")
    builds = {k: dict(git_fixed=v["fix"]["git"][0], flags=[], build_status="ok",
                      build_key_buggy="buggy", build_key_fixed="fixed") for k, v in rows.items()}
    results = [dict(candidate_id=k, status="needs_human" if k == "d" else "reproduced",
                    statements=["CREATE TABLE t(x)", "SELECT 1" if k == "c" else "SELECT x FROM t",
                                "DROP TABLE t"], diverging_query=2) for k in rows]
    used = {k: set() for k in ("target_id", "family", "fix", "build", "setup")}

    def inputs(parts, setup, fixed, seed):
        assert setup == ["CREATE TABLE t(x)"] and fixed == tmp_path / "fixed/sqlite3"
        assert seed == "37/a"
        return [parts.slots()]

    shell = {k: dict(shell="oldshell" if k == "a" else "own") for k in rows}
    return rows, builds, results, used, 37, shell, inputs, lambda kind: tmp_path


def test_manifest(sample):
    data, counts = nb.manifest(*sample)
    target, = data["targets"]
    assert target["target_id"] == "a" and target["query"] == "SELECT x FROM t"
    assert target["inputs"][0]["cols"] == "x"
    assert target["reference"]["sha256"] == hashlib.sha256(b"fixed").hexdigest()
    assert counts == dict(candidates=4, build_ok=4, reproduced=3, splittable=2, unsplittable=1,
                          duplicate_fix=1, used_before=0, targets=1, families=1, by_year={"2017": 1}, by_shell={"oldshell": 1})
    assert target["shell"] == "oldshell"


@pytest.mark.parametrize("key,value", [
    ("target_id", "a"), ("family", "a"), ("fix", "a"),
    ("build", hashlib.sha256(b"buggy").hexdigest()),
    ("setup", nb.archive.setup_hash(["CREATE TABLE t(x)"])),
])
def test_used_before(sample, key, value):
    rows, builds, results, used, seed, shell, inputs, binaries = sample
    used[key].add(value)
    data, counts = nb.manifest(rows, builds, results[:1], used, seed, shell, inputs, binaries)
    assert counts["used_before"] == 1 and data["targets"] == []


@pytest.mark.parametrize("stage", nb.OUTPUTS)
def test_existing_output_blocks_stage(stage, tmp_path):
    path = tmp_path / nb.OUTPUTS[stage][-1]
    path.write_text("existing", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        nb.main([stage, "--out", str(tmp_path)])
    assert exc.value.code == 2
    assert path.read_text(encoding="utf-8") == "existing"


def test_both_sides_of_a_fix_use_the_same_shell():
    """One version without the needed commands moves both sides to our shell. A failed link drops the candidate."""
    ok = lambda a, b: dict(build_status="ok", build_key_buggy=a, build_key_fixed=b, git_buggy=a, git_fixed=b, flags=[])  # noqa: E731
    builds = dict(x=ok("new1", "new2"), y=ok("old1", "new2"), z=ok("old2", "broken"), w=dict(build_status="build_failed"))
    linked = []

    def link(sha, flags):
        linked.append(sha)
        return "gcc failed" if sha == "broken" else None
    got = {r["candidate_id"]: (r["shell"], r["reason"]) for r in nb.shells(builds, 2, lambda p: p.parent.name.startswith("new"), link)}
    assert got == dict(x=("own", None), y=("oldshell", None), z=("none", "gcc failed"), w=("none", "build_failed"))
    assert sorted(linked) == ["broken", "new2", "old1", "old2"]
