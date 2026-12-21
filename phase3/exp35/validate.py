"""Judge original response slots, run finite validation and freeze its inputs and results."""
from __future__ import annotations

import argparse
import re
from concurrent.futures import ProcessPoolExecutor, as_completed
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import Scope, build_scope

from phase2 import falsifier, oracle, query_parts
from phase3.exp35 import common as c, structid
from refsem.run_coverage import binary_for

_CONFIG = c.FROZEN["validation"]
_NONDET = re.compile(
    r"\b(?:random|randomblob|changes|total_changes|last_insert_rowid|sqlite_source_id|sqlite_version)\s*\("
    r"|\bcurrent_(?:date|time|timestamp)\b"
    r"|\b(?:date|time|datetime|julianday|strftime|unixepoch)\s*\(\s*\)", re.I)
_REPORT = ("verdict", "cases", "cases_run", "counterexamples")
_COLUMNS = ("request_id fold rep arm slot parse_status name lhs rhs exact_id struct_id struct_status "
            "novelty novelty_exact duplicate_of trivial static_reason verdict cases cases_run "
            "counterexamples eligible eligible_half reason").split()
_VERDICTS = {"passed", "invalid", "rejected", "rejected_suspected", "sqlite_bug_suspected"}
_REQUESTS = {c.request_id(f, r, a): (f, r, a)
             for f in range(5) for r in range(3) for a in c.ARMS}


def _absorb(root, owners, covered):
    if root is None:
        return
    for scope in root.traverse():
        covered.add(id(scope.expression))
        for node in scope.walk():
            if isinstance(node, exp.Column):
                other = owners.get(id(node))
                if other is not None and other is not scope:
                    raise ValueError("column belongs to two scopes")
                owners[id(node)] = scope


def _column_owners(tree):
    """Map each column to the scope that walks it.

    build_scope skips a scalar subquery used as a JOIN condition. Those selects are
    scoped on their own. build_scope returns None for VALUES.
    """
    owners, covered = {}, set()
    _absorb(build_scope(tree), owners, covered)
    for select in tree.find_all(exp.Select):
        if id(select) not in covered:
            _absorb(build_scope(select), owners, covered)
    return owners, bool(covered)


def _kind_here(scope, qualifier):
    kinds = set()
    for name, src in scope.sources.items():
        if name.lower() != qualifier.lower():
            continue
        if isinstance(src, exp.Table):
            kinds.add("slot" if src.name.lower() == structid.SLOTS["from"] else "other")
        elif isinstance(src, Scope):
            kinds.add("query")
        else:
            raise ValueError(f"unexpected source {type(src).__name__}")
    if not kinds:
        return None
    if len(kinds) != 1:
        raise ValueError(f"ambiguous qualifier {qualifier}")
    return kinds.pop()


def _binding(scope, qualifier):
    """What a qualifier names, walking out through correlated parents."""
    if not qualifier:
        return None
    seen = set()
    while scope is not None and id(scope) not in seen:
        seen.add(id(scope))
        kind = _kind_here(scope, qualifier)
        if kind is not None:
            return kind
        scope = scope.parent
    return None


def _column_reason(col, scope, aliases, slots):
    if col.db or col.catalog:
        return "undeclared_identifier"
    if col.table:
        kind = _binding(scope, col.table)
        if kind == "other":
            raise ValueError(f"column qualifier {col.table} is not a slot, subquery, or CTE")
        # Columns of the slot table are undeclared preconditions, including `q.*`.
        if kind != "query":
            return "undeclared_identifier"
        if col.is_star or col.name.lower() in aliases:
            return None
        return "undeclared_identifier"
    if col.is_star or (col.name.lower() not in aliases and col.name.lower() not in slots):
        return "undeclared_identifier"
    return None


def _identifier_error(tree):
    sources = {n.alias.lower() for n in tree.find_all(exp.CTE, exp.Subquery) if n.alias}
    sources.add(structid.SLOTS["from"])
    for table in tree.find_all(exp.Table):
        name = table.name.lower()
        if (table.db or table.catalog or not isinstance(table.this, exp.Identifier)
                or name not in sources or name in {"sqlite_master", "sqlite_schema", "sqlite_temp_master"}):
            return "fixed_identifier"
    aliases = structid.column_alias_names(tree)
    slots = {name.lower() for name in structid.SLOTS.values()}
    owners, scoped = _column_owners(tree)
    for col in tree.find_all(exp.Column):
        if scoped and id(col) not in owners:
            raise ValueError("column outside scope: " + col.sql(dialect="sqlite"))
        reason = _column_reason(col, owners.get(id(col)), aliases, slots)
        if reason:
            return reason
    return None


def static_check(name, lhs, rhs):
    """Return the first static rejection, or the identities needed for slot-level decisions."""
    try:
        oracle.parse_oracle({"name": name, "pairs": [{"lhs": lhs, "rhs": rhs}]})
    except oracle.InvalidOracle:
        return "invalid_slot", {}
    try:
        for side in (lhs, rhs):
            oracle.check_query(side)
    except oracle.InvalidOracle:
        return "invalid_sql_form", {}

    # Comments act as whitespace, including between a function and its opening parenthesis.
    sides = [query_parts._QUOTED.sub(lambda m: " " if m[0].startswith("/*") else m[0], s)
             for s in (lhs, rhs)]
    masked = [query_parts.mask(s) for s in sides]
    # check_query permits WITH as a prefix, including WITH ... DELETE/UPDATE/INSERT.
    if any(re.search(r"\b(?:delete|insert|update|replace\s+into)\b", s, re.I) for s in masked):
        return "invalid_sql_form", {}
    if any("{from}" not in s for s in masked):
        return "missing_from", {}
    if any(_NONDET.search(s) for s in masked) or any(
            m[0].lower() in ("'now'", '"now"') for s in sides for m in query_parts._QUOTED.finditer(s)):
        return "nondeterministic", {}
    if any(re.search(r"sqlite-\d+", s, re.I) for s in masked):
        return "fixed_identifier", {}
    if any(token in s.lower() for token in structid.SLOTS.values() for s in sides):
        return "fixed_identifier", {}

    sid = structid.struct_id(lhs, rhs)
    if sid is not None:
        for side in (lhs, rhs):
            reason = _identifier_error(structid.parse_side(side))
            if reason:
                return reason, {}
    return None, dict(exact_id=structid.exact_id(lhs, rhs), struct_id=sid,
                      struct_status="ok" if sid else "unknown_structure",
                      trivial=structid.is_trivial(lhs, rhs))


def judge_slots(slots_rows, catalog):
    known = {r["exact_id"] for r in catalog}
    structures = {r["struct_id"] for r in catalog if r["struct_id"] is not None}
    seen, keys, rows = {}, set(), []
    for item in sorted(slots_rows, key=lambda r: (r["request_id"], r["slot"])):
        rid, slot = item["request_id"], item["slot"]
        if (rid not in _REQUESTS or type(slot) is not int or not 1 <= slot <= c.FROZEN["slots_per_request"]
                or (rid, slot) in keys):
            raise ValueError(f"invalid or duplicate slot key: {rid}, {slot}")
        keys.add((rid, slot))
        fold, rep, arm = _REQUESTS[rid]
        row = dict.fromkeys(_COLUMNS)
        row.update(request_id=rid, fold=fold, rep=rep, arm=arm, slot=slot,
                   parse_status=item["parse_status"], name=item.get("name"),
                   lhs=item.get("lhs"), rhs=item.get("rhs"), eligible=False, eligible_half=False)
        rows.append(row)
        if row["parse_status"] != "ok":
            if row["parse_status"] not in {"bad_item", "unparseable", "bad_schema", "missing", "not_received"}:
                raise ValueError(f"unknown parse_status: {row['parse_status']}")
            row["reason"] = row["parse_status"]
            continue
        reason, info = static_check(row["name"], row["lhs"], row["rhs"])
        if reason:
            row["static_reason"] = row["reason"] = reason
            continue
        row.update(info)
        eid, sid = info["exact_id"], info["struct_id"]
        row["novelty_exact"] = "reuse" if eid in known else "new"
        row["novelty"] = ("reuse" if eid in known or sid in structures else
                          "unknown" if sid is None else "new")
        first = seen.setdefault((rid, sid is None, sid or eid), slot)
        if first != slot:
            row.update(duplicate_of=first, reason="duplicate")
        elif info["trivial"]:
            row["reason"] = "trivial"
    return rows


def _latest():
    if any(getattr(falsifier, k.upper()) != _CONFIG[k]
           for k in ("latest", "random_dbs", "adjudicate")) or falsifier.SEED != _CONFIG["falsifier_seed"]:
        raise ValueError("falsifier settings differ from frozen protocol")
    return binary_for(falsifier.LATEST, [])


def falsify_one(exact_id, name, lhs, rhs):
    if structid.exact_id(lhs, rhs) != exact_id:
        raise ValueError("validation key mismatch")
    report = falsifier.falsify(oracle.Oracle(name, ((lhs, rhs),)), _latest())
    return {k: getattr(report, k) for k in _REPORT}


def _apply_report(row, report):
    verdict, cases, ran, count = (report[k] for k in _REPORT)
    if verdict not in _VERDICTS or not 0 <= count <= ran <= cases:
        raise ValueError(f"invalid validation report: {report}")
    eligible = verdict == "passed" and ran > 0
    row.update(verdict=verdict, cases=cases, cases_run=ran, counterexamples=count, eligible=eligible,
               eligible_half=eligible and ran >= _CONFIG["half_cases_sensitivity"] * cases,
               reason=None if eligible else "no_cases_run" if verdict == "passed" else verdict)


def validate_rows(rows, build_dir, jobs, resume, execute=falsify_one):
    """Share a single execution per exact pair. Only the parent writes cache files."""
    cache = build_dir / "validation"
    pending = {}
    for row in rows:
        if row["reason"] is None:
            pending.setdefault(row["exact_id"], []).append(row)
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        futures = {}
        for eid, group in pending.items():
            path = cache / f"{eid}.json"
            if resume and path.exists():
                report = c.read_json(path)
                for row in group:
                    _apply_report(row, report)
            else:
                first = group[0]
                future = pool.submit(execute, eid, first["name"], first["lhs"], first["rhs"])
                futures[future] = (path, group)
        for future in as_completed(futures):
            path, group = futures[future]
            report = future.result()
            for row in group:
                _apply_report(row, report)
            c.atomic_write_json(path, report)


def _products(rows):
    portfolios, candidates = [], {}
    fields = ("slot", "exact_id", "eligible", "eligible_half", "novelty", "novelty_exact")
    for rid, group in groupby(rows, key=lambda r: r["request_id"]):
        fold, rep, arm = _REQUESTS[rid]
        slots = []
        for row in group:
            slots.append({k: row[k] for k in fields})
            if row["eligible"]:
                eid = row["exact_id"]
                candidate = candidates.setdefault(eid, dict(exact_id=eid, name=row["name"],
                                                            lhs=row["lhs"], rhs=row["rhs"], folds=[]))
                if fold not in candidate["folds"]:
                    candidate["folds"].append(fold)
        portfolios.append(dict(request_id=rid, fold=fold, rep=rep, arm=arm, slots=slots))
    return portfolios, [candidates[eid] for eid in sorted(candidates)]


def _write_parquet(path, rows):
    import duckdb

    types = dict.fromkeys(_COLUMNS, "string")
    types.update(dict.fromkeys("fold rep slot duplicate_of cases cases_run counterexamples".split(), "Int64"))
    types.update(dict.fromkeys(("eligible", "eligible_half", "trivial"), "boolean"))
    frame = pd.DataFrame(rows, columns=_COLUMNS).astype(types)
    with TemporaryDirectory(dir=path.parent) as tmp:
        out = Path(tmp) / path.name
        duckdb.from_df(frame).to_parquet(str(out))
        out.replace(path)


def _parser(description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--results-dir", type=Path, default=c.RESULTS)
    parser.add_argument("--build-dir", type=Path, default=c.BUILD)
    return parser


def _inputs(root):
    freeze = c.read_json(root / "freeze1.json")
    if freeze.get("slots_sha256") != c.sha256_file(root / "slots.jsonl"):
        raise ValueError("slots.jsonl differs from freeze1")
    return freeze, judge_slots(c.read_jsonl(root / "slots.jsonl"), c.read_jsonl(root / "known_pairs.jsonl"))


def main_validate(argv: list[str]) -> int:
    parser = _parser("Validate each original slot against the standard finite pool.")
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--resume", action="store_true", help="reuse completed exact-pair cache files")
    args = parser.parse_args(argv)
    root = args.results_dir
    _, rows = _inputs(root)
    validate_rows(rows, args.build_dir, args.jobs, args.resume)
    portfolios, candidates = _products(rows)
    _write_parquet(root / "validation.parquet", rows)
    c.write_jsonl(root / "portfolios.jsonl", portfolios)
    c.write_jsonl(root / "candidates.jsonl", candidates)
    return 0


def _check_complete(root, build_dir):
    import duckdb

    freeze, rows = _inputs(root)
    requests = freeze.get("requests")
    if isinstance(requests, list):  # generate.py locks a list of per-request records
        requests = {r["request_id"]: r for r in requests}
    if (not isinstance(requests, dict) or set(requests) != set(_REQUESTS)
            or len(requests) != c.FROZEN["requests"]):
        raise ValueError("freeze1 does not cover all requests")
    expected = c.FROZEN["requests"] * c.FROZEN["slots_per_request"]
    if len(rows) != expected:
        raise ValueError(f"expected {expected} distinct slots, got {len(rows)}")
    # Reconstruct every terminal row from the frozen slots and completed caches.
    for row in rows:
        if row["reason"] is None:
            path = build_dir / "validation" / f"{row['exact_id']}.json"
            if not path.is_file():
                raise ValueError(f"unfinished slot: missing {path.name}")
            _apply_report(row, c.read_json(path))
    table = duckdb.read_parquet(str(root / "validation.parquet"))
    if table.columns != _COLUMNS or table.fetchall() != [tuple(row[k] for k in _COLUMNS) for row in rows]:
        raise ValueError("validation.parquet does not match final slot decisions")
    portfolios, candidates = _products(rows)
    if c.read_jsonl(root / "portfolios.jsonl") != portfolios or c.read_jsonl(root / "candidates.jsonl") != candidates:
        raise ValueError("portfolios or candidates differ from final slot decisions")


def freeze2_hashes(root, build_dir):
    cache = build_dir / "validation"
    entries = {p.name: c.sha256_file(p) for p in sorted(cache.glob("*.json"))}
    paths = [*Path(__file__).parent.glob("*.py"), c.PROMPT_TEMPLATE_FILE]
    paths.extend(c.REPO_ROOT / name for name in (
        "phase3/phase35_preflight.py", "phase3/phase3_preflight.py", "phase3/common.py",
        "phase3/replay.py", "phase3/replay_capped.py", "phase2/oracle.py", "phase2/falsifier.py",
        "phase2/rescore.py", "phase2/query_pool.py", "phase2/query_parts.py", "tools/run_sql.py",
        "tools/canon.py", "refsem/run_coverage.py"))
    code = {p.relative_to(c.REPO_ROOT).as_posix(): c.sha256_file(p) for p in sorted(paths)}
    files = ("freeze1.json", "slots.jsonl", "known_pairs.jsonl", "validation.parquet",
             "portfolios.jsonl", "candidates.jsonl")
    return dict(protocol=c.PROTOCOL, files={name: c.sha256_file(root / name) for name in files},
                validation_cache_sha256=c.digest(entries), code=code, sqlglot_version=sqlglot.__version__,
                latest_sha256=c.sha256_file(Path(_latest())))


def main_freeze(argv: list[str]) -> int:
    args = _parser("Lock the completed validation or verify the existing lock.").parse_args(argv)
    path = args.results_dir / "freeze2.json"
    _check_complete(args.results_dir, args.build_dir)
    lock = freeze2_hashes(args.results_dir, args.build_dir)
    if path.exists():
        if c.read_json(path) != lock:
            raise ValueError("freeze2 hash mismatch")
    else:
        c.atomic_write_json(path, lock)
    return 0
