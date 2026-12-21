"""replay --stage pilot (container): 1,000 archived cells and 500 archived tiers measured again before any new cell."""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict

import pandas as pd

from . import cohorts as h
from . import common as c

ROOT = c.BUILD / "pilot"


def check_cells(workers: int) -> dict:
    from . import engine
    x = c.read_table(c.BUILD / "pilot_cells.parquet")
    slots, templates = h.slots(), h.templates()
    run = engine.run_cells(ROOT / "cells", engine.blocks_from(x), templates, slots, workers)
    j = x.merge(engine.events(ROOT / "cells"), on=c.CELL, validate="one_to_one")
    if len(j) != len(x):
        raise ValueError("pilot cells missing")
    j["old"] = [c.LABELS[int(k)] for k in j.code]
    bad = j[j.old != j.outcome]
    alone = []
    if len(bad):                                          # a conflict is looked at one cell at a time before anything else
        ex = engine.executor()
        for r in bad.itertuples():
            rows = engine.run_db(r.db_id, {r.target_id: [([r.exact_id], [int(r.q_idx)])]}, templates, slots, ex)
            alone.append(dict(exact_id=r.exact_id, target_id=r.target_id, db_id=r.db_id, q_idx=int(r.q_idx), archived=r.old, batch=r.outcome, alone=rows[0][4]))
    defined = {"F1", "F2", "Hit", "ref_alarm"}
    return dict(run=run, cells=len(j), equal=len(j) - len(bad), states=dict(Counter(j.old)), conflicts=alone,
                blocking=[a for a in alone if {a["archived"], a["batch"]} <= defined])


def check_tiers() -> dict:
    """Counts of the same texts measured again on the instrumented reference build, forward and backward."""
    from phase2 import divergence as dv
    from phase3.exp35 import score
    from . import engine
    x = c.read_table(c.BUILD / "pilot_tiers.parquet")
    slots, templates = h.slots(), h.templates()
    need, pairs = defaultdict(set), {}
    for e, _, b, q in x[c.CELL].itertuples(index=False, name=None):
        pairs[e, b, int(q)] = score._instantiate(templates[e], slots[b, int(q)])
        need[b].update(pairs[e, b, int(q)])
    rule = {}
    for db, texts in sorted(need.items()):
        vectors, _, _ = engine.coverage_texts(dv._targets()[db]["setup"], score._by_digest(texts))
        rule[db] = engine.Tiers(vectors)
    got = [rule[b](t, pairs[e, b, int(q)], False)[0] for e, t, b, q in x[c.CELL].itertuples(index=False, name=None)]
    same = [a == b for a, b in zip(got, x.trace_tier)]
    return dict(cells=len(x), equal=sum(same), tiers=x.trace_tier.value_counts().to_dict(),
                different=[list(map(str, k)) + [old, new] for k, old, new, ok in zip(x[c.CELL].itertuples(index=False, name=None), x.trace_tier, got, same) if not ok])


UNSTABLE = "mech2:sqlite3Select#036"      # the only program whose answer changed between identical runs in the pilot


def check_unstable(repeats: int = 3) -> dict:
    """Every H cell where the unstable program gave no answer in its batch, run alone. Scores are not changed: this bounds what they could hide."""
    from phase3.exp35 import score
    from . import engine, h as hist, portfolio
    slots, templates, ex = h.slots(), h.templates(), engine.executor()
    m = hist.matrices()[UNSTABLE]
    unknown = c.LABELS.index("target_unknown")
    fold = int(h.population().set_index("target_id").fold[UNSTABLE])
    used = defaultdict(set)
    for arm, _, _, _, ids in portfolio.sets_of(fold):
        for e in ids:
            used[e].add(arm)
    rows = []
    for i, e in enumerate(m.cands):
        for j in (m.code[i] == unknown).nonzero()[0]:
            db, q = str(m.db[j]), int(m.q[j])
            alone = [engine.run_db(db, {UNSTABLE: [([e], [q])]}, templates, slots, ex)[0][4] for _ in range(repeats)]
            rows.append(dict(exact_id=e, target_id=UNSTABLE, db_id=db, q_idx=q, arms=";".join(sorted(used[e])), alone=";".join(alone),
                             confirm=bool(ex.confirm(UNSTABLE, db, score._instantiate(templates[e], slots[db, q]))) if "Hit" in alone else None,
                             pair_ref_alarms=int((m.code[i] == c.ALARM).sum()), pair_hits_in_batch=int((m.code[i] == c.HIT).sum())))
    frame = pd.DataFrame(rows, columns=["exact_id", "target_id", "db_id", "q_idx", "arms", "alone", "confirm", "pair_ref_alarms", "pair_hits_in_batch"])
    c.write_csv(c.RESULTS / "h_unstable.csv", frame, c.CELL)
    can = frame[frame.alone.str.contains("Hit") & (frame.pair_ref_alarms == 0) & (frame.pair_hits_in_batch == 0)]
    return dict(target=UNSTABLE, cells=len(frame), repeats=repeats, alone=dict(Counter(frame.alone)), cells_in_sets=int((frame.arms != "").sum()),
                hits_alone=int(frame.alone.str.contains("Hit").sum()), pairs_that_could_turn_strict=sorted(set(can.exact_id)),
                arms_that_could_gain=sorted({a for x in can.arms for a in x.split(";") if a}))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m phase3.exp35fgh replay", description=__doc__)
    ap.add_argument("--stage", choices=["pilot", "unstable"], required=True)
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--resume", action="store_true", help="reuse intact shards (also the default)")
    a = ap.parse_args(argv)
    c.need_lock("design")
    if a.stage == "unstable":
        got = check_unstable()
        c.write_json(c.RESULTS / "h_unstable.json", got)
        print(json.dumps(c.plain(got), ensure_ascii=False)[:2500])
        return 0
    got = dict(cells=check_cells(a.jobs), tiers=check_tiers())
    got["passed"] = not got["cells"]["blocking"] and not got["tiers"]["different"]
    c.write_json(c.RESULTS / "pilot.json", got)
    print(json.dumps(c.plain(got), ensure_ascii=False)[:2500])
    return 0 if got["passed"] else 1
