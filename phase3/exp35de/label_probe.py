"""Container only. Why do some archived card labels not come back? Mapping fault, run noise, or batch context.

1. Every side text of the 213 distinct card units must exist verbatim in the archived shard.
2. Each unit runs 30 times alone, one fresh process per run.
3. For databases with a differing unit, the whole 3.0 query sequence is rebuilt in its original order and the mutant
   runs through it twice. A label that returns only there depends on the queries that ran before it.
4. For all 122 G122 targets, up to 10 F1 and 10 F2/Hit cells (hash order) run alone and are compared with the batch.
Parquet is read in the parent only: duckdb does not survive a fork.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor

import pandas as pd

from phase3.exp35 import score

from . import common as c
from . import replay

REPEATS = 30


def alone(job) -> dict:
    (db, mutant, q, cid, label), pair, slots, executor = job
    n = Counter(replay.run_db(db, {mutant: [([cid], [q])]}, {cid: pair}, {(db, q): slots}, executor)[0][4] for _ in range(REPEATS))
    return dict(exact_id=cid, mutant_id=mutant, db_id=db, q_idx=q, label=label, alone=dict(sorted(n.items())))


def original_context(job) -> list:
    """Rebuild the 3.0 sequence (phase3/replay.py collect) and read the units' outcomes from two full passes."""
    from phase2 import divergence as dv, mutant_probe as mp, oracle, rescore
    from phase2.query_parts import split_query
    from phase2.query_pool import build_pool
    from phase3 import replay as old
    db, units, pairs_of = job
    target, base = dv._targets()[db], str(mp.WORK / "base_sqlite3")
    setup = target["setup"]
    pool = build_pool(split_query(target["query"]), setup, rescore.relations_of(base, setup), f"{mp.SEED}/{db}")
    pairs = {k: list(dict.fromkeys(p for q in pool for p in oracle.instantiate(o, q.slots()))) for k, o in dv.all_oracles()}
    texts = list(dict.fromkeys(s for ps in pairs.values() for p in ps for s in p))
    on_base = {t: rows for t, (_, rows) in old.run_queries_ex(base, setup, texts).items()}
    _, need, _, _ = old.ownership(pairs, on_base, set())
    out = []
    for mutant in sorted({m for m, _, _, _ in units}):
        binary = score.Executor("G122").binaries_for(mutant)[0]
        passes = [old.run_queries_ex(binary, setup, need) for _ in range(2)]
        for m, q, cid, label in units:
            if m == mutant:
                a, b = pairs_of[cid, q]
                got = [score.outcome(("ok", on_base[a]), ("ok", on_base[b]), p[a], p[b]) if a in p and b in p else "absent" for p in passes]
                out.append(dict(exact_id=cid, mutant_id=m, db_id=db, q_idx=q, in_context=got, sequence=len(need)))
    return out


def cell_job(job) -> list:
    (db, target), cells, executor = job
    return [(target, db, q, cid, label, replay.run_db(db, {target: [([cid], [q])]}, {cid: pair}, {(db, q): slots}, executor)[0][4])
            for cid, q, label, pair, slots in cells]


def cell_check(executor, slots: dict, jobs: int, cap: int = 10) -> dict:
    """Batch against alone on the scored targets. One process per cell side, so nothing runs before the cell."""
    templates = {r["exact_id"]: (r["lhs"], r["rhs"]) for r in c.read_jsonl(c.R35 / "candidates.jsonl")}
    changed = pd.concat([replay.v1_events(["F2", "Hit"]), replay.events_table(outcomes=["F2", "Hit"])], ignore_index=True)
    plain = replay.v1_events(["F1"])
    plain = plain[plain.q_idx % 16 == 0]        # cheap thinning before hashing; blind to everything but the input number
    parts = []
    scored = set(plain.target_id)
    for name, e in (("changed", changed[changed.target_id.isin(scored)]), ("F1", plain)):
        e = e.assign(h=[c.digest(c.SEED, "cell-check", *map(str, k)) for k in e[replay.CELL].itertuples(index=False, name=None)])
        parts.append(e.sort_values(["target_id", "h"]).groupby("target_id").head(cap).assign(group=name))
    e = pd.concat(parts, ignore_index=True)
    work = [(k, [(x.exact_id, int(x.q_idx), x.outcome, templates[x.exact_id], slots[k[0], int(x.q_idx)]) for x in g.itertuples()], executor)
            for k, g in e.groupby(["db_id", "target_id"])]
    with ProcessPoolExecutor(jobs) as pool:
        rows = pd.DataFrame([r for part in pool.map(cell_job, work, chunksize=4) for r in part], columns=["target_id", "db_id", "q_idx", "exact_id", "batch", "alone"])
    score._write(c.BUILD / "replay/cell_check.parquet", rows, replay.CELL)
    bad = rows[rows.batch != rows.alone]
    return dict(targets=rows.target_id.nunique(), cells=len(rows), by_batch_outcome=dict(Counter(rows.batch)), different=len(bad),
                transitions=dict(Counter(bad.batch + "->" + bad.alone)), targets_different={t: f"{n}/{(rows.target_id == t).sum()}" for t, n in Counter(bad.target_id).items()})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m phase3.exp35de label_probe", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", type=int, default=14)
    args = ap.parse_args(argv)
    executor = score.Executor("G122")
    x = c.read_table(c.BUILD / "cards.parquet")
    slots = replay.load_slots()
    templates = {e: (a, b) for e, a, b in zip(x.exact_id, x.lhs, x.rhs)}
    units = [(a, b, int(q), e, o) for a, b, q, e, o in
             x[["db_id", "mutant_id", "q_idx", "exact_id", "outcome"]].drop_duplicates().itertuples(index=False, name=None)]
    missing = 0
    for db in sorted({u[0] for u in units}):
        have = set(c.read_table(c.B3 / "shards" / db / "texts.parquet", ["sql"]).sql)
        missing += sum(t not in have for u in units if u[0] == db for t in executor.instantiate(templates[u[3]], slots[db, u[2]]))
    with ProcessPoolExecutor(args.jobs) as pool:
        rows = list(pool.map(alone, [(u, templates[u[3]], slots[u[0], u[2]], executor) for u in units]))
        differ = [r for r in rows if set(r["alone"]) != {r["label"]}]
        work = {}
        for r in differ:
            work.setdefault(r["db_id"], []).append((r["mutant_id"], r["q_idx"], r["exact_id"], r["label"]))
        jobs = [(db, u, {(e, q): executor.instantiate(templates[e], slots[db, q]) for _, q, e, _ in u}) for db, u in sorted(work.items())]
        context = [r for part in pool.map(original_context, jobs) for r in part]
    key = ["exact_id", "mutant_id", "db_id", "q_idx"]
    found = {tuple(r[k] for k in key): r for r in context}
    for r in differ:
        r.update(in_context=found[tuple(r[k] for k in key)]["in_context"], sequence=found[tuple(r[k] for k in key)]["sequence"])
    per_label = Counter()
    bad = {tuple(r[k] for k in key) for r in differ}
    for u in x[key].itertuples(index=False, name=None):
        per_label["differs" if (u[0], u[1], u[2], int(u[3])) in bad else "constant_and_equal"] += 1
    summary = dict(distinct_units=len(rows), side_texts_missing=missing, repeats=REPEATS, units_constant_and_equal=len(rows) - len(differ),
                   units_differing=len(differ), labels=dict(per_label), mutants_differing=dict(Counter(r["mutant_id"] for r in differ)),
                   success_labels_differing=int(sum((a, b, d, int(q)) in bad for a, b, d, q, s in x[[*key, "side"]].itertuples(index=False, name=None) if s == "hit")),
                   restored_in_original_order=sum(set(r["in_context"]) == {r["label"]} for r in differ),
                   cards_on_those_mutants=int((x[x.side == "hit"].mutant_id.isin({r["mutant_id"] for r in differ})).sum()),
                   units=[{k: v for k, v in r.items() if k != "exact_id"} | dict(candidate=r["exact_id"][:12]) for r in differ])
    frame = pd.DataFrame([{**{k: r[k] for k in key}, "label": r["label"], "alone": json.dumps(r["alone"]), "in_context": json.dumps(r.get("in_context"))} for r in rows])
    score._write(c.BUILD / "replay/label_probe.parquet", frame, key)
    summary["scored_cells"] = cell_check(executor, slots, args.jobs)
    c.write_json(c.RESULTS / "d1_label_probe.json", summary)
    print(json.dumps(summary["scored_cells"], ensure_ascii=False, indent=1))
    return 0
