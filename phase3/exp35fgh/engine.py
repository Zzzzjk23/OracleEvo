"""Container execution layer: cells, single-run details, confirmations, neutral checks and slot counts.

All judgement reuses the frozen 3.5 code (`score.outcome`, `score.Executor`, `rescore.confirm`). This module adds per
shard fingerprints that cover the inputs, so a changed byte is refused and a deleted shard is the only one re-run.
"""
from __future__ import annotations

import json
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from phase3.exp35 import score

from . import common as c

SIDES = ["ref_l", "ref_r", "mut_l", "mut_r"]
EVENT = c.CELL + ["outcome", *(f"status_{s}" for s in SIDES), *(f"hash_{s}" for s in SIDES), "text_l", "text_r"]
DETAIL = ["run", "order", "outcome", *(f"status_{s}" for s in SIDES), *(f"hash_{s}" for s in SIDES)]


def executor(setups: dict | None = None):
    """The frozen G122 executor. `setups` adds synthetic databases without touching the archived map."""
    ex = score.Executor("G122")
    if setups:
        clash = set(setups) & set(ex.targets)
        if clash:
            raise ValueError(f"synthetic database shadows an archived one: {sorted(clash)}")
        ex.targets = {**ex.targets, **{db: {"setup": list(s)} for db, s in setups.items()}}
    return ex


# ---------------------------------------------------------------- fingerprints
@lru_cache(maxsize=1)
def environment() -> dict:
    """Scoring code and reference build must equal what 3.5 recorded. Mutant hashes are checked per task."""
    old = c.read_json(c.B35 / "score/fingerprint.json")["G122"]
    code = score._code_hashes()
    if code != old["code"]:
        raise ValueError("scoring code differs from the frozen 3.5 run")
    from phase2 import mutant_probe
    ref = c.stamp(mutant_probe.WORK / "base_sqlite3")
    if ref != old["binaries"]["reference"]:
        raise ValueError("reference build differs from the archive")
    return dict(code=code, reference=ref, scoring=score.SCORING, engine=c.stamp(Path(__file__)))


@lru_cache(maxsize=None)
def frozen_binary(target: str) -> str:
    frozen = c.read_json(c.R3 / "freeze.json")["mutants_sha256"]
    from phase2 import divergence
    path = {m["id"]: m["binary"] for m in divergence.load_mutant_records()}[target]
    got = c.stamp(path)
    if got != frozen[target]:
        raise ValueError(f"{target}: mutant build differs from the archive")
    return got


def shard_stamp(db: str, setup: list, work: dict, templates: dict, slots: dict, env: dict | None = None) -> str:
    """Covers setup text, every slot string, every template text, the targets' builds and the code."""
    ids = sorted({e for blocks in work.values() for es, _ in blocks for e in es})
    qs = sorted({q for blocks in work.values() for _, ks in blocks for q in ks})
    body = dict(env=environment() if env is None else env, db=db, setup=setup, templates=[[e, *templates[e]] for e in ids],
                slots=[[q, slots[db, q]] for q in qs], work={t: b for t, b in sorted(work.items())},
                binaries={t: frozen_binary(t) for t in sorted(work)} if env is None else {})
    return c.text_digest(json.dumps(body, sort_keys=True, ensure_ascii=False, default=list))


def finished(path: Path, stamp: str) -> bool:
    """True for an intact shard with this stamp. A shard with another stamp is refused, not silently replaced."""
    mark = path.with_suffix(".done")
    if not mark.exists() or not path.exists():
        return False
    info = c.read_json(mark)
    if info["stamp"] != stamp:
        raise ValueError(f"{path}: existing shard has a different fingerprint, refuse to mix")
    if info["sha256"] != c.stamp(path) or info["expected"] != info["observed"]:
        raise ValueError(f"{path}: shard content differs from its marker")
    return True


# ---------------------------------------------------------------- cells
def digest_of(rows) -> str | None:
    from phase3 import replay
    return replay.result_hash(rows)


def run_db(db: str, work: dict, templates: dict, slots: dict, ex) -> list:
    """work: target -> [(exact ids, q_idx list)]. Each distinct text runs once per program, in digest order."""
    pairs, ref_texts = {}, set()
    for blocks in work.values():
        for ids, qs in blocks:
            for e in ids:
                for q in qs:
                    if (e, q) not in pairs:
                        p = pairs[e, q] = ex.instantiate(templates[e], slots[db, q])
                        if isinstance(p, tuple):
                            ref_texts.update(p)
    ref = ex.ref(db, score._by_digest(ref_texts))
    ref_hash = {t: digest_of(v[1]) for t, v in ref.items()}
    name = {t: c.short(t) for t in ref_texts}
    rows = []
    for target, blocks in sorted(work.items()):
        texts = {t for ids, qs in blocks for e in ids for q in qs if isinstance(pairs[e, q], tuple) for t in pairs[e, q]}
        mut = ex.mut(target, db, score._by_digest(texts))
        mut_hash = {t: digest_of(v[1]) for t, v in mut.items()}
        for ids, qs in blocks:
            for e in ids:
                for q in qs:
                    p = pairs[e, q]
                    if isinstance(p, str):
                        rows.append((e, target, db, q, p, *(None,) * 10))
                        continue
                    a, b = p
                    sides = ref[a], ref[b], mut[a], mut[b]
                    rows.append((e, target, db, q, score.outcome(*sides), *(s[0] for s in sides),
                                 ref_hash[a], ref_hash[b], mut_hash[a], mut_hash[b], name[a], name[b]))
    return rows


def _shard(job) -> dict:
    path, db, work, templates, slots, stamp, setups = job
    start, cpu = time.time(), time.process_time()
    for attempt in (1, 2):
        try:
            rows = run_db(db, work, templates, slots, executor(setups))
            break
        except OSError:
            if attempt == 2:
                raise
    expected = sum(len(ids) * len(qs) for blocks in work.values() for ids, qs in blocks)
    frame = pd.DataFrame(rows, columns=EVENT)
    if len(frame) != expected or frame.duplicated(c.CELL).any():
        raise ValueError(f"{db}: {len(frame)} rows, expected {expected}")
    frame["q_idx"] = frame.q_idx.astype("int32")
    c.write_table(path, frame, c.CELL)
    info = dict(stamp=stamp, sha256=c.stamp(path), expected=expected, observed=len(frame), attempts=attempt,
                seconds=round(time.time() - start, 3), python_cpu_seconds=round(time.process_time() - cpu, 3),
                peak_rss_kib=score._peak_rss(), targets=len(work), outcomes=dict(Counter(frame.outcome)),
                ref_texts=len({*frame.text_l.dropna(), *frame.text_r.dropna()}),
                mut_texts=sum(len({*g.text_l.dropna(), *g.text_r.dropna()}) for _, g in frame.groupby("target_id")),
                mut_status=dict(Counter(pd.concat([frame.status_mut_l, frame.status_mut_r]).dropna())))
    c.write_json(path.with_suffix(".done"), info)
    return info


def run_cells(folder: Path, jobs: dict, templates: dict, slots: dict, workers: int, setups: dict | None = None,
              only: int | None = None) -> dict:
    """jobs: db -> target -> blocks. Skips intact shards. `only` runs just the smallest n shards (pilot)."""
    from phase2 import divergence
    setups = setups or {}
    known = {db: setups[db] if db in setups else divergence._targets()[db]["setup"] for db in jobs}
    size = {db: sum(len(i) * len(q) for b in w.values() for i, q in b) for db, w in jobs.items()}
    order = sorted(jobs, key=lambda x: (-size[x], x))
    order = order[-only:] if only else order
    todo = []
    for db in order:
        own = {k: v for k, v in slots.items() if k[0] == db}
        stamp = shard_stamp(db, known[db], jobs[db], templates, own)
        path = folder / f"{db}.parquet"
        if not finished(path, stamp):
            used = {e for blocks in jobs[db].values() for ids, _ in blocks for e in ids}
            todo.append((path, db, jobs[db], {e: templates[e] for e in used}, own, stamp,
                         {db: setups[db]} if db in setups else None))
    print(f"{folder.name}: {len(order)} shards, {len(order) - len(todo)} cached, {sum(size[j[1]] for j in todo)} cells to run", flush=True)
    start = time.time()
    if todo:
        with ProcessPoolExecutor(workers) as pool:
            for f in as_completed([pool.submit(_shard, j) for j in todo]):
                f.result()
    return dict(summary(folder, order), wall_seconds=round(time.time() - start, 1), ran_now=len(todo), workers=workers)


def summary(folder: Path, names=None) -> dict:
    done = [c.read_json(p) for p in sorted(folder.glob("*.done")) if names is None or p.stem in set(names)]
    total = {k: dict(sum((Counter(x.get(k) or {}) for x in done), Counter())) for k in ("outcomes", "mut_status")}
    return dict(shards=len(done), **{k: sum(x[k] for x in done) for k in ("expected", "observed", "ref_texts", "mut_texts")},
                worker_seconds=round(sum(x["seconds"] for x in done), 1),
                python_cpu_seconds=round(sum(x["python_cpu_seconds"] for x in done), 1),
                peak_rss_kib=max((x["peak_rss_kib"] for x in done), default=0), retried=sum(x["attempts"] > 1 for x in done), **total)


def events(folder: Path, columns=None, where: str = "true") -> pd.DataFrame:
    """All finished shards of one folder, optionally filtered. Works on host and in the container."""
    parts = []
    for p in sorted(folder.glob("*.parquet")):
        info = c.read_json(p.with_suffix(".done"))
        if info["sha256"] != c.stamp(p) or info["expected"] != info["observed"]:
            raise ValueError(f"unfinished shard {p}")
        t = c.read_table(p, columns)
        parts.append(t if where == "true" else t.query(where))
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=columns or EVENT)


# ---------------------------------------------------------------- one pair on its own, forward twice and backward once
def holds_detail(binary: str, setup: list, texts: tuple) -> list:
    """(status, rows) for both queries after a fresh setup. Same reading rules as oracle.holds."""
    from tools import canon
    from tools.run_sql import run_sql
    r = run_sql(binary, [*setup, *texts])
    n = len(setup)
    if r.timed_out or r.returncode is None or r.returncode < 0:
        return [("timeout" if r.timed_out else "crash", None)] * 2
    return [("sql_error", None) if r.errors[n + i] else ("ok", tuple(sorted(canon.rows(r.per_statement[n + i])))) for i in (0, 1)]


def _detail(job) -> list:
    key, pair, setup, mut, ref = job
    out = []
    for i, order in enumerate(c.FROZEN["f"]["detail_runs"]):
        texts = pair if order == "forward" else pair[::-1]
        got = [holds_detail(b, setup, texts) for b in (ref, mut)]
        if order == "backward":
            got = [x[::-1] for x in got]
        sides = [*got[0], *got[1]]
        out.append((*key, i, order, score.outcome(*sides), *(s[0] for s in sides), *(digest_of(s[1]) for s in sides)))
    return out


def details(path: Path, keys: list, templates: dict, slots: dict, ex, workers: int, stamp_extra: str = "") -> pd.DataFrame:
    """keys: sorted (exact_id, target_id, db_id, q_idx). One row per run. Cached as a whole under one stamp."""
    keys = sorted(keys)
    stamp = c.text_digest("detail", stamp_extra, json.dumps([environment(), keys, sorted(templates[e] for e in {k[0] for k in keys})],
                                                            ensure_ascii=False, sort_keys=True))
    cols = c.CELL + DETAIL
    if not finished(path, stamp):
        jobs = []
        for e, t, db, q in keys:
            pair = ex.instantiate(templates[e], slots[db, q])
            if not isinstance(pair, tuple):
                raise ValueError("a detail run needs an instantiable pair")
            jobs.append(((e, t, db, q), pair, ex.targets[db]["setup"], *ex.binaries_for(t)))
        start = time.time()
        with ProcessPoolExecutor(workers) as pool:
            rows = [r for part in pool.map(_detail, jobs, chunksize=8) for r in part]
        frame = pd.DataFrame(rows, columns=cols)
        c.write_table(path, frame, c.CELL + ["run"])
        c.write_json(path.with_suffix(".done"), dict(stamp=stamp, sha256=c.stamp(path), expected=3 * len(keys), observed=len(frame),
                                                     seconds=round(time.time() - start, 2)))
    return c.read_table(path)


# ---------------------------------------------------------------- confirmations and neutral checks
_EX = None


def _keep(ex):
    global _EX
    _EX = ex


def _decide(job):
    kind, key, pair = job
    return kind, key, bool(_EX.confirm(key[1], key[2], pair) if kind == "confirm" else _EX.hardcoded(pair, key[1]))


def decisions(path: Path, kind: str, wanted, templates: dict, slots: dict, ex, workers: int, archives=()) -> dict:
    """kind is 'confirm' (cell keys) or 'neutral' (exact_id, target_id). A cached answer needs identical side texts."""
    names = c.CELL if kind == "confirm" else c.CELL[:2]
    old = {}
    for source, rows in [*archives, ("own", c.read_jsonl(path) if path.exists() else [])]:
        for r in rows:
            key = tuple(r[k] for k in names)
            if r.get("cohort", "G122") == "G122" and r["ok"] is not None and key not in old:
                old[key] = (bool(r["ok"]), r["pair_sha256"], r.get("source", source) if source == "own" else source)
    out, pending = {}, []
    for key in sorted(wanted):
        sha = score._expected_pair_sha("hardcoded" if kind == "neutral" else "confirm", ("G122", *key), templates, slots, score._instantiate)
        if key in old:
            if old[key][1] != sha:
                raise ValueError(f"cached {kind} answer was measured on other texts: {key}")
            out[key] = dict(ok=old[key][0], pair_sha256=sha, source=old[key][2])
        else:
            pair = templates[key[0]]
            pending.append((kind, key, score._instantiate(pair, slots[key[2], key[3]]) if kind == "confirm" else pair))
            out[key] = dict(ok=None, pair_sha256=sha, source="new")
    if pending:
        with ProcessPoolExecutor(workers, initializer=_keep, initargs=(ex,)) as pool:
            for _, key, ok in pool.map(_decide, pending, chunksize=4):
                out[key]["ok"] = ok
    merged = {tuple(r[k] for k in names): r for r in (c.read_jsonl(path) if path.exists() else [])}
    merged.update({k: dict(zip(names, k), **v) for k, v in out.items()})
    c.write_jsonl(path, [merged[k] for k in sorted(merged)])
    return dict(asked=len(out), ran=len(pending), yes=sum(v["ok"] for v in out.values()), by_source=dict(Counter(v["source"] for v in out.values())))


def old_decisions(kind: str) -> list:
    """Answers recorded by 3.5 and 3.5DE, each with the hash of the texts it was measured on."""
    name = "confirm" if kind == "confirm" else "hardcoded"
    return [("35v1", c.read_jsonl(c.B35 / f"score/{name}_cache.jsonl")), ("35de", c.read_jsonl(c.BDE / f"replay/{name}.jsonl"))]


# ---------------------------------------------------------------- counts at the mutated location (reference build only)
def coverage_texts(setup: list, texts: list, with_rows: bool = False) -> tuple[dict, dict, dict]:
    """text -> (forward, backward) sparse vectors on the instrumented reference build, and reference results."""
    from phase2 import divergence as dv, mutant_probe as mp
    from phase3 import replay as old
    from phase3.exp35de import trace
    trace.bindings()
    got = old.run_queries_ex(str(mp.WORK / "base_sqlite3"), setup, texts)
    expect = {t: rows for t, (_, rows) in got.items()}
    fwd, a = dv.coverage(texts, setup, expect)
    bwd, b = dv.coverage(texts[::-1], setup, expect)
    checks = {k: a[k] + b[k] for k in sorted(set(a) | set(b))}
    return {t: (old.sparse(fwd, t), old.sparse(bwd, t)) for t in texts}, got, checks


class Tiers:
    """Frozen rule of 3.5DE for one database: slot by slot, U when a vector is missing or the two orders disagree."""

    def __init__(self, vectors: dict):
        from phase2 import divergence as dv
        from phase3.exp35de import trace
        self.rule, self.vectors = dv.classify, {t: tuple(None if x is None else trace.parse(x) for x in v) for t, v in vectors.items()}
        self.slots = {m: v["slots"] for m, v in c.read_json(dv.SITES_JSON)["mutants"].items()}
        self.side = {}

    def one(self, target: str, text: str):
        key = target, text
        if key not in self.side:
            got = self.vectors.get(text)
            if got is None or None in got:
                self.side[key] = None, "missing_trace"
            else:
                a, b = (tuple(v.get(s, 0) for s in self.slots[target]) for v in got)
                self.side[key] = (a, None) if a == b else (None, "order_unstable")
        return self.side[key]

    def __call__(self, target: str, pair: tuple, bad_mapping: bool) -> tuple[str, str | None]:
        if bad_mapping:
            return "U", "cont_logic"
        if not self.slots[target]:
            return "U", "no_slots"
        (a, x), (b, y) = (self.one(target, t) for t in pair)
        return ("U", x or y) if a is None or b is None else (self.rule(a, b), None)


def blocks_from(frame: pd.DataFrame) -> dict:
    """Cells to db -> target -> blocks of candidates that share one q_idx list."""
    jobs = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for (db, target, e), g in frame.groupby(["db_id", "target_id", "exact_id"], sort=True):
        jobs[db][target][tuple(sorted({int(q) for q in g.q_idx}))].append(e)
    return {db: {t: [(sorted(ids), list(q)) for q, ids in sorted(b.items())] for t, b in w.items()} for db, w in jobs.items()}


def empty_codes(n: int, m: int) -> np.ndarray:
    return np.full((n, m), c.NOT_MEASURED, dtype=np.uint8)
