"""Phase 3.0 replay. Run in coevodb-phase0 with the repository mounted at /work.

Integer keys and indices are zero-based and local to a database shard.
Result hashes are the first 16 hex digits of SHA-256 over compact UTF-8 JSON
of sorted quote-mode rows. Decisions compare the complete tuples.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from phase2 import divergence as dv
from phase3 import common
from tools.run_sql import run_sql

SHARDS = common.BUILD / "shards"
INDEX = common.RESULTS / "shards_index.json"
SINGLE = "r3__free__sqlite3ExprCollSeq__0"
CASE_DBS = ("sqlite-0030", "sqlite-0061", "sqlite-0076")
SCHEMA = {
    "queries": """db_id VARCHAR, q_idx INTEGER, q_id VARCHAR, source VARCHAR, cols VARCHAR,
                  from_ VARCHAR, p VARCHAR, slot_hash VARCHAR""",
    "attempts": """db_id VARCHAR, q_idx INTEGER, oracle VARCHAR, sub_idx INTEGER, slot_ok BOOLEAN,
                   instantiated BOOLEAN, reason VARCHAR, pair_key INTEGER, orientation TINYINT""",
    "texts": """text_key INTEGER, sql VARCHAR, base_status VARCHAR, base_hash VARCHAR,
                base_nrows BIGINT, in_need BOOLEAN, cov_fwd VARCHAR, cov_bwd VARCHAR""",
    "pairs": """pair_key INTEGER, pair_id VARCHAR, lhs_text_key INTEGER, rhs_text_key INTEGER,
                ref_state VARCHAR, owners_tracked VARCHAR[], owners_all_count INTEGER, in_owners BOOLEAN""",
    "events": """mutant_id VARCHAR, pair_key INTEGER, in_h BOOLEAN, in_r BOOLEAN,
                 mut_lhs_status VARCHAR, mut_lhs_hash VARCHAR, mut_rhs_status VARCHAR, mut_rhs_hash VARCHAR,
                 outcome VARCHAR, hit_kind VARCHAR, trace_ok BOOLEAN, tier VARCHAR, setup_flag BOOLEAN""",
    "mutants": """mutant_id VARCHAR, in_h BOOLEAN, in_r BOOLEAN, setup_flag BOOLEAN,
                  setup_stable_mut BOOLEAN, mut_vs_ref_setup_equal BOOLEAN,
                  n_need INTEGER, n_unknown INTEGER, seconds DOUBLE""",
}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def panel(manifest):
    return {k for arm in manifest["assignments"]["panel"].values() for k in arm}


def make_plan(records, manifest):
    sites = read_json(dv.SITES_JSON)["mutants"]
    random_db = manifest["assignments"]["random_db"]
    jobs = defaultdict(list)
    counts = Counter()
    mapped = set()
    for m in records:
        mid = m["id"]
        slots = sites[mid]["slots"]
        if not slots:
            continue
        if mid in mapped:
            raise ValueError(f"duplicate mutant {mid}")
        mapped.add(mid)
        h, r = set(m["databases"]), set(random_db[mid])
        counts.update(H=len(h), R=len(r), overlap=len(h & r), union=len(h | r))
        for db in sorted(h | r):
            jobs[db].append(dict(mutant_id=mid, in_h=db in h, in_r=db in r,
                                 slots=slots, binary=m["binary"]))
    if mapped != set(random_db) or counts != dict(H=4785, R=4524, overlap=639, union=8670):
        raise ValueError(f"unexpected frozen allocation {counts}")
    return {"counts": dict(counts), "jobs": dict(sorted(jobs.items()))}


def run_queries_ex(binary, setup, queries):
    """Mirror rescore.run_queries, including its recursive timeout floor."""
    from phase2 import rescore
    from tools import canon

    out = {}

    def go(block, timeout):
        r = run_sql(binary, [*setup, *block], timeout=timeout)
        if r.timed_out or r.returncode is None or r.returncode < 0:
            if len(block) == 1:
                status = "timeout" if r.timed_out else "crash" if r.returncode is not None else "UNKNOWN_EXEC"
                out[block[0]] = status, None
                return
            half = len(block) // 2
            shorter = timeout / 2 if timeout > 4 else timeout
            go(block[:half], shorter)
            go(block[half:], shorter)
            return
        for i, q in enumerate(block, len(setup)):
            out[q] = (("sql_error", None) if r.errors[i] else
                      ("ok", tuple(sorted(canon.rows(r.per_statement[i])))))

    for start in range(0, len(queries), rescore.CHUNK):
        go(queries[start:start + rescore.CHUNK], rescore.CHUNK_TIMEOUT)
    return out


def result_hash(rows):
    if rows is None:
        return None
    data = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()[:16]


def ref_state(a, b):
    if a is None or b is None:
        return "ref_unknown"
    return "holds" if a == b else "mismatch"


def outcome(reference, a, b):
    """Only for a pair with a shared, defined reference result."""
    if a is None or b is None:
        return "MUT_UNKNOWN", None
    if a != b:
        return "Hit", "one_side" if reference in (a, b) else "both_differ"
    return ("F1" if a == reference else "F2"), None


def canonical(a, b):
    return ((a, b), 0) if a <= b else ((b, a), 1)


def ownership(pairs, on_base, tracked):
    """First occurrence in the full historical traversal determines need order."""
    all_keys = defaultdict(set)
    for key, expanded in pairs.items():
        for a, b in expanded:
            all_keys[canonical(a, b)[0]].add(key)
    owners = {p: keys for p, keys in all_keys.items()
              if ref_state(on_base[p[0]], on_base[p[1]]) == "holds"}
    need = list(dict.fromkeys(t for p in owners for t in p))
    details = {p: sorted(keys & tracked) for p, keys in all_keys.items() if keys & tracked}
    return owners, need, details, {p: len(all_keys[p]) for p in details}


def attempts(db, pool, tracked, pair_keys):
    from phase2 import oracle

    for i, q in enumerate(pool):
        slots = q.slots()
        for key, o in tracked:
            for j, (lhs, rhs) in enumerate(o.pairs):
                a, b = oracle.fill(lhs, slots), oracle.fill(rhs, slots)
                prefix = db, i, key, j
                if a is None or b is None:
                    yield *prefix, False, False, "missing_slot", None, None
                    continue
                try:
                    pair, direction = canonical(oracle.check_query(a), oracle.check_query(b))
                except oracle.InvalidOracle:
                    yield *prefix, True, False, "invalid_sql", None, None
                    continue
                yield *prefix, True, True, "ok", pair_keys[pair], direction


def setup_check(binary, setup):
    """Discover tables, then read schema and data together in two fresh connections.

    A reproducible error in setup can be part of the regression input. An
    unreadable catalog/table, however, cannot certify stability.
    """
    from tools import canon
    from phase2.query_pool import quote

    catalogs = ("sqlite_master", "sqlite_temp_master")
    schema = [f"SELECT type,name,tbl_name,sql FROM {c} ORDER BY type,name,tbl_name,sql" for c in catalogs]
    initial = run_sql(binary, [*setup, *schema])
    try:
        master = [list(csv.reader(io.StringIO(s), delimiter=",", quotechar="'", strict=True))
                  for s in initial.per_statement[-2:]]
        tables = [(db, name) for db, rows in zip(("main", "temp"), master)
                  for kind, name, _, _ in rows if kind == "table"]
    except (csv.Error, ValueError):
        return None, {}, ["unreadable catalog"]
    selects = [f"SELECT * FROM {db}.{quote(name)}" for db, name in tables]
    pragmas = [f"PRAGMA {m[1]}" for s in setup if (m := re.match(r"\s*PRAGMA\s+(\w+)", s, re.I))]
    statements = [*setup, *selects, *pragmas, *schema]
    errors = [e for e in initial.errors[:len(setup)] if e]

    def snapshot():
        r = run_sql(binary, statements)
        if (r.timed_out or r.returncode is None or r.returncode < 0 or any(r.errors[len(setup):])
                or r.per_statement[-2:] != initial.per_statement[-2:]):
            return None
        return (r.per_statement[-2:], [tuple(sorted(canon.rows(s)))
                                      for s in r.per_statement[len(setup):-2]])

    first, second = snapshot(), snapshot()
    stable = (not initial.timed_out and initial.returncode is not None and initial.returncode >= 0
              and not any(initial.errors[-2:]) and first is not None and first == second)
    return first if stable else None, dict(zip(catalogs, master)), errors


def append_rows(con, name, rows):
    """Append one columnar batch, avoiding row-at-a-time DuckDB transactions."""
    columns = list(zip(*rows, strict=True))
    if columns:
        types = [field.split()[1] for field in SCHEMA[name].split(",")]
        expr = ", ".join(f"unnest(?::{typ}[])" for typ in types)
        con.execute(f"INSERT INTO {name} SELECT {expr}", columns)


def export_tables(con, tmp, expected):
    for name in SCHEMA:
        path = str(tmp / f"{name}.parquet")
        escaped = path.replace("'", "''")
        con.execute(f"COPY {name} TO '{escaped}' (FORMAT PARQUET, COMPRESSION ZSTD)")
        actual = con.execute("SELECT count(*) FROM read_parquet(?)", [path]).fetchone()[0]
        if actual != expected[name]:
            raise ValueError(f"{name} has {actual} rows, expected {expected[name]}")


def sparse(cov, text):
    if text not in cov:
        return None
    return ",".join(f"{s}:{n}" for s, n in sorted(cov[text].items()))


def stable_vectors(slots, need, fwd, bwd):
    def vector(cov, text):
        if text in cov:
            return tuple(cov[text].get(s, 0) for s in slots)

    return {t: v if (v := vector(fwd, t)) == vector(bwd, t) else None for t in need}



class Compatibility:
    """Accumulate process_db rows for H, including untracked owners and setup hits."""

    def __init__(self, db):
        self.db = db
        self.flags = {}
        self.excluded = Counter()
        self.uniq = defaultdict(Counter)
        self.base = defaultdict(Counter)
        self.killed_by = set()
        self.examples = []

    def record(self, mid, pair, keys, tier, va, vb, result, shown):
        if tier is None:
            self.excluded[mid] += 1
            return
        inc = dict(n=1, defined=result != "MUT_UNKNOWN", killed=result == "Hit")
        self.uniq[mid, tier].update(inc)
        for k in keys:
            if k.startswith(dv.BASELINE_PREFIX):
                self.base[k, mid, tier].update(inc)
        if result == "Hit":
            self.killed_by.update((k, mid) for k in keys)
            if tier in ("N", "S") and shown[tier] < 3:
                shown[tier] += 1
                self.examples.append(dict(db=self.db, mutant=mid, tier=tier, lhs=pair[0], rhs=pair[1],
                                          oracles=sorted(keys)[:5], counts=[va, vb]))

    def summary(self, seconds, texts, need, owners, checks):
        def rows(table):
            return [[*k, c["n"], c["defined"], c["killed"]] for k, c in sorted(table.items())]

        return dict(db=self.db, seconds=round(seconds, 1), texts=len(texts), sound_texts=len(need),
                    unique_pairs=len(owners), mutants=list(self.flags), setup_flag=self.flags,
                    checks=checks, excluded=dict(self.excluded), uniq=rows(self.uniq), base=rows(self.base),
                    killed_by=sorted(self.killed_by), examples=self.examples)


def event_rows(job, flag, owners, pair_keys, on_base, got, vectors, compat):
    mid, h, r = job["mutant_id"], job["in_h"], job["in_r"]
    shown = Counter()
    hashes = {}
    if h:
        compat.flags[mid] = flag
    for pair, keys in owners.items():
        if not h and pair not in pair_keys:
            continue
        a, b = pair
        va, vb = vectors[a], vectors[b]
        tier = dv.classify(va, vb) if va is not None and vb is not None else None
        result, kind = outcome(on_base[a], got[a][1], got[b][1])
        if h:
            compat.record(mid, pair, keys, tier, va, vb, result, shown)
        if pair in pair_keys:
            for t in pair:
                if t not in hashes:
                    hashes[t] = result_hash(got[t][1])
            yield (mid, pair_keys[pair], h, r, got[a][0], hashes[a], got[b][0], hashes[b],
                   result, kind, tier is not None, tier, flag)


def collect(con, db, jobs, target, oracles, tracked, base):
    from phase2 import mutant_probe as mp, oracle, rescore
    from phase2.query_parts import split_query
    from phase2.query_pool import build_pool

    start = time.monotonic()
    setup = target["setup"]
    pool = build_pool(split_query(target["query"]), setup, rescore.relations_of(base, setup), f"{mp.SEED}/{db}")
    pairs = {k: list(dict.fromkeys(p for q in pool for p in oracle.instantiate(o, q.slots())))
             for k, o in oracles}
    texts = list(dict.fromkeys(s for ps in pairs.values() for p in ps for s in p))
    baseline = run_queries_ex(base, setup, texts)
    on_base = {t: rows for t, (_, rows) in baseline.items()}
    owners, need, details, owner_counts = ownership(pairs, on_base, tracked)
    fwd, c1 = dv.coverage(need, setup, on_base)
    bwd, c2 = dv.coverage(need[::-1], setup, on_base)
    in_setup = dv.setup_slots(setup)
    checks = {**{f"fwd_{k}": v for k, v in c1.items()}, **{f"bwd_{k}": v for k, v in c2.items()}}
    selected = [(k, o) for k, o in oracles if k in tracked]
    pair_keys = {p: i for i, p in enumerate(details)}
    tracked_texts = {s for p in details for s in p}
    text_keys = {s: i for i, s in enumerate(t for t in texts if t in tracked_texts)}
    needed = set(need)
    expected = dict(queries=len(pool), attempts=len(pool) * sum(len(o.pairs) for _, o in selected),
                    texts=len(text_keys), pairs=len(details), mutants=len(jobs),
                    events=len(jobs) * len(owners.keys() & details.keys()))
    append_rows(con, "queries", (
        (db, i, common.q_id(db, q.cols, q.from_, q.p), q.source, q.cols, q.from_, q.p,
         common.digest("slots", q.slots())) for i, q in enumerate(pool)))
    append_rows(con, "attempts", attempts(db, pool, selected, pair_keys))
    append_rows(con, "pairs", (
        (i, common.pair_id(db, a, b), text_keys[a], text_keys[b], ref_state(on_base[a], on_base[b]),
         details[a, b], owner_counts[a, b], (a, b) in owners) for (a, b), i in pair_keys.items()))
    append_rows(con, "texts", (
        (i, t, baseline[t][0], result_hash(on_base[t]), None if on_base[t] is None else len(on_base[t]),
         t in needed, sparse(fwd, t), sparse(bwd, t)) for t, i in text_keys.items()))
    ref, master, errors = setup_check(base, setup)
    meta = dict(db=db, **master, setup=setup, setup_errors=errors, setup_stable_ref=ref is not None,
                setup_status="UNSTABLE_SETUP" if ref is None else "ok", in_setup=sorted(in_setup),
                checks=checks, rows=expected, reference_seconds=time.monotonic() - start,
                result_hash="SHA-256(compact UTF-8 JSON of sorted quote-mode rows)[:16 hex]")
    compat = Compatibility(db)
    mutants = []
    for job in jobs:
        t0 = time.monotonic()
        slots = job["slots"]
        flag = bool(in_setup.intersection(slots))
        got = run_queries_ex(job["binary"], setup, need)
        vectors = stable_vectors(slots, need, fwd, bwd)
        append_rows(con, "events", event_rows(job, flag, owners, pair_keys, on_base, got, vectors, compat))
        snapshot, _, _ = setup_check(job["binary"], setup)
        equal = None if ref is None or snapshot is None else ref == snapshot
        mutants.append((job["mutant_id"], job["in_h"], job["in_r"], flag, snapshot is not None, equal,
                        len(need), sum(rows is None for _, rows in got.values()), time.monotonic() - t0))
        del got
    append_rows(con, "mutants", mutants)
    return meta, compat.summary(time.monotonic() - start, texts, need, owners, checks)


def fingerprint(db, jobs, inputs):
    return common.digest("replay", db, jobs, inputs)


def file_hashes(folder):
    return {p.name: common.sha256_file(p) for p in sorted(folder.iterdir()) if p.is_file()}


def index_entry(folder, fp, previous=None):
    meta = read_json(folder / "db_meta.json")
    if meta["fingerprint"] != fp:
        raise ValueError(f"{folder.name}: fingerprint changed, use --fresh {folder.name}")
    hashes = file_hashes(folder)
    if (hashes != {**meta["sha256"], "db_meta.json": hashes["db_meta.json"]}
            or (previous is not None and previous["sha256"] != hashes)):
        raise ValueError(f"{folder.name}: checksum mismatch, use --fresh {folder.name}")
    return dict(fingerprint=fp, rows=meta["rows"], sha256=hashes,
                seconds=meta["seconds"], shard_bytes=meta["shard_bytes"])


def prepare(folder, fp, fresh, previous):
    """Return a reusable entry, or prepare a clean staging area for this DB."""
    tmp = folder.with_suffix(".tmp")
    backup = folder.with_suffix(".old")
    if backup.exists() and not folder.exists():
        backup.rename(folder)
    if tmp.exists():
        shutil.rmtree(tmp)
    if folder.exists() and not fresh:
        return index_entry(folder, fp, previous)
    tmp.mkdir(parents=True)
    return None


def publish(folder, meta, fp):
    tmp = folder.with_suffix(".tmp")
    backup = folder.with_suffix(".old")
    meta.update(fingerprint=fp, sha256=file_hashes(tmp), shard_bytes=0)
    # Count db_meta.json itself even across a decimal digit boundary.
    while True:
        common.atomic_write_json(tmp / "db_meta.json", meta)
        size = sum(p.stat().st_size for p in tmp.iterdir())
        if size == meta["shard_bytes"]:
            break
        meta["shard_bytes"] = size
    entry = index_entry(tmp, fp)
    if folder.exists():
        if backup.exists():
            shutil.rmtree(backup)
        folder.rename(backup)
    tmp.rename(folder)
    if backup.exists():
        shutil.rmtree(backup)
    return entry


def replay_db(db, jobs, target, oracles, tracked, base, fp):
    import duckdb
    import resource

    start = time.monotonic()
    folder = SHARDS / db
    tmp = folder.with_suffix(".tmp")
    with duckdb.connect(config={"threads": 1}) as con:
        for name, fields in SCHEMA.items():
            con.execute(f"CREATE TABLE {name} ({fields})")
        meta, summary = collect(con, db, jobs, target, oracles, tracked, base)
        export_tables(con, tmp, meta["rows"])
    common.atomic_write_json(tmp / "compat.json", summary)
    meta.update(seconds=round(time.monotonic() - start, 3),
                maxrss_self_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                maxrss_children_kib=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)
    entry = publish(folder, meta, fp)
    print(db, meta["seconds"], "seconds", meta["rows"], flush=True)
    return entry


def run(args, jobs, manifest):
    from phase2 import mutant_probe as mp

    selected = args.only_db or args.fresh or sorted(jobs)
    if not set(args.fresh) <= set(selected) or set(selected) - jobs.keys():
        raise ValueError("select known databases and include all --fresh databases")
    if args.jobs < 1 or (args.limit is not None and args.limit < 1):
        raise ValueError("--jobs and --limit must be positive")
    targets = dv._targets()
    oracles = dv.all_oracles()
    tracked = set(common.BASELINES) | panel(manifest)
    if len(oracles) != 193 or len(tracked) != 38 or not tracked <= dict(oracles).keys():
        raise ValueError("oracle inventory changed")
    base = str(mp.WORK / "base_sqlite3")
    if common.load_config()["pool_seed"]["mutant"] != mp.SEED:
        raise ValueError("pool seed changed")
    inputs = dict(assignment_hash=manifest["assignment_hash"], replay=common.sha256_file(Path(__file__)),
                  config=common.sha256_file(common.CONFIG), base=common.sha256_file(base),
                  coverage=common.sha256_file(dv.BINARY), sites=common.sha256_file(dv.SITES_TXT),
                  oracles=common.digest([(k, o.pairs) for k, o in oracles]))
    hashes = {}
    index = read_json(INDEX) if INDEX.exists() else {}
    todo = []
    for db in dict.fromkeys(selected):
        for job in jobs[db]:
            path = job["binary"]
            if path not in hashes:
                hashes[path] = common.sha256_file(path)
        local = dict(inputs, target=targets[db], binaries=[hashes[j["binary"]] for j in jobs[db]])
        fp = fingerprint(db, jobs[db], local)
        entry = prepare(SHARDS / db, fp, db in args.fresh, index.get(db))
        if entry is not None:
            print(db, "verified, skipped", flush=True)
            if index.get(db) != entry:
                index[db] = entry
                common.atomic_write_json(INDEX, index)
            continue
        todo.append((db, jobs[db], targets[db], oracles, tracked, base, fp))
        if len(todo) == args.limit:
            break
    if todo:
        with ProcessPoolExecutor(args.jobs) as pool:
            pending = {pool.submit(replay_db, *task): task[0] for task in todo}
            for future in as_completed(pending):
                index[pending[future]] = future.result()
                common.atomic_write_json(INDEX, index)


def compare(old, new, candidates):
    """Yield per-owner discrepancies. New panel positives have no historical negative to check."""
    before = {tuple(row[:3]): tuple(row[3:]) for row in old["base"]}
    after = {tuple(row[:3]): tuple(row[3:]) for row in new["base"]}
    for key in sorted(before.keys() | after.keys()):
        a = before.get(key, (0, 0, 0))
        b = after.get(key, (0, 0, 0))
        if a != b:
            yield (*key, *a, *b)
    missed = set(map(tuple, old["killed_by"])) - set(map(tuple, new["killed_by"]))
    for key, mid in sorted(missed):
        if key in candidates:
            yield key, mid, "killed_by", None, None, 1, None, None, 0


def retry_differences(db, diffs):
    """Old aggregates have no pair IDs. Repeat each implicated tracked pair in isolation."""
    import duckdb
    from phase2 import mutant_probe as mp

    folder = SHARDS / db
    setup = read_json(folder / "db_meta.json")["setup"]
    binaries = {m["id"]: m["binary"] for m in dv.load_mutant_records()}
    log = common.BUILD / "retries" / f"{db}.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect() as con, log.open("a", encoding="utf-8") as out:
        for key, mid in sorted({row[:2] for row in diffs}):
            rows = con.execute("""
                SELECT pair_key, a.sql, b.sql FROM read_parquet(?) p
                JOIN read_parquet(?) a ON p.lhs_text_key=a.text_key
                JOIN read_parquet(?) b ON p.rhs_text_key=b.text_key
                WHERE list_contains(p.owners_tracked, ?) ORDER BY pair_key
            """, [str(folder / f"{t}.parquet") for t in ("pairs", "texts", "texts")] + [key]).fetchall()
            for pk, a, b in rows:
                for attempt in (1, 2):
                    record = dict(oracle=key, mutant_id=mid, pair_key=pk, attempt=attempt)
                    for label, binary in (("ref", str(mp.WORK / "base_sqlite3")), ("mut", binaries[mid])):
                        got = run_queries_ex(binary, setup, [a, b])
                        record[label] = [(got[t][0], result_hash(got[t][1])) for t in (a, b)]
                    print(json.dumps(record), file=out)


def compat(dbs, manifest):
    candidates = panel(manifest)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["db", "oracle", "mutant_id", "tier", "old_n", "old_defined", "old_killed",
                     "new_n", "new_defined", "new_killed"])
    totals = Counter()
    mismatches = {}
    for db in dbs:
        old = read_json(dv.DB_DIR / f"{db}.json")
        new = read_json(SHARDS / db / "compat.json")
        for label, data in (("old", old), ("new", new)):
            for *_, n, defined, killed in data["base"]:
                totals[label, "n"] += n
                totals[label, "defined"] += defined
                totals[label, "killed"] += killed
        diff = list(compare(old, new, candidates))
        if diff:
            mismatches[db] = diff
        writer.writerows((db, *row) for row in diff)
        print(f"{db} diff_keys={len(diff)} uniq_match={old['uniq'] == new['uniq']}")
    common.atomic_write_text(common.RESULTS / "replay_diff.csv", buffer.getvalue())
    for label in ("old", "new"):
        print(label, *(f"{k}={totals[label, k]}" for k in ("n", "defined", "killed")))
    full = set(dbs) == set(manifest["assignments"]["db_fold"])
    match = (totals["old", "n"], totals["old", "defined"]) == (1827581, 1774701)
    print(f"databases={len(dbs)} diff_keys={sum(map(len, mismatches.values()))}",
          f"full_old_totals_match={match}" if full else "partial comparison")
    for db, diff in mismatches.items():
        retry_differences(db, diff)


def singleton():
    import duckdb
    from phase2 import divergence_case as case

    tiers, kinds = Counter(), Counter()
    with duckdb.connect() as con:
        for db in CASE_DBS:
            folder = SHARDS / db
            if not folder.is_dir():
                raise ValueError(f"missing shard {db}")
            rows = con.execute("""
                SELECT tier, outcome, owners_tracked FROM read_parquet(?)
                JOIN read_parquet(?) USING (pair_key)
                WHERE mutant_id=? AND in_h AND trace_ok
            """, [str(folder / "events.parquet"), str(folder / "pairs.parquet"), SINGLE]).fetchall()
            for tier, result, owners in rows:
                n = len(set(owners).intersection(common.BASELINES))
                if n:
                    tiers[tier] += n
                    if tier in dv.ASYM:
                        kinds[result] += 1
    path = common.BUILD / "singleton_case.json"
    log = common.BUILD / "singleton_case.txt"
    proc = subprocess.run([sys.executable, "phase2/divergence_case.py", "pairs", SINGLE, "--out", str(path)],
                          cwd=common.REPO_ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    log.write_bytes(proc.stdout)
    print("shards", dict(tiers), sum(kinds.values()), dict(kinds))
    print(proc.stdout.decode("utf-8", "replace"))
    if proc.returncode:
        raise SystemExit(proc.returncode)
    independent = read_json(path)
    labels = {case.SAME: "F1", case.SAME_WRONG: "F2", case.KILLED: "Hit", case.UNDEFINED: "MUT_UNKNOWN"}
    other = Counter({labels[k]: n for k, n in independent["asym_outcomes_total"].items()})
    match = (tiers == Counter(independent["tiers_recomputed"]) == Counter(N=210, S=409, C=361, P=223)
             and kinds == other == Counter(F1=546, F2=38, Hit=0) and sum(kinds.values()) == 584)
    print(f"singleton_match={match}")
    if not match:
        raise SystemExit(1)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="cmd", required=True)
    commands.add_parser("plan", help="verify H/R allocation and write replay_plan.json")
    p = commands.add_parser("run", help="collect shards, always verifying existing shards before reuse")
    p.add_argument("--only-db", nargs="+", help="restrict to listed database IDs")
    p.add_argument("--jobs", type=int, default=4, help="worker processes (default 4)")
    p.add_argument("--resume", action="store_true", help="reuse verified shards (also the safe default)")
    p.add_argument("--limit", type=int, help="collect at most N pending databases")
    p.add_argument("--fresh", nargs="+", default=[], help="explicitly rebuild these databases")
    p = commands.add_parser("compat", help="compare completed shards and write replay_diff.csv")
    p.add_argument("--only-db", nargs="+", help="compare just these completed database IDs")
    commands.add_parser("singleton", help="check the three shards against divergence_case.py")
    commands.add_parser("status", help="count completed and pending databases")
    args = parser.parse_args(argv)
    manifest = common.load_manifest()
    if args.cmd == "singleton":
        return singleton()
    if args.cmd in ("plan", "run"):
        plan = make_plan(dv.load_mutant_records(), manifest)
        if args.cmd == "run":
            return run(args, plan["jobs"], manifest)
        common.atomic_write_json(common.RESULTS / "replay_plan.json", plan)
        print(*(f"{k}={v}" for k, v in plan["counts"].items()), f"databases={len(plan['jobs'])}")
        return
    dbs = set(manifest["assignments"]["db_fold"])
    required = {f"{name}.parquet" for name in SCHEMA} | {"compat.json", "db_meta.json"}
    done = {db for db in dbs if all((SHARDS / db / name).is_file() for name in required)}
    if args.cmd == "status":
        print(f"completed={len(done)} pending={len(dbs - done)}", *sorted(dbs - done))
        return
    selected = set(args.only_db or done)
    if selected - done:
        parser.error(f"missing shards: {sorted(selected - done)}")
    compat(sorted(selected), manifest)


if __name__ == "__main__":
    main()
