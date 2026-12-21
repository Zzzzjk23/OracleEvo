"""Verify the frozen 3.5 archive and materialize the evaluation and fold tables."""
from __future__ import annotations

import argparse
import ast
import collections
import csv
import json
import re
import tempfile
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq

from phase3 import common as p3, phase35_preflight as pre
from phase3.phase35_preflight import K, paired, require, stats
from phase3.exp35 import common as c

TABLES = c.PHASE3_BUILD / "tables"
CARDS = c.REPO_ROOT / "phase2/results/card_mutants/scores.json"
RESCORE = c.REPO_ROOT / "phase2/results/rescore/scores.json"


def parser(description: str) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=description)
    p.add_argument("--results-dir", type=Path, default=c.RESULTS)
    p.add_argument("--build-dir", type=Path, default=c.BUILD)
    p.add_argument("--plan", type=Path, help="private preflight JSON (defaults to local then frozen plan)")
    p.add_argument("--catalog", type=Path, help="known_pairs.jsonl (defaults to results directory)")
    return p


def paths(args):
    r, private = args.results_dir, args.build_dir / "private"
    local = private / "plan.json"
    plan = args.plan or (local if local.exists() else c.PLAN)
    catalog = args.catalog or r / "known_pairs.jsonl"
    return r, private, plan, catalog


def checked_plan(path):
    plan = c.read_json(path)
    plans = plan["private_training_plan"]
    require(c.digest(plans) == plan["plan_digest"] == c.FROZEN["plan_digest"], "training plan drift")
    return plan


def provenance():
    """Same development targets and repair exclusions as preflight.audit."""
    root, v = c.REPO_ROOT, c.PHASE3_RESULTS
    assign = c.read_json(v / "manifest.json")["assignments"]
    panel = {x for arm in assign["panel"].values() for x in arm}
    cand = {x["key"]: x for x in c.read_json(CARDS)["candidates"] if x["key"] in panel}
    with (v / "31_real.csv").open(encoding="utf-8-sig", newline="") as f:
        dev = {(x["target_id"], x["fix_commit"]) for x in csv.DictReader(f)
               if x["record"] == "target"}
    real = {k for k, _ in dev}
    fixes = {h for _, h in dev}
    require(len(real) == len(fixes) == len(dev) == 25, "real dev groups")
    index = c.read_json(v / "shards_index.json")
    blocked = set(real)
    for db in sorted(set(index) | {c["card"] for c in cand.values()}):
        require(re.fullmatch(r"sqlite-\d+", db), "invalid development ID")
        meta = (root / "corpus/bugs" / db / "bug.yaml").read_text(encoding="utf-8-sig")
        commit = re.search(r"git_fixed:\s*[^0-9a-f]*([a-f0-9]{40})", meta)
        require(commit, "missing repair provenance " + db)
        if commit[1] in fixes:
            blocked.add(db)
    require(not blocked.intersection(c["card"] for c in cand.values()), "panel provenance")
    return dev, blocked, panel, index


def archive(report, blocked, panel, index):
    """Repeat audit's selections in order. audit itself checks all snapshot hashes and subpair joins."""
    tables, v, base = TABLES, c.PHASE3_RESULTS, c.PHASE3_BUILD
    mu = pq.read_table(tables / "mutants.parquet").to_pandas()
    gaps = mu[mu.gap]
    stable = gaps[~gaps.mutant_id.isin(c.read_json(v / "exclude_stable.json"))]

    def shard(db, name, **kw):
        path = base / "shards" / db / (name + ".parquet")
        require(c.sha256_file(path) == index[db]["sha256"][path.name], "shard drift " + db)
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
    tr = a[a.trace_ok & ~a.mutant_id.isin(mu[mu.cont_logic].mutant_id)]
    st = tr[tr.mutant_id.isin(stable.mutant_id)]
    clean = paired(st).merge(good, on=K[:2], validate="m:1")
    require((clean.in_h | clean.in_r).all(), "bad cohort")
    del a, tr, st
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
    train = clean[~clean.db_id.isin(blocked)].merge(
        groups.query("complete == 6 and not hit")[K], on=K, validate="m:1")
    # Joining attempts in audit is many-to-one and preserves every training row.
    require(stats(train) == report["history"] and stats(test) == report["R_gap"], "cohort drift")
    require([stats(test[test.fn_fold == i]) for i in range(5)] == report["R_by_fold"], "fold drift")
    require(len(test.drop_duplicates(K[:2])) == report["R_jobs"], "job count drift")
    inputs = r.drop_duplicates(K).merge(groups[K + ["complete"]], on=K, validate="1:1")
    inputs["six_defined"] = inputs.complete.eq(6)
    return gaps, stable, train.drop_duplicates(K), inputs, base_hit, test


def query_rows(keys):
    index = c.read_json(c.PHASE3_RESULTS / "shards_index.json")
    parts = []
    for db, group in keys.groupby("db_id", sort=True):
        path = c.PHASE3_BUILD / "shards" / db / "queries.parquet"
        require(c.sha256_file(path) == index[db]["sha256"][path.name], "query shard drift " + db)
        parts.append(pq.read_table(path, columns=["db_id", "q_idx", "q_id", "cols", "from_", "p", "source"],
                                   filters=[("q_idx", "in", group.q_idx.unique().tolist())]).to_pandas())
    queries = pd.concat(parts)
    for db, _, qid, cols, from_, p, _ in queries.itertuples(index=False, name=None):
        require(qid == p3.q_id(db, cols, from_, p), "q_id mismatch " + db)
    result = keys.merge(queries, on=["db_id", "q_idx"], validate="m:1")
    require(len(result) == len(keys), "missing query slots")
    return result.sort_values(K).reset_index(drop=True)


def development(scores, dev):
    # Importing phase2.rescore pulls in sqlglot. Load only its standalone catches definition.
    path = c.REPO_ROOT / "phase2/rescore.py"
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    fn, = [f for f in tree.body if isinstance(f, ast.FunctionDef) and f.name == "catches"]
    namespace = {"collections": collections}
    exec(compile(ast.Module([fn], []), str(path), "exec"), namespace)
    caught = namespace["catches"](scores)
    baseline = {x["key"] for x in scores["candidates"] if x["key"].startswith("baseline/")}
    require(len(baseline) == 6, "expected six baselines")
    covered = set().union(*(caught[k] for k in baseline))
    pools = {x["id"]: sum(x["pool"].values()) for x in scores["targets"]}
    require(len(pools) == len(scores["targets"]) == 104 and len(covered) == 79
            and pools.keys() - covered == {k for k, _ in dev}, "D25 baseline mismatch")
    return pools, len(covered)


def old_zero(cards, gaps):
    allowed = {x["key"] for x in cards["candidates"] if not x["hardcoded_own"]}
    return set(gaps) - {mid for key, mid in cards["caught"] if key in allowed}


def eligibility_rows(stable, inputs, base_hit, zero, dev, pools):
    counts = inputs.groupby("mutant_id").agg(jobs=("db_id", "nunique"), n=("q_idx", "size"),
                                            six=("six_defined", "sum")).to_dict("index")
    rows = []
    for m in stable.itertuples():
        mid = m.mutant_id
        status = "no_R_db" if mid not in counts else "R_baseline_hit" if mid in base_hit else "G122"
        nums = counts.get(mid, dict(jobs=0, n=0, six=0))
        rows.append(dict(cohort="G122", target_id=mid, function=m.function, fold=m.fn_fold,
                         cluster_id=m.function, status=status, n_jobs=nums["jobs"], n_inputs=nums["n"],
                         n_inputs_six_defined=nums["six"], old_zero56=mid in zero))
    for target, commit in dev:
        rows.append(dict(cohort="D25", target_id=target, function="", fold="", cluster_id=commit,
                         status="D25", n_jobs=1, n_inputs=pools[target], n_inputs_six_defined="", old_zero56=""))
    return sorted(rows, key=lambda row: (row["cohort"], row["target_id"]))


def check_cards(batch, training, evaluation, blocked):
    require(not set(training).intersection(evaluation), "training/evaluation function overlap")
    for card in batch["cards"]:
        require(card["fn"] in training, "card function outside training fold")
        require(card["key"][1] not in blocked, "card shares a D25 repair")


def fold_rows(train, test, plans, blocked):
    rows = []
    for fold in sorted({b["fold"] for b in plans}):
        tr, ev = train[train.fn_fold != fold], test[test.fn_fold == fold]
        training, evaluation = sorted(set(tr.function)), sorted(set(ev.function))
        keys = set(tr[K + ["function"]].itertuples(index=False, name=None))
        for batch in plans:
            if batch["fold"] == fold:
                check_cards(batch, training, evaluation, blocked)
                require(all((*x["key"], x["fn"]) in keys for x in batch["cards"]), "unknown training input")
        rows.append(dict(fold=fold, train_functions=json.dumps(training), n_train_inputs=len(tr),
                         n_train_functions=len(training), eval_functions=json.dumps(evaluation),
                         n_eval_targets=ev.mutant_id.nunique(), n_eval_functions=len(evaluation),
                         n_eval_inputs=len(ev)))
    return rows


def write_csv(path, rows):
    c.atomic_write_text(path, pd.DataFrame(rows).to_csv(index=False, lineterminator="\n"))


def write_inputs(path, inputs):
    data = query_rows(inputs).rename(columns={"fn_fold": "fold", "complete": "n_base_defined"})
    cols = "mutant_id function fold db_id q_idx q_id cols from_ p n_base_defined six_defined".split()
    data = data[cols].astype({"q_idx": "int32", "n_base_defined": "int8", "six_defined": bool})
    require(not data.duplicated(K).any(), "duplicate G122 input")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        temp = Path(tmp) / path.name
        data.to_parquet(temp, index=False)
        temp.replace(path)


def hashes(plan, catalog):
    require(catalog.is_file(), "missing catalog: " + str(catalog))
    return {**pre.LOCK, "plan.json": c.sha256_file(plan), "known_pairs.jsonl": c.sha256_file(catalog),
            "card_mutants/scores.json": c.sha256_file(CARDS), "rescore/scores.json": c.sha256_file(RESCORE)}


def prepared_hashes(r, private):
    return {p.name: c.sha256_file(p) for p in (r / "folds.csv", r / "eligibility.csv",
            private / "g122_inputs.parquet", private / "d25_targets.json")}


def main(argv: list[str]) -> int:
    r, private, plan, catalog = paths(parser(__doc__).parse_args(argv))
    require(catalog.is_file(), "missing catalog: " + str(catalog))
    require(c.sha256_file(Path(pre.__file__)) == c.FROZEN["preflight_sha256"], "preflight drift")
    report = pre.audit(c.REPO_ROOT, True)
    saved = checked_plan(plan)
    plans = saved["private_training_plan"]
    require(report["plan_digest"] == saved["plan_digest"] and
            c.digest(report["private_training_plan"]) == saved["plan_digest"]
            and report["checks"] == saved["checks"], "saved plan differs from audit")
    dev, blocked, panel, index = provenance()
    gaps, stable, train, inputs, base_hit, test = archive(report, blocked, panel, index)
    no_db = set(stable.mutant_id) - set(inputs.mutant_id)
    pools, covered = development(c.read_json(RESCORE), dev)
    zero = old_zero(c.read_json(CARDS), gaps.mutant_id)
    issues = [] if len(zero) == 56 else [f"expected 56 old uncovered gaps, observed {len(zero)}"]
    folds = fold_rows(train, test, plans, blocked)
    counts = dict(historical_gap=len(gaps), stable_gap=len(stable), no_R_db=len(no_db),
                  R_baseline_hit=len(base_hit), history=len(train), G122=test.mutant_id.nunique(),
                  functions=test.function.nunique(), jobs=len(test.drop_duplicates(K[:2])), inputs=len(test),
                  by_fold=[x["n_eval_targets"] for x in folds])
    require(counts == dict(historical_gap=152, stable_gap=148, no_R_db=22, R_baseline_hit=4,
                           history=1476, G122=122, functions=21, jobs=1219, inputs=74209,
                           by_fold=[32, 7, 48, 23, 12]), f"unexpected counts {counts}")
    g122 = inputs[~inputs.mutant_id.isin(base_hit)]
    counts.update(old_zero56=len(zero), dev_total=len(pools), dev_covered=covered, D25=len(dev),
                  six_defined=int(g122.six_defined.sum()), requests=report["requests"])
    eligibility = eligibility_rows(stable, inputs, base_hit, zero, dev, pools)
    write_inputs(private / "g122_inputs.parquet", g122)
    c.atomic_write_json(private / "d25_targets.json",
                        [dict(target_id=k, fix_commit=h) for k, h in sorted(dev)])
    c.atomic_write_json(r / "config.json", c.FROZEN)
    write_csv(r / "eligibility.csv", eligibility)
    write_csv(r / "folds.csv", folds)
    manifest = dict(protocol=c.PROTOCOL, plan_digest=saved["plan_digest"], hashes=hashes(plan, catalog),
                    counts=counts, excluded=dict(no_R_db=sorted(no_db), R_baseline_hit=sorted(base_hit)),
                    prepared=prepared_hashes(r, private), issues=issues)
    c.atomic_write_json(r / "manifest.json", manifest)
    print(json.dumps(counts, sort_keys=True))
    return 0
