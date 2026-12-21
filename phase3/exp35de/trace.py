"""3.5E layer 2. Reference-side Reach of this round's own candidates (design 4.2). Container only.

sample      write strata (N, n, key digest) for every domain, then lock them before any trace is read
measure     reuse archived vectors whose database, build, configuration and full side text match; measure the rest
            on the same instrumented reference build, forward and backward order
supplement  F1-only targets with no reached observation in the sample: every remaining defined cell
Counts at the mutated location on the reference build are a proxy for Reach. They say nothing about internal state.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from functools import lru_cache

import numpy as np
import pandas as pd

from phase3.exp35 import score

from . import common as c
from . import d1
from . import data as d

ROOT = c.BUILD / "trace"
UNIT = ["exact_id", "db_id", "q_idx"]
KEY = ["domain", "exact_id", "target_id", "db_id", "q_idx"]


# ---------------------------------------------------------------- sampling
def hash_order(stage: str, head: tuple, dbs, qs) -> list:
    """Same value as c.digest(SEED, stage, *head, db, q) for every key, sharing the hashed prefix."""
    text = json.dumps([c.SEED, stage, *head], ensure_ascii=False, separators=(",", ":"))[:-1] + ","
    base = hashlib.sha256(text.encode("utf-8"))
    names = {u: json.dumps(str(u), ensure_ascii=False) for u in set(map(str, dbs))}
    out = []
    for b, q in zip(dbs, qs):
        h = base.copy()
        h.update(f"{names[str(b)]},{int(q)}]".encode("utf-8"))
        out.append(h.hexdigest())
    return out


def strata(code: np.ndarray, order: list, cap: int) -> list:
    """[(outcome code, N, chosen positions)]. F2 and Hit are taken whole, F1 as the first min(N, cap) in hash order."""
    out = []
    for k in (c.F1, c.F2, c.HIT):
        pos = np.nonzero(code == k)[0].tolist()
        if pos:
            pos.sort(key=lambda j: (order[j], j))
            out.append((k, len(pos), pos if k != c.F1 else pos[:cap]))
    return out


def target_sample(job: tuple) -> tuple[list, list]:
    """All domains of one target. The hash ignores the domain, so shared cells are measured once."""
    target, b1, b2 = job
    cap = c.FROZEN["trace_f1_cap"]
    full = d.g122()[target]
    mats = [("C", full, full.cands), ("Cclean", d1.clean(target), full.cands)]
    if b1 or b2:
        mats += [("B1", d1.bridge()[target], b1), ("B2", d1.bridge()[target], b2)]
    rows, table = [], []
    cache = {}
    for domain, mat, ids in mats:
        for cid, i in zip(ids, mat.rows(ids)):
            key = cid, len(mat.q)
            if key not in cache:
                cache[key] = hash_order("trace", (cid, target), mat.db, mat.q)
            for k, size, pos in strata(mat.code[i], cache[key], cap):
                name = c.LABELS[k]
                picked = [f"{mat.db[j]}:{mat.q[j]}" for j in pos]
                table.append((domain, target, cid, name, size, len(pos), c.digest(*picked)))
                rows += [(domain, cid, target, str(mat.db[j]), int(mat.q[j]), name, size, len(pos)) for j in pos]
    if not d.targets().cont_logic[target]:
        order = hash_order("cluster", (target,), full.db, full.q)
        pick = sorted(range(len(order)), key=lambda j: (order[j], j))[:c.FROZEN["trace_cluster_inputs"]]
        for j in pick:
            for i in np.nonzero(full.code[:, j] >= c.F1)[0]:
                rows.append(("cluster", full.cands[i], target, str(full.db[j]), int(full.q[j]), c.LABELS[full.code[i, j]], 1, 1))
    return rows, table


def build_sample(jobs: int) -> dict:
    m = c.read_table(c.BUILD / "membership.parquet", ["band", "target_id", "exact_id", "eligible"])
    m = m[m.eligible.astype(bool)]
    ids = {k: sorted(set(g)) for k, g in m[m.band.isin(["B1", "B2"])].groupby(["band", "target_id"]).exact_id}
    d.g122(), d1.bridge()
    work = [(t, ids.get(("B1", t), []), ids.get(("B2", t), [])) for t in sorted(d.g122())]
    with ProcessPoolExecutor(jobs) as pool:
        parts = list(pool.map(target_sample, work, chunksize=2))
    rows, table = [r for a, _ in parts for r in a], [r for _, b in parts for r in b]
    cards = defaultdict(list)
    for (cid, t, db, q), o in d1.card_cells().items():
        if o in ("F1", "F2", "Hit"):
            rows.append(("A", cid, t, db, q, o, 1, 1))
            cards[t, cid, o].append(f"{db}:{q}")
    table += [("A", t, cid, o, len(v), len(v), c.digest(*sorted(v))) for (t, cid, o), v in cards.items()]
    sample = pd.DataFrame(rows, columns=["domain", "exact_id", "target_id", "db_id", "q_idx", "outcome", "N", "n"])
    strata_table = pd.DataFrame(table, columns=["domain", "target_id", "exact_id", "outcome", "N", "n", "key_digest"])
    c.write_table(ROOT / "sample.parquet", sample, KEY)
    c.write_table(ROOT / "strata.parquet", strata_table, ["domain", "target_id", "exact_id", "outcome"])
    total = strata_table.groupby(["domain", "outcome"])[["N", "n"]].sum()
    lock = dict(protocol=c.SPEC, sample_sha256=c.sha256_file(ROOT / "sample.parquet"), strata_sha256=c.sha256_file(ROOT / "strata.parquet"),
                strata=len(strata_table), units=len(sample), physical_units=len(sample[UNIT].drop_duplicates()),
                totals={f"{a}|{b}": dict(N=int(x.N), n=int(x.n)) for (a, b), x in total.iterrows()},
                cluster_units=int((sample.domain == "cluster").sum()))
    c.write_json(c.RESULTS / "trace_lock.json", lock)
    return lock


# ---------------------------------------------------------------- measurement
def side_texts(units: pd.DataFrame) -> dict:
    from . import replay
    templates, slots = d.templates(), replay.load_slots()
    out = {}
    for e, b, q in units[UNIT].drop_duplicates().itertuples(index=False, name=None):
        pair = score._instantiate(templates[e], slots[b, int(q)])
        if not isinstance(pair, tuple):
            raise ValueError("a defined cell has no instance")
        out[e, b, int(q)] = pair
    return out


@lru_cache(maxsize=1)
def bindings() -> dict:
    from phase2 import divergence as dv, mutant_probe as mp
    frozen = c.read_json(c.R3 / "freeze.json")
    got = dict(cov=c.sha256_file(dv.BINARY), sites=c.sha256_file(dv.SITES_TXT), base=c.sha256_file(mp.WORK / "base_sqlite3"))
    want = dict(cov=frozen["binaries_sha256"]["builds/_divcov/cov_sqlite3"], sites=frozen["sites_sha256"],
                base=frozen["binaries_sha256"]["builds/_mutprobe/base_sqlite3"])
    if got != want:
        raise ValueError("instrumented or reference build differs from the archive")
    return got


def archived(db: str) -> dict:
    """Full side text -> (forward, backward). Null means never measured and is skipped, "" is a measured zero vector."""
    from phase2 import divergence as dv
    folder = c.B3 / "shards" / db
    index = c.read_json(c.R3 / "shards_index.json")[db]["sha256"]
    for name in ("texts.parquet", "db_meta.json"):
        if c.sha256_file(folder / name) != index[name]:
            raise ValueError(f"archived shard changed: {db}/{name}")
    if c.read_json(folder / "db_meta.json")["setup"] != dv._targets()[db]["setup"]:
        raise ValueError(f"{db}: setup differs from the archive")
    t = c.read_table(folder / "texts.parquet", ["sql", "cov_fwd", "cov_bwd"]).dropna()
    return {s: (a, b) for s, a, b in zip(t.sql, t.cov_fwd, t.cov_bwd)}


def measure_db(job: tuple) -> tuple:
    """Forward and backward counts for each text, stored sparsely. Failed texts stay null."""
    from phase2 import divergence as dv, mutant_probe as mp
    from phase3 import replay as old
    db, texts, path, stamp = job
    start = time.time()
    setup = dv._targets()[db]["setup"]
    expect = {t: rows for t, (_, rows) in old.run_queries_ex(str(mp.WORK / "base_sqlite3"), setup, texts).items()}
    fwd, c1 = dv.coverage(texts, setup, expect)
    bwd, c2 = dv.coverage(texts[::-1], setup, expect)
    frame = pd.DataFrame([(t, old.sparse(fwd, t), old.sparse(bwd, t)) for t in texts], columns=["sql", "cov_fwd", "cov_bwd"]).astype("string")
    score._write(path, frame, ["sql"])
    info = dict(input_hash=stamp, sha256=c.sha256_file(path), texts=len(texts), seconds=round(time.time() - start, 2),
                checks={k: c1[k] + c2[k] for k in sorted(set(c1) | set(c2))})
    c.write_json(path.with_suffix(".done"), info)
    return db, info


def measure(need: dict, folder, jobs: int) -> tuple[dict, dict]:
    """need: db -> set of texts. Returns {(db, text): (fwd, bwd)} and totals."""
    tag = c.digest(json.dumps(bindings(), sort_keys=True))
    todo, files = [], {}
    for db, texts in sorted(need.items()):
        if texts:
            texts = score._by_digest(texts)
            stamp = c.digest(tag, db, *texts)
            files[db] = folder / f"{db}.parquet"
            if not score._complete(files[db], stamp):
                todo.append((db, texts, files[db], stamp))
    todo.sort(key=lambda x: -len(x[1]))
    with ProcessPoolExecutor(jobs) as pool:
        for f in as_completed([pool.submit(measure_db, j) for j in todo]):
            f.result()
    out, total = {}, Counter()
    for db, path in files.items():
        info = c.read_json(path.with_suffix(".done"))
        total.update(info["checks"], texts=info["texts"])
        total["worker_seconds"] += info["seconds"]
        t = c.read_table(path)
        out.update({(db, s): (None if pd.isna(a) else a, None if pd.isna(b) else b) for s, a, b in zip(t.sql, t.cov_fwd, t.cov_bwd)})
    return out, dict(total)


def parse(text) -> dict:
    return {int(a): int(b) for a, b in (x.split(":") for x in text.split(","))} if text else {}


class Classifier:
    """Archived rule: compare slot by slot; a text whose two orders disagree on this target's slots is unreliable."""

    def __init__(self, vectors: dict):
        from phase2 import divergence as dv
        self.rule = dv.classify
        self.slots = {m: v["slots"] for m, v in c.read_json(dv.SITES_JSON)["mutants"].items()}
        self.parsed = {k: tuple(None if x is None else parse(x) for x in v) for k, v in vectors.items()}
        self.bad_mapping = {m for m, x in zip(*[c.read_table(c.B3 / "tables/mutants.parquet", ["mutant_id", "cont_logic"])[k] for k in ("mutant_id", "cont_logic")]) if x}

    def __call__(self, target: str, db: str, pair: tuple) -> tuple[str, str | None]:
        if target in self.bad_mapping:
            return "U", "cont_logic"
        slots = self.slots[target]
        if not slots:
            return "U", "no_slots"
        sides = []
        for t in pair:
            got = self.parsed.get((db, t))
            if got is None or None in got:
                return "U", "missing_trace"
            a, b = (tuple(v.get(s, 0) for s in slots) for v in got)
            if a != b:
                return "U", "order_unstable"
            sides.append(a)
        return self.rule(*sides), None


def control(texts: dict, old: dict, sample: pd.DataFrame, jobs: int) -> dict:
    """Archived vectors against fresh ones, on units whose two sides are both archived, chosen in hash order."""
    units = [k for k, p in texts.items() if all((k[1], t) in old for t in p)]
    units = sorted(units, key=lambda k: (c.digest(c.SEED, "trace-control", *k), k))[:c.FROZEN["trace_control_units"]]
    need = defaultdict(set)
    for k in units:
        need[k[1]].update(texts[k])
    fresh, total = measure(need, ROOT / "control", jobs)
    a, b = Classifier(old), Classifier(fresh)
    chosen = sample.drop_duplicates(UNIT + ["target_id"]).merge(pd.DataFrame(units, columns=UNIT), on=UNIT)
    out = Counter()
    for e, b_, q, t in chosen[UNIT + ["target_id"]].itertuples(index=False, name=None):
        x, y = a(t, b_, texts[e, b_, int(q)])[0], b(t, b_, texts[e, b_, int(q)])[0]
        out["unavailable" if "U" in (x, y) else "match" if x == y else "conflict"] += 1
    raw = Counter("equal" if fresh[k] == old[k] else "different" for k in fresh)
    return dict(units=len(units), unit_targets=len(chosen), tiers=dict(out), text_vectors=dict(raw), checks=total)


def classify_rows(sample: pd.DataFrame, texts: dict, vectors: dict, source: dict) -> pd.DataFrame:
    rule = Classifier(vectors)
    tiers = [rule(t, b, texts[e, b, int(q)]) for e, t, b, q in sample[["exact_id", "target_id", "db_id", "q_idx"]].itertuples(index=False, name=None)]
    where = [{source.get((b, t), "none") for t in texts[e, b, int(q)]} for e, b, q in sample[UNIT].itertuples(index=False, name=None)]
    return sample[KEY].assign(trace_tier=[a for a, _ in tiers], unknown_reason=[b for _, b in tiers],
                         trace_source=["none" if a == "U" and b == "cont_logic" else w.copy().pop() if len(w) == 1 else "mixed" for (a, b), w in zip(tiers, where)],
                         repeat_stable=[b != "order_unstable" if b != "cont_logic" else None for _, b in tiers])


def run_measure(jobs: int) -> dict:
    lock = c.read_json(c.RESULTS / "trace_lock.json")
    if c.sha256_file(ROOT / "sample.parquet") != lock["sample_sha256"]:
        raise ValueError("sample changed after its lock")
    sample = c.read_table(ROOT / "sample.parquet")
    flagged = c.read_table(c.B3 / "tables/mutants.parquet", ["mutant_id", "cont_logic"])
    use = sample[~sample.target_id.isin(flagged[flagged.cont_logic.astype(bool)].mutant_id)]
    texts = side_texts(sample)
    wanted = {(b, t) for e, b, q in use[UNIT].drop_duplicates().itertuples(index=False, name=None) for t in texts[e, b, int(q)]}
    dbs = sorted({b for b, _ in wanted})
    old = {(db, s): v for db in dbs for s, v in archived(db).items() if (db, s) in wanted}
    check = control(texts, old, use, jobs)
    if check["tiers"].get("conflict"):
        c.write_json(ROOT / "control_conflict.json", check)
        raise SystemExit(f"stable tier conflict with the archive, investigate first: {check}")
    need = defaultdict(set)
    for b, t in wanted:
        if (b, t) not in old:
            need[b].add(t)
    new, total = measure(need, ROOT / "texts", jobs)
    source = {**dict.fromkeys(old, "archive"), **dict.fromkeys(new, "new")}
    frame = classify_rows(sample, texts, {**old, **new}, source)
    for col in ("unknown_reason", "trace_source", "trace_tier"):
        frame[col] = frame[col].astype("string")
    frame["repeat_stable"] = frame.repeat_stable.astype("boolean")
    c.write_table(ROOT / "trace_tiers.parquet", frame, KEY)
    return dict(control=check, texts_needed=len(wanted), texts_archived=len(old), texts_measured=len(new), checks=total,
                tiers=dict(Counter(frame.domain + "|" + frame.trace_tier)))


def merge(save: bool = True) -> pd.DataFrame:
    """Host step: locked sample (N, n, outcome) plus measured tiers. duckdb folds case, so the container never
    touches the N and n columns together. `verify` reads the saved file while it recomputes, so it passes save=False."""
    sample, tiers = pd.read_parquet(ROOT / "sample.parquet"), pd.read_parquet(ROOT / "trace_tiers.parquet")
    out = sample.merge(tiers.drop(columns="protocol"), on=KEY, how="left", validate="1:1")
    if len(tiers) != len(sample) or out.trace_tier.isna().any():
        raise ValueError("measured rows differ from the locked sample")
    out = out.assign(pi=out.n / out.N).sort_values(KEY, kind="stable").reset_index(drop=True)
    if save:
        c.write_table(ROOT / "trace_sample.parquet", out, KEY)
    return out


def supplement(jobs: int) -> dict:
    """Target-level existence only. These rows never enter the sampled event shares."""
    t = d.targets()
    frame = c.read_table(ROOT / "trace_tiers.parquet")
    own = frame[frame.domain == "C"]
    reached = set(own[own.trace_tier.isin(["S", "C", "P"])].target_id)
    f1_only = [m for m, x in d.g122().items() if x.code.max() == c.F1]
    todo = [m for m in f1_only if m not in reached and not t.cont_logic[m]]
    rows = []
    for m in todo:
        mat = d.g122()[m]
        for i, j in zip(*np.nonzero(mat.code >= c.F1)):
            rows.append((mat.cands[i], m, str(mat.db[j]), int(mat.q[j])))
    units = pd.DataFrame(rows, columns=["exact_id", "target_id", "db_id", "q_idx"])
    out = pd.DataFrame(columns=["target_id", "cells", "N", "S", "C", "P", "U"])
    total = {}
    if len(units):
        texts = side_texts(units)
        wanted = {(b, s) for (_, b, _), p in texts.items() for s in p}
        have = {(db, s): v for db in sorted({b for b, _ in wanted}) for s, v in archived(db).items() if (db, s) in wanted}
        for path in sorted((ROOT / "texts").glob("*.parquet")):
            x = c.read_table(path).dropna()
            have.update({(path.stem, s): (a, b) for s, a, b in zip(x.sql, x.cov_fwd, x.cov_bwd) if (path.stem, s) in wanted})
        need = defaultdict(set)
        for b, s in wanted - have.keys():
            need[b].add(s)
        new, total = measure(need, ROOT / "supplement", jobs)
        rule = Classifier({**have, **new})
        tiers = [rule(m, b, texts[e, b, q])[0] for e, m, b, q in units.itertuples(index=False, name=None)]
        out = pd.crosstab(units.target_id, np.array(tiers)).reindex(columns=c.TIERS, fill_value=0).reset_index()
        out.insert(1, "cells", out[c.TIERS].sum(axis=1))
    for k in ["cells", *c.TIERS]:
        out[k] = out[k].astype("int64")
    out["target_id"] = out.target_id.astype("string")
    c.write_table(ROOT / "supplement.parquet", out, ["target_id"])
    return dict(f1_only_targets=len(f1_only), reached_in_sample=len(set(f1_only) & reached),
                unreliable_mapping=sum(bool(t.cont_logic[m]) for m in f1_only), scanned_targets=len(todo), scanned_cells=len(units),
                reached_after_scan=int((out[["S", "C", "P"]].sum(axis=1) > 0).sum()), checks=total)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m phase3.exp35de trace", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--resume", action="store_true", help="reuse verified shards (also the default)")
    ap.add_argument("--jobs", type=int, default=14)
    ap.add_argument("--stage", nargs="+", choices=["sample", "measure", "supplement"], default=["sample", "measure", "supplement"])
    args = ap.parse_args(argv)
    path = c.RESULTS / "trace_summary.json"
    log = c.read_json(path) if path.exists() else {}
    for stage in args.stage:
        start = time.time()
        if stage == "sample" and (c.RESULTS / "trace_lock.json").exists():
            print("sample already locked, kept", flush=True)
            continue
        log[stage] = dict(dict(sample=build_sample, measure=run_measure, supplement=supplement)[stage](args.jobs))
        log[stage]["wall_seconds"] = round(time.time() - start, 1)
        c.write_json(path, log)
        print(stage, json.dumps(c.plain(log[stage]), ensure_ascii=False)[:2500], flush=True)
    return 0
