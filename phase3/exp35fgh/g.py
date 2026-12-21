"""3.5G in three separate processes. reference: synthetic databases, input pool, reference results and counts.
select: ranking from reference files only. score: target programs, given inputs and templates without any strategy name.
"""
from __future__ import annotations

import argparse
import json
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed

import numpy as np
import pandas as pd

from . import cohorts as h
from . import common as c
from . import g_pool as gp
from . import rules

ROOT = c.BUILD / "g"
ENV_OF = {"G14": "ordinary", "G7T": "ordinary", "G5V": "virtual"}
REACHED = ("S", "C", "P")


def groups() -> dict:
    """target -> (group, fold, environment)"""
    p = c.read_table(c.BUILD / "population.parquet")
    p = p[p.g_group.notna()]
    return {t: (g, int(f), ENV_OF[g]) for t, g, f in zip(p.target_id, p.g_group, p.fold)}


def candidate_sets() -> dict:
    """target -> dict(E, copy, old): admitted exact ids. E is the fold's own eligible set, the ranking uses only E."""
    from .catalog import admission
    ok = admission()
    cat = c.read_table(c.BUILD / "catalog.parquet")
    old = sorted(e for e in cat[cat.in_f59.astype(bool)].exact_id if ok[e][0])
    copies = h.copy_templates().groupby("fold").exact_id.agg(lambda x: sorted(e for e in set(x) if ok[e][0])).to_dict()
    return {t: dict(E=h.fold_pool(f), copy=copies[f], old=old) for t, (_, f, _) in groups().items()}


# ---------------------------------------------------------------- input pool (reference build only)
def family_rows(d: gp.Database, setup_hash: str, ran, taken: set) -> tuple[list, list]:
    """All attempts with their reason, and the chosen inputs. `ran` gives two reference runs of a base query."""
    g = c.FROZEN["g"]
    rows, chosen = [], []
    for family in range(g["families"]):
        seen, usable = set(), []
        for attempt in range(g["attempts"]):
            q = gp.make(d, family, attempt)
            why = ("repeat_in_family" if q in seen else "repeat_of_earlier_family" if q in taken else None)
            if why is None:
                seen.add(q)
                if not gp.fits_slots(*q):
                    why = "slot_form"
                else:
                    a, b = ran[gp.base_query(*q)]
                    why = ("base_undefined" if a is None or b is None else "not_deterministic" if a != b else
                           "too_many_rows" if len(a) > g["max_base_rows"] else None)
            row = dict(env=d.env, db_id=d.db_id, setup_hash=setup_hash, scene=d.scene, block=d.block, family=family, attempt=attempt,
                       cols=q[0], from_=q[1], p=q[2], base_rows=None if why else len(a), reason=why)
            rows.append(row)
            if why is None:
                usable.append((c.digest("G.pool", setup_hash, *(x if x is not None else "" for x in q), int(q[2] is not None)), row))
        taken |= seen
        for rank, (_, row) in enumerate(sorted(usable, key=lambda x: x[0])):
            if rank < g["per_family"]:
                chosen.append(row)
            else:
                row["reason"] = "beyond_quota"
    return rows, chosen


def build_pool() -> dict:
    from phase2 import divergence as dv
    from phase3 import common as p3, replay
    from tools.run_sql import run_sql
    from . import engine
    ex = engine.executor()
    rows, setups, twins = [], {}, []
    probe = {m: all(not run_sql(str(b), [f"SELECT key, value FROM {m}('[1,2]')"]).errors[0] for b in (ex.base, dv.BINARY)) for m in c.FROZEN["g"]["virtual_order"]}
    if not probe["json_each"]:
        raise SystemExit(f"built-in virtual tables: {probe}. The generator is fixed to json_each, so G5V must be reported as not supported by this build")
    for env in ("ordinary", "virtual"):
        for d in gp.databases(env):
            setup = list(d.setup)
            setup_hash = c.text_digest(*setup)
            texts = sorted({gp.base_query(*gp.make(d, f, a)) for f in range(c.FROZEN["g"]["families"]) for a in range(c.FROZEN["g"]["attempts"])})
            one, two = replay.run_queries_ex(ex.base, setup, texts), replay.run_queries_ex(ex.base, setup, texts[::-1])
            got, chosen = family_rows(d, setup_hash, {t: (one[t][1], two[t][1]) for t in texts}, set())
            for i, row in enumerate(chosen):
                row["q_idx"], row["q_id"] = i, p3.q_id(d.db_id, row["cols"], row["from_"], row["p"])
            rows += got
            setups[d.db_id] = setup
            if env == "virtual":
                name = d.db_id.replace("virtual", "twin")
                setups[name] = setup
                for row in chosen:
                    cols, from_, p = gp.make(d, row["family"], row["attempt"], twin=True)
                    twins.append(dict(row, env="twin", db_id=name, cols=cols, from_=from_, p=p, q_id=p3.q_id(name, cols, from_, p)))
    pool = pd.DataFrame(rows + twins)
    pool["q_idx"], pool["base_rows"] = pool.q_idx.astype("Int64"), pool.base_rows.astype("Int64")
    c.write_json(ROOT / "setups.json", setups)
    c.write_table(ROOT / "pool.parquet", pool, ["db_id", "family", "attempt"])
    size = pool[pool.q_idx.notna()].groupby(["env", "db_id", "family"]).size()
    return dict(virtual_modules=probe, databases=len(setups), inputs=int(pool.q_idx.notna().sum()), smallest_layer=int(size.min()), short_layers=int((size < c.FROZEN["g"]["per_family"]).sum()),
                empty_base=int((pool[pool.q_idx.notna()].base_rows == 0).sum()), reasons=pool.reason.fillna("chosen").value_counts().to_dict())


def pool_slots(pool: pd.DataFrame) -> dict:
    from phase3.exp35 import score
    return {(r.db_id, int(r.q_idx)): score._slots(r) for r in pool[pool.q_idx.notna()].itertuples()}


# ---------------------------------------------------------------- reference results and counts
def _reference(job) -> dict:
    from phase2 import divergence as dv
    from phase3.exp35 import score
    from phase3.exp35de import trace
    from . import engine
    path, db, setup, slots, per_target, templates, bad, stamp = job
    start = time.time()
    ids = sorted({e for x in per_target.values() for e in x["all"]})
    pairs = {(e, q): score._instantiate(templates[e], s) for e in ids for q, s in slots.items()}
    texts = score._by_digest({t for p in pairs.values() if isinstance(p, tuple) for t in p})
    vectors, ref, checks = engine.coverage_texts(setup, texts)
    tiers = engine.Tiers(vectors)
    state, vec = {}, {t: None if None in v else c.short("|".join(v)) for t, v in vectors.items()}
    for k, p in pairs.items():
        if isinstance(p, str):
            state[k] = p
        else:
            a, b = ref[p[0]][1], ref[p[1]][1]
            state[k] = "ref_unknown" if a is None or b is None else "holds" if a == b else "ref_alarm"
    rows = []
    for t, x in sorted(per_target.items()):
        own = set(x["E"])
        for e in x["all"]:
            for q in slots:
                p = pairs[e, q]
                tier, why = tiers(t, p, t in bad) if isinstance(p, tuple) else ("U", "no_instance")
                rows.append((t, db, q, e, e in own, state[e, q], *((vec[p[0]], vec[p[1]], c.short(p[0]), c.short(p[1])) if isinstance(p, tuple) else (None,) * 4), tier, why))
    frame = pd.DataFrame(rows, columns=["target_id", "db_id", "q_idx", "exact_id", "in_e_fold", "ref_state", "count_hash_l", "count_hash_r",
                                        "text_l", "text_r", "tier", "unknown_reason"])
    c.write_table(path, frame, ["target_id", "db_id", "q_idx", "exact_id"])
    info = dict(stamp=stamp, sha256=c.stamp(path), expected=sum(len(x["all"]) for x in per_target.values()) * len(slots), observed=len(frame),
                texts=len(texts), failed_texts=sum(v[1] is None for v in ref.values()), checks=checks, seconds=round(time.time() - start, 2),
                states=dict(Counter(state.values())), setup_slots=len(dv.setup_slots(setup)), bindings=trace.bindings(), peak_rss_kib=score._peak_rss())
    c.write_json(path.with_suffix(".done"), info)
    return info


def preselection() -> dict:
    """For every input and old Oracle: the single subpair phase3.tables.preselect would run. Uses ids and texts only."""
    from phase3 import common as p3, tables
    from phase3.exp35 import score
    pool, slots = c.read_table(ROOT / "pool.parquet"), pool_slots(c.read_table(ROOT / "pool.parquet"))
    known = h.known()
    known = known[known.in_panel32.astype(bool)]
    rows = []
    for r in pool[pool.q_idx.notna() & pool.env.ne("twin")].itertuples():
        for oracle, g in known.groupby("source_key"):
            best = {}
            for k in g.sort_values("sub_idx").itertuples():
                pair = score._instantiate((k.lhs, k.rhs), slots[r.db_id, int(r.q_idx)])
                if isinstance(pair, tuple):
                    best.setdefault(tables.one_hash(r.db_id, r.q_id, oracle, p3.pair_id(r.db_id, *pair)), k.exact_id)
            rows.append((r.db_id, int(r.q_idx), oracle, best[min(best)] if best else None))
    x = pd.DataFrame(rows, columns=["db_id", "q_idx", "oracle", "exact_id"])
    c.write_table(ROOT / "preselect.parquet", x, ["db_id", "q_idx", "oracle"])
    return dict(rows=len(x), without_subpair=int(x.exact_id.isna().sum()), oracles=x.oracle.nunique())


def measure_reference(workers: int) -> dict:
    from . import engine
    from phase2 import divergence as dv
    from phase3.exp35de import trace
    pool, setups = c.read_table(ROOT / "pool.parquet"), c.read_json(ROOT / "setups.json")
    slots, templates = pool_slots(pool), h.templates()
    sets, who = candidate_sets(), groups()
    bad = set(h.targets()[h.targets().cont_logic].index)
    tag = c.text_digest(json.dumps([trace.bindings(), engine.environment(), c.stamp(dv.__file__)], sort_keys=True))
    todo = []
    for db in sorted(setups):
        env = db.split("-")[1]
        mine = {t: dict(E=sets[t]["E"], all=sorted({*sets[t]["E"], *sets[t]["copy"], *sets[t]["old"]}))
                for t, (_, _, e) in who.items() if e == ("virtual" if env == "twin" else env)}
        own = {q: s for (b, q), s in slots.items() if b == db}
        stamp = c.text_digest(tag, db, json.dumps([setups[db], own, mine, sorted(templates[e] for e in {e for x in mine.values() for e in x["all"]})],
                                                  sort_keys=True, ensure_ascii=False))
        path = ROOT / "ref" / f"{db}.parquet"
        if not engine.finished(path, stamp):
            todo.append((path, db, setups[db], own, mine, templates, bad, stamp))
    start = time.time()
    if todo:
        with ProcessPoolExecutor(min(workers, 8)) as pool_:
            for f in as_completed([pool_.submit(_reference, j) for j in todo]):
                f.result()
    done = {p.stem: c.read_json(p) for p in sorted((ROOT / "ref").glob("*.done"))}
    checks = sum((Counter(x["checks"]) for x in done.values()), Counter())
    out = dict(databases=len(done), rows=sum(x["observed"] for x in done.values()), texts=sum(x["texts"] for x in done.values()),
               failed_texts=sum(x["failed_texts"] for x in done.values()), checks=dict(checks), ran_now=len(todo),
               worker_seconds=round(sum(x["seconds"] for x in done.values()), 1), wall_seconds=round(time.time() - start, 1),
               peak_rss_kib=max(x["peak_rss_kib"] for x in done.values()))
    if checks["result_mismatch"]:
        raise SystemExit(f"counting build returns other rows than the reference build: {out}")
    return out


def archived_texts() -> dict:
    """G7T calibration: archived old texts that reached the location, measured again on their own databases."""
    from phase2 import divergence as dv
    from phase3.exp35de import trace
    from . import engine
    slots = {m: v["slots"] for m, v in c.read_json(dv.SITES_JSON)["mutants"].items()}
    x = h.inputs()
    rows = []
    cache = {}
    for t in sorted(t for t, (g, _, _) in groups().items() if g == "G7T"):
        found = []
        for db in sorted(set(x[x.target_id == t].db_id)):
            if db not in cache:
                cache[db] = trace.archived(db)
            for s, (a, b) in cache[db].items():
                va, vb = (tuple(trace.parse(v).get(k, 0) for k in slots[t]) for v in (a, b))
                if any(va) and va == vb:
                    found.append((c.digest("G.archive", t, db, s), db, s, va))
        rows += [(t, db, s, v, len(found)) for _, db, s, v in sorted(found)[:c.FROZEN["g"]["archive_texts_per_target"]]]
    need = defaultdict(set)
    for _, db, s, _, _ in rows:
        need[db].add(s)
    fresh = {}
    for db, texts in sorted(need.items()):
        vec, ref, _ = engine.coverage_texts(dv._targets()[db]["setup"], sorted(texts))
        fresh.update({(db, s): (vec[s], ref[s][0]) for s in texts})
    out = []
    for t, db, s, old, n in rows:
        (a, b), status = fresh[db, s]
        va, vb = (None if v is None else tuple(trace.parse(v).get(k, 0) for k in slots[t]) for v in (a, b))
        out.append(dict(target_id=t, db_id=db, text=c.short(s), archived_reaching=n, status=status, stable=va is not None and va == vb,
                        equal=va == old, reached=bool(va and any(va))))
    frame = pd.DataFrame(out)
    c.write_table(ROOT / "archive_recheck.parquet", frame, ["target_id", "db_id", "text"])
    return dict(targets=frame.target_id.nunique(), texts=len(frame), equal=int(frame.equal.sum()), reached=int(frame.reached.sum()),
                defined=int((frame.status == "ok").sum()))


# ---------------------------------------------------------------- selection (reference files only)
def layers(pool: pd.DataFrame) -> dict:
    """(env, db, family) -> {q_idx: q_id}"""
    p = pool[pool.q_idx.notna() & pool.env.ne("twin")]
    return {(e, b, int(f)): {int(q): i for q, i in zip(g.q_idx, g.q_id)} for (e, b, f), g in p.groupby(["env", "db_id", "family"])}


def score_table(ref: pd.DataFrame, halves: dict) -> pd.DataFrame:
    """Numerators per (target, input) over the fold's own eligible templates. An unknown tier never counts as reached."""
    x = ref[ref.in_e_fold.astype(bool)].drop_duplicates(["target_id", "db_id", "q_idx", "exact_id"])
    ok = x.ref_state.eq("holds")
    reach = ok & x.tier.isin(REACHED)
    half = x.exact_id.map(halves)
    y = pd.DataFrame(dict(target_id=x.target_id, db_id=x.db_id, q_idx=x.q_idx.astype(int), n_e=1, n_valid=ok.astype(int), n_reach=reach.astype(int),
                          n_unknown=(ok & x.tier.eq("U")).astype(int), n_reach_0=(reach & half.eq(0)).astype(int), n_reach_1=(reach & half.eq(1)).astype(int)))
    out = y.groupby(["target_id", "db_id", "q_idx"], as_index=False).sum()
    texts = x[ok].assign(v=x.text_l + x.text_r).groupby(["target_id", "db_id", "q_idx"]).v.nunique()
    return out.merge(texts.rename("n_distinct_pairs").reset_index(), how="left").fillna({"n_distinct_pairs": 0}).astype({"n_distinct_pairs": int})


def half_of(e: str, struct) -> int:
    return int(c.digest("G.half", struct or e), 16) % 2


def choose(pool: pd.DataFrame, scores: pd.DataFrame, who: dict) -> pd.DataFrame:
    """Every layer of every strategy with its full ranking. R is shared by all targets of one environment."""
    g = c.FROZEN["g"]
    rows = []
    layer = layers(pool)
    for (env, db, fam), ids in sorted(layer.items()):
        for j in range(g["random_draws"]):
            ties = {q: c.digest("G.random", env, db, fam, j, i) for q, i in ids.items()}
            top = rules.drawn(ties, len(ties))
            k = min(g["pick"], len(top))
            rows += [(env, "*", db, fam, "R", j, q, ids[q], ties[q], 0, r, k, r < k, False, False) for r, q in enumerate(top)]
    by = {t: s.set_index(["db_id", "q_idx"]) for t, s in scores.groupby("target_id")}
    for t, (_, _, env) in sorted(who.items()):
        for (e, db, fam), ids in sorted(layer.items()):
            if e != env:
                continue
            ties = {q: c.digest("G.tie", env, db, fam, i) for q, i in ids.items()}
            part = by[t].loc[db]
            for name, col in (("L", "n_reach"), ("V", "n_valid"), ("H0", "n_reach_0"), ("H1", "n_reach_1")):
                value = {q: int(part.at[q, col]) for q in ids}
                top = rules.ranked(value, ties, len(ids))
                k = min(g["pick"], len(top))
                edge = value[top[k - 1]] if k else 0
                tied = k < len(top) and value[top[k]] == edge
                rows += [(env, t, db, fam, name, 0, q, ids[q], ties[q], value[q], r, k, r < k, tied, not any(value.values())) for r, q in enumerate(top)]
    return pd.DataFrame(rows, columns=["env", "target_id", "db_id", "family", "strategy", "draw", "q_idx", "q_id", "tie_key", "score", "rank",
                                       "quota", "selected", "tie_at_edge", "all_zero_layer"])


def stage_select() -> dict:
    """Opens pool and reference files only. No path of this function leads to a target-program result."""
    pool = c.read_table(ROOT / "pool.parquet")
    halves = {e: half_of(e, s) for e, s in h.structs().items()}
    parts, features = [], []
    for p in sorted((ROOT / "ref").glob("*.parquet")):
        if c.read_json(p.with_suffix(".done"))["sha256"] != c.stamp(p):
            raise ValueError(f"{p}: reference shard changed")
        ref = c.read_table(p)
        parts.append(score_table(ref, halves))
        features.append(ref.merge(parts[-1][[*c.K, "n_e", "n_valid", "n_reach", "n_unknown"]], on=c.K, validate="many_to_one"))
    features = pd.concat(features, ignore_index=True)
    if any(x.startswith(("mut", "target_s", "outcome", "hit")) for x in features.columns):
        raise ValueError("a target-program column reached the selection stage")
    c.write_table(ROOT / "ref_features.parquet", features, [*c.K, "exact_id"])
    scores = pd.concat(parts, ignore_index=True)
    c.write_table(ROOT / "ref_scores.parquet", scores, c.K)
    who = groups()
    chosen = choose(pool, scores[~scores.db_id.str.contains("twin")], who)
    c.write_table(ROOT / "selections.parquet", chosen, ["env", "target_id", "db_id", "family", "strategy", "draw", "q_idx"])
    sel = chosen[chosen.selected]
    tasks = []
    for t, (_, _, env) in who.items():
        x = sel[(sel.env == env) & sel.target_id.isin(["*", t])][["db_id", "q_idx"]].drop_duplicates()
        tasks.append(x.assign(target_id=t))
    tasks = pd.concat(tasks).sort_values(c.K, ignore_index=True)
    sets = candidate_sets()
    c.write_table(ROOT / "tasks.parquet", tasks[c.K], c.K)
    ids = pd.DataFrame([(t, e) for t, s in sorted(sets.items()) for e in sorted({*s["E"], *s["copy"], *s["old"]})], columns=c.X)
    c.write_table(ROOT / "task_templates.parquet", ids, c.X)
    size = tasks.groupby("target_id").size()
    n = ids.groupby("target_id").size()
    return dict(targets=len(who), target_inputs=len(tasks), cells=int((size * n.reindex(size.index)).sum()),
                zero_layers=int(chosen[(chosen.strategy == "L") & (chosen["rank"] == 0)].all_zero_layer.sum()),
                layers=int(((chosen.strategy == "L") & (chosen["rank"] == 0)).sum()),
                edge_ties={s: int(chosen[(chosen.strategy == s) & (chosen["rank"] == 0)].tie_at_edge.sum()) for s in ("L", "V")},
                targets_never_reached=sorted(t for t, x in scores[~scores.db_id.str.contains("twin")].groupby("target_id") if x.n_reach.sum() == 0))


# ---------------------------------------------------------------- blind scoring
def snapshot(binary: str, setup: list, tables: list) -> tuple | None:
    """Catalog text, every table and every setup error, read twice. None when anything is unreadable or unstable."""
    from tools.run_sql import run_sql
    reads = ["SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY 1, 2", *(f'SELECT * FROM "{t}" ORDER BY rowid' for t in tables)]
    got = []
    for _ in range(2):
        r = run_sql(binary, [*setup, *reads])
        if r.timed_out or r.returncode is None or r.returncode < 0 or any(r.errors[len(setup):]):
            return None
        got.append((tuple(r.errors[:len(setup)]), tuple(r.per_statement[len(setup):])))
    return got[0] if got[0] == got[1] else None


def _setup_job(job):
    key, binary, ref, setup, tables = job
    a, b = snapshot(ref, setup, tables), snapshot(binary, setup, tables)
    return (*key, "reference_unstable" if a is None else "target_unstable" if b is None else "equal" if a == b else "different")


def stage_score(workers: int, pilot: bool) -> dict:
    """Works through tasks.parquet and task_templates.parquet. Strategy names are never loaded here."""
    from . import engine
    lock = c.need_lock("selection")
    setups = {db: s for db, s in c.read_json(ROOT / "setups.json").items() if "twin" not in db}
    slots = pool_slots(c.read_table(ROOT / "pool.parquet", ["db_id", "q_idx", "q_id", "cols", "from_", "p"]))
    tasks = c.read_table(ROOT / "tasks.parquet")
    ids = c.read_table(ROOT / "task_templates.parquet").groupby("target_id").exact_id.agg(list).to_dict()
    jobs, templates = defaultdict(dict), h.templates()
    for (db, t), g in tasks.groupby(["db_id", "target_id"]):
        jobs[db][t] = [(sorted(ids[t]), sorted(int(q) for q in g.q_idx))]
    ex = engine.executor(setups)
    tables = {db: sorted(s.split('"')[1] for s in x if s.startswith("CREATE TABLE")) for db, x in setups.items()}
    checks = [((t, db), str(ex.binaries_for(t)[0]), ex.base, setups[db], tables[db]) for db in jobs for t in jobs[db]]
    with ProcessPoolExecutor(workers) as pool_:
        state = pd.DataFrame(list(pool_.map(_setup_job, checks, chunksize=2)), columns=["target_id", "db_id", "setup_state"])
    c.write_table(ROOT / "setup_state.parquet", state, ["target_id", "db_id"])
    cells = engine.run_cells(ROOT / "cells", dict(jobs), templates, slots, workers, setups, only=1 if pilot else None)
    log = dict(selection_lock=lock["digest"], setup_states=state.setup_state.value_counts().to_dict(), cells=cells)
    if pilot:
        return log
    ev = engine.events(ROOT / "cells", [*c.CELL, "outcome"], "outcome == 'Hit'")
    hits = {(e, t, b, int(q)) for e, t, b, q in ev[c.CELL].itertuples(index=False, name=None)}
    log["confirm"] = engine.decisions(ROOT / "confirm.jsonl", "confirm", hits, templates, slots, ex, workers)
    log["neutral"] = engine.decisions(ROOT / "neutral.jsonl", "neutral", {k[:2] for k in hits}, templates, slots, ex, workers, engine.old_decisions("neutral"))
    return log


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m phase3.exp35fgh g", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stage", choices=["reference", "select", "score"], required=True)
    ap.add_argument("--resume", action="store_true", help="reuse intact shards (also the default)")
    ap.add_argument("--jobs", type=int, default=c.FROZEN["limits"]["jobs"])
    ap.add_argument("--pilot", action="store_true", help="score only the smallest locked shard first")
    a = ap.parse_args(argv)
    c.need_lock("design")
    if a.stage == "reference":
        if (c.RESULTS / "selection_lock.json").exists():
            raise SystemExit("the selection lock exists, the pool can no longer change")
        got = dict(pool=build_pool())
        got.update(preselection=preselection(), reference=measure_reference(a.jobs), archive=archived_texts())
    elif a.stage == "select":
        if (c.RESULTS / "selection_lock.json").exists():
            raise SystemExit("the selection lock exists")
        got = stage_select()
    else:
        got = stage_score(a.jobs, a.pilot)
    c.write_json(c.RESULTS / f"g_{a.stage}{'_pilot' if a.pilot else ''}_run.json", got)
    print(json.dumps(c.plain(got), ensure_ascii=False)[:3000])
    return 0
