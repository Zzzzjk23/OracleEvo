"""lock --stage design: before any new measurement. lock --stage selection: before any target program sees a new input."""
from __future__ import annotations

import argparse
import json

import pandas as pd

from . import cohorts as h
from . import common as c

DESIGN_FILES = ["population.parquet", "catalog.parquet", "panel_sources.parquet", "copy_templates.parquet", "copy_subsets.parquet", "candidate_map.parquet",
                "anchors.parquet", "anchor_texts.parquet", "setup_hashes.json", "old_panel.parquet", "old_recheck.parquet", "shared_support.parquet", "expand_tasks.parquet", "control_inputs.parquet",
                "pilot_cells.parquet", "pilot_tiers.parquet", "old_files_before.json"]
SELECTION_FILES = ["g/pool.parquet", "g/setups.json", "g/preselect.parquet", "g/ref_features.parquet", "g/ref_scores.parquet", "g/selections.parquet", "g/tasks.parquet", "g/task_templates.parquet",
                   "g/archive_recheck.parquet", "admission.parquet"]
COMPARISONS = [["Hist", "Copy5"], ["Hist", "M0"], ["M1", "Copy5"], ["Copy5", "M0"], ["M2", "M1"], ["M3", "M2"], ["M3", "M3S"], ["M4", "M3"], ["M5", "M4"], ["M5", "M5S"]]
RULES = {
    "hash_order": "SHA256(json([20261218, stage, *parts])), ascending hex, then the full key",
    "strict": "admitted; no reference alarm in the whole scope; one of the first five raw Hits by (db_id, q_idx) confirmed twice on its own; not caught by the neutral check",
    "same_input_rescue": "e1 differs from e0 and expands to another pair; e1 passes `strict` on the whole scope; e1 is a raw Hit at K and confirmed twice at K; e0 is F2 in both lone reruns at K",
    "shared_side": "the two expanded pairs share exactly one full one-line SQL text; on that text the reference rows and the target rows are the same in both reruns and differ from each other",
    "cross_database": "same target and same two templates satisfy `shared_side` on at least two different setups",
    "g_strategies": "R: digest(G.random, env, db, family, draw, q_id). L: sum of reached templates of the fold's own eligible set, V: sum of valid ones, ties by digest(G.tie, env, db, family, q_id)",
    "g_effect": "100 * mean over targets of [z(L) - mean over 20 draws z(R)], z = mean over M1..M5 and 3 repeats of any strict template in the five slots, each strategy scored on its own inputs",
    "g_confirm": "every raw Hit of a scored cell is confirmed, so the executor needs no strategy name; the first five inside each strategy's inputs decide",
    "g_setup": "a (target, database) whose loaded schema or data differs from the reference is dropped for every strategy",
    "h_effect": "100 * mean over 122 targets and 3 repeats of [mean over M1..M5 strict - mean over all five-subsets of the batch's success templates strict]",
    "input_rates": "inputs equal within a database, databases equal, then targets equal",
    "conditional_rates": "numerator and denominator are averaged with the same weights first, then divided; reached and changed must hold for the same template",
    "matched_slots": "k = min(valid slots); mean over all k-subsets on both sides; k = 0 is not comparable",
    "budget": "inputs by digest(H.budget, target, db, q_idx); cap = the smaller full cost of the two sides; each prefix is scored again",
    "unknown": "U is never counted as reached, every reach number also gets an upper value that counts U as reached",
    "missing": "a missing cell makes the pair [0, 1] unless an alarm or the neutral check already excludes it",
    "interval": "whole functions redrawn 10,000 times, mean re-weighted by the targets drawn; fewer than five functions or five functions with a non-zero net difference is labelled sparse",
}


def private(names) -> dict:
    return {n: c.stamp(c.BUILD / n) for n in names}


def design() -> dict:
    size = h.inputs().groupby("target_id").size()
    fold = h.targets().fold
    f_plan, h_plan = c.read_json(c.RESULTS / "f_plan.json"), c.read_json(c.RESULTS / "h_plan.json")
    cat = c.read_table(c.BUILD / "catalog.parquet")
    g5 = {t: int((~h.inputs()[h.inputs().target_id == t].db_id.isin(h.card_dbs())).sum()) for t in sorted(set(h.f5b_pairs().target_id))}
    outside = sum(size[t] * len(set(cat[cat.in_f59.astype(bool)].exact_id) - set(h.fold_pool(int(fold[t])))) for t in h.f24_targets())
    from . import g_pool
    setups = {d.db_id: c.text_digest(*d.setup) for env in ("ordinary", "virtual") for d in g_pool.databases(env)}
    return dict(
        protocol=c.SPEC, design_sha256=c.DESIGN_SHA256, preflight_sha256=c.PREFLIGHT_SHA256, preflight_digest=c.PREFLIGHT_DIGEST, config=c.FROZEN, rules=RULES,
        comparisons=COMPARISONS, primary=dict(F="targets of F24 with at least one same-input strict rescue / 24", G="L minus R on G14", H="Hist minus Copy5 on G122"),
        code=c.code_hashes(), private=private(DESIGN_FILES), synthetic_setups=setups,
        targets=dict(F24=sorted(h.f24_targets()), F4=list(h.f4_targets()), F5B=sorted(g5), **{g: sorted(x.target_id) for g, x in h.population().groupby("g_group")}),
        expected_cells=dict(f59_outside_archive=int(outside), f_expand_before_admission=f_plan["expand_cells"], f5b=59 * sum(g5.values()), copy5=h_plan["copy_new_cells"]),
        exceptions=dict(shard="two attempts on OSError, then the stage stops", conflict="pilot conflicts are re-run alone; an unexplained one blocks the affected part",
                        missing_group="a group that cannot run is reported as missing, the others go on"),
        order=["pilot", "f controls", "f score", "g reference", "g select", "selection lock", "g score", "h score", "h trace", "analysis"])


def selection() -> dict:
    ref = {p.name: c.read_json(p)["sha256"] for p in sorted((c.BUILD / "g/ref").glob("*.done"))}
    sel = c.read_table(c.BUILD / "g/selections.parquet")
    picked = sel[sel.selected]
    n = picked.groupby(["strategy", "draw", "target_id", "db_id", "family"]).size()
    per = {s: dict(layers=int(len(g)), smallest=int(g.min()), largest=int(g.max())) for s, g in n.groupby(level=0)}
    pool = c.read_table(c.BUILD / "g/pool.parquet")
    for (env, db, fam), g in pool[pool.q_idx.notna() & pool.env.ne("twin")].groupby(["env", "db_id", "family"]):
        want = min(c.FROZEN["g"]["pick"], len(g))
        x = picked[(picked.db_id == db) & (picked.family == fam)]
        if not x.q_idx.isin(g.q_idx.astype(int)).all() or not (x.groupby(["strategy", "draw", "target_id"]).size() == want).all():
            raise ValueError(f"unequal quota or an input outside the pool: {db}/{fam}")
    return dict(protocol=c.SPEC, design_lock=c.stamp(c.RESULTS / "design_lock.json"), code=c.code_hashes(), private=private(SELECTION_FILES), reference_shards=ref,
                quotas=per, pool={str(k): int(v) for k, v in pool[pool.q_idx.notna()].groupby("env").size().items()},
                blind_task_columns=dict(tasks=list(c.read_table(c.BUILD / "g/tasks.parquet").columns), templates=list(c.read_table(c.BUILD / "g/task_templates.parquet").columns)),
                failed_targets=[], unused_budget=int(26 * 8 * 128 - len(c.read_table(c.BUILD / "g/tasks.parquet"))))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m phase3.exp35fgh lock", description=__doc__)
    ap.add_argument("--stage", choices=["design", "selection", "amend"], required=True)
    ap.add_argument("--reason", help="amend: what was wrong and what was changed")
    ap.add_argument("--affects", help="amend: shards that were run again, or `none` with the argument why")
    a = ap.parse_args(argv)
    if a.stage == "amend":
        if not a.reason or not a.affects:
            ap.error("an amendment needs --reason and --affects")
        files = c.unrecorded(c.read_json(c.RESULTS / "design_lock.json"))
        now = c.code_hashes()
        c.write_json(c.RESULTS / "amendments.json", [*c.amendments(), *(dict(file=f, sha256=now[f], reason=a.reason, affects=a.affects) for f in files)])
        print("recorded", files)
        return 0
    path = c.RESULTS / f"{a.stage}_lock.json"
    if a.stage == "selection":
        c.need_lock("design")
        if list((c.BUILD / "g/cells").glob("*")) if (c.BUILD / "g/cells").exists() else []:
            raise SystemExit("target results exist already, the selection can no longer be locked")
    body = c.plain(design() if a.stage == "design" else selection())
    body["digest"] = c.text_digest(json.dumps(body, sort_keys=True, ensure_ascii=False))
    if path.exists():
        old = c.read_json(path)
        if old["digest"] != body["digest"]:
            raise SystemExit(f"{path.name} exists with another fingerprint, refuse to overwrite")
        print("same fingerprint, lock kept", old["digest"])
        return 0
    c.write_json(path, body)
    print(path.name, body["digest"])
    return 0
