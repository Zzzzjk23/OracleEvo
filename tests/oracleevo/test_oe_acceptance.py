"""The acceptance verdicts: a case passes only when all its evidence exists and agrees."""
import pytest

from oracleevo import acceptance as acc


def junit(path, **cases):
    body = "".join(f'<testcase name="{k}">{"" if v == "passed" else "<failure/>" if v == "failed" else "<skipped/>"}</testcase>' for k, v in cases.items())
    path.write_text(f"<testsuites><testsuite>{body}</testsuite></testsuites>", encoding="utf-8")
    return path


def row(name, status="pass", informational=False):
    return dict(name=name, status=status, informational=informational)


ARCHIVE = dict(before=3, changed=[], added=[], against="x")


def test_a_failure_in_any_file_stays_a_failure(tmp_path):
    files = [junit(tmp_path / "a.xml", test_t01_x="failed", test_t02_x="passed"), junit(tmp_path / "b.xml", test_t01_x="passed")]
    assert acc.read_tests(files) == {"test_t01_x": "failed", "test_t02_x": "passed"}


@pytest.mark.parametrize("tests, checks, want", [
    ({"test_t01_x": "passed"}, [row("feedback.path")], "pass"),
    ({}, [row("feedback.path")], "insufficient_evidence"),
    ({"test_t01_x": "passed"}, [], "insufficient_evidence"),
    ({"test_t01_x": "passed"}, [row("feedback.path", informational=True)], "insufficient_evidence"),
    ({"test_t01_x": "skipped"}, [row("feedback.path")], "insufficient_evidence"),
    ({"test_t01_x": "passed"}, [row("feedback.path"), row("feedback.control", "fail")], "fail"),
    ({"test_t01_x": "failed"}, [], "fail"),
])
def test_a_case_needs_every_piece_of_evidence(tests, checks, want):
    assert acc.judge("T01", tests, {"replay": checks}, ARCHIVE)["status"] == want


@pytest.mark.parametrize("archive, want", [(ARCHIVE, "pass"), (None, "insufficient_evidence"), (dict(ARCHIVE, changed=["a"]), "fail")])
def test_changed_old_files_fail_the_last_case(archive, want):
    checks = {"replay": [row("accounts.A.shards")], "pilot": [row("accounts.B5.shards")]}
    tests = {n: "passed" for n in acc.CASES["T12"][1]}
    assert acc.judge("T12", tests, checks, archive)["status"] == want
