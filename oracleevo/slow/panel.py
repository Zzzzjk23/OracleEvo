"""Scores relations on a fixed set of (target, database, query) cells with the archived strict rule.

A panel file holds {"id", "split", "cells": {handle: {setup_hash: [q_idx, ...]}}, "inputs": {setup_hash: {q_idx: slots}},
"order": {setup_hash: name}}. `order` gives the archived database id, because the first five raw Hits in (db_id, q_idx)
order are the ones that get confirmed. Four results per cell come from this run's own executions, never from an archive.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from phase3.exp35 import score
from phase3.exp35fgh import common as old
from phase3.exp35fgh import rules

from .. import common as c
from .. import pre, specs
from ..audit import review
from ..fast import execute

TRIES = old.FROZEN["confirm_tries"]
INELIGIBLE = "ineligible"


def make(split: str, cells: dict, inputs: dict, order: dict) -> dict:
    """Sorted, JSON-ready panel whose id covers every cell."""
    cells = {h: {s: sorted(int(q) for q in qs) for s, qs in sorted(v.items())} for h, v in sorted(cells.items())}
    used = {s for v in cells.values() for s in v}
    inputs = {s: {str(q): x for q, x in sorted(inputs[s].items(), key=lambda kv: int(kv[0]))} for s in sorted(used)}
    body = dict(split=split, cells=cells, inputs=inputs, order={s: order[s] for s in sorted(used)})
    return dict(body, id=c.short("panel", body, n=16))


def size(panel: dict) -> int:
    return sum(len(q) for v in panel["cells"].values() for q in v.values())


def _cell_job(job) -> tuple[list, dict]:
    """All relations on one database: reference once per distinct reference build, each target once."""
    batch, setup_hash, setup, inputs, work, registry, use_pre, phase = job
    runner = execute.shared_runner()
    runner.take_counts()
    pairs, out = {}, []
    qs = sorted({q for v in work.values() for q in v})
    for spec in batch:
        for q in qs:
            slots = inputs[str(q)]
            p = specs.instantiate(spec, slots)
            if use_pre and p != "missing_slot" and pre.check(spec["pre"], slots):
                p = INELIGIBLE
            pairs[spec["revision"], q] = p
    for handle, wanted in sorted(work.items()):
        info = registry[handle]
        texts = {t for spec in batch for q in wanted if isinstance(p := pairs[spec["revision"], q], tuple) for t in p}
        ref = runner.run(info["reference"], setup_hash, setup, texts, phase + "_reference")
        tgt = runner.run(info["target"], setup_hash, setup, texts, phase, budget=300.0)
        for spec in batch:
            for q in wanted:
                p = pairs[spec["revision"], q]
                if isinstance(p, str):
                    out.append((spec["revision"], handle, q, p, None))
                    continue
                sides = [(r[p[i]][0], r[p[i]][1]) for r in (ref, tgt) for i in (0, 1)]
                result = score.outcome(*sides)
                out.append((spec["revision"], handle, q, result, list(p) if result in ("Hit", "ref_alarm") else None))
    return out, runner.take_counts()


def raw(batch: list, panel: dict, registry: dict, setups, *, jobs: int = 1, use_pre: bool = True, phase: str = "panel", pool=None) -> tuple[dict, dict]:
    """({(revision, handle): {(setup_hash, q): (order key, outcome, pair, setup_hash)}}, costs). No confirmation yet."""
    by_setup = defaultdict(dict)
    for handle, v in panel["cells"].items():
        for s, qs in v.items():
            by_setup[s][handle] = qs
    work = [(batch, s, setups(s), panel["inputs"][s], w, {h: registry[h] for h in w}, use_pre, phase)
            for s, w in sorted(by_setup.items(), key=lambda kv: -sum(map(len, kv[1].values())))]
    costs: Counter = Counter()
    cells = defaultdict(dict)
    for (rows, spent), job in zip((pool.map(_cell_job, work) if pool and len(work) > 1 else map(_cell_job, work)), work):
        for rev, handle, q, result, pair in rows:
            cells[rev, handle][job[1], q] = ((panel["order"][job[1]], q), result, pair, job[1])
        _add(costs, spent)
    return dict(cells), _tree(costs)


def evaluate(batch: list, panel: dict, registry: dict, setups, *, jobs: int = 1, use_pre: bool = True, phase: str = "panel", pool=None,
             keep_codes: bool = False) -> dict:
    """{"verdicts": {revision: {handle: verdict}}, "costs": {...}}. `pool` is an optional executor to reuse."""
    if not batch:
        return dict(verdicts={}, costs={})
    cells, spent = raw(batch, panel, registry, setups, jobs=jobs, use_pre=use_pre, phase=phase, pool=pool)
    costs: Counter = Counter()
    _add(costs, spent)
    by_rev = {s["revision"]: s for s in batch}
    verdicts: dict = {rev: {} for rev in by_rev}            # an empty panel still answers for every relation
    for (rev, h), rows in sorted(cells.items()):
        verdicts[rev][h] = verdict(by_rev[rev], h, list(rows.values()), registry[h], setups, keep_codes, costs)
    return dict(verdicts=verdicts, costs=_tree(costs))


def verdict(spec: dict, handle: str, rows: list, info: dict, setups, keep: bool = False, costs: Counter | None = None) -> dict:
    """The strict rule on one relation and one target, from the given rows alone."""
    rows = sorted(rows, key=lambda r: r[0])
    _, _, v, spent = _verdict((spec, handle, rows, info, keep, {s: setups(s) for _, _, p, s in rows if p is not None}))
    if costs is not None:
        _add(costs, spent)
    return v


def _verdict(job):
    spec, handle, rows, info, keep, setups = job
    spent: Counter = Counter()
    keys = [k for k, _, _, _ in rows]
    code = np.array([old.CODE["missing_slot" if r == INELIGIBLE else r] for _, r, _, _ in rows], dtype=np.uint8)
    where = {k: (pair, s) for k, _, pair, s in rows}
    confirmed = {}
    for k in rules.first_hits(code, keys, TRIES):
        pair, s = where[k]
        confirmed[k] = review.confirm(info["target"], info["reference"], setups[s], pair)
        spent["confirm", "sql"] += 8
    bound = None
    if (code == old.HIT).any():
        bound = review.neutral(spec["lhs"], spec["rhs"], info["target"]["binary"], info["reference"]["binary"])
        spent["confirm", "sql"] += 16
    v = rules.decide(code, keys, confirmed, bound, TRIES)
    first = v.pop("first")
    v.update(n_ineligible=sum(r == INELIGIBLE for _, r, _, _ in rows), first_hits=[list(k) for k in first],
             hit_example=None if not first else dict(setup_hash=where[first[0]][1], sql=where[first[0]][0], key=list(first[0])),
             alarms=[dict(setup_hash=s, sql=p, key=list(k)) for k, r, p, s in rows if r == "ref_alarm"][:3])
    if keep:
        v["codes"] = [[k[0], k[1], r] for k, r, _, _ in rows]
    return spec["revision"], handle, v, spent


def _add(costs: Counter, spent) -> None:
    items = spent.items() if isinstance(spent, Counter) else [((p, m), n) for p, v in spent.items() for m, n in v.items()]
    for k, n in items:
        costs[k] += n


def _tree(costs: Counter) -> dict:
    out: dict = defaultdict(dict)
    for (phase, metric), n in sorted(costs.items()):
        out[phase][metric] = round(n, 6)
    return dict(out)


def covered(verdicts: dict) -> set:
    """Targets with a strict success. The unit is the target, however many inputs hit."""
    return {h for h, v in verdicts.items() if v["covers"]}


def measured(batch: list, panel: dict, registry: dict, setups, folder: Path, *, jobs: int = 1, pool=None, phase: str = "panel") -> tuple[dict, dict]:
    """Like `evaluate`, with one cache file per relation and panel. A relation already measured here is not run again."""
    folder = Path(folder) / panel["id"]
    have, todo = {}, []
    for spec in batch:
        path = folder / f"{spec['revision']}.json"
        if path.exists():
            have[spec["revision"]] = c.read_json(path)["verdicts"]
        else:
            todo.append(spec)
    got = evaluate(todo, panel, registry, setups, jobs=jobs, pool=pool, phase=phase)
    for rev, v in got["verdicts"].items():
        c.write_json(folder / f"{rev}.json", dict(revision=rev, panel=panel["id"], split=panel["split"], verdicts=v))
        have[rev] = v
    return have, got["costs"]


def shelf_folder(panel: dict, registry: dict) -> Path:
    """Where the archived relations' verdicts on this panel live. The name covers the cells, both builds of every target and the
    code that judges, so a verdict is never read for anything but what it was measured on."""
    builds = {h: [registry[h][k]["sha256"] for k in ("target", "reference")] for h in panel["cells"]}
    judge = {k: v for k, v in c.code_hashes().items() if k.startswith(("phase", "refsem", "tools")) or k.endswith(("specs.py", "pre.py", "panel.py", "execute.py", "review.py"))}
    return c.SHELF / c.digest("shelf", panel["id"], builds, judge, c.PROTOCOL)[:24]


def shelf(specs_: list, panel: dict, registry: dict, setups, *, jobs: int = 1, pool=None, step: int = 60) -> tuple[dict, dict]:
    """Verdicts of archived relations on a whole panel. Measured the first time, in steps, so a stop loses little. The one-off
    cost is added up in costs.json next to the verdicts and returned, so whoever measures is charged."""
    folder, out, costs = shelf_folder(panel, registry), {}, Counter()
    for i in range(0, len(specs_), step):
        got, spent = measured(specs_[i:i + step], panel, registry, setups, folder, jobs=jobs, pool=pool, phase="shelf")
        out.update(got)
        if spent:
            _add(costs, spent)
            path, total = folder / "costs.json", Counter()
            _add(total, c.read_json(path) if path.exists() else {})
            _add(total, spent)
            c.write_json(path, _tree(total))
    return out, _tree(costs)


def worker_pool(jobs: int):
    return ProcessPoolExecutor(jobs) if jobs > 1 else None
