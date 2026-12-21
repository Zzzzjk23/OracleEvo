"""Audit archived Phase 2 metadata and freeze label-independent Phase 3 assignments.
No SQLite executions, model calls or holdout data. Requires PyYAML.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

import yaml

SEED = "20261216"
REV = "693d3460f96ac790bca11e4923a52f4835d342c3"
BASE = {"CountWrap", "DistinctUnion", "EET", "NoREC", "SubqueryBarrier", "TLP"}
ARMS = ("card", "card_general", "none", "trigger")


def digest(*parts):
    b = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(b).hexdigest()


def folds(counts, axis):
    """Greedy load balancing with stable ties. The counts contain no outcomes."""
    totals, out = [0] * 5, {}
    for key in sorted(counts, key=lambda k: (-counts[k], digest(SEED, axis, k))):
        i = min(range(5), key=lambda j: (totals[j], j))
        totals[i] += counts[key]
        out[key] = i
    return out


def template(pairs):
    # Exact SQL, with only direction, duplicate pairs and pair order removed.
    return digest("tpl", sorted({tuple(sorted(p)) for p in pairs}))


def panel(candidates):
    pools = {a: sorted((c for c in candidates if c["condition"] == a
                        and not c["hardcoded_own"]), key=lambda c: digest(SEED, "panel", c["key"]))
             for a in ARMS}
    used, chosen = set(), {a: [] for a in ARMS}
    for _ in range(8):
        for a in ARMS:
            for c in pools[a]:
                h = template(c["pairs"])
                if h not in used:
                    used.add(h)
                    chosen[a].append(c["key"])
                    break
    return chosen


def audit(root):
    files, issues = {}, []

    def content(rel):
        raw = (root / rel).read_bytes()
        files[rel] = hashlib.sha256(raw).hexdigest()
        return raw.decode("utf-8-sig")

    def read(rel):
        return json.loads(content(rel))

    def collect(pattern):
        return [p.relative_to(root).as_posix() for p in sorted(root.glob(pattern))]

    def check(ok, msg):
        if not ok:
            issues.append(msg)

    scores = read("phase2/results/card_mutants/scores.json")
    real = read("phase2/results/rescore/scores.json")
    summary = read("phase2/results/divergence/summary.json")
    sites = read("builds/_divcov/sites.json")
    check(sites["rev"] == summary["rev"] == content("builds/_mutprobe/REV").strip() == REV,
          "Reference revision changed")
    muts = {m["id"]: m for m in scores["mutants"]}
    cases = {t["id"]: t for t in real["targets"]}
    cand = {c["key"]: c for c in scores["candidates"]}
    check(len(muts) == len(scores["mutants"]) and len(cand) == len(scores["candidates"])
          and len(cases) == len(real["targets"]), "Duplicate entity IDs")
    check(set(muts) == set(sites["mutants"]), "Site ID mismatch")
    check(all(o in cand and m in muts for o, m in scores["caught"]), "Unknown score ID")
    check(len(set(map(tuple, scores["caught"]))) == len(scores["caught"]), "Duplicate score hits")
    check(all((set(cand) | {"baseline/" + o for o in BASE}) <= set(t.get("results", {}))
              for t in cases.values()), "Incomplete dev rows")
    labels = {}
    for p in collect("phase2/card_mutants/*.yaml"):
        for m in yaml.safe_load(content(p))["mutants"]:
            key, lab = m["id"], sorted(m["caught_by_existing_oracles"])
            check(set(lab) <= BASE and labels.setdefault(key, lab) == lab, "Conflicting label " + key)
            check(key in muts and m["function"] == muts[key]["function"], "Function mismatch " + key)
    check(set(muts) == set(labels), "Current label keys do not match mutants")
    mappable = {k for k, v in sites["mutants"].items() if v["slots"]}
    dbs = sorted({d for m in muts.values() for d in m["databases"]})
    check(set(dbs) <= set(cases), "Non-dev database")
    expected = {(m, d) for m in mappable for d in muts[m]["databases"]}
    observed, counts = set(), Counter()
    for p in collect("builds/_divcov/db/*.json"):
        x = read(p)
        check(x["db"] == Path(p).stem and set(x["mutants"]) == set(x["setup_flag"]),
              "Cache identity mismatch " + p)
        observed.update((m, x["db"]) for m in x["mutants"])
        counts["query_only_db_pairs"] += sum(not v for v in x["setup_flag"].values())
        counts["base_rows"] += len(x["base"])
        counts["unique_pair_events"] += sum(r[2] for r in x["uniq"])
        for o, m, tier, n, defined, hit in x["base"]:
            if not (o in {"baseline/" + s for s in BASE} and m in x["setup_flag"]
                    and tier in {"N", "S", "C", "P"} and 0 <= hit <= defined <= n):
                raise ValueError("Malformed aggregate in " + p)
            counts["base_n"] += n
            counts["base_defined"] += defined
    check(observed == expected, "Cache does not match archived database assignments")
    for p in ("phase2/oracles.yaml", "phase2/oracles_nowhere.yaml", "phase2/query_pool.py",
              "phase2/oracle.py", "phase2/query_parts.py", "phase2/divergence.py",
              "phase2/divergence_case.py", "phase2/rescore.py", "tools/canon.py",
              "builds/_divcov/sites.txt"):
        content(p)
    def binary(rel):
        path = Path(rel)
        if path.is_absolute() or ".." in path.parts:
            return False
        p = root / path
        return p.is_file() and p.stat().st_size > 0

    check(binary("builds/_divcov/cov_sqlite3") and binary("builds/_mutprobe/base_sqlite3"),
          "Reference or instrumented binary unavailable")
    fn = Counter(m["function"] for m in muts.values())
    selected = panel(list(cand.values()))
    check(all(len(v) == 8 for v in selected.values()), "Panel quota not met")
    check(all(set(v) <= cand.keys() for v in selected.values()), "Panel ID mismatch")
    counts.update(dict(mutants=len(muts), mapped=len(mappable), functions=len(fn), databases=len(dbs),
                       dev_targets=len(cases), candidates=len(cand), caught_records=len(scores["caught"]),
                       canonical_templates=len({template(c["pairs"]) for c in cand.values()}),
                       hardcoded_own=sum(bool(c["hardcoded_own"]) for c in cand.values()),
                       current_gap=sum(not v for v in labels.values()),
                       stale_gap=sum(not m["existing"] for m in muts.values()),
                       mutant_db=sum(len(m["databases"]) for m in muts.values()),
                       mapped_db=len(observed),
                       binary_paths_found=sum(binary(m["binary"].removeprefix("/work/")) for m in muts.values())))
    counts["clean_templates"] = len({template(c["pairs"]) for c in cand.values() if not c["hardcoded_own"]})
    anchors = dict(clean_templates=144, mutants=378, mapped=377, functions=38, databases=93, dev_targets=104,
                   candidates=187, caught_records=14904, canonical_templates=166, hardcoded_own=22,
                   current_gap=152, stale_gap=177, mutant_db=4801, mapped_db=4785,
                   query_only_db_pairs=2827, base_rows=61516, base_n=1827581, base_defined=1774701,
                   unique_pair_events=55611194, binary_paths_found=378)
    for name, value in anchors.items():
        check(counts[name] == value, f"{name} observed={counts[name]} expected={value}")
    assignments = dict(function_fold=folds(fn, "fn"), db_fold=folds({d: 1 for d in dbs}, "db"),
                       panel=selected,
                       random_db={m: sorted(dbs, key=lambda d: digest(SEED, "db12", m, d))[:12]
                                  for m in sorted(mappable)})
    ff = assignments["function_fold"]
    fold_summary = [
        dict(fold=i, functions=sum(v == i for v in ff.values()),
             mutants=sum(ff[m["function"]] == i for m in muts.values()),
             gaps=sum(ff[m["function"]] == i and not labels.get(m["id"], []) for m in muts.values()))
        for i in range(5)
    ]
    random_pairs = {(m, db) for m, rows in assignments["random_db"].items() for db in rows}
    check(len(random_pairs) == 12 * len(mappable), "DB sampling quota not met")
    allocation = dict(folds=fold_summary, panel_size=sum(map(len, selected.values())),
                      random_pairs=len(random_pairs), shared=len(random_pairs & observed),
                      additional=len(random_pairs - observed))
    return dict(allocation=allocation, protocol="OracleEvo-3-v1", seed=SEED, sqlite_rev=REV, checks=sorted(set(issues)),
                status="REVIEW" if issues else "OK", counts=dict(counts), files=files,
                assignments=assignments, assignment_hash=digest(json.dumps(assignments, sort_keys=True)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="CoEvoDB_new root")
    parser.add_argument("--out", type=Path, help="Optional new JSON manifest. Existing files are never overwritten.")
    args = parser.parse_args()
    result = audit(args.root.resolve())
    print(json.dumps({k: v for k, v in result.items() if k not in {"files", "assignments"}},
                     indent=2, sort_keys=True))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("x", encoding="utf-8", newline="\n") as f:
            json.dump(result, f, indent=2, sort_keys=True, ensure_ascii=False)
            f.write("\n")
    return 0 if result["status"] == "OK" else 2


if __name__ == "__main__":
    raise SystemExit(main())
