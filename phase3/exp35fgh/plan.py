"""audit: both preflights and a hash of every older file. plan: population table and the two pilot samples."""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

from . import cohorts as h
from . import common as c

OLD_REPORTS = ("3.0_*.md", "3.1_*.md", "3.2_*.md", "3.3_*.md", "3.4_*.md", "3.5_*.md", "3.5A_*.md", "3.5B_*.md", "3.5C_*.md", "3.5D*.md", "3.5E_*.md",
               "summary.md", "index.html")


def old_files() -> dict:
    """Frozen files of phase 3, 3.5 and 3.5DE, including the private inputs this round reads and the old reports."""
    from phase3.exp35de import common as de
    paths = set()
    for folder in (c.R35, c.RDE, c.BDE, c.B3, c.R3, c.B35 / "score", c.B35 / "private", c.B35 / "validation"):
        paths |= {p for p in folder.rglob("*") if p.is_file() and not p.name.startswith(("33_oof", "34_f2_oof"))}
    for pattern in OLD_REPORTS:
        paths |= set(c.REPORTS.glob(pattern))
    paths |= {c.REPO_ROOT / "builds/_divcov" / n for n in ("cov_sqlite3", "sites.txt", "sites.json")}
    for folder in ("phase3/exp35", "phase3/exp35de"):
        paths |= set((c.REPO_ROOT / folder).glob("*.py"))
    paths = sorted(paths)
    with ThreadPoolExecutor(8) as pool:
        out = dict(zip((p.relative_to(c.REPO_ROOT).as_posix() for p in paths), pool.map(c.stamp, paths)))
    out.update({k: v for k, v in de.locked_files().items() if k not in out})
    return out


def main_audit(argv=None) -> int:
    argparse.ArgumentParser(prog="python -m phase3.exp35fgh audit", description=__doc__).parse_args(argv)
    from phase3.exp35de import phase35_d1d2e_preflight as upper
    from phase3.exp35de.common import PREFLIGHT_DIGEST as UPPER
    from . import phase35_fgh_preflight as pre
    here = dict(design=c.stamp(c.DESIGN), preflight=c.stamp(c.PACKAGE / "phase35_fgh_preflight.py"))
    if here != dict(design=c.DESIGN_SHA256, preflight=c.PREFLIGHT_SHA256):
        raise ValueError(f"design or preflight copy differs from the delivered files: {here}")
    with ThreadPoolExecutor(2) as pool:
        a, b = pool.submit(pre.run, c.REPO_ROOT), pool.submit(upper.run, c.REPO_ROOT, quick=False)
        report, old = a.result(), b.result()
    if report["status"] != "OK" or report["audit_digest"] != c.PREFLIGHT_DIGEST or old["status"] != "OK" or old["audit_digest"] != UPPER:
        raise ValueError(f"preflight digests {report['audit_digest']} {old['audit_digest']}")
    files = old_files()
    path = c.BUILD / "old_files_before.json"
    if path.exists():
        before = c.read_json(path)
        changed = sorted(k for k in before.keys() | files.keys() if before.get(k) != files.get(k))
        if changed:
            raise ValueError(f"an older file changed since the first audit: {changed[:5]}")
    else:
        c.write_json(path, files)
    c.write_json(c.RESULTS / "preflight.json", dict(
        protocol=c.SPEC, files=here, preflight=report, upstream=dict(status=old["status"], audit_digest=old["audit_digest"]), old_files=len(files),
        old_files_digest=hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest(), host_python=platform.python_version(),
        host_packages={"pandas": pd.__version__, "numpy": np.__version__}))
    print(report["status"], report["audit_digest"], "| upstream", old["status"], old["audit_digest"][:12], "| old files", len(files))
    return 0


def pilot_cells(n: int) -> pd.DataFrame:
    """1,000 archived C cells: up to 40 of every state first, the rest split evenly over folds, all in digest order."""
    from phase3.exp35de import data as d
    fold, rows = h.targets().fold, []
    for t, m in sorted(d.g122().items()):
        keys = [(str(b), int(q)) for b, q in zip(m.db, m.q)]
        for e, code in zip(m.cands, m.code):
            rng = c.rng("pilot.cell", t, e)                     # 12 cells per pair keep the draw cheap and fixed
            for j in sorted(rng.permutation(len(keys))[:12]):
                rows.append((e, t, *keys[j], int(code[j]), int(fold[t])))
            for k in (c.ALARM, c.TARGET_UNKNOWN, c.F2, c.HIT, c.CODE["missing_slot"], c.CODE["invalid_sql"], c.REF_UNKNOWN):
                rows += [(e, t, *keys[j], k, int(fold[t])) for j in np.nonzero(code == k)[0][:2]]
    x = pd.DataFrame(rows, columns=[*c.CELL, "code", "fold"]).drop_duplicates(c.CELL)
    x["order"] = [c.digest("pilot.order", *k) for k in x[c.CELL].itertuples(index=False, name=None)]
    x = x.sort_values(["order", *c.CELL], ignore_index=True)
    first = x[x.groupby("code").cumcount() < 40]
    rest = x.drop(first.index)
    need = n - len(first)
    quota = need // 5
    more = rest[rest.groupby("fold").cumcount() < quota]
    last = rest.drop(more.index).head(need - len(more))
    return pd.concat([first, more, last]).drop(columns="order").reset_index(drop=True)


def pilot_tiers(n: int) -> pd.DataFrame:
    x = c.read_table(c.BDE / "trace/trace_sample.parquet", [*c.CELL, "trace_tier", "domain"])
    x = x[(x.domain == "C") & x.trace_tier.isin(["N", "S", "C", "P"])].drop(columns="domain").drop_duplicates(c.CELL).astype({"q_idx": int})
    x["order"] = [c.digest("pilot.tier", *k) for k in x[c.CELL].itertuples(index=False, name=None)]
    x = x.sort_values(["order", *c.CELL], ignore_index=True)
    first = x[x.groupby("trace_tier").cumcount() < n // 4]
    return pd.concat([first, x.drop(first.index).head(n - len(first))]).drop(columns="order").reset_index(drop=True)


def main_plan(argv=None) -> int:
    argparse.ArgumentParser(prog="python -m phase3.exp35fgh plan", description=__doc__).parse_args(argv)
    if (c.RESULTS / "design_lock.json").exists():
        raise SystemExit("design_lock.json exists, a changed plan needs a new results version")
    if c.read_json(c.RESULTS / "preflight.json")["preflight"]["status"] != "OK":
        raise ValueError("run audit first")
    p = h.population()
    c.write_table(c.BUILD / "population.parquet", p, ["target_id"])
    cells, tiers = pilot_cells(c.FROZEN["pilot_cells"]), pilot_tiers(c.FROZEN["pilot_tiers"])
    c.write_table(c.BUILD / "pilot_cells.parquet", cells, c.CELL)
    c.write_table(c.BUILD / "pilot_tiers.parquet", tiers, c.CELL)
    group = p[p.g_group.notna()].groupby("g_group")
    got = dict(targets=len(p), binaries=p.binary_sha.nunique(), functions=p.function.nunique(), stages=p.archived_stage.value_counts().to_dict(),
               f24=int(p.f_group.eq("F24").sum()), f24_binaries=p[p.f_group.eq("F24")].binary_sha.nunique(), not_applicable=int((~p.applicable).sum()),
               g_groups={g: dict(targets=len(x), binaries=x.binary_sha.nunique(), functions=x.function.value_counts().to_dict()) for g, x in group},
               pilot_cells={c.LABELS[int(k)]: int(v) for k, v in cells.code.value_counts().sort_index().items()},
               pilot_tiers=tiers.trace_tier.value_counts().to_dict())
    want = dict(targets=122, binaries=112, functions=21, f24=24, f24_binaries=23, not_applicable=18)
    sizes = {g: (v["targets"], v["binaries"]) for g, v in got["g_groups"].items()}
    if any(got[k] != v for k, v in want.items()) or sizes != dict(G14=(14, 13), G5V=(5, 4), G7T=(7, 7)) or len(cells) != 1000 or len(tiers) != 500:
        raise ValueError(f"population differs from the design: {got}")
    c.write_json(c.RESULTS / "plan.json", got)
    print(json.dumps(c.plain(got), ensure_ascii=False))
    return 0
