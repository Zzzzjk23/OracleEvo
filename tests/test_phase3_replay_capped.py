from pathlib import Path

import pytest

from phase3 import replay, replay_capped

BASE = Path(__file__).resolve().parent.parent / "builds" / "_mutprobe" / "base_sqlite3"


def test_budget_spent_marks_everything_without_running(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("must not execute after the budget is spent")
    monkeypatch.setattr("tools.run_sql.run_sql", boom)
    ticks = iter([0.0, 10.0, 10.0, 10.0])
    got = replay_capped.run_queries_budget("x", [], ["SELECT 1", "SELECT 2"], budget=5, clock=lambda: next(ticks))
    assert got == {"SELECT 1": ("budget", None), "SELECT 2": ("budget", None)}


@pytest.mark.skipif(not BASE.exists(), reason="needs the reference SQLite build")
def test_matches_original_executor_within_budget():
    setup = ["CREATE TABLE t(a)", "INSERT INTO t VALUES (1),(1),(NULL)"]
    queries = ["SELECT a FROM t", "SELECT * FROM nope", "SELECT a FROM t WHERE 0"]
    assert replay_capped.run_queries_budget(str(BASE), setup, queries) == replay.run_queries_ex(str(BASE), setup, queries)


def test_install_patches_only_this_process_module():
    original = replay.run_queries_ex
    try:
        replay_capped.install()
        assert replay.run_queries_ex is replay_capped._patched
        assert replay.fingerprint("d", [], {}) != replay_capped._fingerprint("d", [], {})
    finally:
        replay.run_queries_ex = original
        replay.fingerprint = replay_capped._fingerprint
        replay.collect = replay_capped._collect
