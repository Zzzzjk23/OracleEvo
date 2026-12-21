"""Read-only audit for OracleEvo 3.5F/G/H, using the 2026-12-17 SQLite mutation archive.

Python 3.11+, pandas, numpy and pyarrow. No experiment code is imported. No SQL
or model is run. stdout is aggregate JSON. Failure returns 2 with JSON on stderr.
The importable run(root) checks pinned input bytes and recomputes cohort joins.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

SPEC = "OracleEvo-3.5FGH-v1"
K = ["target_id", "db_id", "q_idx"]
X = ["target_id", "exact_id"]
HIST = ["M1", "M2", "M3", "M4", "M5"]
FNS = ["computeNumericType", "sqlite3AtoF", "sqlite3ExprCollSeq"]
OUTSIDE = ["sqlite3DeleteFrom", "sqlite3GenerateConstraintChecks", "convertToWithoutRowidTable"]
PIN = {
    "phase3/results/35de_v1/verify.json": "7df92cdb1917adc8ee178fa05a45b614c396b4c13c866c59ab2a7ee63873f4a2",
    "phase3/results/35de_v1/plan_lock.json": "7209b7a801310baaa4a8ed2932fb612061c76df23ae2b2134386919adc57bcd6",
    "phase3/results/35de_v1/trace_lock.json": "e8da4d0c9d51b11b9d841b157b91b2389b34850dc4836edc3e4df73387f9dfaa",
    "phase3/results/35de_v1/e_f1_targets.csv": "7b5515d583a018bdfed11736a2cc6ccc9f7e6f2917cb0717e66fb343748876c1",
    "phase3/results/35de_v1/e_background_reach.csv": "6f6dc0574cef3bb0521d01adad65bdd14dae90e8e66af59551e974be655d8ffe",
    "phase3/results/35de_v1/d2_old_panel_by_target.csv": "7ca653c1a14007f40d60da18b2aa9f2f78cd721871a0e3a61c9ee1ca0b749c15",
    "phase3/results/35de_v1/d1_label_probe.json": "3bd5bf01df4d12477c62434ba6ecdacc8a999c98a6d5714c16f84698f8b5401d",
    "builds/_phase35de/v1/bands.parquet": "41a05bf5121130de83f5c540623550152564caf780be9b2c9ea795c461763a84",
    "builds/_phase35de/v1/membership.parquet": "7a3c09851506f94e4d32b2d851da40ac50c09ec28514b89298a3142cc78d6c43",
    "builds/_phase35de/v1/cards.parquet": "eade7c4c61eaba26e77458f09c8de97d1f5b9d9a7a1414f124b896986d2da94c",
    "builds/_phase35de/v1/pair_scores.parquet": "619dc7339e966f7df85f3453fd9d86948bacc3219862ac722753d8c4a7d43ac9",
    "builds/_phase35de/v1/trace/trace_sample.parquet": "df0fba00b159c32615a3d8e99ba680febfa6a85673d9bb65cdd96b69b5936fb2",
    "builds/_phase35de/v1/slots.parquet": "c1dc66a82742edf6ec1e9770d546166f7f65189fb1f9d2a8c75d0cc36b24e99b",
    "builds/_phase35de/v1/matrices/g122.npz": "6d950e78cbb16a191397565c325c6e84988e4f6161339518f8c98af0281b9891",
    "builds/_phase35de/v1/matrices/g122.json": "f1110ae502ed3a00591ff75a3017402e8179b41759fbfc0c87307b78664b7df0",
    "builds/_phase35de/v1/matrices/old32.npz": "34e30ffaef02a45b78cdc5e2f3b487a4046148fd3a1a2e93785d43326f31e8e6",
    "builds/_phase35de/v1/matrices/old32.json": "d9160ec914fca67e59cb9a19767604767efa428e811e0461c1bb030d61387069",
    "builds/_phase35de/v1/matrices/bridge_gclean.npz": "b5529ccd2aa83b0b28359d0a62e54f895f60a380f4f68d8f5df76fac57101029",
    "builds/_phase35de/v1/matrices/bridge_gclean.json": "c5eda3e101681549f5c9ced1e8e68db7819d25fc18522827d86ad152a811c4a9",
    "phase3/results/35v1/config.json": "950027cf736f2b7a2fb95014d88909684068b413951c426c1fccef0853f6ad38",
    "phase3/results/35v1/freeze2.json": "02d314d2a7264df685642afc660939d8a6885d69b30fb3013e12f49a36e18558",
    "phase3/results/35v1/eligibility.csv": "d36971a649e802bb401d5ee93c865dbe6f70423872449efb681ab7e3d4d1365c",
    "phase3/results/35v1/validation.parquet": "74aefad9a56792d3b8cfb4054649ec3b83b93fa66bff23d854868064786a1f2e",
    "phase3/results/35v1/candidate_target.parquet": "da61517d3145d83b72f2f7d764fe85ab51981509a0e277c33bd3152bee195bde",
    "phase3/results/35v1/target_scores.parquet": "2aa3961a1f6777df94e69b3d418e887aa627a8d495aa809f67495052e82dfd96",
    "phase3/results/35v1/portfolios.jsonl": "b59617a9263a656aa6f8df32d2b7d251e035ecac386ded6e5052656cf921fe04",
    "phase3/results/35v1/known_pairs.jsonl": "8cc660efdf6f6e18bcb0cadbf1b5e04b7c610841dca540882bf5488ed79d9723",
    "phase3/results/35v1/candidates.jsonl": "1efd0eca0c062034c65db1b859d688db704b941fbb9769e27e922a33ead7261a",
    "builds/_phase35/v1/private/g122_inputs.parquet": "cc096e9af0e5be615ef86d01d0d6ae287fe67b61841794615d47f4c16e52089c",
    "phase3/results/v1/freeze.json": "d833c57adf780ee5761f11a880ae7246dc2c5286312f2790761d2a4cd4298225",
    "phase3/results/v1/manifest.json": "73173273b65b3860b24bc2289c58a021fc790700094dbea2bce0504504f558f6",
    "phase3/results/v1/shards_index.json": "6b3b11833d7cfc637ab8b16902915423ce14cc293c5607e330448d6162120aaa",
    "builds/_phase3/v1/tables/opp.parquet": "88e5fd7c65d8378a99eb6c95ade2d950955035530678b219c6d0ef67e940caad",
    "builds/_phase3/v1/tables/mutants.parquet": "78a9c3190babe8c7967bcb425617fb545a4d2140491f599855c5852d999530b1",
    "builds/_phase3/v1/tables/queries.parquet": "119ed3ddd3e5e09963eeb5d009dbfcbaf8b296e8943fcdc7e1746a0f94bf44e5",
    "phase3/exp35de/phase35_d1d2e_preflight.py": "dd02d0b6d3a90c6bf597977d042ac16ee4f069788c42ddd529062aa47c8aabb6"
}


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def digest(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, separators=(",", ":"),
                                     sort_keys=True, default=int).encode()).hexdigest()


def numbins(ids, hashes):
    return len({hashes[m] for m in ids})


def verify_mats(root):
    counts = {}
    for name in ["g122", "old32", "bridge_gclean"]:
        idx, p = read(root / (name + ".json")), root / (name + ".npz")
        check(sha(p) == idx["sha256"], f"{name} matrix digest")
        n = 0
        with np.load(p, allow_pickle=False) as z:
            check(len(z.files) == len(idx["index"]), f"{name} keys")
            for i, (_, d) in enumerate(sorted(idx["index"].items())):
                a = z[f"m{i}"]
                check(a.shape == (len(d["cands"]), len(d["q"])) and len(d["dbs"]) == len(d["q"])
                      and a.dtype == np.uint8 and a.max() < 8, f"{name} cells")
                n += a.size
        counts[name] = n
    check(counts["g122"] == 4403573 and counts["old32"] == 2374688, "matrix size")
    return counts


def group_g(r, gt, pop, hashes):
    f = pd.read_csv(r / "e_f1_targets.csv").set_index("target_id")
    back = pd.read_csv(r / "e_background_reach.csv").set_index("target_id")
    check(f.index.is_unique and set(f.index) == set(back.index) and back.index.is_unique, "F1 metadata")
    tot = gt.groupby("target_id")[["n_hit", "n_F2", "covers"]].sum()
    check(set(tot.index) == set(pop.index), "target list")
    st = pd.Series(np.select([tot.covers.gt(0), tot.n_hit.gt(0), tot.n_F2.gt(0)],
                             ["strict", "rejected", "F2"], default="F1"), index=tot.index)
    check(set(st[st == "F1"].index) == set(f.index), "F1 classification")
    f = f.join(back[["old_reached"]])
    never = f.state.eq("never_reached_full_scan")
    outside = f.function.isin(OUTSIDE)
    check((f.loc[never, "scan_N"] == f.loc[never, "defined_cells"]).all(), "incomplete full scan")
    check((~f.loc[never, "scan_U"].gt(0)).all(), "unknown in never-reached")
    labels = np.select([outside, f.state.eq("unknown_mapping"), never & f.old_reached,
                        never & f.function.eq("allocateIndexInfo"), never],
                       ["outside", "unknown", "old_reached", "virtual", "ordinary"], default="reached_F1")
    st.loc[f.index] = labels
    expected = dict(outside=18, unknown=14, old_reached=7, virtual=5, ordinary=14, reached_F1=29,
                    F2=19, rejected=9, strict=7)
    check(st.value_counts().to_dict() == expected, "G122 partitions")
    info = {}
    for label in ["ordinary", "virtual", "old_reached"]:
        ids = st[st == label].index
        info[label] = dict(targets=len(ids), binaries=numbins(ids, hashes),
                           functions=pop.loc[ids, "function"].value_counts().to_dict(),
                           targets_digest=digest(sorted(ids)))
    return dict(stages=expected, strata=info)


def group_f(r, t, gt, tr, pop, inputs, known, cards, ps, hashes):
    source = gt[gt.target_id.map(pop.function).isin(FNS) & gt.n_ref_alarm.eq(0) & gt.n_F2.gt(0)]
    ev = tr[(tr.domain == "C") & (tr.outcome == "F2")].merge(source[X], on=X, validate="many_to_one")
    keys = ev[K].drop_duplicates()
    ids = sorted(keys.target_id.unique())
    check((len(source), len(ev), len(keys), len(ids), ev.exact_id.nunique()) == (666,4038,932,24,108),
          "F anchor support")
    check(ev.trace_tier.value_counts().to_dict() == {"S":2963,"C":1075}
          and ev.N.eq(ev.n).all() and not ev.duplicated(K + ["exact_id"]).any(), "F2 tier or duplicates")
    check(len(ev.merge(inputs[K], on=K, validate="many_to_one")) == len(ev), "unbound anchors")
    clean = keys[~keys.db_id.isin(cards.db_id)]
    panel = known[known.in_panel32]
    check((panel.source_key.nunique(), len(panel), panel.exact_id.nunique(), panel.struct_id.nunique())
          == (32,67,59,55), "panel dictionary")
    check(panel.struct_status.eq("ok").all(), "unmapped panel structure")
    old = pq.read_table(t / "tables/opp.parquet",
        filters=[("in_r","=",True), ("setup_flag","=",False), ("group","!=","baseline"),
                 ("mutant_id","in",ids)],
        columns=["mutant_id","db_id","q_idx","oracle","chosen_pair_key","status","outcome"]
        ).to_pandas().rename(columns={"mutant_id":"target_id"})
    old = old.merge(keys, on=K, validate="many_to_one")
    check(len(old)==32*len(keys) and not old.duplicated(K+["oracle"]).any()
          and set(old.oracle) == set(panel.source_key), "old preselection matrix")
    hit = old[(old.status == "defined") & (old.outcome == "Hit")]
    four = pd.read_csv(r / "d2_old_panel_by_target.csv")
    four = four[(four["group"]=="F2_no_hit") & (four.rule=="exact") & (four.inputs_with_difference>0)]
    h4 = hit[hit.target_id.isin(four.target_id)]
    check((len(four), len(h4), h4[K].drop_duplicates().shape[0], len(hit), hit.oracle.nunique(),
           hit.target_id.nunique()) == (4,558,558,714,1,5), "old witness split")
    one = panel[panel.source_key.isin(hit.oracle)]
    check(len(one)==1 and hit.chosen_pair_key.notna().all(), "expected one old atomic pair")
    cid = one.iloc[0].exact_id
    check(cid.startswith("dfe5676ebf17") and not ev[ev.target_id.isin(hit.target_id)].exact_id.eq(cid).any(),
          "old witness identity")
    review = ps[(ps.side=="B") & (ps.target_id.isin(hit.target_id)) & (ps.exact_id==cid)]
    check(len(review)==5 and review.target_id.nunique()==5 and review.hardcoded.all()
          and review.confirmed.all() and not review.covers.any(), "Gclean neutral control")
    sizes = inputs.groupby("target_id").size()
    panel_ids = set(panel.exact_id)
    prior = gt[gt.target_id.isin(ids) & gt.exact_id.isin(panel_ids)]
    return dict(anchor_events=len(ev), unique_keys=len(keys), targets=len(ids), binaries=numbins(ids,hashes),
                dbs=keys.db_id.nunique(), candidates=ev.exact_id.nunique(), pairs=len(source),
                clean_keys=len(clean), clean_targets=clean.target_id.nunique(), facets=ev.trace_tier.value_counts().to_dict(),
                keys_digest=digest(sorted([list(x) for x in keys.itertuples(index=False, name=None)])),
                old_four_keys=len(h4), old_four_binaries=numbins(four.target_id,hashes),
                old_five_keys=len(hit), old_five_neutral_on_B=len(review), old_unique_exact=1,
                panel_slots=len(panel), panel_unique=len(panel_ids), full_inputs=int(sizes.loc[ids].sum()),
                F59_full_ceiling=int(59*sizes.loc[ids].sum()),
                F59_outside_C_ceiling=int(59*sizes.loc[ids].sum()-prior.n_inputs.sum()),
                extra_catalog=len(set(known.loc[known.in_card187,"exact_id"])-panel_ids))

def group_h(b, q, pop, inputs, gt, tr, cards, ps, val):
    hit = cards[cards.side=="hit"].sort_values(["fold","rep","card"])
    check(len(hit)==120 and hit.groupby(["fold","rep"]).size().eq(8).all()
          and not hit.duplicated(["fold","rep","card"]).any(), "card batches")
    direct = hit.drop_duplicates(["fold","rep","struct_id"])
    sizes = direct.groupby(["fold","rep"]).size()
    check(len(sizes)==15 and sizes.between(6,7).all() and hit.exact_id.nunique()==15, "reuse support")
    for fold, g in hit.groupby("fold"):
        check(set(g.function).isdisjoint(set(pop.loc[pop.fold.eq(fold),"function"])), "held function leak")
    check(len(val)==600 and val.eligible.sum()==457 and val[val.eligible].exact_id.nunique()==238,
          "eligible slots")
    original = load_pq(q/"target_scores.parquet")
    original = original[(original.cohort=="G122") & (original.variant=="main") & (original.eligibility=="main")]
    check(len(original)==2928 and not original.duplicated(["target_id","arm","rep"]).any()
          and original[original.any_strict.eq(1)].target_id.nunique()==7, "original target scores")
    extra = 0
    for fold, g in direct.groupby("fold"):
        new = set(g.exact_id)-set(val.loc[val.eligible & val.fold.eq(fold),"exact_id"])
        extra += len(new)*int(inputs.fold.eq(fold).sum())
    bn = load_pq(b/"bands.parquet")
    bn = bn[(bn.band=="B2") & bn.never_card_binary]
    check((len(bn),bn.target_id.nunique(),bn.binary.nunique())==(276,23,21), "B2 no-card support")
    m = load_pq(b/"membership.parquet")
    s = m[m.eligible & m.band.isin(["B2","C"]) & m.arm.isin(HIST) & m.target_id.isin(bn.target_id)].copy()
    s["side"] = s.band.str[0]
    s = s.merge(ps, on=["side","scope_id"]+X, how="left", validate="many_to_one")
    check(s.n_hit.notna().all(), "missing pair score")
    s["changed"] = (s.n_hit + s.n_F2)>0
    s["raw"] = s.n_hit>0
    by = s.groupby(["band","target_id"])[["changed","raw","covers"]].max().groupby(level=0).sum()
    check(by.loc["B2"].tolist()==[6,1,1] and by.loc["C"].tolist()==[1,1,1], "B2 union")
    ids = set(s.loc[s.band.eq("B2") & s.changed,"target_id"])-set(s.loc[s.band.eq("C") & s.changed,"target_id"])
    hh = s[s.band.eq("B2") & s.changed & s.target_id.isin(ids)]
    uniq = hh.drop_duplicates(X)
    ev = tr[(tr.domain=="B2") & tr.outcome.ne("F1")].merge(uniq[X],on=X,validate="many_to_one")
    check((len(ids),bn[bn.target_id.isin(ids)].binary.nunique(),len(uniq),len(ev),
           len(ev[K].drop_duplicates()))==(5,3,13,917,752), "B2 extra events")
    check(ev.trace_tier.eq("S").all() and ev.outcome.eq("F2").all() and uniq.n_F2.sum()==917
          and uniq.loc[uniq.exact_id.str.startswith("c93ada823031"),"n_F2"].sum()==587, "B2 tiers")
    check(not hh.duplicated(["origin_fold","rep","arm","target_id"]).any() and len(hh)==63, "B2 opportunity count")
    return dict(portfolios=120, eligible_by_arm=val.groupby("arm").eligible.sum().to_dict(),
                empty_M0=int((val[val.arm.eq("M0")].groupby(["fold","rep"]).eligible.sum()==0).sum()),
                direct_templates=hit.exact_id.nunique(), direct_batch_sizes=sizes.value_counts().to_dict(),
                direct_not_in_eligible=len(set(hit.exact_id)-set(val.loc[val.eligible,"exact_id"])),
                direct_additional_cell_ceiling=extra, original_strict=original.groupby("arm").any_strict.sum().to_dict(),
                never_card_comparisons=len(bn)*5, never_card_targets=23, extra_targets=len(ids),
                extra_f2=len(ev), extra_keys=len(ev[K].drop_duplicates()), affected_portfolio_rows=len(hh),
                extra_dominant_template=587)


def load_pq(path):
    return pd.read_parquet(path, engine="pyarrow")


def run(root):
    root = Path(root).resolve()
    for name, expected in PIN.items():
        check(sha(root/name)==expected, "SHA-256 mismatch: "+name)
    b, r = root/"builds/_phase35de/v1", root/"phase3/results/35de_v1"
    q, t = root/"phase3/results/35v1", root/"builds/_phase3/v1"
    check(read(r/"verify.json")["status"]=="OK", "prior verification failed")
    freeze = read(root/"phase3/results/v1/freeze.json")
    for name, expected in freeze["binaries_sha256"].items():
        check(sha(root/name)==expected, "reference binary: "+name)
    check(sha(root/"builds/_divcov/sites.txt")==freeze["sites_sha256"], "position index")
    pop = pd.read_csv(q/"eligibility.csv").query("status=='G122'").set_index("target_id")
    check(len(pop)==122 and pop.index.is_unique and pop.function.nunique()==21, "population")
    hashes = freeze["mutants_sha256"]
    inputs = load_pq(root/"builds/_phase35/v1/private/g122_inputs.parquet").rename(columns={"mutant_id":"target_id"})
    check(len(inputs)==74209 and not inputs.duplicated(K).any() and inputs.fold.eq(inputs.target_id.map(pop.fold)).all(),
          "input keys")
    gt = load_pq(q/"candidate_target.parquet").query("cohort=='G122' and variant=='main'")
    check(len(gt)==7223 and not gt.duplicated(X).any() and gt.n_inputs.sum()==4403573
          and gt.covers.eq(gt.confirmed & ~gt.hardcoded & gt.n_ref_alarm.eq(0)).all(), "pair scores")
    tr, cards = load_pq(b/"trace/trace_sample.parquet"), load_pq(b/"cards.parquet")
    ps, val = load_pq(b/"pair_scores.parquet"), load_pq(q/"validation.parquet")
    known = pd.read_json(q/"known_pairs.jsonl", lines=True)
    check(all(row.exact_id==digest("tpl",[sorted([row.lhs,row.rhs])])
              for row in known.itertuples()), "catalog template identity")
    out = dict(protocol=SPEC, pinned_files=len(PIN), matrices=verify_mats(b/"matrices"),
               inputs=len(inputs), clean_inputs=int((~inputs.db_id.isin(cards.db_id)).sum()),
               targets=len(pop), binaries=numbins(pop.index,hashes),
               F=group_f(r,t,gt,tr,pop,inputs,known,cards,ps,hashes),
               G=group_g(r,gt,pop,hashes), H=group_h(b,q,pop,inputs,gt,tr,cards,ps,val))
    check(out["clean_inputs"]==38707 and out["binaries"]==112, "Gclean or binaries")
    out["audit_digest"] = digest(out)
    out["status"] = "OK"
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="root of CoEvoDB_new")
    args = parser.parse_args()
    try:
        result = run(args.repo)
    except Exception as exc:
        print(json.dumps(dict(status="BLOCKED",error=str(exc)),ensure_ascii=True), file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True, indent=2, default=int))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
