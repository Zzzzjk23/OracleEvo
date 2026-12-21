"""catalog --stage list: exact templates, sources, Copy5 sets. --stage validate (container): admission of unverified ones."""
from __future__ import annotations

import argparse
import time
from concurrent.futures import ProcessPoolExecutor

import pandas as pd

from . import cohorts as h
from . import common as c

FOLDER = c.BUILD / "validation"


def build_list() -> dict:
    cat = h.catalog()
    c.write_table(c.BUILD / "catalog.parquet", cat, ["exact_id"])
    k = h.known()
    panel = k[k.in_panel32][["source_key", "sub_idx", "exact_id", "struct_id"]]
    c.write_table(c.BUILD / "panel_sources.parquet", panel, ["source_key", "sub_idx"])
    copies = h.copy_templates()
    c.write_table(c.BUILD / "copy_templates.parquet", copies, ["fold", "rep", "place"])
    out = dict(exact_templates=len(cat), f59=int(cat.in_f59.sum()), f59_structures=cat[cat.in_f59].struct_id.nunique(),
               panel_slots=len(panel), expand=int(cat.in_expand.sum()), copy=int(cat.in_copy.sum()),
               copy_batch_sizes={str(a): int(b) for a, b in copies.groupby(["fold", "rep"]).size().value_counts().items()},
               copy_subsets=len(h.copy_subsets()), evidence=cat.evidence.value_counts().to_dict())
    want = dict(f59=59, f59_structures=55, panel_slots=67, expand=223, copy=15, copy_batch_sizes={"6": 8, "7": 7}, copy_subsets=195)
    if any(out[a] != b for a, b in want.items()):
        raise ValueError(f"catalog differs from the design: {out}")
    return out


def _validate(job) -> dict:
    from phase3.exp35 import structid, validate
    e, lhs, rhs = job
    start = time.time()
    if structid.exact_id(lhs, rhs) != e:
        raise ValueError("template identity")
    row = dict(exact_id=e, static_reason=None, trivial=None, verdict=None, cases=0, cases_run=0, counterexamples=0, eligible=False)
    reason, info = validate.static_check("archived", lhs, rhs)
    if reason:
        row.update(static_reason=reason, reason=reason)
    elif info["trivial"]:
        row.update(trivial=True, reason="trivial")
    else:
        row.update(trivial=False, **validate.falsify_one(e, "archived", lhs, rhs))
        row["eligible"] = row["verdict"] == "passed" and row["cases_run"] > 0
        row["reason"] = None if row["eligible"] else "no_cases_run" if row["verdict"] == "passed" else row["verdict"]
    return dict(row, seconds=round(time.time() - start, 3))


def run_validation(workers: int) -> dict:
    """Unverified templates only. Old slot evidence is re-run for F59 and Copy5 as a control, never to overrule it."""
    c.need_lock("design")
    cat = c.read_table(c.BUILD / "catalog.parquet")
    from phase3.exp35 import validate
    tag = c.text_digest(c.stamp(validate.__file__), c.stamp(c.REPO_ROOT / "phase2/falsifier.py"), c.stamp(validate._latest()))
    if c.stamp(validate._latest()) != c.read_json(c.R35 / "freeze2.json")["latest_sha256"]:
        raise ValueError("validator build differs from 3.5")
    todo, got = [], {}
    for r in cat[cat.evidence.eq("to_validate") | cat.in_f59.astype(bool) | cat.in_copy.astype(bool)].itertuples():
        path = FOLDER / f"{r.exact_id}.json"
        stamp = c.text_digest(tag, r.lhs, r.rhs)
        if path.exists():
            old = c.read_json(path)
            if old["stamp"] != stamp:
                raise ValueError(f"{path}: validated under another configuration")
            got[r.exact_id] = old
        else:
            todo.append((path, stamp, (r.exact_id, r.lhs, r.rhs)))
    start = time.time()
    with ProcessPoolExecutor(workers) as pool:
        for (path, stamp, job), row in zip(todo, pool.map(_validate, [j for _, _, j in todo])):
            got[job[0]] = dict(row, stamp=stamp)
            c.write_json(path, got[job[0]])
    v = h.validation()
    slot = {e: g for e, g in v[v.verdict.notna()].groupby("exact_id")}
    rows, conflict = [], []
    for r in cat.itertuples():
        new = got.get(r.exact_id)
        if r.evidence == "slot_validation":
            s = slot[r.exact_id].iloc[0]
            rows.append(dict(exact_id=r.exact_id, evidence="slot_validation", eligible=True, reason=None, verdict="passed", static_reason=None,
                             cases=int(s.cases), cases_run=int(s.cases_run), counterexamples=int(s.counterexamples)))
            if new is not None and not new["eligible"]:
                conflict.append(r.exact_id)
        else:
            rows.append(dict(exact_id=r.exact_id, evidence="validated_now", eligible=new["eligible"], reason=new["reason"], verdict=new["verdict"],
                             static_reason=new["static_reason"], cases=new["cases"], cases_run=new["cases_run"], counterexamples=new["counterexamples"]))
            if r.exact_id in slot and slot[r.exact_id].iloc[0].verdict != new["verdict"]:
                conflict.append(r.exact_id)
    out = pd.DataFrame(rows).astype({"eligible": bool})
    c.write_table(c.BUILD / "admission.parquet", out, ["exact_id"])
    j = out.merge(cat[["exact_id", "in_f59", "in_expand", "in_copy"]], on="exact_id")
    table = {g: {str(a): int(b) for a, b in j[j[g].astype(bool)].assign(reason=j.reason.fillna("admitted")).reason.value_counts().items()}
             for g in ("in_f59", "in_expand", "in_copy")}
    return dict(ran_now=len(todo), controls=int((cat.evidence.eq("slot_validation") & cat.exact_id.isin(list(got))).sum()),
                conflicts_with_slot_evidence=conflict, by_group=table, wall_seconds=round(time.time() - start, 1),
                worker_seconds=round(sum(x["seconds"] for x in got.values()), 1))


def admission() -> dict:
    x = c.read_table(c.BUILD / "admission.parquet")
    return {e: (bool(ok), None if pd.isna(r) else r) for e, ok, r in zip(x.exact_id, x.eligible, x.reason)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m phase3.exp35fgh catalog", description=__doc__)
    ap.add_argument("--stage", choices=["list", "validate"], required=True)
    ap.add_argument("--resume", action="store_true", help="reuse finished templates (also the default)")
    ap.add_argument("--jobs", type=int, default=12)
    a = ap.parse_args(argv)
    if a.stage == "list":
        if (c.RESULTS / "design_lock.json").exists():
            raise SystemExit("the design lock exists, the catalog can no longer change")
        got = build_list()
    else:
        got = run_validation(a.jobs)
    c.write_json(c.RESULTS / f"catalog_{a.stage}.json", got)
    print(got)
    return 0
