"""Replay-shaped Parquet fixtures, without SQLite execution."""
import csv
import json

import duckdb
import pytest

from phase3 import common, replay, tables

DB = "mini"
BASE = common.BASELINES
PANEL = "candidate"


def make_shard(root, flip=False, in_h=True, failed_pair=None):
    folder = root / "shards" / DB
    folder.mkdir(parents=True)
    meta = dict(sqlite_master=[["table", "t", "t", "CREATE TABLE t(a)"]],
                sqlite_temp_master=[], setup_status="UNSTABLE_SETUP")
    common.atomic_write_json(folder / "db_meta.json", meta)
    (root / "shards" / "unfinished.tmp").mkdir()
    common.atomic_write_json(root / "results/shards_index.json", {DB: {}})
    rows = {name: [] for name in replay.SCHEMA}
    rows["queries"] = [(DB, i, f"query{i}", "original", "*", "t", p, "") for i, p in enumerate((None, "a=1"))]
    # q0 covers the entire funnel. q1 has a complete baseline intersection.
    # Repeated subtemplates reverse orientation without adding an owner.
    for q, expansions in enumerate((
        [[], [None], [0], [1], [2], [3, 4, 3], [3]],
        [[3], [4], [5], [6], [3], [3], [3]],
    )):
        for key, keys in zip((*BASE, PANEL), expansions, strict=True):
            for sub in range(3):
                pair = keys[sub] if sub < len(keys) else None
                ok = pair is not None
                slot = sub < len(keys)
                reason = "ok" if ok else "invalid_sql" if slot else "missing_slot"
                orientation = (q ^ (sub == 2)) if ok else None
                rows["attempts"].append((DB, q, key, sub, slot, ok, reason, pair, orientation))

    # Pairs 3..6 have empty, identical, one-sided and unstable global counts.
    vectors = [("", "")] * 4 + [("1:2", "1:2"), ("", "7:3"), ("1:2", "1:1")]
    for k, (left, right) in enumerate(vectors):
        for t, value in enumerate((left, right)):
            reverse = "1:3" if k == 6 and t else value
            rows["texts"].append((2*k+t, "x", "ok", "", 0, True, value, reverse))
        ref = {0: "ref_unknown", 1: "mismatch", failed_pair: "mismatch"}.get(k, "holds")
        rows["pairs"].append((k, f"p{k}", 2*k, 2*k+1, ref, [], 0, ref == "holds"))
    for mid, flag in (("m", False), ("m2", True)):
        rows["mutants"].append((mid, in_h, True, flag, flag, True, 0, 0, 0.0))
        outcomes = ["MUT_UNKNOWN", "F1", "Hit", "Hit", "F2"]
        for k, (outcome, tier) in enumerate(zip(outcomes, ("C", "N", "S", "P", None)), 2):
            if k == failed_pair:
                continue
            if flip and outcome != "MUT_UNKNOWN":
                outcome = "Hit" if outcome != "Hit" else "F1"
            kind = "one_side" if outcome == "Hit" else None
            rows["events"].append((mid, k, in_h, True, "ok", "", "ok", "", outcome,
                                   kind, tier is not None, tier, flag))
    with duckdb.connect() as con:
        for name, schema in replay.SCHEMA.items():
            con.execute(f"create table {name} ({schema})")
            replay.append_rows(con, name, rows[name])
            con.execute(f"copy {name} to '{folder / (name + '.parquet')}' (format parquet)")


@pytest.fixture
def mini(tmp_path, monkeypatch):
    assignments = dict(db_fold={DB: 2}, function_fold={"fn": 1}, panel={"arm": [PANEL]})
    monkeypatch.setattr(common, "load_manifest", lambda: dict(assignments=assignments))
    monkeypatch.setattr(tables, "mutant_rows", lambda folds: [
        (mid, "mech", "fn", folds["fn"], True, 1, "other", False) for mid in ("m", "m2")])
    monkeypatch.setattr(tables, "oracle_rows", lambda panel: [
        (k, "baseline" if k in BASE else "arm", [("a", "b")] * 3) for k in (*BASE, PANEL)])

    def run(name="base", **kwargs):
        root = tmp_path / name
        make_shard(root, **kwargs)
        paths = dict(tables=root / "tables", results=root / "results")
        info = tables.build(shards=root / "shards", **paths)
        assert info["databases"] == [DB]
        assert info["rows"]["opp"] == 2 * 2 * 7
        return root

    return run


@pytest.fixture
def sample(mini):
    root = mini()
    with duckdb.connect() as con:
        for table in ("opp", "units", "queries"):
            con.execute(f"create view {table} as from '{root / 'tables' / (table + '.parquet')}'")
        yield con, root


def test_selection_before_results(sample, mini):
    con, _ = sample
    flipped = mini("flipped", flip=True)
    con.execute(f"create view flipped as from '{flipped / 'tables/opp.parquet'}'")
    assert con.execute("""
        select count(*) from opp o join flipped f using(mutant_id,db_id,q_idx,oracle)
        where o.chosen_pair_key is distinct from f.chosen_pair_key
           or o.chosen_orientation is distinct from f.chosen_orientation
           or (o.status='defined' and o.y=f.y)
    """).fetchone() == (0,)
    key = BASE[-1]
    chosen = min((3, 4), key=lambda i: common.digest(common.SEED, "one", DB, "query0", key, f"p{i}"))
    assert con.execute("""
        select distinct chosen_pair_key,chosen_orientation,n_sub_ok,n_pairs,expandable,n_valid_pairs,y_any,y
        from opp where q_idx=0 and oracle=?
    """, [key]).fetchall() == [(chosen, 0, 3, 2, True, 2, True, chosen == 4)]

    failed = mini("failed", failed_pair=chosen)
    con.execute(f"create view failed as from '{failed / 'tables/opp.parquet'}'")
    assert con.execute("""
        select distinct chosen_pair_key,status,y,n_valid_pairs,y_any
        from failed where q_idx=0 and oracle=?
    """, [key]).fetchall() == [(chosen, "ref_mismatch", None, 1, chosen == 3)]


def test_funnel_and_nulls(sample):
    con, root = sample
    assert con.execute("""
        select status from opp where q_idx=0 and mutant_id='m' and "group"='baseline' order by oracle
    """).fetchall() == [(s,) for s in ("no_slot", "not_expanded", "ref_unknown", "ref_mismatch",
                                       "mut_unknown", "defined")]
    assert con.execute("select count(*) from opp where (status='defined')<>(y is not null)").fetchone() == (0,)
    with (root / "results/funnel.csv").open() as f:
        rows = list(csv.DictReader(f))
    for row in rows:
        assert int(row["n_defined"]) == sum(int(row[k]) for k in ("F1", "F2", "Hit"))
        assert int(row["attempts"]) == sum(int(row[k]) for k in (
            "no_slot", "not_expanded", "ref_unknown", "ref_mismatch", "mut_unknown", "n_defined"))
    counts = {(r["granularity"], r["cohort"], r["setup_flag"]): r for r in rows}
    h = counts["opp", "H", "false"]
    assert [int(h[k]) for k in ("attempts", "n_defined", "trace_unreliable", "unstable_setup_dbs",
                                "unstable_mutant_dbs")] == [12, 7, 1, 1, 1]
    assert counts["units", "P", "all"]["attempts"] == "2"
    assert counts["opp", "R", "true"]["unstable_mutant_dbs"] == "0"


def test_owners_and_weights(sample):
    con, _ = sample
    assert con.execute("""
        select mutant_id,db_id,pair_key,oracle from units group by all
        having abs(sum(attr_w)-1)>1e-12 or count(distinct q_idx)<>count(*)
    """).fetchall() == []
    assert con.execute("""
        select q_idx,orientation,attr_w from units where mutant_id='m' and pair_key=3 and oracle=?
        order by q_idx
    """, [BASE[-1]]).fetchall() == [(0, 0, .5), (1, 1, .5)]
    assert con.execute("select count(distinct oracle) from units where pair_key=3").fetchone() == (4,)
    assert con.execute("select min(pair_key),countif(outcome='MUT_UNKNOWN') from units").fetchone() == (2, 2)


def test_blind_and_tiers(sample):
    con, _ = sample
    assert con.execute("""
        select distinct pair_key,blind_ok,blind_jaccard,blind_l1,blind_one_side,blind_empty,r,a
        from units where pair_key>=3 order by pair_key
    """).fetchall() == [
        (3, True, 0., 0., 0., True, False, False),
        (4, True, 0., 0., 0., False, True, False),
        (5, True, 1., .75, 1 / 356, False, True, True),
        (6, False, None, None, None, None, None, None),
    ]
    assert tables.blind({"1": 3, "2": 1}, {"1": 1}, total=4) == (True, .5, .5, .25, False)
    assert tables.recorded_slots() == 356
    assert tables.stable_counts(None, None) is None
    assert con.execute("select distinct r,a from units where tier='C'").fetchall() == [(True, True)]


def test_support(sample):
    con, root = sample
    assert con.execute("select db_fold,db_tables,pred from queries order by q_idx").fetchall() == [
        (2, "1", "none"), (2, "1", "simple")]
    report = tables.support(tables=root / "tables", results=root / "results")
    assert report == json.loads((root / "results/support.json").read_text())
    assert report["trigger_q"]
    # F2 is trace-unknown. It counts for 3.4.
    assert {k: v["count"] for k, v in report["checks"].items()} == {
        "3.2_functions": 1, "3.2_databases": 1, "3.3_hit_functions": 1, "3.4_f2_functions": 1}
    assert report["diagnostics"]["no_slot"]["rate"] == 1/12
    assert report["diagnostics"]["no_predicate"]["rate"] == .5


def test_empty_denominator(mini):
    root = mini(in_h=False)
    report = tables.support(tables=root / "tables", results=root / "results")
    assert all(v["rate"] == "NA" and v["reason"] for v in report["diagnostics"].values())
    assert all(v["count"] == 0 for v in report["checks"].values())


@pytest.mark.parametrize("n_slots,continuation", [(0, False), (1, True)])
def test_support_exclusions(mini, monkeypatch, n_slots, continuation):
    monkeypatch.setattr(tables, "mutant_rows", lambda folds: [
        (mid, "mech", "fn", folds["fn"], True, n_slots, "other", continuation)
        for mid in ("m", "m2")])
    root = mini()
    checks = tables.support(tables=root / "tables", results=root / "results")["checks"]
    assert checks["3.2_functions"]["count"] == 1
    assert checks["3.3_hit_functions"]["count"] == checks["3.4_f2_functions"]["count"] == 0


def test_real_shards(tmp_path):
    dbs = ["sqlite-0001", "sqlite-0030", "sqlite-0061", "sqlite-0076", "sqlite-0134"]
    if not all((tables.SHARDS / db / "db_meta.json").exists() for db in dbs):
        pytest.skip("Five completed replay shards are not available")
    paths = dict(tables=tmp_path / "tables", results=tmp_path / "results")
    common.atomic_write_json(paths["results"] / "shards_index.json", dict.fromkeys(dbs))
    info = tables.build(only_db=dbs, **paths)
    assert info["databases"] == dbs
    assert info["rows"]["oracles"] == 38
    assert all(info["rows"].values())
    report = tables.support(**paths)
    assert report["trigger_q"] and report["checks"]["3.2_databases"]["count"] <= len(dbs)
