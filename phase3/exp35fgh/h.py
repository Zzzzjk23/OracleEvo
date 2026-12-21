"""3.5H execution. portfolios (before the lock): frozen five-slot sets, Copy5 sets, and the rebuild of 3.5 scores.
score: Copy5 cells missing from the archive, confirmations, neutral checks. trace: reference counts for every definable cell.
"""
from __future__ import annotations

import argparse
import json
import multiprocessing
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from functools import lru_cache

import numpy as np
import pandas as pd

from . import cohorts as h
from . import common as c
from . import rules

ROOT = c.BUILD / "h"
ROLE_FIELDS = ("exact_id", "struct_id")


# ---------------------------------------------------------------- frozen portfolios
def batch_sets() -> dict:
    """(fold, rep) -> field -> (success side, failure side, old catalog) ids of that batch's eight cards."""
    from phase3.exp35de import data as d
    return {k: d.exposure_tables(cards) for k, cards in d.batches().items()}


def shown_texts() -> dict:
    """(fold, rep, arm) -> what that request's prompt really displayed, as sets of normalized side pairs."""
    import re
    out = {}
    for p in sorted((c.B35 / "private/requests").glob("*.json")):
        r = c.read_json(p)
        sets = {k: {tuple(sorted(re.sub(r"\s+", " ", x).strip() for x in row[1:3])) for row in r["history"][k]} for k in ("success", "failure")}
        out[int(r["fold"]), int(r["rep"]), r["arm"]] = sets["success"], sets["failure"]
    return out


def displayed(pair: tuple, shown: tuple) -> str:
    import re
    key = tuple(sorted(re.sub(r"\s+", " ", x).strip() for x in pair))
    a, b = key in shown[0], key in shown[1]
    return "both" if a and b else "success" if a else "failure" if b else "not_shown"


def candidate_map() -> pd.DataFrame:
    """600 original slots plus the Copy5 members of each batch with their probability of being drawn."""
    from phase3.exp35de import data as d
    v = h.validation().sort_values(["fold", "rep", "arm", "slot"])
    sets, shown, text = batch_sets(), shown_texts(), h.templates()
    rows = []
    for r in v.itertuples():
        ok = bool(r.eligible)
        role = {f: "not_eligible" for f in ROLE_FIELDS}
        show = "not_eligible"
        if ok:
            ids = dict(exact_id=r.exact_id, struct_id=r.struct_id if r.struct_status == "ok" else None)
            role = {f: d.exposure(ids[f], *sets[r.fold, r.rep][f]) for f in ROLE_FIELDS}
            show = displayed(text[r.exact_id], shown[int(r.fold), int(r.rep), r.arm])
        rows.append(dict(fold=int(r.fold), rep=int(r.rep), arm=r.arm, place=int(r.slot), exact_id=r.exact_id if ok else None, struct_id=r.struct_id if ok else None,
                         admission="slot_validation" if ok else "empty", reject_reason=None if ok else r.reason, role_exact=role["exact_id"],
                         role_struct=role["struct_id"], shown=show, novelty=r.novelty if ok else None, draw_probability=1.0))
    size = h.copy_templates().groupby(["fold", "rep"]).size()
    for r in h.copy_templates().itertuples():
        rows.append(dict(fold=int(r.fold), rep=int(r.rep), arm="Copy5", place=int(r.place) + 1, exact_id=r.exact_id, struct_id=r.struct_id, admission="pending",
                         reject_reason=None, role_exact="success", role_struct="success", shown="source", novelty="reuse",
                         draw_probability=c.FROZEN["h"]["copy_slots"] / int(size[r.fold, r.rep])))
    return pd.DataFrame(rows)


def rebuild_scores() -> dict:
    """120 sets, 457 valid slots and 238 templates back to the 2,928 archived target scores."""
    pt = h.pair_table()
    good = {(t, e) for t, e in pt[pt.covers][c.X].itertuples(index=False, name=None)}
    old = c.read_table(c.R35 / "target_scores.parquet")
    old = old[(old.cohort == "G122") & (old.variant == "main") & (old.eligibility == "main")]
    old = {(t, a, int(r)): int(s) for t, a, r, s in old[["target_id", "arm", "rep", "any_strict"]].itertuples(index=False, name=None)}
    fold, sets = h.targets().fold, h.portfolios()
    new = {(t, a, r): int(any((t, e) in good for e in sets[int(fold[t]), r, a])) for t in fold.index for a in c.ARMS for r in range(3)}
    by = {a: sum(v for (_, x, _), v in new.items() if x == a) for a in c.ARMS}
    out = dict(rows=len(new), archived_rows=len(old), different=sum(new[k] != old.get(k) for k in new), strict_by_arm=by,
               strict_targets=len({t for (t, _, _), v in new.items() if v}), valid_slots=sum(map(len, sets.values())),
               templates=len({e for v in sets.values() for e in v}), empty_m0=sum(not sets[f, r, "M0"] for f in range(5) for r in range(3)))
    want = dict(rows=2928, archived_rows=2928, different=0, strict_targets=7, valid_slots=457, templates=238, empty_m0=6,
                strict_by_arm=dict(M0=3, M1=3, M2=4, M3=2, M3S=2, M4=7, M5=2, M5S=1))
    if out != want:
        raise ValueError(f"archived scores are not reproduced: {out}")
    return out


def stage_portfolios() -> dict:
    if (c.RESULTS / "design_lock.json").exists():
        raise SystemExit("the design lock exists, the sets can no longer change")
    m = candidate_map()
    c.write_table(c.BUILD / "candidate_map.parquet", m, ["fold", "rep", "arm", "place"])
    subsets = pd.DataFrame([(f, r, i, j, e, w) for f, r, i, ids, w in h.copy_subsets() for j, e in enumerate(ids)],
                           columns=["fold", "rep", "subset", "member", "exact_id", "weight"])
    c.write_table(c.BUILD / "copy_subsets.parquet", subsets, ["fold", "rep", "subset", "member"])
    size = h.inputs().groupby("fold").size()
    new = {f: sorted(set(g.exact_id) - set(h.fold_pool(int(f)))) for f, g in h.copy_templates().groupby("fold")}
    got = dict(rebuild=rebuild_scores(), copy_subsets=len(h.copy_subsets()), copy_new_cells=int(sum(len(v) * size[f] for f, v in new.items())),
               copy_new_templates={str(f): len(v) for f, v in new.items()}, roles=Counter(m[m.arm.isin(c.HIST)].role_exact), shown=Counter(m[m.arm != "Copy5"].shown),
               shown_by_arm={a: dict(Counter(g.shown)) for a, g in m.groupby("arm")})
    if got["copy_new_cells"] != c.FROZEN["limits"]["copy_cells"]:
        raise ValueError(f"Copy5 cells differ from the design: {got['copy_new_cells']}")
    c.write_json(c.RESULTS / "h_plan.json", got)
    return got


# ---------------------------------------------------------------- matrices
def copy_ids() -> dict:
    """fold -> admitted Copy5 templates. A rejected template leaves its slot empty."""
    from .catalog import admission
    ok = admission()
    return {int(f): sorted(e for e in set(g.exact_id) if ok[e][0]) for f, g in h.copy_templates().groupby("fold")}


@lru_cache(maxsize=1)
def matrices() -> dict:
    """target -> Mat over its fold's eligible templates and Copy5, on the target's whole G122 range."""
    from phase3.exp35de import data as d
    from . import engine
    new = {t: g for t, g in engine.events(ROOT / "cells", [*c.CELL, "outcome"]).groupby("target_id")}
    fold, copies = h.targets().fold, copy_ids()
    out = {}
    for t, old in d.g122().items():
        extra = sorted(set(copies[int(fold[t])]) - set(old.cands))
        ids = sorted([*old.cands, *extra])
        mat = d.Mat(t, ids, old.db, old.q, engine.empty_codes(len(ids), len(old.q)))
        mat.code[mat.rows(old.cands)] = old.code
        if extra and t in new:
            g = new[t]
            d.fill(mat, g.exact_id.tolist(), g.db_id.tolist(), [int(q) for q in g.q_idx], g.outcome.tolist())
        out[t] = mat
    return out


def copy_jobs() -> dict:
    fold, copies = h.targets().fold, copy_ids()
    x = h.inputs()
    jobs = defaultdict(dict)
    for (t, b), g in x.groupby(["target_id", "db_id"]):
        ids = sorted(set(copies[int(fold[t])]) - set(h.fold_pool(int(fold[t]))))
        if ids:
            jobs[b][t] = [(ids, sorted(int(q) for q in g.q_idx))]
    return dict(jobs)


def stage_score(workers: int) -> dict:
    from . import engine
    ex, slots, templates = engine.executor(), h.slots(), h.templates()
    log = dict(cells=engine.run_cells(ROOT / "cells", copy_jobs(), templates, slots, workers))
    hits = {(m.cands[i], t, str(m.db[j]), int(m.q[j])) for t, m in matrices().items() for i, j in zip(*np.nonzero(m.code == c.HIT))}
    log["confirm"] = engine.decisions(ROOT / "confirm.jsonl", "confirm", hits, templates, slots, ex, workers, engine.old_decisions("confirm"))
    log["neutral"] = engine.decisions(ROOT / "neutral.jsonl", "neutral", {k[:2] for k in hits}, templates, slots, ex, workers, engine.old_decisions("neutral"))
    return log


# ---------------------------------------------------------------- counts for every definable cell
def stored_vectors(db: str) -> dict:
    """Archived count vectors of this database from phase 3 and 3.5DE, checked by file hash and build binding."""
    from phase3.exp35de import trace
    out = dict(trace.archived(db))
    tag = c.text_digest(json.dumps(trace.bindings(), sort_keys=True))
    for name in ("texts", "supplement"):
        p = c.BDE / "trace" / name / f"{db}.parquet"
        if p.exists():
            info = c.read_json(p.with_suffix(".done"))
            x = c.read_table(p)
            if info["sha256"] != c.stamp(p) or info["input_hash"] != c.text_digest(tag, db, *_digest_order(x.sql)):
                raise ValueError(f"{p}: archived counts are not bound to this build")
            x = x.dropna()
            out.update({s: (a, b) for s, a, b in zip(x.sql, x.cov_fwd, x.cov_bwd)})
    return out


def _digest_order(texts) -> list:
    from phase3.exp35 import score
    return score._by_digest(texts)


def _trace_db(job) -> dict:
    from phase2 import divergence as dv
    from phase3.exp35 import score
    from . import engine
    path, db, work, templates, slots, stamp = job
    start = time.time()
    pairs = {}
    for _, ids, qs, code in work:
        for i, j in zip(*np.nonzero((code >= c.F1) & (code != c.NOT_MEASURED))):
            k = ids[i], qs[j]
            if k not in pairs:
                pairs[k] = score._instantiate(templates[k[0]], slots[db, k[1]])
    wanted = {t for p in pairs.values() for t in p}
    have = {t: v for t, v in stored_vectors(db).items() if t in wanted}
    need = _digest_order(wanted - have.keys())
    fresh, _, checks = engine.coverage_texts(dv._targets()[db]["setup"], need) if need else ({}, {}, {})
    rule = engine.Tiers({**have, **fresh})
    out, reasons = {}, Counter()
    for n, (t, ids, qs, code) in enumerate(work):
        tier = engine.empty_codes(*code.shape)
        for i, j in zip(*np.nonzero((code >= c.F1) & (code != c.NOT_MEASURED))):
            name, why = rule(t, pairs[ids[i], qs[j]], False)
            tier[i, j] = c.TIER_CODE[name]
            reasons[why or name] += 1
        out[f"m{n}"] = tier
    path.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(path, **out)
    vec = pd.DataFrame([(c.short(t), a, b) for t, (a, b) in sorted(fresh.items())], columns=["text", "cov_fwd", "cov_bwd"])
    if len(vec):
        c.write_table(path.with_suffix(".parquet"), vec, ["text"])
    info = dict(stamp=stamp, sha256=c.stamp(path), expected=sum(int(((w[3] >= c.F1) & (w[3] != c.NOT_MEASURED)).sum()) for w in work),
                observed=sum(reasons.values()), index=[[w[0], w[1], w[2]] for w in work], texts=len(wanted), reused=len(have), measured=len(fresh),
                checks=checks, reasons=dict(reasons), seconds=round(time.time() - start, 2), peak_rss_kib=score._peak_rss())
    c.write_json(path.with_suffix(".done"), info)
    return info


def stage_trace(workers: int) -> dict:
    from phase3.exp35de import trace
    from . import engine
    mats, slots, templates = matrices(), h.slots(), h.templates()
    bad = h.targets().cont_logic
    work = defaultdict(list)
    for t, m in sorted(mats.items()):
        if not bad[t]:
            for db in sorted(set(m.db)):
                col = np.nonzero(m.db == db)[0]
                work[str(db)].append((t, m.cands, [int(q) for q in m.q[col]], m.code[:, col]))
    tag = c.text_digest(json.dumps([trace.bindings(), engine.environment()], sort_keys=True))
    todo = []
    for db, w in work.items():
        own = {k: v for k, v in slots.items() if k[0] == db}
        ids = sorted({e for x in w for e in x[1]})
        stamp = c.text_digest(tag, db, json.dumps([[x[0], x[1], x[2], x[3].tolist()] for x in w]), json.dumps([templates[e] for e in ids], ensure_ascii=False),
                              json.dumps(sorted([k[1], v] for k, v in own.items()), sort_keys=True, ensure_ascii=False))
        path = ROOT / "trace" / f"{db}.npz"
        if not engine.finished(path, stamp):
            todo.append((path, db, w, {e: templates[e] for e in ids}, own, stamp))
    todo.sort(key=lambda x: -sum(y[3].size for y in x[2]))
    start = time.time()
    if todo:
        # spawn: the parent has read parquet with duckdb, and a forked child that reads parquet again can hang
        with ProcessPoolExecutor(workers, mp_context=multiprocessing.get_context("spawn")) as pool:
            for f in as_completed([pool.submit(_trace_db, j) for j in todo]):
                f.result()
    done = [c.read_json(p) for p in sorted((ROOT / "trace").glob("*.done"))]
    checks = sum((Counter(x["checks"]) for x in done), Counter())
    return dict(databases=len(done), ran_now=len(todo), **{k: sum(x[k] for x in done) for k in ("expected", "observed", "texts", "reused", "measured")},
                checks=dict(checks), reasons=dict(sum((Counter(x["reasons"]) for x in done), Counter())), worker_seconds=round(sum(x["seconds"] for x in done), 1),
                wall_seconds=round(time.time() - start, 1), peak_rss_kib=max(x["peak_rss_kib"] for x in done))


@lru_cache(maxsize=1)
def tiers() -> dict:
    """target -> tier codes shaped like its Mat. U for the targets without a reliable mapping, 255 where undefined."""
    from . import engine
    mats = matrices()
    out = {t: engine.empty_codes(*m.code.shape) for t, m in mats.items()}
    for t in h.targets()[h.targets().cont_logic].index:
        out[t][(mats[t].code >= c.F1) & (mats[t].code != c.NOT_MEASURED)] = c.TIER_CODE["U"]
    for p in sorted((ROOT / "trace").glob("*.npz")):
        info = c.read_json(p.with_suffix(".done"))
        if info["sha256"] != c.stamp(p) or info["expected"] != info["observed"]:
            raise ValueError(f"unfinished count shard {p}")
        with np.load(p) as z:
            for n, (t, ids, qs) in enumerate(info["index"]):
                m = mats[t]
                if ids != m.cands:
                    raise ValueError("count shard order")
                col = np.nonzero(m.db == p.stem)[0]
                if [int(q) for q in m.q[col]] != qs:
                    raise ValueError("count shard inputs")
                out[t][:, col] = z[f"m{n}"]
    for t, m in mats.items():
        if ((out[t] == c.NOT_MEASURED) != ((m.code < c.F1) | (m.code == c.NOT_MEASURED))).any():
            raise ValueError(f"{t}: counts do not cover exactly the definable cells")
    return out


@lru_cache(maxsize=1)
def answers() -> tuple[dict, dict]:
    conf = {tuple(r[k] for k in c.CELL): r["ok"] for r in c.read_jsonl(ROOT / "confirm.jsonl")}
    neut = {(r["exact_id"], r["target_id"]): r["ok"] for r in c.read_jsonl(ROOT / "neutral.jsonl")}
    return conf, neut


def decisions(clean: bool) -> pd.DataFrame:
    conf, neut = answers()
    rows = []
    for t, m in matrices().items():
        mask = ~np.isin(m.db, sorted(h.card_dbs())) if clean else np.ones(len(m.q), dtype=bool)
        keys = [(str(b), int(q)) for b, q in zip(m.db[mask], m.q[mask])]
        for e, code in zip(m.cands, m.code[:, mask]):
            first = rules.first_hits(code, keys)
            got = rules.decide(code, keys, {k: conf.get((e, t, *k)) for k in first}, neut.get((e, t)))
            rows.append(dict(scope="Gclean" if clean else "G122", target_id=t, exact_id=e, **{k: v for k, v in got.items() if k != "first"}, first_keys=json.dumps(got["first"])))
    return pd.DataFrame(rows)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m phase3.exp35fgh h", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stage", choices=["portfolios", "score", "trace"], required=True)
    ap.add_argument("--resume", action="store_true", help="reuse intact shards (also the default)")
    ap.add_argument("--jobs", type=int, default=c.FROZEN["limits"]["jobs"])
    a = ap.parse_args(argv)
    if a.stage == "portfolios":
        got = stage_portfolios()
    else:
        c.need_lock("design")
        got = stage_score(a.jobs) if a.stage == "score" else stage_trace(a.jobs)
        c.write_json(c.RESULTS / f"h_{a.stage}_run.json", got)
    print(json.dumps(c.plain(got), ensure_ascii=False)[:3000])
    return 0
