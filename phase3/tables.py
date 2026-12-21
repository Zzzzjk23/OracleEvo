"""Build Phase 3.2–3.4 analysis tables from completed replay shards only.

Each shard is processed independently. Only small dimensions and sparse coverage
vectors enter Python. DuckDB streams the Parquet parts into single output files.
"""
from __future__ import annotations

import argparse
import functools
import json
import sys
import tempfile
import time
from pathlib import Path

import duckdb

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from phase3 import common, features

SHARDS = common.BUILD / "shards"
TABLES = common.BUILD / "tables"
RESULTS = common.RESULTS


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def mutant_rows(folds):
    from phase2 import card_mutant_score, divergence, mutant_probe

    sites = read_json(divergence.SITES_JSON)["mutants"]
    lines = (mutant_probe.WORK / "sqlite3.c").read_bytes().decode("utf-8", "surrogateescape").split("\n")
    labels = card_mutant_score.current_labels()
    for m in divergence.load_mutant_records():
        mid, fn = m["id"], m["function"]
        cls = divergence.mutation_class(m["source"], m["op"], lines[m["line"] - 1])
        yield (mid, m["source"], fn, folds[fn], not labels[mid], len(sites[mid]["slots"]),
               cls, cls == "机械：续行上的 &&/||")


def oracle_rows(panel):
    from phase2 import oracle, rescore

    scores = read_json(common.REPO_ROOT / "phase2/results/card_mutants/scores.json")
    candidates = {c["key"]: c for c in scores["candidates"]}
    base = {common.BASELINE_PREFIX + o.name: o.pairs
            for o in oracle.load_oracles() + oracle.load_oracles(rescore.NOWHERE)}
    for key in common.BASELINES:
        yield key, "baseline", base[key]
    for condition, keys in panel.items():
        for key in keys:
            c = candidates[key]
            if c["condition"] != condition or c["hardcoded_own"]:
                raise ValueError(f"Invalid panel member {key}")
            yield key, condition, c["pairs"]


def insert_rows(con, table, rows):
    columns = list(zip(*rows, strict=True))
    if columns:
        types = [r[1] for r in con.execute(f"describe {table}").fetchall()]
        expr = ", ".join(f"unnest(?::{typ}[])" for typ in types)
        con.execute(f"insert into {table} select {expr}", columns)


def dimensions(con, assignments):
    con.execute("""
        create table mutants(mutant_id varchar primary key, source varchar, function varchar,
            fn_fold integer, gap boolean, n_slots integer, mutation_class varchar, cont_logic boolean);
        create table oracles(oracle varchar primary key, "group" varchar, template_id varchar,
            tie varchar, n_sub integer);
        create table queries(db_id varchar, q_idx integer, q_id varchar, source varchar,
            cols varchar, from_ varchar, p varchar, db_fold integer, parse_ok boolean,
            from_struct varchar, pred varchar, g varchar, projection varchar, null_check boolean,
            "collate" boolean, "cast" boolean, "in" boolean, "between" boolean, "like" boolean,
            subquery boolean, n_tables varchar, ast_bin varchar, db_tables varchar, db_index boolean,
            db_view boolean, db_collation boolean)
    """)
    insert_rows(con, "mutants", mutant_rows(assignments["function_fold"]))
    rows = []
    for key, group, pairs in oracle_rows(assignments["panel"]):
        tpl = common.template(pairs)
        rows.append((key, group, tpl, common.tie_key(tpl), len(pairs)))
    insert_rows(con, "oracles", rows)


def add_queries(con, folder, meta, fold):
    main = meta.get("sqlite_master")
    master = None if main is None else main + (meta.get("sqlite_temp_master") or [])
    db_features = features.db_features(master)
    # Missing catalog flags are SQL NULL, distinct from a known absent feature.
    if master is None:
        db_features.update(db_index=None, db_view=None, db_collation=None)
    q = con.execute("select db_id,q_idx,q_id,source,cols,from_,p from read_parquet(?)",
                    [str(folder / "queries.parquet")])
    records = []
    for db, idx, qid, source, cols, from_, p in q.fetchall():
        if db != folder.name:
            raise ValueError(f"Unexpected database {db} in {folder}")
        records.append(dict(db_id=db, q_idx=idx, q_id=qid, cols=cols, from_=from_, p=p,
                            db_fold=fold, **features.query_features(source, cols, from_, p), **db_features))
    names = [r[0] for r in con.execute("describe queries").fetchall()]
    insert_rows(con, "queries", ([r[k] for k in names] for r in records))


def stable_counts(fwd, bwd):
    """Replay sorts integer slot IDs. Empty strings are observed empty vectors."""
    if fwd is None or fwd != bwd:
        return None
    counts = {}
    for item in fwd.split(",") if fwd else ():
        slot, value = item.split(":")
        count = int(value)
        if count:
            counts[slot] = count
    return counts


@functools.lru_cache(maxsize=1)
def recorded_slots() -> int:
    """Size of the fixed, archived slot list (builds/_divcov/sites.json), the same for every row."""
    return len(json.loads((common.REPO_ROOT / "builds" / "_divcov" / "sites.json").read_text(encoding="utf-8"))["slots"])


def blind(left, right, total=None):
    """(blind_ok, jaccard, l1, one_side, empty). Jaccard distance = |L xor R| / |L or R| (0 when both empty);
    one_side = slots nonzero on exactly one side / all recorded slots (fixed list, design 3.3B), so it is not
    a rescaled copy of the Jaccard distance."""
    if left is None or right is None:
        return False, None, None, None, None
    total = recorded_slots() if total is None else total
    union = left.keys() | right.keys()
    n = len(union)
    only = len(left.keys() ^ right.keys())
    jaccard = only / n if n else 0.0
    distance = sum(abs(left.get(k, 0) - right.get(k, 0)) for k in union)
    return True, jaccard, distance / (1 + sum(left.values()) + sum(right.values())), only / total, not n


def add_blind(con, folder):
    vectors = {k: stable_counts(f, b) for k, f, b in con.execute(
        "select text_key,cov_fwd,cov_bwd from read_parquet(?)",
        [str(folder / "texts.parquet")]).fetchall()}
    con.execute("""create or replace temp table coverage(pair_key integer, blind_ok boolean,
        blind_jaccard double, blind_l1 double, blind_one_side double, blind_empty boolean)""")
    pairs = con.execute("select pair_key,lhs_text_key,rhs_text_key from pairs where ref_state='holds'")
    insert_rows(con, "coverage", ((k, *blind(vectors[l], vectors[r])) for k, l, r in pairs.fetchall()))


def one_hash(db: str, q_id: str, oracle: str, pair_id: str) -> str:
    return common.digest(common.SEED, "one", db, q_id, oracle, pair_id)


def preselect(con, folder):
    """Materialize ID-only choices before opening event or reference result columns."""
    con.execute("""
        create or replace temp table choices as
        with unique_pairs as (
            select db_id,q_idx,oracle,pair_key,
                   arg_min(orientation,sub_idx) orientation,
                   countif(instantiated)::integer n_ok, bool_or(slot_ok) has_slot
            from read_parquet(?) join oracles using(oracle)
            group by db_id,q_idx,oracle,pair_key
        ), ranked as (
            select u.*, q_id, db_fold, g, "group",
                   sum(n_ok) over w as n_sub_ok,
                   count(pair_key) over w as n_pairs,
                   bool_or(has_slot) over w as any_slot,
                   row_number() over (partition by db_id,q_idx,oracle
                       order by one_hash(db_id,q_id,oracle,pair_id) nulls last) as rank_one,
                   count(*) over owner as n_q, min(q_idx) over owner as first_q
            from unique_pairs u join queries using(db_id,q_idx) join oracles using(oracle)
            left join (select pair_key,pair_id from read_parquet(?)) using(pair_key)
            window w as (partition by db_id,q_idx,oracle),
                   owner as (partition by db_id,oracle,pair_key)
        )
        select * from ranked where pair_key is not null or n_pairs=0
    """, [str(folder / "attempts.parquet"), str(folder / "pairs.parquet")])
    expected = con.execute("""select count(*) from queries cross join oracles where db_id=?""",
                           [folder.name]).fetchone()[0]
    actual = con.execute("select count(*) from choices where rank_one=1").fetchone()[0]
    if actual != expected:
        raise ValueError(f"{folder.name}: {actual} choices, expected {expected}")


def expand(con, folder):
    for table in ("mutants", "pairs", "events"):
        name = "jobs" if table == "mutants" else table
        path = sql_path(folder / f"{table}.parquet")
        con.execute(f"create or replace temp view {name} as select * from read_parquet('{path}')")
    add_blind(con, folder)
    con.execute("""
        create or replace temp table expanded as
        select j.mutant_id, c.db_id, c.q_idx, c.oracle, c."group", c.pair_key, c.orientation,
               c.rank_one=1 as chosen, c.n_sub_ok::integer n_sub_ok, c.n_pairs::integer n_pairs,
               c.n_q, c.first_q, c.g, c.db_fold, j.in_h, j.in_r, j.setup_flag, j.setup_stable_mut,
               p.ref_state, e.outcome, e.hit_kind, e.trace_ok, e.tier,
               case when not c.any_slot then 'no_slot'
                    when c.n_pairs=0 then 'not_expanded'
                    when p.ref_state='ref_unknown' then 'ref_unknown'
                    when p.ref_state='mismatch' then 'ref_mismatch'
                    when e.outcome='MUT_UNKNOWN' then 'mut_unknown'
                    when e.outcome in ('F1','F2','Hit') then 'defined'
                    else error('Incomplete pair or event in ' || c.db_id)
               end as status
        from jobs j cross join choices c
        left join pairs p on p.pair_key=c.pair_key
        left join events e on p.ref_state='holds' and e.pair_key=c.pair_key and e.mutant_id=j.mutant_id
    """)
    if con.execute("select count(*) from jobs anti join mutants using(mutant_id)").fetchone()[0]:
        raise ValueError(f"{folder.name}: missing mutant metadata")


OPP = """
    with totals as (
        select mutant_id,q_idx,oracle, countif(status='defined')::integer n_valid_pairs,
               bool_or(outcome='Hit') filter(status='defined') y_any
        from expanded group by mutant_id,q_idx,oracle
    )
    select mutant_id, db_id, q_idx, oracle, "group", n_sub_ok, n_pairs, n_pairs>0 expandable,
           pair_key chosen_pair_key, orientation chosen_orientation, ref_state, outcome,
           hit_kind, trace_ok, tier, status, case when status='defined' then outcome='Hit' end y,
           n_valid_pairs, y_any, in_h, in_r, setup_flag, function, fn_fold, db_fold, g
    from expanded join totals using(mutant_id,q_idx,oracle) join mutants using(mutant_id)
    where chosen
"""

UNITS = """
    select mutant_id, db_id, pair_key, oracle, "group", q_idx, orientation, 1.0/n_q attr_w,
           outcome, hit_kind, trace_ok, tier, tier<>'N' as r, tier in ('C','P') as a,
           setup_flag, in_h, in_r, function, fn_fold, db_fold, cont_logic, source,
           blind_ok, blind_jaccard, blind_l1, blind_one_side, blind_empty
    from expanded join mutants using(mutant_id) join coverage using(pair_key)
    where ref_state='holds'
"""

# A pair contributes once per owner (equivalently sum of attr_w), including
# reference failures. Attempts producing no pair still count once per q,o.
FUNNEL = """
    with members as (
        select granularity, cohort, setup_flag, mutant_id, setup_stable_mut, status, outcome, trace_ok
        from expanded
        cross join (values ('opp'),('units')) t(granularity)
        cross join (values ('H'),('R'),('P')) c(cohort)
        where ((granularity='opp' and chosen) or
               (granularity='units' and (pair_key is null or q_idx=first_q)))
          and ((cohort='H' and in_h and "group"='baseline') or
               (cohort='R' and in_r and "group"='baseline') or
               (cohort='P' and in_h and "group"<>'baseline'))
    )
    select granularity, cohort, coalesce(setup_flag::varchar,'all') setup_flag,
           count(*) attempts, countif(status='no_slot') no_slot,
           countif(status='not_expanded') not_expanded, countif(status='ref_unknown') ref_unknown,
           countif(status='ref_mismatch') ref_mismatch, countif(status='mut_unknown') mut_unknown,
           countif(outcome='F1') F1, countif(outcome='F2') F2, countif(outcome='Hit') Hit,
           countif(status='defined') n_defined, countif(not trace_ok) trace_unreliable,
           ?::integer unstable_setup_dbs,
           count(distinct mutant_id) filter(not setup_stable_mut) unstable_mutant_dbs
    from members group by granularity,cohort,rollup(setup_flag)
"""


def sql_path(path):
    return str(path).replace("'", "''")


def parquet(con, query, dest):
    return con.execute(f"copy ({query}) to '{sql_path(dest)}' (format parquet, compression zstd)").fetchone()[0]


def finish_funnel(con, results, stage):
    columns = [r[0] for r in con.execute("describe funnel").fetchall()][3:]
    sums = ", ".join(f"coalesce(sum({k}),0)::bigint as {k}" for k in columns)
    con.execute(f"""
        create temp table report as
        select granularity,cohort,setup_flag,{sums}
        from (values ('opp'),('units')) g(granularity)
        cross join (values ('H'),('R'),('P')) c(cohort)
        cross join (values ('true'),('false'),('all')) s(setup_flag)
        left join funnel using(granularity,cohort,setup_flag)
        group by all order by granularity,cohort,setup_flag
    """)
    if con.execute("""select count(*) from report where n_defined<>F1+F2+Hit or
        attempts<>no_slot+not_expanded+ref_unknown+ref_mismatch+mut_unknown+n_defined""").fetchone()[0]:
        raise ValueError("Funnel counts do not reconcile")
    csv = stage / "funnel.csv"
    con.execute(f"copy report to '{sql_path(csv)}' (format csv, header, null 'NA')")
    common.atomic_write_text(results / csv.name, csv.read_text(encoding="utf-8"))


def shard_list(shards, results, only_db):
    available = {p.name: p for p in shards.iterdir() if not p.name.endswith(".tmp") and p.is_dir()}
    index = results / "shards_index.json"
    indexed = set(read_json(index)) if index.exists() else set()
    selected = set(only_db) if only_db else set(available)
    if not selected or selected - available.keys():
        raise ValueError(f"No completed shards for {sorted(selected - available.keys()) or shards}")
    if selected != indexed:
        print(f"WARNING: reading {len(selected)} shards, shards_index.json lists {len(indexed)}. "
              "See tables/build_info.json for selected databases.", file=sys.stderr)
    return [available[k] for k in sorted(selected)]


def build(only_db=None, *, shards=SHARDS, tables=TABLES, results=RESULTS):
    folders = shard_list(shards, results, only_db)
    assignments = common.load_manifest()["assignments"]
    tables.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=tables) as tmp, duckdb.connect() as con:
        stage = Path(tmp)
        con.execute("set threads=4")
        con.execute(f"set temp_directory='{sql_path(stage / 'spill')}'")
        con.create_function("one_hash", one_hash)
        dimensions(con, assignments)
        for i, folder in enumerate(folders):
            meta = read_json(folder / "db_meta.json")
            add_queries(con, folder, meta, assignments["db_fold"][folder.name])
            preselect(con, folder)
            expand(con, folder)
            for name, query in (("opp", OPP), ("units", UNITS)):
                parquet(con, query, stage / f"{name}-{i:04}.parquet")
            prefix = "insert into funnel " if i else "create temp table funnel as "
            con.execute(prefix + FUNNEL, [meta["setup_status"] == "UNSTABLE_SETUP"])
            con.execute("drop table expanded")
        counts = {}
        for name in ("mutants", "oracles", "queries", "opp", "units"):
            src = name
            if name in ("opp", "units"):
                src = f"read_parquet('{sql_path(stage / (name + '-*.parquet'))}')"
            counts[name] = parquet(con, f"select * from {src}", stage / f"{name}.parquet")
        for name in counts:
            (stage / f"{name}.parquet").replace(tables / f"{name}.parquet")
        finish_funnel(con, results, stage)
        info = dict(databases=[p.name for p in folders], rows=counts, feature_version=features.FEATURE_VERSION)
        common.atomic_write_json(tables / "build_info.json", info)
        return info


def support(*, tables=TABLES, results=RESULTS):
    with duckdb.connect() as con:
        con.execute("set threads=4")
        for name in ("opp", "units", "mutants", "queries"):
            path = sql_path(tables / f"{name}.parquet")
            con.execute(f"create view {name} as select * from read_parquet('{path}')")
        # Keep one row per decision for the six-way intersection. Diagnostics
        # count missing slots per attempted oracle and missing p per input.
        con.execute("""
            create temp table decisions as
            select mutant_id,db_id,q_idx,function,countif(status='no_slot') missing_slots,
                   count(*) attempts,count(distinct oracle) filter(status='defined') n_defined
            from opp where in_h and not setup_flag and "group"='baseline'
            group by mutant_id,db_id,q_idx,function
        """)
        fn, db = con.execute("""
            select count(distinct function),count(distinct db_id) from decisions where n_defined=?
        """, [len(common.BASELINES)]).fetchone()
        hits, f2 = con.execute("""
            select count(distinct u.function) filter(outcome='Hit' and trace_ok),
                   count(distinct u.function) filter(outcome='F2')
            from units u join mutants m using(mutant_id)
            where in_h and not setup_flag and "group"='baseline' and not u.cont_logic
              and m.n_slots>0 and outcome in ('Hit','F1','F2')
        """).fetchone()
        slots, attempts = con.execute("select sum(missing_slots), sum(attempts) from decisions").fetchone()
        no_p, queries = con.execute("""
            select countif(p is null), count(*) from queries semi join decisions using(db_id,q_idx)
        """).fetchone()
    counts = {"3.2_functions": (fn, 10), "3.2_databases": (db, 20),
              "3.3_hit_functions": (hits, 10), "3.4_f2_functions": (f2, 10)}
    checks = {key: dict(count=n, threshold=t, met=n >= t) for key, (n, t) in counts.items()}

    def ratio(n, total):
        return dict(count=n or 0, total=total or 0, rate=n / total if total else "NA",
                    **({} if total else {"reason": "empty H baseline query-only sample"}))

    result = dict(checks=checks, trigger_q=not all(c["met"] for c in checks.values()),
                  diagnostics=dict(no_slot=ratio(slots, attempts), no_predicate=ratio(no_p, queries)))
    common.atomic_write_json(results / "support.json", result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("build", help="Build analysis tables and funnel.csv")
    make.add_argument("--only-db", nargs="+", action="extend", help="Use only these completed database IDs")
    commands.add_parser("support", help="Check the Q thresholds and write support.json")
    args = parser.parse_args(argv)
    start = time.monotonic()
    result = build(args.only_db) if args.command == "build" else support()
    print(json.dumps(result, ensure_ascii=False))
    print(f"{args.command} seconds={time.monotonic() - start:.3f}", end="")
    if sys.platform == "linux":
        import resource
        print(f" peak_rss_kib={resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}", end="")
    print()


if __name__ == "__main__":
    main()
