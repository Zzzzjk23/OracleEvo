"""Container only. Measure the missing D1 cells with the unchanged 3.5 executor, in a separate cache.

Stages (default all, in this order): overlap (at most 1,000 archived cells re-measured first), events (two small
shards as a pilot, then the rest), cards (archived success and failure subpairs, twice), confirm, alarms.
A shard is written to a temporary name, checked, then renamed, with a .done marker holding hash and counts.
"""
from __future__ import annotations

import argparse
import json
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed

import pandas as pd

from phase3.exp35 import score

from . import common as c

CELL = ["exact_id", "target_id", "db_id", "q_idx"]
STATUS = ["ref_status_l", "ref_status_r", "mut_status_l", "mut_status_r"]
STAGES = ["overlap", "events", "cards", "confirm", "alarms"]
ROOT = c.BUILD / "replay"


def load_slots() -> dict:
    return {(r.db_id, r.q_idx): score._slots(r) for r in c.read_table(c.BUILD / "slots.parquet").itertuples()}


def run_db(db: str, work: dict, templates: dict, slots: dict, executor) -> list:
    """work: target -> [(template ids, q_idx list)]. Each target's texts run once; results fan out to all cells."""
    pairs, ref_texts = {}, set()
    for blocks in work.values():
        for ids, qs in blocks:
            for cid in ids:
                for q in qs:
                    if (cid, q) not in pairs:
                        p = pairs[cid, q] = executor.instantiate(templates[cid], slots[db, q])
                        if isinstance(p, tuple):
                            ref_texts.update(p)
    ref = executor.ref(db, score._by_digest(ref_texts))
    rows = []
    for target, blocks in sorted(work.items()):
        texts = {t for ids, qs in blocks for cid in ids for q in qs
                 if isinstance(pairs[cid, q], tuple) for t in pairs[cid, q]}
        mut = executor.mut(target, db, score._by_digest(texts))
        for ids, qs in blocks:
            for cid in ids:
                for q in qs:
                    p = pairs[cid, q]
                    if isinstance(p, str):
                        rows.append((cid, target, db, q, p, None, None, None, None))
                    else:
                        sides = ref[p[0]], ref[p[1]], mut[p[0]], mut[p[1]]
                        rows.append((cid, target, db, q, score.outcome(*sides), *(s[0] for s in sides)))
    return rows


def shard(path, db, work, templates, slots, fingerprint, executor) -> dict:
    expected = sum(len(ids) * len(qs) for blocks in work.values() for ids, qs in blocks)
    for attempt in (1, 2):
        start = time.time()
        try:
            rows = run_db(db, work, templates, slots, executor)
            break
        except OSError:
            if attempt == 2:
                raise
    text = ["exact_id", "target_id", "db_id", "outcome", *STATUS]
    frame = pd.DataFrame(rows, columns=CELL + ["outcome"] + STATUS).astype(
        {"q_idx": "int32", **dict.fromkeys(text, "string")}).assign(protocol=c.SPEC)
    if len(frame) != expected or frame.duplicated(CELL).any():
        raise ValueError(f"{db}: {len(frame)} rows, expected {expected}")
    score._write(path, frame, CELL)
    mut = pd.concat([frame.mut_status_l, frame.mut_status_r]).dropna()
    info = dict(input_hash=fingerprint, sha256=c.sha256_file(path), expected=expected, observed=len(frame),
                attempts=attempt, seconds=round(time.time() - start, 3), peak_rss_kib=score._peak_rss(),
                targets=len(work), outcomes=dict(Counter(frame.outcome)), mut_status=dict(Counter(mut)))
    c.write_json(path.with_suffix(".done"), info)
    print(db, {k: info[k] for k in ("observed", "seconds", "peak_rss_kib", "attempts")}, flush=True)
    return info


def run_shards(name, jobs, templates, slots, fingerprint, args, executor, pilot=0) -> None:
    folder = ROOT / name
    sizes = {db: sum(len(i) * len(q) for b in w.values() for i, q in b) for db, w in jobs.items()}
    todo = [db for db in sorted(jobs, key=lambda x: (-sizes[x], x))
            if not score._complete(folder / f"{db}.parquet", fingerprint)]
    print(f"{name}: {len(jobs)} shards, {len(jobs) - len(todo)} cached, "
          f"{sum(sizes[x] for x in todo)} cells to run", flush=True)

    def submit(pool, db):
        own = {k: v for k, v in slots.items() if k[0] == db}
        return pool.submit(shard, folder / f"{db}.parquet", db, jobs[db], templates, own, fingerprint, executor)

    with ProcessPoolExecutor(args.jobs) as pool:
        first = todo[-pilot:] if pilot and len(todo) == len(jobs) else []
        if first:
            got = [f.result() for f in [submit(pool, db) for db in first]]
            cells = sum(g["observed"] for g in got)
            c.write_json(ROOT / f"{name}_pilot.json", dict(
                shards=len(got), cells=cells, seconds=[g["seconds"] for g in got],
                peak_rss_kib=max(g["peak_rss_kib"] for g in got), remaining_cells=sum(sizes[x] for x in todo) - cells))
        for f in as_completed([submit(pool, db) for db in todo if db not in first]):
            f.result()


def rect_jobs(frame: pd.DataFrame) -> dict:
    """Cells to db -> target -> blocks of candidates that share the same q_idx list."""
    jobs = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for (db, target, cid), g in frame.groupby(["db_id", "target_id", "exact_id"], sort=True):
        jobs[db][target][tuple(sorted(int(q) for q in g.q_idx))].append(cid)
    return {db: {t: [(ids, list(q)) for q, ids in sorted(b.items())] for t, b in w.items()} for db, w in jobs.items()}


def event_jobs() -> dict:
    """A and B cells missing from v1. Their databases are disjoint because Gclean drops card databases."""
    a = c.read_table(c.BUILD / "units_a.parquet")
    b = c.read_table(c.BUILD / "units_b.parquet")
    s = c.read_table(c.BUILD / "scope_inputs.parquet")
    jobs = rect_jobs(a[~a.in_v1.astype(bool)])
    a_dbs = set(jobs)
    need = b[~b.in_v1.astype(bool)].groupby("target_id").exact_id.agg(list).to_dict()
    for (db, target), g in s[(s.source == "Gclean") & s.target_id.isin(list(need))].groupby(["db_id", "target_id"]):
        if db in a_dbs:
            raise ValueError("A and B share a database")
        jobs.setdefault(db, {})[target] = [(sorted(need[target]), sorted(int(q) for q in g.q_idx))]
    return jobs


def fingerprint(mutants: list, dbs: list) -> tuple[dict, str]:
    """Same bindings as 3.5 plus this module. Every shared entry must equal the archived fingerprint."""
    setups, binaries = score._g122_facts(dbs, mutants)
    old = c.read_json(c.B35 / "score/fingerprint.json")["G122"]
    frozen = c.read_json(c.R3 / "freeze.json")["mutants_sha256"]
    drift = [k for k, v in setups.items() if old["setups"].get(k, v) != v]
    drift += [k for k, v in binaries.items() if v != old["binaries"].get(k, frozen.get(k))]
    code = score._code_hashes()
    if drift or code != old["code"]:
        raise ValueError(f"environment differs from the frozen 3.5 run: {drift or 'scoring code'}")
    inputs = ("units_a.parquet", "units_b.parquet", "scope_inputs.parquet", "slots.parquet", "cards.parquet")
    body = dict(protocol=c.SPEC, setups=setups, binaries=binaries, code=code, scoring=score.SCORING,
                replay_sha256=c.sha256_file(c.PACKAGE / "replay.py"),
                inputs={p: c.sha256_file(c.BUILD / p) for p in inputs},
                candidates_sha256=c.sha256_file(c.R35 / "candidates.jsonl"))
    return body, c.digest(json.dumps(body, sort_keys=True))


def _in(outcomes) -> str:
    return "(" + ",".join(f"'{o}'" for o in outcomes) + ")"


def events_table(name="events", outcomes=c.LABELS) -> pd.DataFrame:
    import duckdb
    files = sorted(str(p) for p in (ROOT / name).glob("*.parquet"))
    return duckdb.execute("select exact_id, target_id, db_id, q_idx::integer q_idx, outcome from read_parquet(?) "
                          f"where outcome in {_in(outcomes)}", [files]).df()


def v1_events(outcomes) -> pd.DataFrame:
    import duckdb
    parts = []
    for fold in range(5):
        ids = c.read_json(c.B35 / f"score/G122/candidates_fold{fold}.json")
        files = sorted(str(p) for p in (c.B35 / f"score/G122/events/fold={fold}").glob("*.parquet"))
        e = duckdb.execute("select cand, mutant_id target_id, db_id, q_idx::integer q_idx, outcome from "
                           f"read_parquet(?, hive_partitioning=false) where outcome in {_in(outcomes)}", [files]).df()
        parts.append(e.assign(exact_id=[ids[i] for i in e.cand])[CELL + ["outcome"]])
    return pd.concat(parts, ignore_index=True)


def check_overlap(old: pd.DataFrame, new: pd.DataFrame) -> dict:
    """All eight labels. Only F1/F2/Hit against F1/F2/Hit is a conflict; the rest is availability drift."""
    j = old.merge(new, on=CELL, validate="1:1", suffixes=("_v1", "_new"))
    if len(j) != len(old) or len(j) != len(new):
        raise ValueError("overlap units missing")
    defined = {"F1", "F2", "Hit"}
    differ = j[j.outcome_v1 != j.outcome_new]
    both = differ.outcome_v1.isin(defined) & differ.outcome_new.isin(defined)
    unstable = set(c.read_json(c.R3 / "exclude_stable.json"))
    return dict(units=len(j), equal=len(j) - len(differ), by_v1_outcome=dict(Counter(j.outcome_v1)),
                defined_conflicts=int(both.sum()), availability_drift=int((~both).sum()),
                transitions=dict(Counter(differ.outcome_v1 + "->" + differ.outcome_new)),
                conflict_dbs=sorted(set(differ[both].db_id)), conflict_targets=sorted(set(differ[both].target_id)),
                conflict_targets_known_unstable=sorted(set(differ[both].target_id) & unstable))


def needed_confirmations() -> tuple[set, set]:
    """(confirm units, pairs with any raw Hit) over every scope: A cards, and Gclean for B and C portfolios."""
    flags = ["Hit", "ref_alarm"]
    e = pd.concat([events_table(outcomes=flags), v1_events(flags)], ignore_index=True)
    if e.duplicated(CELL).any():
        raise ValueError("a new shard repeats an archived cell")
    m = c.read_table(c.BUILD / "membership.parquet")
    s = c.read_table(c.BUILD / "scope_inputs.parquet")
    pairs = m[m.eligible.astype(bool)][["scope_id", "exact_id"]].drop_duplicates()
    x = e.merge(s[["scope_id", "target_id", "db_id", "q_idx"]], on=["target_id", "db_id", "q_idx"])
    x = x.merge(pairs, on=["scope_id", "exact_id"])
    units, raw = set(), set()
    for (_, cid, target), g in x.groupby(["scope_id", "exact_id", "target_id"]):
        rows = {(a, int(b)): o for a, b, o in zip(g.db_id, g.q_idx, g.outcome)}
        if "Hit" in rows.values():
            raw.add((cid, target))
        units.update((cid, target, *k) for k in score._hits(rows, c.FROZEN["confirm_tries"]))
    return units, raw


def _confirm_one(job):
    kind, key, pair, executor = job
    ok = executor.confirm(key[1], key[2], pair) if kind == "confirm" else executor.hardcoded(pair, key[1])
    return kind, key, bool(ok)


def confirm(templates, slots, executor, jobs) -> dict:
    """Reuse an archived decision only when target, input and both side texts hash to the same value."""
    units, raw = needed_confirmations()
    stats, pending, out = Counter(), [], {"confirm": {}, "hardcoded": {}}
    for kind, wanted, key in (("confirm", units, score.CONFIRM_KEY), ("hardcoded", raw, score.CONFIRM_KEY[:3])):
        cache = score._load_cache(c.B35 / f"score/{kind}_cache.jsonl", key)
        old = {k[1:]: v for k, v in cache.items() if k[0] == "G122"}
        for k in sorted(wanted):
            sha = score._expected_pair_sha(kind, ("G122", *k), templates, slots, score._instantiate)
            if k in old and old[k]["pair_sha256"] == sha:
                out[kind][k] = dict(ok=old[k]["ok"], pair_sha256=sha, source="v1")
            else:
                pair = templates[k[0]]
                if kind == "confirm":
                    pair = score._instantiate(pair, slots[k[2], k[3]])
                pending.append((kind, k, pair, executor))
                out[kind][k] = dict(ok=None, pair_sha256=sha, source="new")
            stats[f"{kind}_{out[kind][k]['source']}"] += 1
    with ProcessPoolExecutor(jobs) as pool:
        for kind, k, ok in pool.map(_confirm_one, pending, chunksize=4):
            out[kind][k]["ok"] = ok
    for kind, names in (("confirm", CELL), ("hardcoded", CELL[:2])):
        c.write_jsonl(ROOT / f"{kind}.jsonl", [dict(zip(names, k), **v) for k, v in sorted(out[kind].items())])
    return dict(stats)


def _card_job(job):
    db, rows, templates, slots, executor = job
    batch, alone = {}, {}
    work = defaultdict(lambda: defaultdict(list))
    for target, q, cid in rows:
        work[target][q].append(cid)
        for r in run_db(db, {target: [([cid], [q])]}, templates, slots, executor):
            alone[r[0], r[1], r[3]] = r[4]
    blocks = {t: [(ids, [q]) for q, ids in by.items()] for t, by in work.items()}
    for r in run_db(db, blocks, templates, slots, executor):
        batch[r[0], r[1], r[3]] = r[4]
    return [(cid, t, db, q, batch[cid, t, q], alone[cid, t, q]) for t, q, cid in rows]


def cards(slots, executor, jobs) -> dict:
    """Two executions separate a mapping error (both differ from the label) from run-to-run noise."""
    x = c.read_table(c.BUILD / "cards.parquet")
    templates = {e: (a, b) for e, a, b in zip(x.exact_id, x.lhs, x.rhs)}
    todo = x[["db_id", "mutant_id", "q_idx", "exact_id"]].drop_duplicates()
    work = [(db, sorted((m, int(q), e) for m, q, e in zip(g.mutant_id, g.q_idx, g.exact_id)), templates,
             {k: v for k, v in slots.items() if k[0] == db}, executor) for db, g in todo.groupby("db_id")]
    with ProcessPoolExecutor(jobs) as pool:
        rows = [r for part in pool.map(_card_job, work) for r in part]
    key = ["exact_id", "mutant_id", "db_id", "q_idx"]
    frame = pd.DataFrame(rows, columns=[*key, "batched", "alone"])
    score._write(ROOT / "cards.parquet", frame, key)
    j = x.merge(frame, on=key, validate="m:1")
    return dict(labels=len(j), distinct_units=len(frame), batched_equal=int((j.outcome == j.batched).sum()),
                alone_equal=int((j.outcome == j.alone).sum()))


def normalize(rows):
    """Numeric spelling only (1 against 1.0), to tell formatting differences from wrong relations."""
    def cell(v):
        try:
            return f"{float(v):.12g}"
        except (TypeError, ValueError):
            return str(v)
    return sorted(tuple(cell(v) for v in r) if isinstance(r, (tuple, list)) else (cell(r),) for r in rows)


def alarm_class(runs) -> str:
    (a, b), (a2, b2) = runs
    if None in (a, b, a2, b2):
        return "unknown"
    if a != a2 or b != b2:
        return "unstable_result"
    if a == b:
        return "not_reproduced"
    if normalize(a) == normalize(b):
        return "formatting_only"
    if set(a) == set(b):
        return "relation_wrong_multiplicity"
    return "relation_wrong_row_count" if len(a) != len(b) else "relation_wrong_values"


def _alarm_job(job):
    db, units, templates, slots, executor = job
    out = []
    for cid, q in units:
        pair = executor.instantiate(templates[cid], slots[db, q])
        runs = [executor.ref(db, list(dict.fromkeys(pair))) for _ in range(2)]
        runs = [tuple(r[t][1] for t in pair) for r in runs]
        out.append((cid, db, q, alarm_class(runs), *(len(v) if v is not None else -1 for v in runs[0])))
    return out


def alarms(templates, slots, executor, jobs) -> dict:
    """Reference-only reruns of the alarm inputs behind the 17 archived raw-hit pairs, classified by script."""
    t = c.read_table(c.R35 / "candidate_target.parquet")
    t = t[(t.cohort == "G122") & (t.variant == "main") & (t.n_hit > 0) & (t.n_ref_alarm > 0)]
    e = v1_events(["ref_alarm"]).merge(t[["exact_id", "target_id"]], on=["exact_id", "target_id"])
    units = e[["db_id", "exact_id", "q_idx"]].drop_duplicates()
    work = [(db, sorted((x, int(q)) for x, q in zip(g.exact_id, g.q_idx)), templates,
             {k: v for k, v in slots.items() if k[0] == db}, executor) for db, g in units.groupby("db_id")]
    with ProcessPoolExecutor(jobs) as pool:
        rows = [r for part in pool.map(_alarm_job, work) for r in part]
    frame = pd.DataFrame(rows, columns=["exact_id", "db_id", "q_idx", "alarm_class", "rows_l", "rows_r"])
    score._write(ROOT / "alarms.parquet", frame, ["exact_id", "db_id", "q_idx"])
    return dict(pairs=len(t), alarm_events=len(e), distinct_reference_units=len(frame),
                classes=dict(Counter(frame.alarm_class)))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m phase3.exp35de replay", description=__doc__)
    ap.add_argument("--resume", action="store_true", help="reuse verified shards (also the default)")
    ap.add_argument("--jobs", type=int, default=14, help="worker processes")
    ap.add_argument("--stage", nargs="+", choices=STAGES, default=STAGES)
    args = ap.parse_args(argv)
    lock = c.read_json(c.RESULTS / "plan_lock.json")
    for name, sha in lock["private"].items():
        if c.sha256_file(c.BUILD / name) != sha:
            raise ValueError(f"{name} changed after the lock")
    executor = score.Executor("G122")
    templates = {r["exact_id"]: (r["lhs"], r["rhs"]) for r in c.read_jsonl(c.R35 / "candidates.jsonl")}
    slots = load_slots()
    jobs = event_jobs()
    sample = c.read_table(c.BUILD / "overlap_sample.parquet")
    card = c.read_table(c.BUILD / "cards.parquet")
    names = sorted({t for w in jobs.values() for t in w} | set(sample.target_id) | set(card.mutant_id))
    body, fp = fingerprint(names, sorted(set(jobs) | set(sample.db_id) | set(card.db_id)))
    c.write_json(ROOT / "fingerprint.json", dict(body, sha256=fp))
    log_path = c.RESULTS / "replay_summary.json"
    log = c.read_json(log_path) if log_path.exists() else {}
    for stage in args.stage:
        start = time.time()
        if stage == "overlap":
            run_shards("overlap", rect_jobs(sample), templates, slots, fp, args, executor)
            old = v1_events(c.LABELS).merge(sample[CELL], on=CELL)
            result = check_overlap(old, events_table("overlap"))
        elif stage == "events":
            if log.get("overlap", {}).get("defined_conflicts", 1):
                raise SystemExit("F1/F2/Hit conflict (or no overlap check): inspect before merging new shards")
            run_shards("events", jobs, templates, slots, fp, args, executor, pilot=2)
            done = [c.read_json(p) for p in sorted((ROOT / "events").glob("*.done"))]
            total = {k: sum((Counter(x[k]) for x in done), Counter()) for k in ("outcomes", "mut_status")}
            result = dict(shards=len(done), expected=sum(x["expected"] for x in done),
                          observed=sum(x["observed"] for x in done),
                          worker_seconds=round(sum(x["seconds"] for x in done), 1),
                          peak_rss_kib=max(x["peak_rss_kib"] for x in done),
                          retried_shards=sum(x["attempts"] > 1 for x in done), **total)
        elif stage == "cards":
            result = cards(slots, executor, args.jobs)
        elif stage == "confirm":
            result = confirm(templates, slots, executor, args.jobs)
        else:
            result = alarms(templates, slots, executor, args.jobs)
        log[stage] = dict(result, wall_seconds=round(time.time() - start, 1))
        c.write_json(log_path, log)
        print(stage, json.dumps(c.plain(log[stage]), ensure_ascii=False)[:1500], flush=True)
    return 0
