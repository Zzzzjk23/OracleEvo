"""Read-only preflight for OracleEvo 3.5D1/D2/E. Python 3.11+, pandas, numpy, pyarrow.

Only reads frozen tables. Does not start a database, send requests, import repository
code or open model responses. JSON on stdout contains aggregate counts only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

SPEC = "OracleEvo-3.5D1D2E-v1"
K = ["mutant_id", "db_id", "q_idx"]
LOCK = {
    "phase3/results/v1/freeze.json": "d833c57adf780ee5761f11a880ae7246dc2c5286312f2790761d2a4cd4298225",
    "phase3/results/35v1/freeze0.json": "3e4f0de109f4a1f520ad96a8c9a05efdefc6aeda1ea7f781183dd2cb0537b24c",
    "phase3/results/35v1/manifest.json": "988a0e6cbac6ced50770845d17a206d0d37a5d3032fed8ba7cc4861d35b2ba36",
    "phase3/results/35v1/freeze2.json": "02d314d2a7264df685642afc660939d8a6885d69b30fb3013e12f49a36e18558",
    "phase3/results/35v1/candidate_target.parquet": "da61517d3145d83b72f2f7d764fe85ab51981509a0e277c33bd3152bee195bde",
    "phase3/results/35v1/target_scores.parquet": "2aa3961a1f6777df94e69b3d418e887aa627a8d495aa809f67495052e82dfd96",
    "builds/_phase35/v1/score/fingerprint.json": "15b1cc161c14e03ae7a0d740d2c5d8b08de8b4ad9c9cc92f03f86fd59884a89c",
    "builds/_phase3/v1/tables/queries.parquet": "119ed3ddd3e5e09963eeb5d009dbfcbaf8b296e8943fcdc7e1746a0f94bf44e5",
    "builds/_phase3/v1/tables/oracles.parquet": "8498e5d481b3f6da6edb71b0d56e119a132a278e060ab3e3c54d2f53ed26b721",
    "builds/_phase3/v1/tables/units.parquet": "9a2a7529558a0ab3b14b6c690585dc1dd0b1b3226e14882bb5a165d58e8a08fc",
}
LABELS = ["missing_slot", "invalid_sql", "ref_unknown", "ref_alarm",
          "target_unknown", "F1", "F2", "Hit"]
COUNTS = ["n_" + ("hit" if a == "Hit" else a) for a in LABELS]


def check(ok, message):
    if not ok:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def verify(path, expected):
    with path.open("rb") as stream:
        got = hashlib.file_digest(stream, "sha256").hexdigest()
    check(expected == got, f"SHA-256 mismatch: {path}")


def load_snapshot(root):
    r = root / "phase3/results/35v1"
    b = root / "builds/_phase35/v1"
    old = root / "builds/_phase3/v1"
    v = root / "phase3/results/v1"
    for path, expected in LOCK.items():
        verify(root / path, expected)
    m = read(r / "manifest.json")
    for name, sha in read(r / "freeze2.json")["files"].items():
        verify(r / name, sha)
    for name, sha in m["prepared"].items():
        verify((b / "private" if name.endswith((".parquet", ".json")) else r) / name, sha)
    for path in [old / "tables/opp.parquet", old / "tables/mutants.parquet",
                 v / "manifest.json", v / "shards_index.json", v / "exclude_stable.json",
                 v / "31_real.csv", b / "private/plan.json"]:
        verify(path, m["hashes"][path.name])
    return r, b, old, v


def levels(table):
    return pd.Series(np.select(
        [table.covers.gt(0), table.n_hit.gt(0), table.n_F2.gt(0), table.n_F1.gt(0)],
        ["strict", "raw_rejected", "F2_no_hit", "F1_only"], default="no_defined"),
        index=table.index)


def anchors(t):
    check(not t.duplicated(["target_id", "exact_id"]).any(), "duplicate pair")
    check((t[COUNTS] >= 0).all().all() and t[COUNTS].sum(axis=1).eq(t.n_inputs).all(),
          "non-exclusive outcome counts")
    check((t.n_inputs - t.n_missing_slot - t.n_invalid_sql).eq(t.n_instantiable).all()
          and (t.n_instantiable - t.n_ref_unknown).eq(t.n_ref_defined).all()
          and (t.n_ref_defined - t.n_ref_alarm).eq(t.n_ref_holds).all(), "bad denominator")
    check(t.covers.eq(t.confirmed & ~t.hardcoded & t.n_ref_alarm.eq(0)).all()
          and (~t.confirmed | t.n_hit.gt(0)).all(), "strict policy")
    target = t.groupby("target_id")[["n_F1", "n_F2", "n_hit", "covers"]].sum()
    z = levels(target)
    return z, dict(target_levels=z.value_counts().to_dict(), pairs=len(t),
                   pair_levels=levels(t).value_counts().to_dict(),
                   events=int(t.n_inputs.sum()), counts=t[COUNTS].sum().to_dict(),
                   raw_pairs=int(t.n_hit.gt(0).sum()),
                   raw_with_alarm=int((t.n_hit.gt(0) & t.n_ref_alarm.gt(0)).sum()),
                   confirmed_pairs=int(t.confirmed.sum()),
                   confirmed_hardcoded=int((t.confirmed & t.hardcoded).sum()),
                   covers_pairs=int(t.covers.sum()))


def audit_events(b, cohort, inputs, val, t, eligible):
    """Check the complete grid, ID dictionaries and all 8 counts for every pair."""
    base = b / "score" / cohort
    fp = read(b / "score/fingerprint.json")[cohort]["sha256"]
    is_g = cohort == "G122"
    ids = {}
    tasks = {}
    if is_g:
        for f, group in val.groupby("fold"):
            ids[f] = sorted(group.exact_id.unique())
            check(read(base / f"candidates_fold{f}.json") == ids[f], "G122 ID order")
        for (f, db), group in inputs.groupby(["fold", "db_id"]):
            tasks[base / f"events/fold={f}/{db}.parquet"] = f, group[K]
    else:
        ids[-1] = sorted(val.exact_id.unique())
        check(read(base / "candidates.json") == ids[-1], "D25 ID order")
        for row in eligible[eligible.status == cohort].itertuples():
            db = row.target_id
            path = base / f"events/{db}.parquet"
            n = int(row.n_inputs)
            check(len(read(path.with_suffix(".done"))["pool"]) == n, "D25 pool")
            tasks[path] = -1, pd.DataFrame(dict(mutant_id=db, db_id=db, q_idx=range(n)))
    check(set(tasks) == set((base / "events").rglob("*.parquet")), cohort + " file grid")
    counts = {}
    for path, (f, grid) in tasks.items():
        marker = read(path.with_suffix(".done"))
        verify(path, marker["sha256"])
        check(marker["input_hash"] == fp, f"stale shard: {path}")
        # ParquetFile reads only the file, without inferring a fold partition.
        e = pq.ParquetFile(path).read(columns=["cand", *K, "outcome"]).to_pandas()
        nc = len(ids[f])
        check(len(e) == len(grid) * nc and not e.duplicated(["cand", *K]).any(),
              f"row grid: {path}")
        check(e.cand.between(0, nc-1).all() and
              len(e[K].drop_duplicates().merge(grid, on=K, validate="1:1")) == len(grid),
              f"key grid: {path}")
        labels = pd.Categorical(e.outcome, categories=LABELS).codes
        check((labels >= 0).all(), f"unmapped outcome: {path}")
        targets, names = pd.factorize(e.mutant_id)
        idx = (targets * nc + e.cand.to_numpy()) * len(LABELS) + labels
        arr = np.bincount(idx, minlength=len(names)*nc*len(LABELS)).reshape(len(names), nc, -1)
        for mid, a in zip(names, arr):
            if mid not in counts:
                counts[mid] = (f, a.copy())
            else:
                check(counts[mid][0] == f, "target crosses folds")
                counts[mid][1][:] += a
    audit = t.set_index(["target_id", "exact_id"])[COUNTS].sort_index()
    check(sum(len(a) for f, a in counts.values()) == len(audit), "wrong pair count")
    for mid, (f, a) in counts.items():
        expected = audit.loc[mid]
        check(list(expected.index) == ids[f] and np.array_equal(a, expected.to_numpy()),
              f"event counts disagree: {cohort}")
    return len(tasks)


def old_alignment(old, v, x, new):
    """Use only selected subpairs on exactly the frozen R keys, independent of trace."""
    panel = {o for arm in read(v / "manifest.json")["assignments"]["panel"].values() for o in arm}
    check(len(panel) == 32, "panel")
    columns = K + ["oracle", "group", "status", "outcome", "y_any"]
    q = pq.read_table(old / "tables/opp.parquet", columns=columns, use_threads=False,
                      filters=[("mutant_id", "in", list(new.index)), ("in_r", "=", True),
                               ("setup_flag", "=", False)]).to_pandas()
    q = q.merge(x[K], on=K, validate="m:1")
    check(not q.duplicated(K + ["oracle"]).any(), "duplicate opp")
    base = q.group.eq("baseline")
    check(q.loc[base, "oracle"].nunique() == 6 and set(q.loc[~base, "oracle"]) == panel,
          "wrong old inventory")
    check(len(q) == 38 * len(x) and not q.loc[base, "y_any"].eq(True).any(), "old grid")
    a = q.loc[~base]
    defined = a.status.eq("defined")
    z = pd.DataFrame(dict(F1=defined & a.outcome.eq("F1"), F2=defined & a.outcome.eq("F2"),
                          Hit=defined & a.outcome.eq("Hit"))).groupby(a.mutant_id, observed=True).any()
    z = z.reindex(new.index)
    tag = pd.Series(np.select([z.Hit, z.F2, z.F1], ["Hit", "F2_no_hit", "F1_only"],
                              default="no_defined"), index=new.index)
    return dict(old_32_rows=len(a), baseline_6_rows=int(base.sum()),
                old_raw_targets=int(z.Hit.sum()),
                both_f1_only=int((tag.eq("F1_only") & new.eq("F1_only")).sum()),
                new_rows_old_columns=pd.crosstab(new, tag).to_dict(orient="index"))


def support(old, v, x):
    index = read(v / "shards_index.json")
    jobs = []
    for db, meta in sorted(index.items()):
        path = old / "shards" / db / "mutants.parquet"
        verify(path, meta["sha256"][path.name])
        jobs.append(pd.read_parquet(path).assign(db_id=db))
    jobs = pd.concat(jobs, ignore_index=True)
    jobs = jobs[jobs.mutant_id.isin(x.mutant_id) & ~jobs.setup_flag & jobs.setup_stable_mut &
                jobs.mut_vs_ref_setup_equal.eq(True)]
    check(not jobs.duplicated(K[:2]).any(), "duplicate jobs")
    h = jobs[jobs.in_h & ~jobs.in_r]
    r = jobs[jobs.in_r & ~jobs.in_h]
    both = jobs[jobs.in_r & jobs.in_h]
    check(set(map(tuple, jobs.loc[jobs.in_r, K[:2]].values)) ==
          set(map(tuple, x[K[:2]].values)), "R input mismatch")
    return dict(H_only_jobs=len(h), R_only_jobs=len(r), overlap_jobs=len(both),
                paired_targets=len(set(h.mutant_id) & set(r.mutant_id)))


def bridge_audit(r, b, old, v, x, eligible, plan, slots):
    """Outcome-blind support and upper bounds for fixed offline cells, never a replay."""
    from collections import defaultdict
    batches = {(f, rep) for f in range(5) for rep in range(3)}
    packs = plan["private_training_plan"]
    check(len(packs) == 15 and {(a["fold"], a["rep"]) for a in packs} == batches,
          "incomplete batch plan")
    meta = pd.read_parquet(old / "tables/mutants.parquet").set_index("mutant_id")
    binary = read(v / "freeze.json")["mutants_sha256"]
    arms = ["M0", "M1", "M2", "M3", "M3S", "M4", "M5", "M5S"]
    check(set(slots.arm) == set(arms) and not slots.duplicated(["request_id", "slot"]).any()
          and len(slots.groupby(["fold", "rep", "arm"])) == 120
          and slots.groupby(["fold", "rep", "arm"]).size().eq(5).all(), "slot lattice")
    valid = slots[slots.eligible]
    check(not valid.duplicated(["request_id", "exact_id"]).any(), "repeat inside portfolio")
    g = eligible[eligible.status == "G122"].set_index("target_id")
    check(g.index.isin(binary).all() and meta.loc[g.index].fn_fold.eq(g.fold).all(),
          "target/fold mismatch")
    check(g.assign(digest=g.index.map(binary)).groupby("digest").function.nunique().max() == 1,
          "shared executable across functions")
    cards = pd.DataFrame([[p["fold"], p["rep"], c["fn"], *c["key"]]
                          for p in packs for c in p["cards"]], columns=["f", "rep", "function", *K])
    check(cards.function.eq(cards.mutant_id.map(meta.function)).all()
          and cards.mutant_id.isin(binary).all() and not cards.duplicated(["f", "rep", *K]).any(),
          "card mismatch")
    queries = pd.read_parquet(old / "tables/queries.parquet", columns=["db_id", "q_idx", "q_id"])
    check(len(cards.merge(queries, on=K[1:], validate="m:1")) == 120, "unknown card input")
    check(len(x.merge(queries, on=K[1:]+["q_id"], validate="m:1")) == len(x), "input ID drift")
    card_dbs = set(cards.db_id)
    clean = x[~x.db_id.isin(card_dbs)]
    check(set(clean.mutant_id) == set(g.index), "target lost after card DB exclusion")
    n = clean.groupby("mutant_id").size().to_dict()
    dkeys = {m: set(zip(d.db_id, d.q_idx)) for m, d in clean.groupby("mutant_id")}
    refs = {f: set(gr.exact_id) for f, gr in valid.groupby("fold")}
    has = {m: refs[int(z.fold)] for m, z in g.iterrows()}
    all_keys = set(map(tuple, x[K].itertuples(index=False, name=None)))
    anchors = set()
    cells = defaultdict(set)
    levels_by_m = []
    pairable = []
    alias = 0
    for (f, rep), h in cards.groupby(["f", "rep"]):
        ids = set(valid.loc[(valid.fold == f) & (valid.rep == rep), "exact_id"])
        for key in h[K].itertuples(index=False, name=None):
            anchors.update((key, cid) for cid in ids)
        m_seen = set(h.mutant_id)
        code_seen = {binary[m] for m in m_seen}
        held = g[g.fold == f]
        check(not set(held.index.map(binary)) & code_seen, "held executable in history")
        held_keys = set().union(*(dkeys[m] for m in held.index))
        for m, row in g[g.function.isin(h.function)].iterrows():
            if m in m_seen:
                label = "B1"
            elif binary[m] in code_seen:
                alias += 1
                continue
            else:
                label = "B2"
            levels_by_m.append((f, rep, m, row.function, label, n[m], len(ids), len(ids & has[m])))
            if dkeys[m] & held_keys:
                pairable.append((label, row.function, m, len(dkeys[m] & held_keys)))
            cells[m].update(ids)
    a = pd.DataFrame(levels_by_m, columns=["f", "rep", "m", "fn", "band", "n", "c", "reuse"])
    d = pd.DataFrame(pairable, columns=["band", "fn", "m", "n"])
    support = {}
    for label, group in a.groupby("band"):
        matched = d[d.band == label]
        support[label] = dict(batch_targets=len(group), targets=group.m.nunique(),
                              functions=group.fn.nunique(), rows_before_dedup=int((group.n * group.c).sum()),
                              within_v1_rows_before_dedup=int((group.n * group.reuse).sum()),
                              exact_input_matched_batch_targets=len(matched),
                              matched_functions=matched.fn.nunique(),
                              function_sizes=sorted(group.groupby("fn").m.nunique().tolist()))
    check(len(a) + alias == 408 and alias == 3 and
          support["B1"]["batch_targets"] == 74 and support["B2"]["batch_targets"] == 331,
          "unexpected support")
    # A is on card databases, while B1/B2 exclude the entire global card database union.
    unseen_a = sum(key not in all_keys or cid not in has[key[0]] for key, cid in anchors)
    total_b = sum(len(ids)*n[m] for m, ids in cells.items())
    unseen_b = sum(len(ids - has[m])*n[m] for m, ids in cells.items())
    global_unseen = g[g.function.isin(cards.function) & ~g.index.map(binary).isin(
        {binary[m] for m in cards.mutant_id})]
    return dict(card_dbs=len(card_dbs), card_keys_in_G122=len(all_keys & set(map(tuple, cards[K].values))),
                G122_unique_binaries=len({binary[m] for m in g.index}),
                shared_functions=g[g.function.isin(cards.function)].function.nunique(),
                shared_targets=int(g.function.isin(cards.function).sum()), aliases_excluded=alias,
                Gclean_inputs=len(clean), Gclean_dbs=clean.db_id.nunique(), min_inputs=min(n.values()),
                Gclean_targets=len(n), never_card_binary_targets=len(global_unseen),
                never_card_binary_functions=global_unseen.function.nunique(),
                bands=support, A_unique_rows=len(anchors), A_missing_v1=unseen_a,
                B_unique_rows=total_b, B_missing_v1=unseen_b, extra_cell_bound=unseen_a+unseen_b)


def portfolio_audit(r, val, t, g):
    """Reconstruct strict coverage from slots, without treating repeated IDs as independent."""
    active = val[val.eligible][["fold", "rep", "arm", "exact_id", "novelty"]]
    keys = ["fold", "rep", "arm", "target_id"]
    rows = active.merge(g.reset_index()[["target_id", "fold"]], on="fold")
    rows = rows.merge(t[["target_id", "exact_id", "covers"]], on=["target_id", "exact_id"],
                      how="left", validate="m:1")
    check(rows.covers.notna().all(), "missing candidate x target")
    scores = pd.read_parquet(r / "target_scores.parquet")
    a = scores[(scores.variant == "main") & (scores.cohort == "G122") & (scores.eligibility == "main")]
    check(len(a) == 2928 and not a.duplicated(keys).any(), "target score grid")
    got = a.set_index(keys)
    u = rows[rows.covers]
    for field, subset in [("any_strict", u), ("reuse_only", u[u.novelty == "reuse"]),
                          ("new_only", u[u.novelty == "new"])]:
        expected = got.index.isin(subset.set_index(keys).index)
        check(np.array_equal(got[field].values, expected.astype(int)), f"portfolio {field}")
    return dict(scores=len(a), eligible_slot_targets=len(rows),
                strict_by_arm=a.groupby("arm").any_strict.sum().to_dict())


def run(root: Path, quick=False):
    r, b, old, v = load_snapshot(root)
    x = pd.read_parquet(b / "private/g122_inputs.parquet")
    e = pd.read_csv(r / "eligibility.csv")
    g = e[e.status.eq("G122")].set_index("target_id")
    check(len(g) == 122 and g.index.is_unique and not x.duplicated(K).any() and len(x) == 74209,
          "G122 keys")
    check(x.fold.eq(x.mutant_id.map(g.fold)).all() and x.function.eq(x.mutant_id.map(g.function)).all()
          and x.function.nunique() == 21 and x.groupby("function").fold.nunique().eq(1).all(),
          "fold mapping")
    check(e.loc[e.status.eq("D25"), "cluster_id"].nunique() == 25, "D25 clusters")
    val = pd.read_parquet(r / "validation.parquet")
    check(len(val) == 600 and val.eligible.sum() == 457, "slot mismatch")
    slots = val
    val = val[val.eligible]
    check(val.exact_id.nunique() == 238, "eligible unique")
    plan = read(b / "private/plan.json")
    cards = [c for pack in plan["private_training_plan"] for c in pack["cards"]]
    for pack in plan["private_training_plan"]:
        held = set(g.loc[g.fold.eq(pack["fold"]), "function"])
        check(len(pack["cards"]) == 8 and not held.intersection(c["fn"] for c in pack["cards"]),
              "held function in card pack")
    check(len(cards) == 120, "card count")
    out = dict(protocol=SPEC, mode="quick" if quick else "full", inputs=len(x),
               dbs=x.db_id.nunique(), six_defined=int(x.six_defined.sum()),
               fold_candidates=val.groupby("fold").exact_id.nunique().to_list(),
               distinct_cards=len({tuple(c["key"]) for c in cards}),
               history=plan["history"], archived_jobs=support(old, v, x))
    out["bridge"] = bridge_audit(r, b, old, v, x, e, plan, slots)
    ct = pd.read_parquet(r / "candidate_target.parquet")
    for name in ["G122", "D25"]:
        t = ct[(ct.cohort == name) & (ct.variant == "main")]
        z, out[name] = anchors(t)
        check(set(z.index) == set(e.loc[e.status.eq(name), "target_id"]), "targets")
        if name == "G122":
            out["portfolios"] = portfolio_audit(r, slots, t, g)
        if not quick:
            out[name]["verified_shards"] = audit_events(b, name, x, val, t, e)
            if name == "G122":
                out["old_alignment"] = old_alignment(old, v, x, z)
    out["status"] = "QUICK_ONLY" if quick else "OK"
    out["audit_digest"] = hashlib.sha256(json.dumps(out, sort_keys=True, default=int).encode()).hexdigest()
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", type=Path, default=Path.cwd(), help="path to CoEvoDB_new")
    ap.add_argument("--quick", action="store_true", help="skip event and old panel scans, not full approval")
    args = ap.parse_args()
    try:
        report = run(args.repo.resolve(), args.quick)
    except Exception as exc:
        print(json.dumps(dict(status="BLOCKED", error=str(exc))), file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, sort_keys=True, default=int))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
