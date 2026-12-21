"""Post-hoc diagnostics for OracleEvo-3.5-v1 (not part of the frozen decision rules).

Reads the frozen validation table and the scored candidate x target table and
writes, per arm and cohort, where the 75 slots of each arm were lost on the way
to a covered target (parse -> eligible -> applicable -> raw hit -> covers), plus
which targets were covered and by which kind of candidate.  Nothing here changes
an outcome, a level or a pattern; it only counts rows of existing result files.

    python -m phase3.exp35.posthoc            # writes phase3/results/35v1/posthoc.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from . import common as c

ARMS = ["M0", "M1", "M2", "M3", "M3S", "M4", "M5", "M5S"]


def slot_targets(val: pd.DataFrame, elig: pd.DataFrame, cohort: str) -> pd.DataFrame:
    """One row per (eligible slot, target it is scored on) for a cohort.

    G122 slots are scored on the targets of their own held-out fold; D25 slots
    on all 25 fixed regressions.
    """
    slots = val[val["eligible"]][["request_id", "fold", "rep", "arm", "slot", "exact_id", "novelty"]]
    tg = elig[elig["status"] == cohort][["target_id", "fold"]]
    if cohort == "G122":
        tg = tg.astype({"fold": int})
        return slots.merge(tg, on="fold", how="inner")
    return slots.merge(tg.drop(columns="fold"), how="cross")


def funnel(val: pd.DataFrame, pairs: pd.DataFrame, ct: pd.DataFrame) -> dict[str, dict[str, int]]:
    """Per arm: slots lost at each stage on the way to a covered target."""
    m = pairs.merge(ct, on=["exact_id", "target_id"], how="left")
    for col in ["n_instantiable", "n_hit", "n_ref_alarm"]:
        m[col] = m[col].fillna(0)
    for col in ["covers", "confirmed", "hardcoded"]:
        m[col] = m[col].fillna(False).astype(bool)
    m["hit_noalarm"] = (m["n_hit"] > 0) & (m["n_ref_alarm"] == 0)
    per_slot = m.groupby(["request_id", "slot"]).agg(
        arm=("arm", "first"),
        applicable=("n_instantiable", lambda s: bool((s > 0).any())),
        raw_hit=("n_hit", lambda s: bool((s > 0).any())),
        hit_noalarm=("hit_noalarm", "any"),
        confirmed=("confirmed", "any"),
        covers=("covers", "any"),
    ).reset_index()
    out: dict[str, dict[str, int]] = {}
    for arm in ARMS:
        v = val[val["arm"] == arm]
        s = per_slot[per_slot["arm"] == arm]
        out[arm] = {
            "slots": int(len(v)),
            "parsed": int((v["parse_status"] == "ok").sum()),
            "eligible": int(v["eligible"].sum()),
            "applicable": int(s["applicable"].sum()),
            "raw_hit": int(s["raw_hit"].sum()),
            "hit_without_ref_alarm": int(s["hit_noalarm"].sum()),
            "confirmed": int(s["confirmed"].sum()),
            "covers": int(s["covers"].sum()),
        }
    return out


def covered(pairs: pd.DataFrame, ct: pd.DataFrame) -> dict:
    m = pairs.merge(ct[ct["covers"]][["exact_id", "target_id"]], on=["exact_id", "target_id"])
    by_target = {t: {a: int(g[g["arm"] == a][["fold", "rep"]].drop_duplicates().shape[0])
                     for a in ARMS if (g["arm"] == a).any()}
                 for t, g in m.groupby("target_id")}
    cands = m.drop_duplicates("exact_id")
    return {
        "targets_covered_any_arm": int(m["target_id"].nunique()),
        "covering_candidates": int(len(cands)),
        "covering_candidates_by_novelty": {k: int(v) for k, v in cands["novelty"].value_counts().items()},
        "rounds_by_target_and_arm": by_target,
    }


def pair_funnel(ct: pd.DataFrame) -> dict[str, int]:
    hit = ct[ct["n_hit"] > 0]
    return {
        "candidate_target_pairs": int(len(ct)),
        "pairs_with_raw_hit": int(len(hit)),
        "raw_hit_pairs_with_ref_alarm": int((hit["n_ref_alarm"] > 0).sum()),
        "confirmed": int(ct["confirmed"].sum()),
        "hardcoded": int(ct["hardcoded"].sum()),
        "covers": int(ct["covers"].sum()),
    }


def compute(results: Path) -> dict:
    val = pd.read_parquet(results / "validation.parquet")
    ct_all = pd.read_parquet(results / "candidate_target.parquet")
    elig = pd.read_csv(results / "eligibility.csv")
    out: dict = {"note": "post-hoc counts; not used by any level or pattern"}
    for cohort in ["G122", "D25"]:
        ct = ct_all[(ct_all["cohort"] == cohort) & (ct_all["variant"] == "main")]
        pairs = slot_targets(val, elig, cohort)
        block = {"funnel_by_arm": funnel(val, pairs, ct), "pairs": pair_funnel(ct), **covered(pairs, ct)}
        key = "function" if cohort == "G122" else "cluster_id"
        cl = elig[elig["status"] == cohort].set_index("target_id")[key]
        block["clusters_covered_any_arm"] = int(cl.reindex(list(block["rounds_by_target_and_arm"])).nunique())
        block["clusters_in_cohort"] = int(cl.nunique())
        if cohort == "G122":
            z = set(elig[(elig["status"] == "G122") & (elig["old_zero56"].astype(str).str.lower().isin(["true", "1"]))]["target_id"])
            block["old_zero56_in_cohort"] = len(z)
            block["covered_in_old_zero56"] = len(z & set(block["rounds_by_target_and_arm"]))
        out[cohort] = block
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m phase3.exp35.posthoc", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--results-dir", type=Path, default=c.RESULTS)
    args = ap.parse_args(argv)
    res = compute(args.results_dir)
    path = args.results_dir / "posthoc.json"
    path.write_text(json.dumps(res, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    for cohort in ["G122", "D25"]:
        print(cohort, json.dumps(res[cohort]["funnel_by_arm"], ensure_ascii=False))
        print(cohort, json.dumps(res[cohort]["pairs"]), "targets_covered_any_arm", res[cohort]["targets_covered_any_arm"])
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
