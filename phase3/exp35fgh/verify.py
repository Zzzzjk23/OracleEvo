"""verify (host): archive, lock, joins, scoring, selection_blind, independent, reproducible, tests. Every part names what it did not check."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

from . import cohorts as h
from . import common as c

TOL = 1e-8


def part(ok: bool, **facts) -> dict:
    return dict(status="OK" if ok else "FAILED", **facts)


def archive() -> dict:
    """Old files byte for byte, and the old C results counted again."""
    from . import plan, recompute
    before, now = c.read_json(c.BUILD / "old_files_before.json"), plan.old_files()
    changed = sorted(k for k in before.keys() | now.keys() if before.get(k) != now.get(k))
    old = recompute.archive()
    c.write_json(c.BUILD / "old_files_after.json", now)
    return part(not changed, files=len(now), changed=changed[:20], counted_again=old)


def lock() -> dict:
    """Locks unbroken, their own digests right, and every code change after the lock named."""
    out, ok = {}, True
    for stage in ("design", "selection"):
        x = c.need_lock(stage)
        body = {k: v for k, v in x.items() if k != "digest"}
        same = c.text_digest(json.dumps(body, sort_keys=True, ensure_ascii=False)) == x["digest"]
        now = c.code_hashes()
        ok &= same
        out[stage] = dict(digest=x["digest"], digest_ok=same, private_files=len(x["private"]), code_changed_since=sorted(k for k in now if x["code"].get(k) != now[k]), unrecorded_changes=c.unrecorded(x))
        ok &= not c.unrecorded(x)
    x = c.read_json(c.RESULTS / "selection_lock.json")
    ok &= x["design_lock"] == c.stamp(c.RESULTS / "design_lock.json")
    d = c.read_json(c.RESULTS / "design_lock.json")
    ok &= (d["design_sha256"], d["preflight_sha256"]) == (c.stamp(c.DESIGN), c.stamp(c.PACKAGE / "phase35_fgh_preflight.py"))
    return part(ok, **out, amendments=c.amendments(), unchecked="amended code is listed with its reason, the argument is not checked by program")


def joins() -> dict:
    """Every shard intact and complete, keys unique, the private tables unique on their contract keys."""
    from . import engine
    facts, ok = {}, True
    for name in ("pilot/cells", "f/cells/controls", "f/cells/f59", "f/cells/expand", "f/cells/f5b", "g/cells", "h/cells"):
        x = engine.events(c.BUILD / name, c.CELL)
        twice = int(x.duplicated(c.CELL).sum())
        ok &= len(x) > 0 and twice == 0
        facts[name] = dict(cells=len(x), duplicates=twice)
    A = c.BUILD / "analysis"
    keys = {"rescue": ["catalog", "scope", *c.K, "e0", "e1"], "f_pair_decisions": ["scope", *c.X], "g_pair_decisions": ["strategy", "draw", *c.X], "h_pair_decisions": ["scope", *c.X],
            "g_portfolio_scores": ["scope", "strategy", "draw", "target_id", "arm", "rep", "subset"], "h_portfolio_scores": ["scope", "variant", "target_id", "arm", "rep", "subset"]}
    for name, k in keys.items():
        twice = int(c.read_table(A / f"{name}.parquet", k).duplicated(k).sum())
        ok &= twice == 0
        facts[name] = dict(duplicates=twice)
    size = h.inputs().groupby("target_id").size()
    f = c.read_table(A / "f_pair_decisions.parquet", ["scope", "target_id", "n_inputs", "n_missing"])
    full = f[f.scope == "F24"]
    ok &= bool((full.n_inputs == full.target_id.map(size)).all() and (f.n_missing == 0).all())
    return part(ok, **facts, f24_rows=len(full))


def scoring() -> dict:
    """The archived verdicts reproduced by this round's executor, and the pilot."""
    t = c.read_table(c.BUILD / "f/controls.parquet")
    pilot = c.read_json(c.RESULTS / "pilot.json")
    log = c.read_json(c.RESULTS / "f_controls_run.json")["summary"]
    moved = t[t.cells_different > 0]                      # allowed only for a program whose two identical reruns disagree (amended gate)
    ok = bool((t["exit"] == t.archived_exit).all() and set(moved.target_id) <= set(log["unstable_targets"]) and pilot["passed"])
    return part(ok, control_pairs=t["exit"].value_counts().to_dict(), control_cells=int(t.cells.sum()), control_cells_different=int(t.cells_different.sum()), unstable_programs=log["unstable_targets"], pilot_cells=[pilot["cells"]["equal"], pilot["cells"]["cells"]],
                pilot_tiers=[pilot["tiers"]["equal"], pilot["tiers"]["cells"]], conflicts=pilot["cells"]["conflicts"])


def selection_blind(got: dict) -> dict:
    """The selection made again from reference files, with no result file in reach, and the scorer's task list without names."""
    tasks, ids = c.read_table(c.BUILD / "g/tasks.parquet"), c.read_table(c.BUILD / "g/task_templates.parquet")
    columns = sorted(set(tasks.columns) | set(ids.columns))
    lock_ = c.read_json(c.RESULTS / "selection_lock.json")
    ref = {p.name: c.read_json(p)["sha256"] for p in sorted((c.BUILD / "g/ref").glob("*.done"))}
    first = min(p.stat().st_mtime for p in (c.BUILD / "g/cells").glob("*.parquet"))
    before = (c.RESULTS / "selection_lock.json").stat().st_mtime < first
    ok = got["mismatched_rows"] == 0 and got["quotas_equal"] and not set(columns) & {"strategy", "rank", "score", "draw"} and ref == lock_["reference_shards"] and before
    return part(ok, different_rows=got["mismatched_rows"], equal_quota=got["quotas_equal"], layers_checked=got["checked"], task_columns=columns, reference_shards=len(ref), locked_before_first_target_shard=before)


def same(a, b) -> bool:
    if isinstance(a, dict):
        return isinstance(b, dict) and a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, (list, tuple)):
        return isinstance(b, (list, tuple)) and len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return (np.isnan(a) and np.isnan(b)) or abs(a - b) <= TOL
    return a == b


def ours() -> dict:
    """The main analysis' numbers in the shape the independent module uses."""
    x = c.read_table(c.BUILD / "analysis/rescue.parquet")
    setups = c.read_json(c.BUILD / "setup_hashes.json")
    out = {}
    for name, (catalog, scope) in dict(F59=("F59", "F24"), F_expand=("F_expand", "F24_expand"), F5B=("F59", "F5B"), F59_Gclean=("F59", "F24_clean")).items():
        w = x[(x.catalog == catalog) & (x.scope == scope) & (x.status == "rescued")]
        s = w[w.shared_deviates.fillna(False).astype(bool)]
        n = s.assign(setup=s.db_id.map(setups)).groupby(["target_id", "e0", "e1"]).setup.nunique()
        out[name] = dict(targets=sorted(set(w.target_id)), n_k=len(w[c.K].drop_duplicates()), pairs=sorted(map(list, {*w[["target_id", "e1"]].itertuples(index=False, name=None)})),
                         shared_targets=sorted(set(s.target_id)), shared_n_k=len(s[c.K].drop_duplicates()), cross_db_targets=sorted({k[0] for k in n[n >= 2].index}))
    return out


def independent(re: dict) -> dict:
    """F sets, G and H effects against the module that never imports the main aggregation.

    The main numbers are taken before rounding. The public tables hold ten significant digits, too few for an absolute
    1e-8 on values near 1,000; `reproducible` checks that those tables are these same numbers, byte for byte.
    """
    from . import g_eval, h_eval
    diff = []
    mine = ours()
    for name, sets in mine.items():
        for k, v in sets.items():
            if not same(v, re["f_sets"][name][k]):
                diff.append(f"F {name} {k}")
    g = g_eval.effects()
    n = 0
    for name, groups in re["g_effects"].items():
        for group, v in groups.items():
            for m in "SDROY":
                r = g[(g.cohort == name) & (g.group == group) & (g.metric == m)].set_index(["left", "right"])
                for (a, b), key in {("L", "R"): "L-R", ("L", "V"): "L-V"}.items():
                    n += 1
                    if not (same(float(r.at[(a, b), "difference"]), v[key][m]) and same(float(r.at[(a, b), "left_value"]), v[a][m]) and same(float(r.at[(a, b), "right_value"]), v[b][m])):
                        diff.append(f"G {name} {group} {m} {key}")
    p = h_eval.paired("G122")
    p = p[(p.scope == "G122") & (p.variant == "all")].set_index(["left", "right", "metric"])
    for pair, v in re["h_effects"]["contrasts"].items():
        a, b = pair.split("-")
        n += 8
        r = p.loc[(a, b, "S")]
        low, high = v["S_ci95"]
        if not (same(float(r.ci_low), low) and same(float(r.ci_high), high) and all(same(float(p.at[(a, b, m), "difference"]), v["mean"][m]) for m in "SDROY")):
            diff.append(f"H {pair}")
    t = h_eval.by_target().set_index("target_id").hist_minus_copy_pp
    by = {k: v["S"] for k, v in re["h_effects"]["contrasts"]["Hist-Copy5"]["by_target"].items()}
    n += len(by)
    if set(by) != set(t.index) or any(not same(float(t[k]), x) for k, x in by.items()):
        diff.append("H Hist-Copy5 by target")
    rates = h_eval.stage_rates()
    rates = rates[(rates.scope == "G122") & (rates.variant == "all")].set_index("group")
    for group, v in re["h_effects"]["arms"].items():
        for m, x in v.items():
            n += 1
            if not same(float(rates.at[group, "strict_pct" if m == "S" else f"{m}_per_1000"]), x):
                diff.append(f"H {group} {m}")
    return part(not diff, tolerance=TOL, f_sets=sum(len(x) for x in mine.values()), numbers=n, different=diff, copy5_sets=re["h_effects"]["subsets"],
                unchecked="matched slots, budget prefixes, common support and novelty tables are covered by simulated tests only")


def reproducible() -> dict:
    """All public tables and the four reports made again in an empty folder and compared byte by byte."""
    from . import analyze
    with tempfile.TemporaryDirectory(prefix="fgh_") as tmp:
        out, private = Path(tmp) / "public", Path(tmp) / "private"
        subprocess.run([sys.executable, "-B", "-m", "phase3.exp35fgh", "analyze", "--out", str(out), "--private", str(private)], cwd=c.REPO_ROOT, check=True, capture_output=True)
        names = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())
        bad = [n for n in names if n not in analyze.VOLATILE and (out / n).read_bytes() != (c.RESULTS / n).read_bytes()]
        reports = {}
        from . import report
        made = report.build(out)
        for n, text in made.items():
            path = c.REPORTS / n
            reports[n] = path.exists() and path.read_text(encoding="utf-8") == text
    return part(not bad and all(reports.values()), files=len(names), different=bad, reports=reports, not_compared=list(analyze.VOLATILE))


def tests(path: str | None) -> dict:
    """Result of the test run, read from the junit file so the command that made it is on record."""
    if not path or not Path(path).exists():
        return dict(status="NOT_VERIFIED", reason="no junit file given")
    import xml.etree.ElementTree as ET
    n = dict(tests=0, failures=0, errors=0, skipped=0)
    for s in ET.parse(path).getroot().iter("testsuite"):
        for k in n:
            n[k] += int(s.get(k, 0))
    return part(n["failures"] + n["errors"] == 0 and n["tests"] > 0, **n)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m phase3.exp35fgh verify", description=__doc__)
    ap.add_argument("--junit", action="append", default=[], help="pytest --junitxml file, may be given twice (host and container)")
    ap.add_argument("--part", action="append", help="only these parts; verify.json is then not written")
    a = ap.parse_args(argv)
    from . import recompute
    want = set(a.part or [])
    re = {}
    if not want or want & {"selection_blind", "independent"}:
        re = dict(f_sets=recompute.f_sets(), g_selection=recompute.g_selection(), g_effects=recompute.g_effects(), h_effects=recompute.h_effects())
        c.write_json(c.BUILD / "recompute.json", re)
    jobs = dict(archive=archive, lock=lock, joins=joins, scoring=scoring, selection_blind=lambda: selection_blind(re["g_selection"]), independent=lambda: independent(re),
                reproducible=reproducible, tests=lambda: {Path(p).stem: tests(p) for p in a.junit} if a.junit else tests(None))
    out = {}
    for name, f in jobs.items():
        if not want or name in want:
            out[name] = f()
            print(name, json.dumps(c.plain(out[name]), ensure_ascii=False)[:600], flush=True)
    status = [x["status"] for k, x in out.items() if k != "tests"] + [x["status"] for x in (out.get("tests", {}).values() if a.junit else [out.get("tests", {})]) if isinstance(x, dict) and "status" in x]
    out["status"] = "OK" if set(status) == {"OK"} else "INCOMPLETE" if "FAILED" not in status else "FAILED"
    if not want:
        c.write_json(c.RESULTS / "verify.json", dict(protocol=c.SPEC, **out))
    print(out["status"])
    return 0 if out["status"] != "FAILED" else 1
