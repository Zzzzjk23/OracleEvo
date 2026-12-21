"""Re-check everything: preflight, frozen files, lock, second aggregation, and the key numbers by a separate route.

The separate route reads parquet rows directly and loops in plain Python. It shares no aggregation code with d1, d2
or analyze, so a shared mistake in those modules shows up here.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

from . import common as c

STAGES = {"d2": ["--jobs", "6"], "outcomes": [], "d1": [], "analyze": []}
DEFINED = {"F1", "F2", "Hit"}


def recompute(stage: str, folder: str) -> dict:
    """Run one aggregation again into an empty folder and compare every file byte by byte."""
    out = Path(folder) / stage
    out.mkdir()
    run = subprocess.run([sys.executable, "-m", "phase3.exp35de", stage, "--out", str(out), *STAGES[stage]], cwd=c.REPO_ROOT,
                         capture_output=True, text=True, encoding="utf-8", errors="replace")
    if run.returncode:
        raise RuntimeError(f"{stage}: {run.stderr[-2000:]}")
    files = sorted(p.name for p in out.iterdir())
    return dict(files=len(files), different=[n for n in files if (out / n).read_bytes() != (c.RESULTS / n).read_bytes()])


def matrices() -> dict:
    """Rebuild the cached matrices from the shards and compare every array."""
    from . import d1, data as d
    out = {}
    for name, path, build in (("g122", d.G122_MATS, d.build_g122), ("old32", d.OLD_MATS, d.build_old), ("bridge", d.BRIDGE_MATS, d1.build_bridge)):
        a, b = d.load_mats(path), build()
        out[name] = a.keys() == b.keys() and all(
            a[m].cands == b[m].cands and all(np.array_equal(getattr(a[m], k), getattr(b[m], k)) for k in ("db", "q", "code")) for m in a)
    return out


def archive() -> dict:
    from . import phase35_d1d2e_preflight as pre
    report = pre.run(c.REPO_ROOT, quick=False)
    old = c.read_json(c.BUILD / "old_files_before.json")
    now = c.locked_files()
    return dict(preflight=report["status"], digest_equal=report["audit_digest"] == c.PREFLIGHT_DIGEST, old_files=len(now),
                old_files_changed=sorted(k for k in old.keys() | now.keys() if old.get(k) != now.get(k)))


def lock() -> dict:
    x = c.read_json(c.RESULTS / "plan_lock.json")
    now = c.code_hashes()
    t = c.read_json(c.RESULTS / "trace_lock.json")
    return dict(code_changed_after_lock=sorted(k for k, v in x["code"].items() if now.get(k) != v), code_added_after_lock=sorted(set(now) - set(x["code"])),
                private_changed=sorted(k for k, v in x["private"].items() if c.sha256_file(c.BUILD / k) != v),
                config_equal=c.plain(c.FROZEN) == x["config"],
                trace_sample_equal=c.sha256_file(c.BUILD / "trace/sample.parquet") == t["sample_sha256"],
                trace_strata_equal=c.sha256_file(c.BUILD / "trace/strata.parquet") == t["strata_sha256"])


def _mean(x) -> float:
    x = list(x)
    return sum(x) / len(x)


def _raw_cells() -> tuple[dict, dict]:
    """(pair -> {(db, q): label}) from v1 shards and from the new shards, keeping only Hit and ref_alarm rows."""
    import pyarrow.parquet as pq
    v1, new = defaultdict(dict), defaultdict(dict)
    for fold in range(5):
        ids = c.read_json(c.B35 / f"score/G122/candidates_fold{fold}.json")
        for p in sorted((c.B35 / f"score/G122/events/fold={fold}").glob("*.parquet")):
            t = pq.ParquetFile(p).read(["cand", "mutant_id", "db_id", "q_idx", "outcome"]).to_pandas()
            t = t[t.outcome.isin(["Hit", "ref_alarm"])]
            for a, m, b, q, o in t.itertuples(index=False, name=None):
                v1[ids[a], m][str(b), int(q)] = str(o)
    for p in sorted((c.BUILD / "replay/events").glob("*.parquet")):
        t = pq.ParquetFile(p).read(["exact_id", "target_id", "db_id", "q_idx", "outcome"]).to_pandas()
        t = t[t.outcome.isin(["Hit", "ref_alarm"])]
        for a, m, b, q, o in t.itertuples(index=False, name=None):
            new[a, m][str(b), int(q)] = str(o)
    return v1, new


def separate_d1() -> dict:
    """Delta and raw hits for B1, B2 and the M0-adjusted difference, from raw rows and the decision files."""
    import json
    val = pd.read_parquet(c.R35 / "validation.parquet")
    port = defaultdict(list)
    for f, r, a, e, ok in val[["fold", "rep", "arm", "exact_id", "eligible"]].itertuples(index=False, name=None):
        if ok:
            port[int(f), int(r), str(a)].append(e)
    conf = {tuple(x[k] for k in ("exact_id", "target_id", "db_id", "q_idx")): x["ok"] for x in map(json.loads, (c.BUILD / "replay/confirm.jsonl").open(encoding="utf-8"))}
    hard = {(x["exact_id"], x["target_id"]): x["ok"] for x in map(json.loads, (c.BUILD / "replay/hardcoded.jsonl").open(encoding="utf-8"))}
    cards = c.read_json(c.B35 / "private/plan.json")["private_training_plan"]
    card_dbs = {x["key"][1] for b in cards for x in b["cards"]}
    if len(card_dbs) != 39:
        raise ValueError("card databases")
    v1, new = _raw_cells()
    bands = pd.read_parquet(c.BUILD / "bands.parquet")

    def cover(e, t):
        rows = {k: o for part in (v1, new) for k, o in part.get((e, t), {}).items() if k[0] not in card_dbs}
        hits = sorted(k for k, o in rows.items() if o == "Hit")
        strict = bool(hits) and "ref_alarm" not in rows.values() and any(conf[e, t, b, q] for b, q in hits[:5]) and not hard[e, t]
        return strict, bool(hits)
    memo = {}

    def y(f, r, a, t, which):
        for e in port[f, r, a]:
            if (e, t) not in memo:
                memo[e, t] = cover(e, t)
        return int(any(memo[e, t][which] for e in port[f, r, a]))
    out = {}
    for level in ("B1", "B2"):
        for which, name in ((0, "strict"), (1, "raw")):
            tree, net, n_b, n_c = defaultdict(lambda: defaultdict(list)), defaultdict(lambda: defaultdict(list)), 0, 0
            for x in bands[bands.band == level].itertuples():
                diff = {}
                for a in ("M0", "M1", "M2", "M3", "M4", "M5"):
                    left, right = y(x.fold, x.rep, a, x.target_id, which), y(x.target_fold, x.rep, a, x.target_id, which)
                    diff[a] = left - right
                    if a != "M0":
                        n_b, n_c = n_b + left, n_c + right
                h = _mean(diff[a] for a in ("M1", "M2", "M3", "M4", "M5"))
                tree[x.function][x.target_id].append(h)
                net[x.function][x.target_id].append(h - diff["M0"])
            out[level, name] = [100 * _mean(_mean(_mean(v) for v in ts.values()) for ts in z.values()) for z in (tree, net)] + [n_b, n_c]
    t = pd.read_csv(c.RESULTS / "d1_target_paired.csv").set_index(["level", "metric", "arm"])
    worst = 0.0
    for (level, name), (delta, net, n_b, n_c) in out.items():
        row = t.loc[level, name, "history"]
        worst = max(worst, abs(delta - row.difference_pp), abs(net - t.loc[level, name, "history_minus_M0"].difference_pp),
                    abs(n_b - row.left_numerator), abs(n_c - row.right_numerator))
    return dict(values={f"{a}|{b}": [round(x, 9) for x in v] for (a, b), v in out.items()}, max_abs_error=worst, equal=worst < 1e-6)


def separate_d2() -> dict:
    """Primary D2 difference and both replacement rates, by explicit loops over every co-defined failing start."""
    import pyarrow.parquet as pq
    cells = defaultdict(lambda: defaultdict(dict))
    for fold in range(5):
        for p in sorted((c.B35 / f"score/G122/events/fold={fold}").glob("*.parquet")):
            t = pq.ParquetFile(p).read(["cand", "mutant_id", "db_id", "q_idx", "outcome"]).to_pandas()
            t = t[t.outcome.isin(["F1", "F2", "Hit"])]
            for a, m, b, q, hit in zip(t.cand, t.mutant_id, t.db_id, t.q_idx, t.outcome.astype(str) == "Hit"):
                cells[str(m)][int(a)][str(b), int(q)] = bool(hit)
    function = pd.read_csv(c.R35 / "eligibility.csv").query("cohort == 'G122'").set_index("target_id").function
    per = defaultdict(list)
    starts = 0
    for m, rows in cells.items():
        col_n, col_h = Counter(), Counter()
        for row in rows.values():
            for k, h in row.items():
                col_n[k] += 1
                col_h[k] += h
        s_c = s_i = n = 0
        for row in rows.values():
            hits, size = sum(row.values()), len(row)
            if size < 2:
                continue
            for k, h in row.items():
                if not h and col_n[k] > 1:
                    s_c += col_h[k] / (col_n[k] - 1)
                    s_i += hits / (size - 1)
                    n += 1
        starts += n
        per[function[m]].append((s_c / n, s_i / n))
    swap_c, swap_i = (1000 * _mean(_mean(v[j] for v in x) for x in per.values()) for j in (0, 1))
    t = pd.read_csv(c.RESULTS / "d2_replacements.csv")
    row = t[(t.variant == "exact") & (t.move == "fail->Hit")].iloc[0]
    worst = max(abs(swap_c - row.swap_candidate_per_1000), abs(swap_i - row.swap_input_per_1000), abs(swap_c - swap_i - row.diff_per_1000), abs(starts - row.common_starts))
    return dict(values=[round(swap_c, 9), round(swap_i, 9), starts], max_abs_error=worst, equal=worst < 1e-6)


def separate_trace() -> dict:
    """F1 shares of domain C straight from the unit file."""
    f = pd.read_parquet(c.BUILD / "trace/trace_sample.parquet")
    g = f[(f.domain == "C") & (f.outcome == "F1")]
    weight = defaultdict(float)
    for tier, big, n in zip(g.trace_tier, g.N, g.n):
        weight[tier] += big / n
    total = sum(weight.values())
    table = pd.read_csv(c.RESULTS / "e_bounds.csv")
    row = table[(table.comparison == "C") & (table.events == "F1")].iloc[0]
    low, high = sum(weight[k] for k in "SCP") / total, (sum(weight[k] for k in "SCP") + weight["U"]) / total
    worst = max(abs(low - row.low), abs(high - row.high), abs(total - row.weighted_total) / total)
    return dict(values=dict(N=weight["N"] / total, S=weight["S"] / total, C=weight["C"] / total, P=weight["P"] / total, U=weight["U"] / total),
                max_abs_error=worst, equal=worst < 1e-9)


def retier() -> dict:
    """Result of the container step, valid only for the tier file it was run on."""
    r = c.read_json(c.RESULTS / "trace_retier.json")
    return dict(r, same_tier_file=r["tiers_sha256"] == c.sha256_file(c.BUILD / "trace/trace_tiers.parquet"))


def reports() -> dict:
    from . import report
    built = report.build()
    return {name: (c.REPO_ROOT / "reports/phase3" / name).read_text(encoding="utf-8") == text for name, text in built.items()}


def _call(job):
    name, args = job
    return name, globals()[name](*args)


def main(argv=None) -> int:
    argparse.ArgumentParser(prog="python -m phase3.exp35de verify", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args(argv)
    with tempfile.TemporaryDirectory(dir=c.BUILD) as folder, ProcessPoolExecutor(6) as pool:
        single = {n: pool.submit(_call, (n, ())) for n in ("archive", "matrices", "separate_d1", "separate_d2", "separate_trace", "reports")}
        again = {s: pool.submit(recompute, s, folder) for s in STAGES}
        out = dict(lock=lock(), retier=retier(), recomputed={s: f.result() for s, f in again.items()}, **{n: f.result()[1] for n, f in single.items()})
    a, k = out["archive"], out["lock"]
    ok = dict(archive=a["preflight"] == "OK" and a["digest_equal"] and not a["old_files_changed"],
              lock=not k["private_changed"] and k["config_equal"] and k["trace_sample_equal"] and k["trace_strata_equal"],
              recomputed=not any(x["different"] for x in out["recomputed"].values()), matrices=all(out["matrices"].values()),
              separate=all(out[n]["equal"] for n in ("separate_d1", "separate_d2", "separate_trace")),
              retier=out["retier"]["same_tier_file"] and out["retier"]["units"] == 2000 and not out["retier"]["different"],
              reports=all(out["reports"].values()))
    out["checks"], out["status"] = ok, "OK" if all(ok.values()) else "FAILED"
    c.write_json(c.RESULTS / "verify.json", out)
    print(out["status"], ok, "code changed after lock:", k["code_changed_after_lock"])
    return 0 if out["status"] == "OK" else 1
