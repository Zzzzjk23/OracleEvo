"""Phase 3.0 unit tests plus CLI/Parquet checks in the replay image."""
import os
from types import SimpleNamespace

import pytest

from phase3 import common, replay

BASE = common.REPO_ROOT / "builds/_mutprobe/base_sqlite3"
needs_cli = pytest.mark.skipif(not BASE.is_file() or os.name != "posix",
                               reason="requires Linux base_sqlite3")


@pytest.mark.parametrize("a,b,state", [(None, (), "ref_unknown"), ((), ("1",), "mismatch"),
                                      ((), (), "holds")])
def test_ref_state(a, b, state):
    assert replay.ref_state(a, b) == replay.ref_state(b, a) == state


@pytest.mark.parametrize("a,b,result,kind", [
    (None, (), "MUT_UNKNOWN", None),
    (None, None, "MUT_UNKNOWN", None),
    ((), ("4",), "Hit", "one_side"),
    (("4",), ("5",), "Hit", "both_differ"),
    ((), (), "F1", None),
    (("4",), ("4",), "F2", None),
])
def test_outcome(a, b, result, kind):
    assert replay.outcome((), a, b) == replay.outcome((), b, a) == (result, kind)


def test_multisets():
    samples = [(), ("NULL",), ("''",), ("''", "''"), None]
    assert len(set(map(replay.result_hash, samples))) == len(samples)
    assert replay.result_hash(None) is None


def test_plan():
    # The archived record list also works on hosts without the SQLite environment.
    records = replay.read_json(common.REPO_ROOT / "phase2/results/card_mutants/scores.json")["mutants"]
    plan = replay.make_plan(records, common.load_manifest())
    assert plan["counts"] == dict(H=4785, R=4524, overlap=639, union=8670)
    jobs = [(db, job) for db, rows in plan["jobs"].items() for job in rows]
    assert len(jobs) == len({(db, j["mutant_id"]) for db, j in jobs}) == 8670
    assert sum(j["in_h"] and j["in_r"] for _, j in jobs) == 639


def test_owners():
    a, b = common.BASELINES[:2]
    pair = ("a", "b")
    assert replay.canonical(*pair) == (pair, 0)
    assert replay.canonical(*pair[::-1]) == (pair, 1)
    assert common.pair_id("db", *pair) == common.pair_id("db", *pair[::-1])
    pairs = {"untracked": [("x", "y"), pair], a: [pair, pair[::-1]], b: [pair[::-1], ("a", "c")]}
    base = dict(a=(), b=(), c=None, x=(), y=())
    owners, need, tracked, counts = replay.ownership(pairs, base, {a, b})
    assert need == ["x", "y", "a", "b"]
    assert tracked == {pair: [a, b], ("a", "c"): [b]}
    assert counts[pair] == 3
    assert ("a", "c") not in owners
    compat = replay.Compatibility("db")
    got = {t: ("ok", (t,)) for t in need}
    job = dict(mutant_id="m", in_h=True, in_r=True)
    rows = list(replay.event_rows(job, True, owners, {pair: 0}, base, got, dict.fromkeys(need, (1,)), compat))
    assert len(rows) == 1
    assert rows[0][:4] == ("m", 0, True, True)
    assert rows[0][-5:] == ("Hit", "both_differ", True, "S", True)
    assert compat.killed_by == {(a, "m"), (b, "m"), ("untracked", "m")}
    assert compat.uniq["m", "S"]["n"] == 2
    assert compat.base[a, "m", "S"]["n"] == compat.base[b, "m", "S"]["n"] == 1


@pytest.mark.parametrize("left,right,tier", [
    ((0, 0), (0, 0), "N"), ((1, 0), (1, 0), "S"), ((2, 0), (1, 0), "C"),
    ((0, 0), (1, 0), "P"), ((1, 0), None, None),
])
def test_trace(left, right, tier):
    vectors = {"a": left, "b": right}
    for p in (("a", "b"), ("b", "a")):
        c = replay.Compatibility("db")
        job = dict(mutant_id="m", in_h=False, in_r=True)
        row, = replay.event_rows(job, False, {p: {"o"}}, {p: 0}, dict.fromkeys(p, ()),
                                 dict.fromkeys(p, ("ok", ())), vectors, c)
        assert row[-5:] == ("F1", None, tier is not None, tier, False)
        assert not c.uniq and not c.flags


def test_local_vectors():
    fwd = {"a": {1: 3}, "b": {}, "c": {}, "d": {3: 1}}
    bwd = {"a": {}, "b": {}, "d": {}}
    assert replay.stable_vectors([1, 2], list("abcd"), fwd, bwd) == {
        "a": None, "b": (0, 0), "c": None, "d": (0, 0)}
    assert replay.sparse(fwd, "b") == ""
    assert replay.sparse(bwd, "c") is None


def test_attempts():
    pytest.importorskip("sqlglot")
    from phase2 import oracle, query_pool

    q = query_pool.Query("original", "a", "t", None)
    o = oracle.Oracle("o", (("SELECT {p}", "SELECT 1"), ("bad", "SELECT 2"),
                            ("SELECT 2", "SELECT 1"), ("SELECT 1", "SELECT 2")))
    rows = list(replay.attempts("db", [q], [("o", o)], {("SELECT 1", "SELECT 2"): 7}))
    assert [r[3:] for r in rows] == [
        (0, False, False, "missing_slot", None, None), (1, True, False, "invalid_sql", None, None),
        (2, True, True, "ok", 7, 1), (3, True, True, "ok", 7, 0)]


@needs_cli
def test_equivalent():
    from phase2 import rescore

    setup = ["CREATE TABLE t(a)", "INSERT INTO t VALUES (2),(1),(1)"]
    queries = ["SELECT a FROM t", "SELECT bad FROM t", "SELECT NULL", "SELECT ''", "SELECT a FROM t WHERE 0"]
    got = replay.run_queries_ex(str(BASE), setup, queries)
    assert {q: r if s == "ok" else None for q, (s, r) in got.items()} == rescore.run_queries(
        str(BASE), setup, queries)
    assert list(got.values()) == [("ok", ("1", "1", "2")), ("sql_error", None), ("ok", ("NULL",)),
                                  ("ok", ("''",)), ("ok", ())]


@needs_cli
def test_setup():
    setup = ["PRAGMA foreign_keys=ON", "CREATE TEMP TABLE t(a,b)", "INSERT INTO t VALUES (1,'a')"]
    first, schema, errors = replay.setup_check(str(BASE), setup)
    assert first is not None and not errors and schema["sqlite_temp_master"][0][1] == "t"
    second, _, _ = replay.setup_check(str(BASE), setup + ["INSERT INTO t VALUES (1,'a')"])
    assert second is not None and first != second


def test_bisection(monkeypatch):
    pytest.importorskip("sqlglot")
    from phase2 import rescore

    calls = []

    def fake(binary, block, timeout):
        calls.append((block, timeout))
        rc = -11 if "crash" in block else None if "unknown" in block else 0
        return SimpleNamespace(timed_out="timeout" in block, returncode=rc, errors=[""], per_statement=[""])

    monkeypatch.setattr(replay, "run_sql", fake)
    monkeypatch.setattr(rescore, "run_sql", fake)
    queries = ["ok", "timeout", "crash", "unknown"]
    got = replay.run_queries_ex("bin", [], queries)
    assert [s for s, _ in got.values()] == ["ok", "timeout", "crash", "UNKNOWN_EXEC"]
    extended = calls.copy()
    calls.clear()
    assert rescore.run_queries("bin", [], queries) == {t: rows for t, (_, rows) in got.items()}
    assert calls == extended


def test_compare():
    old = dict(base=[["a", "m", "N", 2, 1, 0]], killed_by=[["p", "m"], ["untracked", "m"]])
    new = dict(base=[["a", "m", "P", 1, 1, 1]], killed_by=[["p", "other"]])
    assert list(replay.compare(old, new, {"p"})) == [
        ("a", "m", "N", 2, 1, 0, 0, 0, 0), ("a", "m", "P", 0, 0, 0, 1, 1, 1),
        ("p", "m", "killed_by", None, None, 1, None, None, 0)]


def test_resume(tmp_path):
    folder = tmp_path / "db"
    fp = replay.fingerprint("db", ["m"], {"base": "x"})
    assert replay.prepare(folder, fp, False, None) is None
    (tmp_path / "db.tmp/compat.json").write_text("{}")
    entry = replay.publish(folder, dict(rows={}, seconds=0), fp)
    assert replay.prepare(folder, fp, False, entry) == entry
    changed = replay.fingerprint("db", ["m"], {"base": "y"})
    with pytest.raises(ValueError, match="--fresh db"):
        replay.prepare(folder, changed, False, entry)
    (folder / "compat.json").write_text("broken")
    with pytest.raises(ValueError, match="checksum"):
        replay.prepare(folder, fp, False, entry)


def test_interrupt(tmp_path):
    duckdb = pytest.importorskip("duckdb")
    folder = tmp_path / "db"
    tmp = folder.with_suffix(".tmp")
    data = [(m, 0, True, True, "ok", "h", "ok", "h", "F1", None, True, "S", False)
            for m in ("m", "n")]

    def build(rows):
        assert replay.prepare(folder, "fp", True, None) is None
        assert not list(tmp.iterdir())
        with duckdb.connect() as con:
            for name, fields in replay.SCHEMA.items():
                con.execute(f"CREATE TABLE {name} ({fields})")
            for row in rows:
                replay.append_rows(con, "events", [row])
            counts = {name: 2 if name == "events" else 0 for name in replay.SCHEMA}
            replay.export_tables(con, tmp, counts)
            replay.publish(folder, dict(rows=counts, seconds=0), "fp")
            result = con.execute("SELECT * FROM read_parquet(?) ORDER BY ALL",
                                 [str(folder / "events.parquet")]).fetchall()
            assert result == data
            return common.digest(result)

    expected = build(data)
    tmp.mkdir()
    (tmp / "events.parquet").write_bytes(b"interrupted")
    assert build(data[::-1]) == expected


def test_shared_execution_and_historical_order(monkeypatch):
    """Untracked SQL must still affect the historical base and mutant batches."""
    duckdb = pytest.importorskip("duckdb")
    pytest.importorskip("sqlglot")
    from phase2 import oracle, query_pool, rescore

    a, b, c, d, e, f = [f"SELECT {i}" for i in range(6)]
    x, y = common.BASELINES[:2]
    oracles = [("other", oracle.Oracle("o", ((d, c), (b, a)))),
               (x, oracle.Oracle("x", ((a, b), (a, e), (a, f)))),
               (y, oracle.Oracle("y", ((b, a),)))]
    pool = [query_pool.Query("original", "*", "t", None),
            query_pool.Query("random", "x", "t", "x>0")]
    monkeypatch.setattr(query_pool, "build_pool", lambda *args: pool)
    monkeypatch.setattr(rescore, "relations_of", lambda *args: {})
    monkeypatch.setattr(replay.dv, "setup_slots", lambda setup: {7})
    monkeypatch.setattr(replay, "setup_check", lambda *args: ((), {}, []))
    batches = []

    def queries(binary, setup, texts):
        batches.append((binary, texts))
        got = dict.fromkeys(texts, ("ok", ()))
        if binary == "base":
            got[e] = "ok", ("e",)
            got[f] = "sql_error", None
        else:
            got[b] = "ok", ("b",)
        return got

    def coverage(texts, setup, on_base):
        batches.append(("coverage", texts))
        return dict.fromkeys(texts, {}), {}

    monkeypatch.setattr(replay, "run_queries_ex", queries)
    monkeypatch.setattr(replay.dv, "coverage", coverage)
    jobs = [dict(mutant_id=m, binary=m, slots=[7], in_h=m == "both", in_r=True)
            for m in ("both", "random")]
    with duckdb.connect() as con:
        for name, fields in replay.SCHEMA.items():
            con.execute(f"CREATE TABLE {name} ({fields})")
        meta, summary = replay.collect(con, "db", jobs, {"query": "SELECT * FROM t", "setup": []},
                                       oracles, {x, y}, "base")
        assert batches == [("base", [d, c, b, a, e, f]), ("coverage", [c, d, a, b]),
                           ("coverage", [b, a, d, c]), ("both", [c, d, a, b]), ("random", [c, d, a, b])]
        assert meta["rows"] == dict(queries=2, attempts=8, texts=4, pairs=3, events=2, mutants=2)
        assert con.execute("SELECT ref_state FROM pairs ORDER BY pair_key").fetchall() == [
            ("holds",), ("mismatch",), ("ref_unknown",)]
        assert con.execute("SELECT count(*) FROM attempts WHERE pair_key=0").fetchone() == (4,)
        assert con.execute("SELECT mutant_id, outcome FROM events ORDER BY 1").fetchall() == [
            ("both", "Hit"), ("random", "Hit")]
        assert summary["uniq"] == [["both", "N", 2, 2, 1]]
        assert summary["base"] == [[key, "both", "N", 1, 1, 1] for key in (x, y)]

