from pathlib import Path

import pytest

pytest.importorskip("sqlglot")

from phase3.exp35 import common as c, structid, validate as v


BASE = "SELECT {cols} FROM {from}"
OTHER = BASE + " WHERE {p}"


def slot(i=1, lhs=BASE, rhs=OTHER, rid="f0r0-M0"):
    return dict(request_id=rid, slot=i, parse_status="ok", name="test", lhs=lhs, rhs=rhs, flags=[])


@pytest.mark.parametrize("side,reason", [
    ("SELECT {other}", "invalid_slot"),
    ("DELETE FROM {from}", "invalid_sql_form"),
    ("WITH q AS (SELECT * FROM {from}) DELETE FROM q", "invalid_sql_form"),
    (BASE + "; SELECT 2", "invalid_sql_form"),
    (BASE + " -- hidden", "invalid_sql_form"),
    ("SELECT readfile('x') FROM {from}", "invalid_sql_form"),
    ("SELECT 1", "missing_from"),
    ("SELECT '{from}'", "missing_from"),
    ("SELECT * FROM sqlite_master JOIN {from}", "fixed_identifier"),
    ("SELECT * FROM {from}, t0", "fixed_identifier"),
    ("SELECT * FROM {from} JOIN pragma_table_info('x')", "fixed_identifier"),
    ("SELECT * FROM {from} WHERE sqlite-123", "fixed_identifier"),
    ("SELECT rowid FROM {from}", "undeclared_identifier"),
    ("SELECT c0 FROM {from}", "undeclared_identifier"),
    ("SELECT t.c0 FROM {from} AS t", "undeclared_identifier"),
    ("SELECT missing.x FROM (SELECT {cols} AS x FROM {from}) q", "undeclared_identifier"),
])
def test_static_rejection(side, reason):
    for lhs, rhs in ((BASE, side), (side, BASE)):
        assert v.static_check("x", lhs, rhs)[0] == reason


@pytest.mark.parametrize("expr", [
    "random()", "RANDOMBLOB (2)", "changes()", "total_changes()", "last_insert_rowid()",
    "sqlite_source_id()", "sqlite_version()", "current_time", "current_timestamp", "current_date",
    "date()", "time( )", "Datetime('now')", 'strftime("%H","NOW")', "strftime()",
    "julianday()", "unixepoch()", "random/*x*/()",
])
def test_nondeterministic(expr):
    assert v.static_check("x", f"SELECT {expr} FROM {{from}}", BASE)[0] == "nondeterministic"


def test_slot_columns_and_table_alias_spellings():
    assert v.static_check("x", BASE, "SELECT x FROM {from} AS x")[0] == "undeclared_identifier"
    joined = "SELECT t.v FROM {from} AS t JOIN (SELECT {cols} AS v FROM {from}) AS s ON 1"
    swapped = "SELECT t.w FROM {from} AS t JOIN (SELECT {cols} AS w FROM {from}) AS s ON 1"
    assert v.static_check("x", BASE, joined)[0] == "undeclared_identifier"
    assert v.static_check("x", BASE, swapped)[0] == "undeclared_identifier"
    legal = "SELECT s.v FROM {from} AS t JOIN (SELECT {cols} AS v FROM {from}) AS s ON 1"
    assert v.static_check("x", BASE, legal)[0] is None
    correlated = ("SELECT (SELECT max(q.c) FROM (SELECT DISTINCT {cols} AS c FROM {from}) AS q "
                  "WHERE (SELECT count(*) FROM (SELECT DISTINCT {cols} AS c FROM {from}) AS r "
                  "WHERE r.c > q.c) = 100) FROM {from}")
    assert v.static_check("x", BASE, correlated)[0] is None
    on_scalar = "SELECT {cols} FROM {from} LEFT JOIN (SELECT 1) ON (SELECT 1 WHERE {p})"
    assert v.static_check("x", BASE, on_scalar)[0] is None


def test_local_identifiers_and_quoting():
    side = ("WITH a(x) AS (SELECT {cols} FROM {from}) SELECT b.x AS val FROM a AS b "
            "WHERE 'random() sqlite-123' <> 'abc''now' /* 'now' */ ORDER BY VAL")
    reason, info = v.static_check("x", BASE, side)
    assert reason is None and info["struct_id"]


def test_reuse_duplicate_and_cross_request():
    # A subpair of card-general/sqlite-0108/card_general/0 in rescore/scores.json.
    old = ('SELECT {cols} FROM {from} WHERE EXISTS (SELECT 1 FROM (SELECT 1) AS "_ol 9f3c" '
           'LEFT JOIN (SELECT 1 AS "_oh 9f3c") AS "_or 9f3c" ON {p} '
           'WHERE "_or 9f3c"."_oh 9f3c" IS NOT NULL)')
    renamed = old.replace('"_ol 9f3c"', "a").replace('"_or 9f3c"', "b").replace('"_oh 9f3c"', "x")
    catalog = [dict(exact_id=structid.exact_id(OTHER, old), struct_id=structid.struct_id(OTHER, old))]
    rows = v.judge_slots([slot(2, OTHER, old), slot(1, renamed, OTHER),
                          slot(1, old, OTHER, "f0r0-M1")], catalog)
    first, second, third = rows
    assert first["novelty"] == "reuse" and first["novelty_exact"] == "new"
    assert second["reason"] == "duplicate" and second["duplicate_of"] == 1
    assert third["reason"] is None and third["novelty_exact"] == third["novelty"] == "reuse"


def test_unknown_and_trivial():
    bad = BASE + " WHERE ("
    rows = v.judge_slots([slot(1, BASE, bad), slot(2, bad, BASE), slot(3, BASE, BASE.lower())], [])
    assert rows[0]["struct_status"] == "unknown_structure" and rows[0]["novelty"] == "unknown"
    assert rows[0]["reason"] is None and rows[1]["duplicate_of"] == 1
    assert rows[2]["reason"] == "trivial" and not rows[2]["eligible"]
    assert v._products(rows)[1] == []
    known = [dict(exact_id=rows[0]["exact_id"], struct_id=None)]
    assert v.judge_slots([slot(1, BASE, bad)], known)[0]["novelty"] == "reuse"


def test_static_failures_keep_original_slots():
    items = [slot(1, BASE, "SELECT 1"), slot(2, BASE, BASE), dict(request_id="f0r0-M0", slot=3,
                                                               parse_status="not_received")]
    rows = v.judge_slots(items, [])
    assert [row["reason"] for row in rows] == ["missing_from", "trivial", "not_received"]
    portfolios, candidates = v._products(rows)
    assert not candidates
    assert [s["slot"] for s in portfolios[0]["slots"]] == [1, 2, 3]
    assert not any(s["eligible"] for s in portfolios[0]["slots"])
    with pytest.raises(ValueError, match="duplicate slot"):
        v.judge_slots(items + [items[0]], [])


def _fake(eid, name, lhs, rhs):
    # Exclusive creation also catches duplicate scheduling across requests.
    Path(name).touch(exist_ok=False)
    return dict(verdict="passed", cases=10, cases_run=5, counterexamples=0)


def _never(*args):
    raise AssertionError("cache hit called execution function")


def test_cache_and_fold_sharing(tmp_path):
    slots = [slot(), slot(1, OTHER, BASE, "f2r0-M1")]
    for item in slots:
        item["name"] = str(tmp_path / "called")
    for resume, fn in [(False, _fake), (True, _never)]:
        rows = v.judge_slots(slots, [])
        v.validate_rows(rows, tmp_path, jobs=2, resume=resume, execute=fn)
        assert all(row["eligible_half"] for row in rows)
        assert v._products(rows)[1][0]["folds"] == [0, 2]
    assert (tmp_path / "called").exists()


@pytest.mark.parametrize("verdict,ran,eligible,half", [
    ("passed", 0, False, False), ("passed", 4, True, False), ("passed", 5, True, True),
    ("passed", 10, True, True), ("rejected", 10, False, False),
])
def test_half_threshold(verdict, ran, eligible, half):
    row = {}
    v._apply_report(row, dict(verdict=verdict, cases=10, cases_run=ran, counterexamples=0))
    assert row["eligible"] is eligible and row["eligible_half"] is half


def test_freeze_and_resume(tmp_path, monkeypatch):
    r, b = tmp_path / "R", tmp_path / "B"
    args = ["--results-dir", str(r), "--build-dir", str(b)]
    ids = sorted(v._REQUESTS)
    slots = [slot(i, rid=rid) if i == 1 else dict(request_id=rid, slot=i, parse_status="missing")
             for rid in ids for i in range(1, 6)]
    c.write_jsonl(r / "known_pairs.jsonl", [])
    latest = tmp_path / "latest"
    latest.write_bytes(b"synthetic")
    monkeypatch.setattr(v, "_latest", lambda: latest)
    lock = r / "freeze2.json"

    def inputs(data):
        c.write_jsonl(r / "slots.jsonl", data)
        c.atomic_write_json(r / "freeze1.json", dict(requests=dict.fromkeys(ids),
                            slots_sha256=c.sha256_file(r / "slots.jsonl")))

    inputs(slots[:-1])
    with pytest.raises(ValueError, match="600"):
        v.main_freeze(args)
    inputs(slots)
    intact = c.read_json(r / "freeze1.json")
    c.atomic_write_json(r / "freeze1.json", dict(intact, requests=dict.fromkeys(ids[1:])))
    with pytest.raises(ValueError, match="all requests"):
        v.main_freeze(args)
    c.atomic_write_json(r / "freeze1.json", intact)
    with pytest.raises(ValueError, match="unfinished"):
        v.main_freeze(args)
    assert not lock.exists()
    cache = b / "validation" / (structid.exact_id(BASE, OTHER) + ".json")
    c.atomic_write_json(cache, dict(verdict="passed", cases=10, cases_run=5, counterexamples=0))
    assert v.main_validate(args + ["--resume"]) == 0
    assert len(c.read_jsonl(r / "portfolios.jsonl")) == 120
    assert c.read_jsonl(r / "candidates.jsonl")[0]["folds"] == list(range(5))
    assert v.main_freeze(args) == 0
    files = [lock, r / "validation.parquet", r / "portfolios.jsonl", r / "candidates.jsonl"]
    before = [c.sha256_file(f) for f in files]
    assert v.main_validate(args + ["--resume"]) == v.main_freeze(args) == 0
    assert before == [c.sha256_file(f) for f in files]
    cache.write_bytes(cache.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="hash mismatch"):
        v.main_freeze(args)
    assert c.sha256_file(lock) == before[0]
