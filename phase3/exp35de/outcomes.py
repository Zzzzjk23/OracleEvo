"""3.5E layer 1. Where archived outcomes are lost, recomputed from every event (design 4.1). No execution."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

from . import common as c
from . import data as d

LEVELS = ["no_defined", "F1_only", "F2_no_hit", "raw_rejected", "strict"]
COUNTS = ["n_" + ("hit" if a == "Hit" else a) for a in c.LABELS]


def levels(t: pd.DataFrame) -> pd.Series:
    """Highest evidence first: strict, raw Hit, F2, F1, nothing defined."""
    pick = [t.covers.gt(0), t.n_hit.gt(0), t.n_F2.gt(0), t.n_F1.gt(0)]
    return pd.Series(np.select(pick, LEVELS[:0:-1], default=LEVELS[0]), index=t.index)


def pair_table(cohort: str) -> pd.DataFrame:
    t = c.read_table(c.R35 / "candidate_target.parquet")
    return t[(t.cohort == cohort) & (t.variant == "main")].reset_index(drop=True)


def target_table(t: pd.DataFrame) -> pd.DataFrame:
    return t.groupby("target_id")[["n_F1", "n_F2", "n_hit", "covers", "n_ref_alarm", "n_ref_unknown", "n_target_unknown"]].sum()


def event_statuses(cohort: str) -> Counter:
    """(outcome, reason) counts. The reason is the first non-ok side, in the order ref l, ref r, mut l, mut r."""
    out = Counter()
    for path in sorted((c.B35 / f"score/{cohort}/events").rglob("*.parquet")):
        e = c.read_table(path, ["outcome", "ref_status_l", "ref_status_r", "mut_status_l", "mut_status_r"])
        e = e[e.outcome.isin(["ref_unknown", "target_unknown"])]
        for key, n in e.groupby(list(e.columns), dropna=False, observed=True).size().items():
            sides = [f"{s}:{v}" for s, v in zip(("ref", "ref", "target", "target"), key[1:]) if v != "ok"]
            out[key[0], sides[0] if sides else "all_ok"] += n
    return out


def funnel_row(scope: str, cohort: str, n: dict) -> dict:
    total = sum(n.values())
    formed = total - n["n_missing_slot"] - n["n_invalid_sql"]
    ref_ok = formed - n["n_ref_unknown"]
    holds = ref_ok - n["n_ref_alarm"]
    done = n["n_F1"] + n["n_F2"] + n["n_hit"]
    moved = n["n_F2"] + n["n_hit"]

    def share(a, b):
        return a / b if b else np.nan
    return dict(cohort=cohort, scope=scope, events=total, **{k: int(n[k]) for k in COUNTS}, instantiated=formed,
                reference_defined=ref_ok, reference_holds=holds, defined=done, changed=moved, defined_rate=share(done, total),
                alarm_rate_of_reference_defined=share(n["n_ref_alarm"], ref_ok), target_unknown_rate=share(n["n_target_unknown"], holds),
                changed_rate=share(moved, done), hit_rate_of_changed=share(n["n_hit"], moved), hit_rate_of_defined=share(n["n_hit"], done))


def funnels() -> pd.DataFrame:
    rows = []
    for cohort in ("G122", "D25"):
        t = pair_table(cohort)
        rows.append(funnel_row("all", cohort, t[COUNTS].sum().to_dict()))
        if cohort == "G122":
            fn = t.target_id.map(d.targets().function)
            rows += [funnel_row(f"function:{f}", cohort, g[COUNTS].sum().to_dict()) for f, g in t.groupby(fn)]
            level = levels(target_table(t))
            rows += [funnel_row(f"level:{x}", cohort, g[COUNTS].sum().to_dict()) for x, g in t.groupby(t.target_id.map(level))]
    return pd.DataFrame(rows)


def status_table() -> pd.DataFrame:
    return pd.DataFrame([dict(cohort=k, outcome=o, reason=s, events=n) for k in ("G122", "D25")
                         for (o, s), n in sorted(event_statuses(k).items())])


def pair_target() -> pd.DataFrame:
    """Level counts for pairs and targets, and where targets move once pairs with an alarm are dropped."""
    rows = []
    for cohort in ("G122", "D25"):
        t = pair_table(cohort)
        pair, target = levels(t), target_table(t)
        z = levels(target)
        clean = t[t.n_ref_alarm == 0]
        after = levels(target_table(clean)).reindex(z.index).fillna("no_candidate_left")
        for lv in LEVELS:
            mine = target[z == lv]
            rows.append(dict(cohort=cohort, level=lv, pairs=int((pair == lv).sum()), targets=int((z == lv).sum()),
                             pairs_with_alarm=int(((pair == lv) & (t.n_ref_alarm > 0)).sum()),
                             targets_also_F1=int((mine.n_F1 > 0).sum()), targets_also_F2=int((mine.n_F2 > 0).sum()),
                             targets_also_alarm=int((mine.n_ref_alarm > 0).sum()),
                             targets_also_unknown=int(((mine.n_ref_unknown + mine.n_target_unknown) > 0).sum()),
                             **{f"after_dropping_alarm_pairs_{x}": int(((z == lv) & (after == x)).sum()) for x in LEVELS + ["no_candidate_left"]}))
    return pd.DataFrame(rows)


def raw_pairs() -> pd.DataFrame:
    """The 31 raw-hit pairs, each in exactly one exit: alarm veto, not confirmed, neutral rule, strict."""
    t = pair_table("G122")
    t = t[t.n_hit > 0].copy()
    t["exit"] = np.select([t.covers, t.n_ref_alarm > 0, ~t.confirmed, t.hardcoded], ["strict", "alarm_veto", "not_confirmed", "neutral_rule"], "other")
    if (t.exit == "other").any():
        raise ValueError("unclassified raw-hit pair")
    if t[t.exit == "alarm_veto"].n_confirm_tried.any():
        raise ValueError("a vetoed pair was confirmed")
    t["struct_id"] = t.exact_id.map(d.structs())
    t["function"] = t.target_id.map(d.targets().function)
    return t


def hit_and_alarm_dbs(target: str, cid: str) -> dict:
    mat = d.g122()[target]
    row = mat.code[mat.rows([cid])[0]]
    hit, alarm = set(mat.db[row == c.HIT].tolist()), set(mat.db[row == c.ALARM].tolist())
    return dict(hit_dbs=len(hit), alarm_dbs=len(alarm), shared_dbs=len(hit & alarm),
                reference_defined=int((row >= c.ALARM).sum()), hits_in_alarm_free_dbs=int(sum(mat.db[j] not in alarm for j in np.nonzero(row == c.HIT)[0])))


def alarm_classes() -> dict:
    """(exact_id, db, q) -> script class, from the container rerun. Empty when that stage has not run."""
    path = c.BUILD / "replay/alarms.parquet"
    if not path.exists():
        return {}
    a = c.read_table(path)
    return {(e, b, int(q)): k for e, b, q, k in zip(a.exact_id, a.db_id, a.q_idx, a.alarm_class)}


def rejection() -> pd.DataFrame:
    t = raw_pairs()
    z = levels(target_table(pair_table("G122")))
    classes = alarm_classes()
    rows = []
    for r in t.itertuples():
        mat = d.g122()[r.target_id]
        code = mat.code[mat.rows([r.exact_id])[0]]
        n = Counter(classes.get((r.exact_id, mat.db[j], int(mat.q[j])), "not_rerun") for j in np.nonzero(code == c.ALARM)[0])
        where = hit_and_alarm_dbs(r.target_id, r.exact_id)
        rows.append(dict(target_id=r.target_id, function=r.function, target_level=z[r.target_id], candidate=r.exact_id[:12],
                         structure=(r.struct_id or "unknown")[:12], exit=r.exit, n_hit=r.n_hit, n_F2=r.n_F2, n_ref_alarm=r.n_ref_alarm,
                         confirm_started=r.n_confirm_tried > 0, n_confirm_tried=r.n_confirm_tried, confirmed=r.confirmed, neutral=r.hardcoded,
                         **where, alarm_share=r.n_ref_alarm / max(where["reference_defined"], 1),
                         alarm_classes=";".join(f"{k}={v}" for k, v in sorted(n.items())) or "none"))
    return pd.DataFrame(rows)


def rejection_summary(t: pd.DataFrame) -> dict:
    """Target-level union is recomputed each time; nothing is subtracted from a total."""
    vetoed = t[t.target_level == "raw_rejected"]
    neutral = t[t.exit == "neutral_rule"]
    covered = set(t[t.exit == "strict"].target_id)
    without_neutral = covered | set(neutral.target_id)
    by_target = vetoed.groupby("target_id")
    return dict(pairs=Counter(t.exit), raw_events_in_vetoed_pairs=int(t[t.exit == "alarm_veto"].n_hit.sum()),
                raw_events_total=int(t.n_hit.sum()), targets_strict=len(covered), targets_raw_not_covered=vetoed.target_id.nunique(),
                raw_not_covered_exits=Counter(vetoed.exit), neutral_targets=neutral.target_id.nunique(),
                neutral_targets_still_covered=len(set(neutral.target_id) & covered),
                targets_if_neutral_rule_ignored=len(without_neutral),
                vetoed_targets_confirm_never_started=int((by_target.confirm_started.sum() == 0).sum()),
                vetoed_targets_sharing_hit_and_alarm_db=int((by_target.shared_dbs.max() > 0).sum()),
                vetoed_structures=vetoed.structure.nunique(), vetoed_candidates=vetoed.candidate.nunique(),
                vetoed_functions=vetoed.groupby("function").target_id.nunique().to_dict(),
                alarm_classes=sum((Counter({k: int(v) for k, v in (p.split("=") for p in s.split(";"))})
                                   for s in vetoed.alarm_classes if s != "none"), Counter()))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m phase3.exp35de outcomes", description=__doc__)
    ap.add_argument("--out", type=Path, default=c.RESULTS)
    args = ap.parse_args(argv)
    f = funnels()
    if f.set_index(["cohort", "scope"]).events["G122", "all"] != 4403573:
        raise ValueError("event total")
    rej = rejection()
    c.write_csv(args.out / "e_event_funnel.csv", f, ["cohort", "scope"])
    c.write_csv(args.out / "e_event_status.csv", status_table(), ["cohort", "outcome", "reason"])
    c.write_csv(args.out / "e_pair_target.csv", pair_target())
    c.write_csv(args.out / "e_rejection.csv", rej, ["exit", "target_id", "candidate"])
    c.write_json(args.out / "e_rejection_summary.json", rejection_summary(rej))
    print(f[f.scope == "all"].T.to_string())
    print(c.plain(rejection_summary(rej)))
    return 0
