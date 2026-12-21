"""OracleEvo 3.5 scoring. --resume reuses a cohort only when its fingerprint matches.

--fresh deletes that cohort's events and confirm/hardcoded cache rows, then reruns.
costs.csv: logical_checks and logical_sides are pre-cache work attributed to each arm.
mut_texts counts distinct mutant-side texts that arm executes per (target, database);
ref_texts counts distinct reference texts per database. Both exclude budget skips.
attributed_mut_texts and attributed_ref_texts use those same groupings and include
budget skips. wall_seconds_shared is overlapping batch wall clock and is not additive.
"""
from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
import time
from functools import cache
from importlib.util import find_spec
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

from phase3 import common as archive
from phase3.exp35 import common as c

SCORING = c.FROZEN["scoring"]
UNIT = SCORING["units_per_check"]
INVALID = ("missing_slot", "invalid_sql")
EVENTS = "cand mutant_id db_id q_idx outcome ref_status_l ref_status_r mut_status_l mut_status_r".split()
KEY = ["mutant_id", "db_id", "q_idx"]
USE_ARROW = find_spec("pyarrow") is not None
SCORE_CODE = ("phase3/exp35/score.py", "phase3/replay.py", "phase3/replay_capped.py", "phase2/oracle.py",
              "phase2/rescore.py", "phase2/falsifier.py", "tools/run_sql.py", "tools/canon.py")


def _read(path):
    if USE_ARROW:
        return pd.read_parquet(path)
    import duckdb
    return duckdb.read_parquet(str(path), hive_partitioning=False).df()


def _write(path, frame, keys):
    frame = frame.sort_values(keys, ignore_index=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as tmp:
        out = Path(tmp) / path.name
        if USE_ARROW:
            frame.to_parquet(out, index=False)
        else:
            import duckdb
            duckdb.from_df(frame).to_parquet(str(out))
        out.replace(path)


def outcome(ref_l, ref_r, mut_l, mut_r):
    for status, _ in (ref_l, ref_r, mut_l, mut_r):
        if status in INVALID:
            return status
    a, b, x, y = (v[1] for v in (ref_l, ref_r, mut_l, mut_r))
    if a is None or b is None:
        return "ref_unknown"
    if a != b:
        return "ref_alarm"
    if x is None or y is None:
        return "target_unknown"
    if x != y:
        return "Hit"
    return "F1" if x == a else "F2"


def _instantiate(template, slots):
    from phase2 import oracle

    filled = [oracle.fill(side, slots) for side in template]
    if None in filled:
        return "missing_slot"
    try:
        return tuple(oracle.check_query(side) for side in filled)
    except oracle.InvalidOracle:
        return "invalid_sql"


class Executor:
    instantiate = staticmethod(_instantiate)

    def __init__(self, cohort):
        self.cohort = cohort
        if cohort == "G122":
            from phase2 import divergence, mutant_probe
            self.base = str(mutant_probe.WORK / "base_sqlite3")
            self.targets = divergence._targets()
            self.binaries = {m["id"]: m["binary"] for m in divergence.load_mutant_records()}
        else:
            from phase2 import generalize
            self.targets = {t["id"]: t for t in generalize.targets()[0]}
            self.binaries = {}

    def binaries_for(self, target):
        if self.cohort == "G122":
            return self.binaries[target], self.base
        if target not in self.binaries:
            from refsem.run_coverage import binary_for
            t = self.targets[target]
            self.binaries[target] = tuple(binary_for(t[k], t["flags"]) for k in ("git_buggy", "git_fixed"))
        return self.binaries[target]

    def ref(self, db, texts):
        from phase3 import replay
        fixed = self.base if self.cohort == "G122" else self.binaries_for(db)[1]
        return replay.run_queries_ex(fixed, self.targets[db]["setup"], texts)

    def mut(self, mutant, db, texts):
        from phase3 import replay, replay_capped
        binary = self.binaries_for(mutant)[0]
        setup = self.targets[db]["setup"]
        if self.cohort == "D25":
            return replay.run_queries_ex(binary, setup, texts)
        return replay_capped.run_queries_budget(binary, setup, texts, budget=SCORING["mutant_budget_seconds"])

    def confirm(self, target, db, pair):
        from phase2 import rescore
        return rescore.confirm(*self.binaries_for(target), self.targets[db]["setup"], pair)

    def hardcoded(self, template, target):
        from phase2 import falsifier, oracle
        return falsifier.catches_neutral(oracle.Oracle("candidate", (template,)), *self.binaries_for(target))

    @staticmethod
    def neutral_pairs(template):
        from phase2 import falsifier, oracle, query_parts
        candidate = oracle.Oracle("candidate", (template,))
        return [oracle.instantiate(candidate, query_parts.split_query(q).slots())
                for q in falsifier.NEUTRAL_QUERIES]


def _slots(row):
    p = None if pd.isna(row.p) else row.p
    if row.q_id != archive.q_id(row.db_id, row.cols, row.from_, p):
        raise ValueError(f"q_id mismatch {row.db_id}/{row.q_idx}")
    slots = {"cols": row.cols, "from": row.from_}
    if p:
        slots["p"] = p
    return slots


def _peak_rss():
    if sys.platform == "win32":
        import psutil
        return psutil.Process().memory_info().peak_wset // 1024
    import resource
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


def _by_digest(texts):
    return sorted(texts, key=lambda t: c.digest("text", t))


def _execute(db, inputs, folds, ids, templates, owners, executor):
    """One reference batch per db, one mutant batch per job. q_idx is local to db."""
    start = time.time_ns()
    pairs, ref_texts = {}, set()
    for target, queries in inputs.items():
        for cid in ids[folds[target]]:
            for idx, slots in queries.items():
                if (cid, idx) not in pairs:
                    pair = pairs[cid, idx] = executor.instantiate(templates[cid], slots)
                    if isinstance(pair, tuple):
                        ref_texts.update(pair)
    ref = executor.ref(db, _by_digest(ref_texts))
    events = defaultdict(list)
    costs = {f: defaultdict(Counter) for f in set(folds.values())}
    ref_by_arm = defaultdict(set)

    def account(cost, side, texts, results):
        # `texts` is already the arm's distinct set: mutant side per (target, database),
        # reference side per database (the caller drops texts counted earlier in this db).
        # *_texts excludes budget skips; attributed_*_texts counts every text the arm needs.
        counts = Counter(results[t][0] for t in texts)
        cost[side + "_texts"] += len(texts) - counts["budget"]
        cost["attributed_" + side + "_texts"] += len(texts)
        cost.update({side + "_" + k: v for k, v in counts.items()})
        cost["cache_hits"] -= len(texts)

    n_texts = len(ref_texts)
    for target, queries in sorted(inputs.items()):
        fold = folds[target]
        texts, by_arm = set(), defaultdict(set)
        for cid in ids[fold]:
            needed = {t for q in queries if isinstance(p := pairs[cid, q], tuple) for t in p}
            texts.update(needed)
            for arm, multiplicity in owners[fold, cid].items():
                by_arm[arm].update(needed)
                cost = costs[fold][arm]
                cost["logical_checks"] += multiplicity * len(queries)
                sides = multiplicity * UNIT * sum(isinstance(pairs[cid, q], tuple) for q in queries)
                cost["logical_sides"] += sides
                cost["cache_hits"] += sides
        mut = executor.mut(target, db, _by_digest(texts))
        n_texts += len(texts)
        for arm, needed in by_arm.items():
            account(costs[fold][arm], "mut", needed, mut)
            account(costs[fold][arm], "ref", needed - ref_by_arm[arm], ref)
            ref_by_arm[arm].update(needed)
        for i, cid in enumerate(ids[fold]):
            for idx in queries:
                pair = pairs[cid, idx]
                if isinstance(pair, str):
                    result, statuses = pair, (None,) * 4
                else:
                    l, r = pair
                    sides = ref[l], ref[r], mut[l], mut[r]
                    result, statuses = outcome(*sides), tuple(v[0] for v in sides)
                events[fold].append((i, target, db, idx, result, *statuses))
    end = time.time_ns()
    seconds = round((end - start) / 1e9, 6)
    print(f"{db} mutants={len(inputs)} texts={n_texts} seconds={seconds}", flush=True)
    return events, costs, dict(start_ns=start, end_ns=end, peak_rss_kib=_peak_rss())


def _compat(args):
    import duckdb
    from phase2 import divergence

    start = time.monotonic()
    baseline = {k: o for k, o in divergence.all_oracles() if k.startswith("baseline/")}
    if set(baseline) != set(archive.BASELINES):
        raise ValueError("baseline catalog mismatch")
    templates = {k: o.pairs[0] for k, o in baseline.items() if len(o.pairs) == 1}
    ids = sorted(templates)
    archived = duckdb.execute("""
        SELECT mutant_id, db_id, q_idx, oracle, chosen_pair_key, outcome, status
        FROM read_parquet(?) WHERE "group"='baseline' AND db_id IN (SELECT unnest(?))
        AND oracle IN (SELECT unnest(?)) AND chosen_pair_key IS NOT NULL
        ORDER BY db_id, mutant_id, q_idx, oracle
        """, [str(c.PHASE3_BUILD / "tables/opp.parquet"), args.only_db, ids]).df()
    if archived.duplicated(KEY + ["oracle"]).any() or set(archived.db_id) != set(args.only_db):
        raise ValueError("missing database or duplicate archived opportunity")
    excluded = set(c.read_json(c.PHASE3_RESULTS / "exclude_stable.json"))
    executor = Executor("G122")
    mismatches = []
    mapping = dict(mut_unknown="target_unknown", ref_mismatch="ref_alarm", ref_unknown="ref_unknown")
    for db, rows in archived.groupby("db_id"):
        folder = c.PHASE3_BUILD / "shards" / db
        queries = {q.q_idx: _slots(q) for q in _read(folder / "queries.parquet").itertuples()}
        keys = dict(zip(*_read(folder / "pairs.parquet")[["pair_key", "pair_id"]].values.T))
        for q, name, key in rows[["q_idx", "oracle", "chosen_pair_key"]].drop_duplicates().itertuples(index=False):
            pair = _instantiate(templates[name], queries[q])
            if isinstance(pair, str) or archive.pair_id(db, *pair) != keys[key]:
                raise ValueError(f"chosen pair mismatch {db}/{q}/{name}")
        inputs = {m: queries for m in rows.mutant_id.unique()}
        events, _, _ = _execute(db, inputs, dict.fromkeys(inputs, 0), {0: ids}, templates,
                             defaultdict(Counter), executor)
        actual = {(m, q, ids[i]): (out, *statuses) for i, m, _, q, out, *statuses in events[0]}
        for row in rows.itertuples():
            expected = row.outcome if row.status == "defined" else mapping[row.status]
            got, *statuses = actual[row.mutant_id, row.q_idx, row.oracle]
            if expected != got:
                mismatches.append(dict(mutant_id=row.mutant_id, db_id=db, q_idx=row.q_idx,
                                       oracle=row.oracle, archived=expected, observed=got,
                                       reason=f"{expected}->{got}", excluded=row.mutant_id in excluded,
                                       statuses=statuses))
    total = len(archived)
    matching = total - len(mismatches)
    mismatches.sort(key=lambda x: tuple(x[k] for k in KEY + ["oracle"]))
    summary = dict(compared=total, matching=matching, rate=matching / total, oracles=ids,
                   reasons=Counter(x["reason"] for x in mismatches),
                   outside_exclusions=sum(not x["excluded"] for x in mismatches),
                   seconds=round(time.monotonic() - start, 3))
    c.write_jsonl(args.results_dir / "mismatches.jsonl", mismatches)
    c.atomic_write_json(args.results_dir / "compat.json", summary)
    print(json.dumps(summary, sort_keys=True))
    return 0


def main(argv: list[str], *, executor=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m phase3.exp35 score", description=__doc__)
    parser.add_argument("--results-dir", type=Path, default=c.RESULTS)
    parser.add_argument("--build-dir", type=Path, default=c.BUILD)
    parser.add_argument("--cohort", choices=["G122", "D25"])
    parser.add_argument("--only-db", nargs="+")
    parser.add_argument("--stage", choices=["execute", "confirm", "summarize", "all"], default="all")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--resume", action="store_true")
    mode.add_argument("--fresh", action="store_true", help="discard this cohort's events and caches")
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--skip-freeze-check", action="store_true")
    parser.add_argument("--compat-baselines", action="store_true")
    args = parser.parse_args(argv)
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    if args.fresh and (args.stage not in ("all", "execute") or args.compat_baselines):
        parser.error("--fresh requires scoring with --stage execute or all")
    if (args.skip_freeze_check or args.compat_baselines) and args.results_dir.resolve().is_relative_to(c.RESULTS.resolve()):
        parser.error("test and compatibility runs require a separate --results-dir")
    if args.compat_baselines:
        if not args.only_db or args.cohort == "D25":
            parser.error("--compat-baselines requires --only-db and G122")
        return _compat(args)
    if not args.cohort:
        parser.error("--cohort is required")
    _score(args, executor)
    return 0


def _hits(events, tries):
    if "ref_alarm" in events.values():
        return []
    return sorted(k for k, v in events.items() if v == "Hit")[:tries]


def covers(events, confirm_fn, hardcoded_fn, tries=SCORING["confirm_tries"]):
    """One candidate and target. Callbacks take (db_id, q_idx) and (), respectively."""
    if not isinstance(events, dict):
        events = {(e["db_id"], e["q_idx"]): e["outcome"] for e in events}
    counts = Counter(events.values())
    applied = len(events) - sum(counts[k] for k in INVALID)
    defined = applied - counts["ref_unknown"]
    checks = [confirm_fn(*key) for key in _hits(events, tries)]
    hardcoded = bool(counts["Hit"] and hardcoded_fn())
    return dict(n_inputs=len(events), n_instantiable=applied, n_ref_defined=defined,
                n_missing_slot=counts["missing_slot"], n_invalid_sql=counts["invalid_sql"],
                n_ref_unknown=counts["ref_unknown"],
                n_ref_alarm=counts["ref_alarm"], n_ref_holds=defined - counts["ref_alarm"],
                n_target_unknown=counts["target_unknown"], n_F1=counts["F1"], n_F2=counts["F2"],
                n_hit=counts["Hit"], n_confirm_tried=len(checks), confirmed=any(checks),
                hardcoded=hardcoded, unstable_seen=not all(checks), covers=any(checks) and not hardcoded)


def budget_prefix(inputs_in_digest_order, portfolio_slots, instantiable, cap):
    """Slots are exact IDs or None, in slot order. Return (exact_id, input_key) checks."""
    prefix = set()
    for key in inputs_in_digest_order:
        for cid in portfolio_slots:
            if cid is not None and instantiable(cid, key):
                if (len(prefix) + 1) * UNIT > cap:
                    return prefix
                prefix.add((cid, key))
    return prefix


def aggregate_portfolio(slots, events, scores, *, n_inputs, **key):
    """Eligible slots only. Events and candidate scores belong to this exact input subset."""
    selected = [s["exact_id"] for s in slots]
    hits = [s for s in slots if scores[s["exact_id"]]["covers"]]
    applicable = {q for cid in selected for q, result in events[cid].items() if result not in INVALID}
    totals = Counter()
    for cid in selected:
        for name in ("n_ref_defined", "n_ref_alarm", "n_instantiable", "n_target_unknown"):
            totals[name] += scores[cid][name]
    applied = totals["n_instantiable"]
    row = dict(**key, n_inputs=n_inputs, n_applicable=len(applicable),
               n_ref_defined=totals["n_ref_defined"], n_ref_alarm=totals["n_ref_alarm"],
               n_unknown=applied - totals["n_ref_defined"] + totals["n_target_unknown"],
               any_strict=int(bool(hits)), reuse_only=int(any(s["novelty"] == "reuse" for s in hits)),
               unstable_only=int(bool(hits) and all(scores[s["exact_id"]]["unstable_seen"] for s in hits)),
               cost_units=UNIT * applied)
    for suffix in ("", "_exact"):
        kinds = {s["novelty" + suffix] for s in hits}
        old = int(bool(kinds & {"reuse", "unknown"}))
        row["new_only" + suffix] = int("new" in kinds)
        row["old_or_unknown_only" + suffix] = old
        row["new_increment" + suffix] = row["any_strict"] - old
    return row


def _eligible(portfolio, eligibility):
    field = "eligible" if eligibility == "main" else "eligible_half"
    return [s for s in portfolio["slots"] if s[field]]


def _batch(p):
    return p["fold"], p["rep"]


def _views(cohort, target, events, keys, six, exclusions, portfolios):
    """Yield shared subsets once. Each budget prefix belongs to just one combination."""
    groups = [(p, e, _eligible(p, e)) for p in portfolios for e in ("main", "half")]
    yield "main", "", keys, events, groups
    if cohort == "D25":
        return

    def subset(selected):
        return {cid: {k: rows[k] for k in selected} for cid, rows in events.items()}

    yield "six_def", "", six, subset(six), groups
    for f, r in sorted({_batch(p) for p in portfolios}):
        remain = [k for k in keys if k[0] not in exclusions[f, r]]
        batch = [g for g in groups if _batch(g[0]) == (f, r)]
        used = {s["exact_id"] for _, _, slots in batch for s in slots}
        batch_rows = {cid: {k: events[cid][k] for k in remain} for cid in sorted(used)}
        yield "excl_card_db", f"{f}-{r}", remain, batch_rows, batch
        order = sorted(keys, key=lambda k: c.digest(c.SEED, f, r, target, *k))
        for group in batch:
            ids = [s["exact_id"] for s in group[2]]
            prefix = budget_prefix(order, ids, lambda cid, k: events[cid][k] not in INVALID,
                                   c.budget_cap(len(keys)))
            rows = {cid: {} for cid in ids}
            for cid, k in prefix:
                rows[cid][k] = events[cid][k]
            yield "budget", "", keys, rows, [group]


CONFIRM_KEY = ["cohort", "exact_id", "target_id", "db_id", "q_idx"]
TARGET_KEY = ["cohort", "variant", "eligibility", "fold", "rep", "arm", "target_id"]
CAND_KEY = ["cohort", "variant", "batch", "exact_id", "target_id"]
BUDGET_KEY = ["fold", "rep", "arm", "eligibility", "target_id"]
CACHE_FILES = ("confirm_cache.jsonl", "hardcoded_cache.jsonl")


@cache
def _binary_sha256(path: str) -> str:
    """Hash one binary path once per process."""
    return c.sha256_file(Path(path))


def _code_hashes():
    return {name: c.sha256_file(c.REPO_ROOT / name) for name in SCORE_CODE}


def _g122_facts(dbs, mutants):
    """Digest of each database setup, plus sha256 of the reference and mutant binaries."""
    from phase2 import divergence, mutant_probe

    targets = divergence._targets()
    binaries = {m["id"]: m["binary"] for m in divergence.load_mutant_records()}
    missing_db = sorted(set(dbs) - targets.keys())
    missing_m = sorted(set(mutants) - binaries.keys())
    if missing_db or missing_m:
        raise ValueError(f"missing G122 setup or binary: db={missing_db} mutant={missing_m}")
    setups = {db: c.digest(targets[db]["setup"]) for db in sorted(dbs)}
    hashes = {"reference": _binary_sha256(str(mutant_probe.WORK / "base_sqlite3"))}
    hashes.update({m: _binary_sha256(str(binaries[m])) for m in sorted(mutants)})
    return setups, hashes


def _d25_binding(executor, target_id, pool):
    """Digest of the target spec and its input-pool slots, plus both binary sha256."""
    target = executor.targets[target_id]
    buggy, fixed = executor.binaries_for(target_id)
    spec = c.digest(target["setup"], target["query"], target["git_buggy"], target["git_fixed"], target["flags"])
    return {"spec": spec, "buggy_sha256": _binary_sha256(str(buggy)),
            "fixed_sha256": _binary_sha256(str(fixed)), "slots": c.digest(pool)}


def _pair_sha256(left, right):
    """sha256 of two instantiated side texts."""
    return c.sha256_text(json.dumps([left, right], ensure_ascii=False, separators=(",", ":")))


def _fill(template, slots):
    """Same slot rule as phase2.oracle.fill, without importing oracle (that pulls in sqlglot)."""
    import re
    needed = set(re.findall(r"\{(\w+)\}", template))
    if not needed <= set(slots):
        return None
    return re.sub(r"\{(\w+)\}", lambda m: slots[m.group(1)], template)


# phase2.falsifier.NEUTRAL_QUERIES. Kept here so cache hashing does not import falsifier.
NEUTRAL_QUERIES = ("SELECT zz1 FROM zz", "SELECT zz1 FROM zz WHERE zz1 > 0")


def _hardcoded_pair_sha(template):
    """sha256 of the neutral-query instantiations of one candidate pair."""
    from phase2 import query_parts

    filled = []
    for query in NEUTRAL_QUERIES:
        parts = query_parts.split_query(query)
        if parts is None:
            raise ValueError(f"neutral query did not split: {query}")
        sides = tuple(_fill(side, parts.slots()) for side in template)
        if None not in sides:
            filled.append(sides)
    if not filled:
        raise ValueError("hardcoded pair has no instantiated neutral text")
    return c.sha256_text(json.dumps(filled, ensure_ascii=False, separators=(",", ":")))


def _expected_pair_sha(kind, key, templates, slots, instantiate):
    cid = key[1]
    if kind == "hardcoded":
        return _hardcoded_pair_sha(templates[cid])
    pair = instantiate(templates[cid], slots[key[3], key[4]])
    if not isinstance(pair, tuple):
        raise ValueError(f"invalid pair for confirmed input {key}")
    return _pair_sha256(*pair)


def _load_cache(path, key):
    if not path.exists():
        return {}
    out = {}
    for row in c.read_jsonl(path):
        ident = tuple(row[part] for part in key)
        if ident in out:
            raise ValueError(f"duplicate cache key {ident}")
        if "ok" not in row or "pair_sha256" not in row:
            raise ValueError(f"cache row missing pair_sha256: {path}")
        out[ident] = {"ok": row["ok"], "pair_sha256": row["pair_sha256"]}
    return out


def _store_cache(path, key, cache):
    c.write_jsonl(path, [dict(zip(key, ident), **cache[ident]) for ident in sorted(cache)])


def _verify_cache_pairs(kind, cache, cohort, templates, slots, instantiate):
    for key, row in cache.items():
        if key[0] != cohort:
            continue
        if row["pair_sha256"] != _expected_pair_sha(kind, key, templates, slots, instantiate):
            raise ValueError(f"pair_sha256 mismatch for {kind} {key}")


def _confirm(root, needed, raw, templates, slots, executor):
    instantiate = executor.instantiate if executor is not None else _instantiate
    for name, keys, wanted in (("confirm", CONFIRM_KEY, needed), ("hardcoded", CONFIRM_KEY[:3], raw)):
        path = root / f"{name}_cache.jsonl"
        cache = _load_cache(path, keys)
        missing = []
        for key in sorted(wanted):
            sha = _expected_pair_sha(name, key, templates, slots, instantiate)
            row = cache.get(key)
            if row is None:
                missing.append((key, sha))
            elif row["pair_sha256"] != sha:
                raise ValueError(f"pair_sha256 mismatch for {name} {key}")
        for i, (key, sha) in enumerate(missing, 1):
            _, cid, target, *rest = key
            if rest:
                db, q = rest
                pair = instantiate(templates[cid], slots[db, q])
                if not isinstance(pair, tuple):
                    raise ValueError(f"invalid pair for confirmed input {key}")
                ok = executor.confirm(target, db, pair)
            else:
                ok = executor.hardcoded(templates[cid], target)
            cache[key] = {"ok": ok, "pair_sha256": sha}
            if i % 100 == 0 or i == len(missing):
                _store_cache(path, keys, cache)
        if not path.exists():
            _store_cache(path, keys, cache)


def _evaluate(cohort, target, cluster, views, caches, output):
    confirmations, hardcoded = caches
    candidates, scores, budgets = output
    for variant, batch, keys, rows, groups in views:
        stats = {}
        for cid, events in rows.items():
            key = (cohort, cid, target)
            try:
                stats[cid] = covers(events, lambda db, q: confirmations[(*key, db, q)], lambda: hardcoded[key])
            except KeyError as err:
                raise ValueError(f"missing confirm or hardcoded cache entry {err}") from err
            if variant != "budget":
                candidates.append(dict(cohort=cohort, variant=variant, batch=batch,
                                       exact_id=cid, target_id=target, **stats[cid]))
        for p, eligibility, slots in groups:
            identity = dict(fold=p["fold"], rep=p["rep"], arm=p["arm"], eligibility=eligibility,
                            target_id=target)
            row = aggregate_portfolio(slots, rows, stats, **identity, cohort=cohort, variant=variant,
                                      cluster_id=cluster, n_inputs=len(keys))
            scores.append(row)
            if variant == "budget":
                budgets.append(dict(**identity, units_used=row["cost_units"], cap=c.budget_cap(len(keys)),
                                    covered=row["any_strict"], n_ref_alarm_prefix=row["n_ref_alarm"],
                                    n_ref_defined_prefix=row["n_ref_defined"]))


def _d25_pool(db, executor, expected):
    from phase2 import query_parts, query_pool, rescore

    t = executor.targets[db]
    if rescore.SEED != SCORING["d25_seed"] or t["git_fixed"] != expected["cluster_id"]:
        raise ValueError(f"D25 seed or fix mismatch: {db}")
    fixed = executor.binaries_for(db)[1]
    pool = query_pool.build_pool(query_parts.split_query(t["query"]), t["setup"],
                                 rescore.relations_of(fixed, t["setup"]), f"{rescore.SEED}/{db}")
    if Counter(q.source for q in pool) != expected["pool"]:
        raise ValueError(f"pool_mismatch: {db}")
    return [q.slots() for q in pool]


def _development(targets):
    from phase2 import rescore

    data = c.read_json(rescore.RESULT)
    catches = rescore.catches(data)
    baseline = [x["key"] for x in data["candidates"] if x["key"].startswith("baseline/")]
    covered = set().union(*(catches[k] for k in baseline))
    pools = {x["id"]: x["pool"] for x in data["targets"]}
    with (c.PHASE3_RESULTS / "31_real.csv").open(encoding="utf-8-sig", newline="") as f:
        dev = {(r["target_id"], r["fix_commit"]) for r in csv.DictReader(f) if r["record"] == "target"}
    if (len(pools) != 104 or len(covered) != 79 or len(baseline) != 6 or pools.keys() - covered != targets.keys()
            or dev != {(k, v["cluster_id"]) for k, v in targets.items()} or len({h for _, h in dev}) != 25):
        raise ValueError("D25 baseline or fix_commit mismatch")
    for db in targets:
        targets[db]["pool"] = pools[db]


def _inputs(args, targets):
    jobs, six, slots = defaultdict(dict), defaultdict(set), {}
    if args.cohort == "D25":
        if not args.skip_freeze_check:
            _development(targets)
        return {db: {db: {}} for db in targets}, six, slots

    frame = _read(args.build_dir / "private/g122_inputs.parquet")
    if frame.duplicated(KEY).any() or set(frame.mutant_id) != set(targets):
        raise ValueError("duplicate input or G122 target mismatch")
    if not args.skip_freeze_check:
        sizes = frame.groupby("fold").mutant_id.nunique().tolist()
        if (len(frame), frame.function.nunique(), sizes) != (74209, 21, [32, 7, 48, 23, 12]):
            raise ValueError("G122 counts mismatch")
    for row in frame.itertuples():
        db, target, q = row.db_id, row.mutant_id, row.q_idx
        if row.fold != targets[target]["fold"] or row.function != targets[target]["cluster_id"]:
            raise ValueError(f"fold/function mismatch {target}")
        if row.six_defined != (row.n_base_defined == len(archive.BASELINES)):
            raise ValueError(f"six_defined mismatch {target}/{db}/{q}")
        value = _slots(row)
        if slots.setdefault((db, q), value) != value:
            raise ValueError(f"inconsistent slots {db}/{q}")
        jobs[db].setdefault(target, {})[q] = value
        if row.six_defined:
            six[target].add((db, q))
    if not args.skip_freeze_check and sum(map(len, jobs.values())) != 1219:
        raise ValueError("G122 job count mismatch")
    return jobs, six, slots


def _event_path(folder, fold, db):
    events = folder / "events"
    return (events if fold == -1 else events / f"fold={fold}") / f"{db}.parquet"


def _complete(path, fingerprint):
    marker = path.with_suffix(".done")
    if path.is_file() and marker.is_file():
        data = c.read_json(marker)
        if data["input_hash"] == fingerprint and data["sha256"] == c.sha256_file(path):
            return data
    return None


def _shard(folder, db, fingerprint, inputs, folds, ids, templates, owners, expected, executor):
    events, costs, info = _execute(db, inputs, folds, ids, templates, owners, executor)
    if folder.name == "D25":
        pool = inputs[db]
        info["pool"] = [pool[i] for i in range(len(pool))]
    for fold in sorted({folds[m] for m in inputs}):
        path = _event_path(folder, fold, db)
        frame = pd.DataFrame(events[fold], columns=EVENTS).astype(
            {"cand": "int32", "q_idx": "int32", "outcome": "category",
             **dict.fromkeys(["mutant_id", "db_id", *EVENTS[5:]], "string")})
        _write(path, frame, ["cand", *KEY])
        c.atomic_write_json(path.with_suffix(".done"), dict(input_hash=fingerprint, costs=costs[fold],
                                                           sha256=c.sha256_file(path), **info))


def _fingerprint_payload(args, jobs, targets, executor):
    private = args.build_dir / "private"
    body = {
        "cohort": args.cohort,
        "candidates_sha256": c.sha256_file(args.results_dir / "candidates.jsonl"),
        "portfolios_sha256": c.sha256_file(args.results_dir / "portfolios.jsonl"),
        "g122_inputs_sha256": c.sha256_file(private / "g122_inputs.parquet"),
        "scoring": SCORING,
        "code": _code_hashes(),
    }
    if args.cohort == "G122":
        setups, binaries = _g122_facts(sorted(jobs), sorted(targets))
        body["setups"] = setups
        body["binaries"] = binaries
    else:
        body["targets"] = {db: _d25_binding(executor, db, [jobs[db][db][i] for i in range(len(jobs[db][db]))])
                           for db in sorted(jobs)}
    body["sha256"] = c.digest({k: v for k, v in body.items() if k != "sha256"})
    return body


def _cohort_dirty(folder, root, cohort):
    if folder.exists() and any(path.is_file() for path in folder.rglob("*")):
        return True
    for name in CACHE_FILES:
        path = root / name
        if path.is_file() and any(row.get("cohort") == cohort for row in c.read_jsonl(path)):
            return True
    return False


def _reset_cohort(folder, root, cohort):
    if folder.exists():
        shutil.rmtree(folder)
    for name in CACHE_FILES:
        path = root / name
        if path.is_file():
            c.write_jsonl(path, [row for row in c.read_jsonl(path) if row.get("cohort") != cohort])


def _bind_fingerprint(args, folder, payload):
    """Reuse confirm/hardcoded caches and shards only when this cohort's fingerprint matches."""
    root = args.build_dir / "score"
    path = root / "fingerprint.json"
    stored = c.read_json(path) if path.is_file() else {}
    previous = stored.get(args.cohort)
    if args.fresh:
        _reset_cohort(folder, root, args.cohort)
    elif previous != payload and (previous is not None or _cohort_dirty(folder, root, args.cohort)):
        raise ValueError(
            f"{args.cohort} fingerprint mismatch; use a new --build-dir or --fresh "
            "to delete this cohort's events and caches and rerun")
    stored[args.cohort] = payload
    c.atomic_write_json(path, stored)
    return payload["sha256"]


def _run_jobs(args, folder, jobs, targets, folds, ids, templates, owners, executor):
    if args.cohort == "D25":
        executor = executor or Executor(args.cohort)
        for db in sorted(jobs):
            try:
                pool = _d25_pool(db, executor, targets[db])
            except ValueError as err:
                c.atomic_write_json(folder / "events" / f"{db}.error.json", dict(target_id=db, error=str(err)))
                raise
            jobs[db] = {db: dict(enumerate(pool))}
    fingerprint = _bind_fingerprint(args, folder, _fingerprint_payload(args, jobs, targets, executor))
    selected = set(args.only_db or jobs)
    if not selected <= jobs.keys():
        raise ValueError(f"unknown databases: {selected - jobs.keys()}")
    fingerprints, pending = {}, []
    for db in sorted(jobs):
        inputs = jobs[db]
        by_target = {m: folds[m] for m in inputs}
        expected = targets[db] if args.cohort == "D25" else None
        fingerprints[db] = fingerprint
        if args.stage not in ("execute", "all") or db not in selected:
            continue
        if args.resume:
            done = {f for f in set(by_target.values()) if _complete(_event_path(folder, f, db), fingerprint)}
            by_target = {m: f for m, f in by_target.items() if f not in done}
            inputs = {m: inputs[m] for m in by_target}
            if not inputs:
                continue
        pending.append((folder, db, fingerprint, inputs, by_target, ids, templates, owners, expected))

    if args.stage in ("execute", "all"):
        for f, index in ids.items():
            name = "candidates.json" if f == -1 else f"candidates_fold{f}.json"
            c.atomic_write_json(folder / name, index)
    if pending:
        executor = executor or Executor(args.cohort)
        if args.jobs == 1:
            for job in pending:
                _shard(*job, executor)
        else:
            with ProcessPoolExecutor(max_workers=args.jobs) as workers:
                futures = [workers.submit(_shard, *job, executor) for job in pending]
                for future in as_completed(futures):
                    future.result()
    return fingerprints, executor


def _targets_from_events(folder, jobs, folds, ids, fingerprints, slots, metadata):
    """Load only one fold's three event columns and outcomes at a time."""
    for fold, index in sorted(ids.items()):
        frames = []
        for db, inputs in sorted(jobs.items()):
            if not any(folds[t] == fold for t in inputs):
                continue
            path = _event_path(folder, fold, db)
            info = _complete(path, fingerprints[db])
            if info is None:
                raise ValueError(f"missing or stale events: {path}")
            metadata[db, fold] = info
            if fold == -1:
                inputs[db] = dict(enumerate(info["pool"]))
                slots.update({(db, q): v for q, v in inputs[db].items()})
            frame = _read(path)[["cand", *KEY, "outcome"]]
            if not frame.db_id.eq(db).all() or frame.duplicated(["cand", *KEY]).any():
                raise ValueError(f"invalid shard {path}")
            frames.append(frame)
        table = pd.concat(frames, ignore_index=True)
        grouped = table.groupby("mutant_id")
        for target in sorted(t for t in folds if folds[t] == fold):
            keys = sorted((db, q) for db, inputs in jobs.items() for q in inputs.get(target, {}))
            rows = {cid: {} for cid in index}
            if index:
                for cand, _, db, q, result in grouped.get_group(target).itertuples(index=False, name=None):
                    rows[index[cand]][db, q] = result
                expected = set(keys)
                if any(v.keys() != expected for v in rows.values()):
                    raise ValueError(f"incomplete events {target}")
            yield target, keys, rows


def _publish(args, output, metadata, portfolios):
    r = args.results_dir
    candidates, scores, budgets = output
    table = pd.DataFrame(scores)
    if not args.skip_freeze_check:
        n = 2928 if args.cohort == "G122" else 3000
        sizes = table[table.variant == "main"].groupby("eligibility").size().to_dict()
        if sizes != dict(main=n, half=n):
            raise ValueError(f"unexpected {args.cohort} main row counts: {sizes}")
    fields = list(covers({}, None, None))
    for name, frame, key in [
        ("candidate_target", pd.DataFrame(candidates, columns=CAND_KEY + fields), CAND_KEY),
        ("target_scores", table, TARGET_KEY),
    ]:
        path = r / f"{name}.parquet"
        if path.exists():
            old = _read(path)
            other = old[old.cohort != args.cohort]
            if len(other):
                frame = pd.concat([frame, other], ignore_index=True)
        if frame.duplicated(key).any():
            raise ValueError(f"duplicate {name}")
        _write(path, frame, key)
    if args.cohort == "G122":
        _write(r / "budget_target.parquet", pd.DataFrame(budgets), BUDGET_KEY)
    _write_costs(args, metadata, portfolios)


def _write_costs(args, metadata, portfolios):
    # Shared texts are counted once within each arm. Worker time and RSS overlap across arms.
    r = args.results_dir
    root = args.build_dir / "score"
    costs = {arm: Counter() for arm in c.ARMS}
    # Union overlapping time intervals so parallel workers do not multiply wall time.
    last = Counter()
    for info in sorted(metadata.values(), key=lambda x: x["start_ns"]):
        for arm, counts in info["costs"].items():
            costs[arm].update(counts)
            # Shared across arms: the batch wall clock overlaps, so this column is not additive.
            costs[arm]["wall_seconds_shared"] += max(0, info["end_ns"] - max(info["start_ns"], last[arm])) / 1e9
            last[arm] = max(last[arm], info["end_ns"])
            costs[arm]["peak_rss_kib"] = max(costs[arm]["peak_rss_kib"], info["peak_rss_kib"])
    c.atomic_write_json(root / args.cohort / "costs.json", costs)
    other = root / ("G122" if args.cohort == "D25" else "D25") / "costs.json"
    if other.exists():
        for arm, counts in c.read_json(other).items():
            counts = dict(counts)
            if "wall_seconds_shared" not in counts and "wall_seconds" in counts:
                counts["wall_seconds_shared"] = counts.pop("wall_seconds")
            else:
                counts.pop("wall_seconds", None)
            peak = counts.pop("peak_rss_kib", 0)
            costs[arm].update(counts)
            costs[arm]["peak_rss_kib"] = max(costs[arm]["peak_rss_kib"], peak)
    for p in portfolios:
        costs[p["arm"]]["requests"] += 1
    for v in _read(r / "validation.parquet").itertuples():
        if pd.notna(v.cases_run):
            costs[v.arm]["validation_cases"] += int(v.cases_run)
    ledger = r / "requests.jsonl"
    if ledger.exists() or not args.skip_freeze_check:
        for request in c.read_jsonl(ledger):
            for key in ("input_tokens", "output_tokens", "latency_ms"):
                costs[request["arm"]][key] += request[key] or 0
    fields = ("requests input_tokens output_tokens latency_ms validation_cases logical_checks logical_sides "
              "ref_texts mut_texts attributed_ref_texts attributed_mut_texts cache_hits "
              "wall_seconds_shared peak_rss_kib").split()
    fields += [f"{s}_{v}" for s in ("ref", "mut") for v in
               ("ok", "timeout", "crash", "UNKNOWN_EXEC", "sql_error", "budget")]
    rows = [dict(arm=a, **{k: costs[a][k] for k in fields}) for a in sorted(costs)]
    c.atomic_write_text(r / "costs.csv", pd.DataFrame(rows).to_csv(index=False, lineterminator="\n"))


def _score(args, executor):
    r, build, cohort = args.results_dir, args.build_dir, args.cohort
    if not args.skip_freeze_check:
        _verify_freeze(r, build)
    root = build / "score"
    folder = root / cohort
    with (r / "eligibility.csv").open(encoding="utf-8-sig", newline="") as f:
        targets = {t["target_id"]: t for t in csv.DictReader(f) if t["cohort"] == t["status"] == cohort}
    if not targets:
        raise ValueError(f"no {cohort} targets")
    folds = {m: int(t["fold"]) if cohort == "G122" else -1 for m, t in targets.items()}
    for m, t in targets.items():
        t["fold"] = folds[m]
    portfolios = c.read_jsonl(r / "portfolios.jsonl")
    templates = {x["exact_id"]: (x["lhs"], x["rhs"]) for x in c.read_jsonl(r / "candidates.jsonl")}
    owners = defaultdict(Counter)
    by_fold = defaultdict(list)
    for p in portfolios:
        f = p["fold"] if cohort == "G122" else -1
        by_fold[f].append(p)
        p["slots"].sort(key=lambda s: s["slot"])
        used = [s["exact_id"] for s in _eligible(p, "main")]
        if len(set(used)) != len(used) or any(s["eligible_half"] and not s["eligible"] for s in p["slots"]):
            raise ValueError(f"inconsistent eligibility {p['request_id']}")
        for cid in used:
            owners[f, cid][p["arm"]] += 1
    ids = {f: sorted(cid for fold, cid in owners if fold == f) for f in set(folds.values())}
    if any(not by_fold[f] for f in ids) or set(templates) != {cid for _, cid in owners}:
        raise ValueError("portfolio/candidate mismatch")
    jobs, six, slots = _inputs(args, targets)
    fingerprints, executor = _run_jobs(args, folder, jobs, targets, folds, ids, templates, owners, executor)
    if args.stage == "execute":
        return
    exclusions = {}
    if cohort == "G122":
        plan = c.read_json(build / "private/plan.json")["private_training_plan"]
        exclusions = {_batch(p): {card["key"][1] for card in p["cards"]} for p in plan}

    metadata = {}
    output = ([], [], [])
    for stage in (["confirm", "summarize"] if args.stage == "all" else [args.stage]):
        needed, raw = set(), set()
        verified = False
        if stage == "summarize":
            confirm_cache = _load_cache(root / "confirm_cache.jsonl", CONFIRM_KEY)
            hard_cache = _load_cache(root / "hardcoded_cache.jsonl", CONFIRM_KEY[:3])
        for target, keys, rows in _targets_from_events(folder, jobs, folds, ids, fingerprints, slots, metadata):
            t = targets[target]
            if len(keys) != int(t["n_inputs"]):
                raise ValueError(f"input count mismatch {target}")
            views = _views(cohort, target, rows, keys, six[target], exclusions, by_fold[folds[target]])
            if stage == "confirm":
                for variant, _, _, subset, _ in views:
                    for cid, events in subset.items():
                        if variant == "main" and "Hit" in events.values():
                            raw.add((cohort, cid, target))
                        for db, q in _hits(events, SCORING["confirm_tries"]):
                            needed.add((cohort, cid, target, db, q))
            else:
                if not verified:
                    instantiate = executor.instantiate if executor is not None else _instantiate
                    _verify_cache_pairs("confirm", confirm_cache, cohort, templates, slots, instantiate)
                    _verify_cache_pairs("hardcoded", hard_cache, cohort, templates, slots, instantiate)
                    caches = ({k: v["ok"] for k, v in confirm_cache.items()},
                              {k: v["ok"] for k, v in hard_cache.items()})
                    verified = True
                _evaluate(cohort, target, t["cluster_id"], views, caches, output)
        if stage == "confirm":
            if raw and executor is None:
                executor = Executor(cohort)
            _confirm(root, needed, raw, templates, slots, executor)
        else:
            _publish(args, output, metadata, portfolios)


def _load_prepare():
    """prepare.py imports pyarrow, which the score container does not install."""
    import sys
    import types
    try:
        import pyarrow.parquet  # noqa: F401
    except ModuleNotFoundError:
        sys.modules.setdefault("pyarrow", types.ModuleType("pyarrow"))
        sys.modules.setdefault("pyarrow.parquet", types.ModuleType("pyarrow.parquet"))
    from phase3.exp35 import prepare
    return prepare


def _verify_freeze(r, build):
    path = r / "freeze2.json"
    if not path.is_file():
        raise ValueError(f"missing {path}")
    lock = c.read_json(path)
    if not lock.get("files") or any(c.sha256_file(r / k) != v for k, v in lock["files"].items()):
        raise ValueError("freeze2 file hash mismatch")
    from phase3.exp35 import validate
    if lock != validate.freeze2_hashes(r, build):
        raise ValueError("freeze2 hash mismatch")
    prepare = _load_prepare()
    freeze0_path = r / "freeze0.json"
    if not freeze0_path.is_file():
        raise ValueError(f"missing {freeze0_path}")
    lock0 = c.read_json(freeze0_path)
    for name in ("config.json", "manifest.json", "eligibility.csv", "folds.csv"):
        key = name.split(".")[0] + "_sha256"
        if lock0.get(key) != c.sha256_file(r / name):
            raise ValueError(f"freeze0 {key} mismatch")
    private = build / "private"
    manifest = c.read_json(r / "manifest.json")
    if manifest.get("prepared") != prepare.prepared_hashes(r, private):
        raise ValueError("manifest prepared hashes mismatch")
    if lock0.get("plan_json_sha256") != c.sha256_file(private / "plan.json"):
        raise ValueError("freeze0 plan_json_sha256 mismatch")

