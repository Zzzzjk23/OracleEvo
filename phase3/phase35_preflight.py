"""OracleEvo 3.5 v1 | read-only audit of frozen Phase 3 archives. Python 3.11+, pandas, pyarrow.
Prints aggregate JSON. --plan includes private training pointers: never send it to a model.
Does not launch a DBMS, generate candidates, access a network, or open old holdouts.
"""
from __future__ import annotations
import argparse
import csv
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import random
import re
import sys

PROTOCOL = "OracleEvo-3.5-v1"
SEED = 20261216
K = ["mutant_id", "db_id", "q_idx"]
ARMS = ["M0", "M1", "M2", "M3", "M3S", "M4", "M5", "M5S"]
LOCK = {
    "opp.parquet": "88e5fd7c65d8378a99eb6c95ade2d950955035530678b219c6d0ef67e940caad",
    "mutants.parquet": "78a9c3190babe8c7967bcb425617fb545a4d2140491f599855c5852d999530b1",
    "31_real.csv": "44cb0933a1228ce77d4951bcd7a386f3a6d961fb14363b7fb85008e7071b1cd6",
    "exclude_stable.json": "0c1297805425ace2a1883579919af49f88b7a023621d1fe51c2dd1bf018b7c8a",
    "shards_index.json": "6b3b11833d7cfc637ab8b16902915423ce14cc293c5607e330448d6162120aaa",
    "scores.json": "4d03ef3c9db2f8208aafa66d7743629136b006dbc1018a18b2f7469dd054429e",
    "manifest.json": "73173273b65b3860b24bc2289c58a021fc790700094dbea2bce0504504f558f6"
}


def require(ok, why):
    if not ok:
        raise ValueError(why)


def digest(*data):
    return sha256(json.dumps(data, ensure_ascii=False, separators=(",", ":"),
                             sort_keys=True).encode()).hexdigest()


def filehash(path):
    return sha256(path.read_bytes()).hexdigest()


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def stats(a):
    return dict(inputs=len(a.drop_duplicates(K)), mutants=a.mutant_id.nunique(),
                functions=a.function.nunique(), dbs=a.db_id.nunique())


def paired(a):
    g = a.groupby(K, sort=False).y
    return a[g.transform("max") & ~g.transform("min")].copy()


def choose_shuffle(cards, known, rng):
    # Hidden row IDs, template collisions, and observational support are distinct.
    # Prefer distinct functions, then low observed support. No test outcomes.
    n = len(cards)
    ids = list(range(n))
    sig = [c["miss"][0:2] for c in cards]
    opts = []
    for _ in range(512):
        q = ids[:]
        while any(i == j for i, j in enumerate(q)):
            rng.shuffle(q)
        if any(cards[i]["hit"][0] == sig[j][0] for i, j in enumerate(q)):
            continue  # a template should not be displayed against itself
        still = sum(sig[j] in known[cards[i]["key"]] for i, j in enumerate(q))
        same = sum(sig[j] == sig[i] for i, j in enumerate(q))
        same_fn = sum(cards[i]["fn"] == cards[j]["fn"] for i, j in enumerate(q))
        opts.append(((same, still, same_fn), q))
    require(opts, "no M3S permutation")
    (same, still, same_fn), perm = min(opts, key=lambda t: (t[0][0], t[0][2], t[0][1]))
    return perm, {"unchanged": same, "supported": still, "same_function": same_fn}


def permute_tiers(cards, rng):
    out, changed, eligible = {}, 0, 0
    for role in ("hit", "miss"):
        old = [c[role][2] for c in cards]
        new = old[:]
        groups = defaultdict(list)
        for i, c in enumerate(cards):
            if old[i] != "N":
                groups[c[role][1]].append(i)  # keep Hit, F1 and F2 distinct
        for idx in groups.values():
            before = [old[i] for i in idx]
            if len(set(before)) < 2:
                continue
            eligible += len(idx)
            # Deterministic maximum-change rotation for a multiset, random tie order.
            rng.shuffle(idx)
            idx.sort(key=lambda j: old[j])
            k = max(Counter(before).values())
            for i, j in zip(idx, idx[k:] + idx[:k]):
                new[i] = old[j]
            require(Counter(new[i] for i in idx) == Counter(before), "tier margins")
        require(all((a == "N") == (b == "N") for a, b in zip(old, new)), "Reach changed")
        changed += sum(a != b for a, b in zip(old, new))
        out[role] = new
    return out, changed, eligible


def make_plans(df):
    # Sample equal numbers per function up to one extra. No balancing on tiers.
    by_fn, events = defaultdict(lambda: defaultdict(lambda: defaultdict(list))), {}
    known, folded = defaultdict(set), {}
    for t in df.sort_values(K + ["oracle", "sub_idx"]).itertuples(index=False):
        key = (t.mutant_id, t.db_id, int(t.q_idx))
        folded[t.function] = int(t.fn_fold)
        if key not in events:
            by_fn[t.function][t.mutant_id][t.db_id].append(key)
            events[key] = defaultdict(dict)
        sig = (t.tpl, t.outcome, t.tier, t.oracle, int(t.sub_idx))
        events[key][t.outcome].setdefault(t.tpl, sig)
        if not t.y:
            known[key].add(sig[:2])
    plans, diag = [], []
    for fold in range(5):
        fs = sorted(f for f in by_fn if folded[f] != fold)
        require(len(fs) >= 6, "not enough training functions")
        for rep in range(3):
            seed = int(digest(PROTOCOL, SEED, fold, rep)[:16], 16)
            rng = random.Random(seed)
            order = fs[:]
            rng.shuffle(order)
            used, cards = set(), []
            for j in range(8):
                f = order[j % len(order)]
                buckets = by_fn[f]
                mids = [m for m in sorted(buckets) if any(
                    k not in used for ks in buckets[m].values() for k in ks)]
                dbs = buckets[rng.choice(mids)]
                db = rng.choice([b for b in sorted(dbs) if any(k not in used for k in dbs[b])])
                key = rng.choice([k for k in dbs[db] if k not in used])
                used.add(key)
                obs = events[key]
                select = lambda items: items[rng.choice(sorted(items))]
                hit = select(obs["Hit"])
                outcome = rng.choice(sorted(set(obs) - {"Hit"}))
                miss = select(obs[outcome])
                require(hit[0] != miss[0], "same subpair on opposite outcomes")
                cards.append(dict(key=key, fn=f, hit=hit, miss=miss))
            rng.shuffle(cards)
            perm, checks = choose_shuffle(cards, known, rng)
            initial = dict(checks)
            for attempt in range(33):
                if not (checks["unchanged"] or checks["same_function"] or checks["supported"] > 4):
                    break
                require(attempt < 32, "M3S cannot be identified in this pack")
                # Preserve every key, success, and failure class. Re-pick the
                # failed subpair for all arms before any generation or scoring.
                for c in cards:
                    c["miss"] = select(events[c["key"]][c["miss"][1]])
                perm, checks = choose_shuffle(cards, known, rng)
            checks.update(redraws=attempt, initial_supported=initial["supported"])
            tiers, changed, eligible = permute_tiers(cards, rng)
            hs = list(range(len(cards)))
            ms = hs[:]
            rng.shuffle(hs)
            rng.shuffle(ms)
            request_order = ARMS[:]
            rng.shuffle(request_order)
            plans.append(dict(fold=fold, rep=rep, seed=seed, cards=cards,
                              hit_display=hs, miss_display=ms, m3s_source=perm,
                              m5s_tiers=tiers, request_order=request_order))
            diag.append(dict(fold=fold, rep=rep, functions=len(set(c["fn"] for c in cards)),
                             miss_N=sum(c["miss"][2] == "N" for c in cards),
                             F2=sum(c["miss"][1] == "F2" for c in cards),
                             changed_tiers=changed, variable_cells=eligible, **checks))
    return plans, diag


def audit(root, detail):
    import pandas as pd
    import pyarrow.parquet as pq

    base = root / "builds/_phase3/v1"
    tables, v = base / "tables", root / "phase3/results/v1"
    scores = root / "phase2/results/card_mutants/scores.json"
    for path in [tables / "opp.parquet", tables / "mutants.parquet", scores,
                 *(v / n for n in ("31_real.csv", "exclude_stable.json",
                                   "shards_index.json", "manifest.json"))]:
        require(filehash(path) == LOCK[path.name], "snapshot drift: " + str(path))
    man = load(v / "manifest.json")
    require(man["assignment_hash"] == "51404eb29ab128aea3beb8d2a6522c636d86f32f262ff64a8f28116d02261015",
            "unexpected assignments")
    assign = man["assignments"]
    panel = {x for arm in assign["panel"].values() for x in arm}
    cand = {x["key"]: x for x in load(scores)["candidates"] if x["key"] in panel}
    require(len(cand) == 32 and not any(c["hardcoded_own"] for c in cand.values()), "panel")
    mu = pq.read_table(tables / "mutants.parquet").to_pandas()
    require((mu.function.map(assign["function_fold"]) == mu.fn_fold).all(), "fold drift")
    gaps = mu[mu.gap]
    stable = gaps[~gaps.mutant_id.isin(load(v / "exclude_stable.json"))]
    with (v / "31_real.csv").open(encoding="utf-8-sig", newline="") as f:
        dev = {(x["target_id"], x["fix_commit"]) for x in csv.DictReader(f)
               if x["record"] == "target"}
    real = {k for k, _ in dev}
    fixes = {h for _, h in dev}
    require(len(real) == len(fixes) == len(dev) == 25, "real dev groups")
    index = load(v / "shards_index.json")
    blocked = set(real)
    for db in sorted(set(index) | {c["card"] for c in cand.values()}):
        require(re.fullmatch(r"sqlite-\d+", db), "invalid development ID")
        meta = (root / "corpus/bugs" / db / "bug.yaml").read_text(encoding="utf-8-sig")
        commit = re.search(r"git_fixed:\s*[^0-9a-f]*([a-f0-9]{40})", meta)
        require(commit, "missing repair provenance " + db)
        if commit[1] in fixes:
            blocked.add(db)
    require(not blocked.intersection(c["card"] for c in cand.values()), "panel provenance")
    def shard(db, name, **kw):
        path = base / "shards" / db / (name + ".parquet")
        require(filehash(path) == index[db]["sha256"][path.name], "shard drift " + db)
        return pq.read_table(path, **kw).to_pandas()
    jobs = pd.concat([shard(db, "mutants").assign(db_id=db) for db in sorted(index)])
    require(not jobs.duplicated(K[:2]).any(), "duplicate job")
    ok = jobs[(~jobs.setup_flag) & jobs.setup_stable_mut &
              jobs.mut_vs_ref_setup_equal.eq(True)].merge(stable, on="mutant_id", validate="m:1")
    good = ok[K[:2]]
    def opp(cols, filters):
        return pq.read_table(tables / "opp.parquet", columns=cols.split(),
                             filters=[("setup_flag", "=", False)] + filters).to_pandas()
    a = opp("mutant_id db_id q_idx oracle tier trace_ok y outcome fn_fold function "
            "chosen_pair_key in_h in_r", [("mutant_id", "in", gaps.mutant_id.tolist()),
            ("status", "=", "defined"), ("group", "!=", "baseline")])
    require(set(a.oracle) == panel and not a.duplicated(K + ["oracle"]).any(), "panel rows")
    h = a[a.in_h]
    tr = a[a.trace_ok & ~a.mutant_id.isin(mu[mu.cont_logic].mutant_id)]
    st = tr[tr.mutant_id.isin(stable.mutant_id)]
    clean = paired(st).merge(good, on=K[:2], validate="m:1")
    require((clean.in_h | clean.in_r).all(), "bad cohort")
    out = dict(protocol=PROTOCOL, seed=SEED, historical_gap=len(gaps), stable_gap=len(stable),
               H_defined=stats(h), H_contrast=stats(paired(h)),
               H_trace=stats(paired(tr[tr.in_h])), H_stable=stats(paired(st[st.in_h])),
               H_same_setup=stats(clean[clean.in_h]), HR_same_setup=stats(clean), dev_fixes=len(fixes))
    del a, h, tr, st
    b = opp("mutant_id db_id q_idx oracle y_any fn_fold function in_r status",
            [("mutant_id", "in", stable.mutant_id.tolist()), ("group", "=", "baseline")])
    b = b.merge(good, on=K[:2], validate="m:1")
    require(not b.duplicated(K + ["oracle"]).any(), "duplicate baseline")
    groups = b.assign(defined=b.status.eq("defined")).groupby(K, as_index=False).agg(
        n=("oracle", "size"), complete=("defined", "sum"), hit=("y_any", "any"))
    require(groups.n.eq(6).all(), "incomplete baseline rows")
    r = b[b.in_r]
    base_hit = set(r.loc[r.y_any.eq(True), "mutant_id"])
    test = r[~r.mutant_id.isin(base_hit)].drop_duplicates(K)
    out.update(R_setup=stats(r), R_already_hit=len(base_hit), R_gap=stats(test),
               R_jobs=len(test.drop_duplicates(K[:2])),
               R_by_fold=[stats(test[test.fn_fold == i]) for i in range(5)])
    train = clean[~clean.db_id.isin(blocked)].merge(
        groups.query("complete == 6 and not hit")[K], on=K, validate="m:1")
    cols = ["db_id", "q_idx", "oracle", "sub_idx", "pair_key"]
    sub = pd.concat([shard(db, "attempts", columns=cols, filters=[("instantiated", "=", True)])
                     for db in sorted(train.db_id.unique())])
    sub = sub.groupby(["db_id", "q_idx", "oracle", "pair_key"], as_index=False).sub_idx.min()
    df = train.merge(sub.rename(columns={"pair_key": "chosen_pair_key"}),
                     on=["db_id", "q_idx", "oracle", "chosen_pair_key"], validate="m:1")
    require(len(df) == len(train), "unmapped subpair")
    df["tpl"] = [digest("subpair", sorted(cand[o]["pairs"][i]))
                 for o, i in zip(df.oracle, df.sub_idx)]
    hit, miss = df[df.y], df[~df.y].copy()
    miss["signature"] = list(zip(miss.tpl, miss.outcome))
    out.update(history=stats(df), H_history=stats(df[df.in_h]), R_history=stats(df[df.in_r]),
               history_by_fold=[stats(df[df.fn_fold == i]) for i in range(5)],
               hit_tiers=dict(Counter(hit.tier)), miss_tiers=dict(Counter(miss.tier)),
               hit_subpairs=hit.tpl.nunique(), miss_subpairs=miss.tpl.nunique(),
               inputs_with_F2=stats(df[df.outcome == "F2"])["inputs"])
    # Independent uniform historical destination and uniform failure row, with replacement.
    for column in ["oracle", "signature"]:
        freq = Counter(miss[column])
        bags = miss.groupby(K)[column].agg(set)
        out["support_" + column] = sum(sum(freq[x] for x in bag) for bag in bags) / (len(bags)*len(miss))
    plans, checks = make_plans(df)
    out.update(plan_digest=digest(plans), checks=checks, requests=len(plans)*len(ARMS),
               slots=len(plans)*len(ARMS)*5)
    require([out[z]["inputs"] for z in ("H_contrast", "H_trace", "H_stable",
               "H_same_setup", "HR_same_setup", "history", "R_gap")] ==
            [320, 275, 270, 222, 2204, 1476, 74209], "input counts")
    require([x["mutants"] for x in out["R_by_fold"]] == [32, 7, 48, 23, 12], "test fold sizes")
    require(all(c["unchanged"] == 0 and c["supported"] <= 4 for c in checks), "weak M3S")
    require(all(c["changed_tiers"] >= 4 for c in checks), "weak M5S")
    require(out["plan_digest"] == "d54acb0f9ec4f67c167f315ccd7d1450bddd6914d727fb0fab83a54d797cd9d3",
            "training plan drift: compare sort, input bytes and Python environment")
    if detail:
        out["private_training_plan"] = plans
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", type=Path, default=Path.cwd(), help="CoEvoDB_new root")
    p.add_argument("--plan", action="store_true", help="include private source pointers in JSON")
    args = p.parse_args()
    try:
        out = audit(args.repo.resolve(), args.plan)
    except (ValueError, KeyError, ImportError, OSError) as err:
        print(json.dumps({"status": "BLOCKED", "reason": str(err)}), file=sys.stderr)
        return 2
    print(json.dumps(dict(status="OK", **out), ensure_ascii=True, indent=2, sort_keys=True,
                     default=lambda x: x.item()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
