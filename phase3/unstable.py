"""Classify historical-compatibility differences of the 3.0 replay and freeze the unstable-mutant list.

Reads phase3/results/v1/replay_diff.csv (written by `replay.py compat`) and the isolated reruns in
builds/_phase3/v1/retries/<db>.jsonl (each implicated tracked pair re-run twice, alone, on both builds).

A mutant with any differing key goes into the exclusion list used by the `--tag stable` sensitivity runs.
Mutants whose only differences are in the all-oracle physical-pair aggregate (`uniq`, which also covers the
155 untracked candidates) get cause `uniq_only` and are excluded as well (strict common stable subset).
Its cause is `nondeterministic` when two isolated reruns of the same pair disagree on the mutant build,
`reference_unstable` when they disagree on the reference build, otherwise `unexplained` (consistent in
isolation, so the difference depends on batch context; candidates for DATA_REVIEW).

    python phase3/unstable.py            # writes unstable_mutants.json (detail) and exclude_stable.json (id list); prints a summary
"""
from __future__ import annotations

import argparse
import collections
import csv
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from phase3 import common  # noqa: E402

DIFF = common.RESULTS / "replay_diff.csv"
RETRIES = common.BUILD / "retries"
OUT = common.RESULTS / "unstable_mutants.json"
LIST = common.RESULTS / "exclude_stable.json"   # plain id list for --exclude-mutants


def classify(diff_rows: list[dict], retries: dict[str, list[dict]]) -> dict:
    """diff_rows: replay_diff.csv rows; retries: db -> retry records. Pure function (tested)."""
    keys = collections.defaultdict(list)
    for r in diff_rows:
        keys[r["mutant_id"]].append(r)
    reruns = collections.defaultdict(lambda: collections.defaultdict(list))
    for db, recs in retries.items():
        for r in recs:
            reruns[r["mutant_id"]][(db, r["oracle"], r["pair_key"])].append(r)
    out = {}
    for mid, rows in sorted(keys.items()):
        groups = reruns.get(mid, {})
        # compat may be re-run (retry logs are appended), so compare every rerun of a pair, not just two
        mut_flip = sum(1 for v in groups.values() if len({json.dumps(x["mut"]) for x in v}) > 1)
        ref_flip = sum(1 for v in groups.values() if len({json.dumps(x["ref"]) for x in v}) > 1)
        cause = "reference_unstable" if ref_flip else "nondeterministic" if mut_flip else "unexplained"
        out[mid] = dict(cause=cause, diff_keys=len(rows), databases=sorted({r["db"] for r in rows}),
                        rerun_pairs=len(groups), mutant_flips=mut_flip, reference_flips=ref_flip)
    return out


def uniq_differences(shards: Path, old_dir: Path) -> dict[str, int]:
    """mutant -> number of (db, tier) keys whose all-oracle [n, defined, killed] differ from the archive."""
    out = collections.Counter()
    for f in sorted(shards.glob("*/compat.json")):
        new = json.loads(f.read_text(encoding="utf-8"))
        old = json.loads((old_dir / f"{f.parent.name}.json").read_text(encoding="utf-8"))
        a = {tuple(r[:2]): r[2:] for r in old["uniq"]}
        b = {tuple(r[:2]): r[2:] for r in new["uniq"]}
        for k in a.keys() | b.keys():
            if a.get(k, [0, 0, 0]) != b.get(k, [0, 0, 0]):
                out[k[0]] += 1
    return dict(out)


def compat_totals(dbs, shards: Path, old_dir: Path) -> dict:
    """Old/new sums of n, defined, killed over the `base` rows, as `replay.py compat` prints them."""
    totals = {label: dict(n=0, defined=0, killed=0) for label in ("old", "new")}
    for db in dbs:
        for label, path in (("old", old_dir / f"{db}.json"), ("new", shards / db / "compat.json")):
            for *_, n, defined, killed in json.loads(path.read_text(encoding="utf-8"))["base"]:
                totals[label]["n"] += n
                totals[label]["defined"] += defined
                totals[label]["killed"] += killed
    return dict(databases=len(dbs), **totals)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.parse_args(argv)
    rows = list(csv.DictReader(DIFF.open(encoding="utf-8")))
    retries = {p.stem: [json.loads(x) for x in p.open(encoding="utf-8") if x.strip()]
               for p in sorted(RETRIES.glob("*.jsonl"))}
    info = classify(rows, retries)
    uniq = uniq_differences(common.BUILD / "shards", common.REPO_ROOT / "builds" / "_divcov" / "db")
    dbs = sorted(f.parent.name for f in (common.BUILD / "shards").glob("*/compat.json"))
    common.atomic_write_json(common.RESULTS / "compat_totals.json",
                             compat_totals(dbs, common.BUILD / "shards", common.REPO_ROOT / "builds" / "_divcov" / "db"))
    for mid, n in sorted(uniq.items()):
        info.setdefault(mid, dict(cause="uniq_only", diff_keys=0, databases=[], rerun_pairs=0,
                                  mutant_flips=0, reference_flips=0))["uniq_diff_keys"] = n
    causes = collections.Counter(v["cause"] for v in info.values())
    common.atomic_write_text(LIST, json.dumps(sorted(info), indent=1) + "\n")
    common.atomic_write_json(OUT, dict(source=[str(DIFF.relative_to(REPO_ROOT)), "builds/_phase3/v1/retries/*.jsonl"],
                                       command="python phase3/unstable.py", diff_rows=len(rows),
                                       causes=dict(causes), mutants=info, exclude=sorted(info)))
    print(f"diff rows {len(rows)}; mutants {len(info)}; causes {dict(causes)} -> {OUT.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
