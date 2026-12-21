"""Single-pair identities and the frozen comparison catalog for OracleEvo 3.5."""
from __future__ import annotations

import argparse
import json
from functools import lru_cache
from pathlib import Path

import sqlglot
from sqlglot import exp

from phase2 import oracle
from phase3.common import template
from phase3.exp35 import common

if sqlglot.__version__ != "30.39.0":
    raise ValueError(f"expected sqlglot 30.39.0, got {sqlglot.__version__}")

SLOTS = {key: f"__slot_{key}__" for key in oracle.SLOTS}


def exact_id(lhs: str, rhs: str) -> str:
    return template([(lhs, rhs)])


def parse_side(sql: str) -> exp.Expression | None:
    filled = oracle.fill(sql, SLOTS)
    if filled is None or any(token in sql.lower() for token in SLOTS.values()):
        return None
    try:
        tree = sqlglot.parse_one(filled, read="sqlite")
    except sqlglot.errors.SqlglotError:
        return None
    # parse_one also accepts standalone expressions and multi-statement blocks.
    return tree if isinstance(tree, (exp.Query, exp.Values)) else None


_SLOT_KEYS = {value.lower() for value in SLOTS.values()}


def _alias_sets(tree):
    """Table-alias spellings, column-alias spellings, and CTE names (all lower-case)."""
    tables, columns, ctes = set(), set(), set()
    for node in tree.walk(bfs=False):
        if isinstance(node, exp.TableAlias) and isinstance(node.args.get("this"), exp.Identifier):
            tables.add(node.name.lower())
            if isinstance(node.parent, exp.CTE):
                ctes.add(node.name.lower())
                columns.update(col.name.lower() for col in node.columns if isinstance(col, exp.Identifier))
        elif isinstance(node, exp.Alias) and isinstance(node.args.get("alias"), exp.Identifier):
            columns.add(node.alias.lower())
    return tables, columns, ctes


def column_alias_names(tree):
    """Names defined by exp.Alias or a CTE column list. Table-alias spellings are not included."""
    return _alias_sets(tree)[1]


def _remember(mapping, key, prefix):
    if key and key not in _SLOT_KEYS and key not in mapping:
        mapping[key] = f"{prefix}{len(mapping) + 1}"


def _write(ident, mapping):
    if isinstance(ident, exp.Identifier):
        renamed = mapping.get(ident.name.lower())
        if renamed:
            ident.set("this", renamed)
            ident.set("quoted", False)


def _rename_aliases(tree):
    """Rename aliases by binding site. Table aliases and column aliases use separate namespaces.

    A column identifier is renamed only when its spelling is a defined column alias.
    A qualifier is renamed only when its spelling is a defined table alias or CTE name.
    """
    tables, columns, ctes = _alias_sets(tree)
    table_of, column_of = {}, {}
    for node in tree.walk(bfs=False):
        if isinstance(node, exp.Column):
            qualifier = node.args.get("table")
            qkey = qualifier.name.lower() if isinstance(qualifier, exp.Identifier) else ""
            if qkey in tables:
                _remember(table_of, qkey, "_t")
                _write(qualifier, table_of)
            name = node.args.get("this")
            nkey = name.name.lower() if isinstance(name, exp.Identifier) else ""
            if nkey in columns:
                _remember(column_of, nkey, "_c")
                _write(name, column_of)
        elif isinstance(node, exp.Alias):
            ident = node.args.get("alias")
            if isinstance(ident, exp.Identifier) and ident.name.lower() in columns:
                _remember(column_of, ident.name.lower(), "_c")
                _write(ident, column_of)
        elif isinstance(node, exp.TableAlias):
            ident = node.args.get("this")
            if isinstance(ident, exp.Identifier) and ident.name.lower() in tables:
                _remember(table_of, ident.name.lower(), "_t")
                _write(ident, table_of)
            if isinstance(node.parent, exp.CTE):
                for col in node.columns:
                    if isinstance(col, exp.Identifier) and col.name.lower() in columns:
                        _remember(column_of, col.name.lower(), "_c")
                        _write(col, column_of)
        elif isinstance(node, exp.Table):
            ident = node.this if isinstance(node.this, exp.Identifier) else None
            if ident is not None and ident.name.lower() in ctes:
                _remember(table_of, ident.name.lower(), "_t")
                _write(ident, table_of)


@lru_cache(maxsize=2048)
def normalize_side(sql: str) -> str | None:
    tree = parse_side(sql)
    if tree is None:
        return None
    _rename_aliases(tree)
    # The SQLite generator otherwise renders both NUMERIC and REAL as REAL.
    for dtype in tree.find_all(exp.DataType):
        if dtype.this == exp.DataType.Type.DECIMAL:
            dtype.set("this", "NUMERIC")
    try:
        return tree.sql(dialect="sqlite", comments=False, unsupported_level=sqlglot.ErrorLevel.RAISE)
    except sqlglot.errors.SqlglotError:
        return None


def struct_id(lhs: str, rhs: str) -> str | None:
    left, right = normalize_side(lhs), normalize_side(rhs)
    if left is None or right is None:
        return None
    return common.sha256_text(json.dumps(sorted([left, right])))


def is_trivial(lhs: str, rhs: str) -> bool:
    left, right = normalize_side(lhs), normalize_side(rhs)
    return lhs == rhs if left is None or right is None else left == right


def main_catalog(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results-dir", type=Path, default=common.RESULTS)
    parser.add_argument("--build-dir", type=Path, default=common.BUILD)
    args = parser.parse_args(argv)
    root = common.REPO_ROOT / "phase2/results"
    sources = common.read_json(root / "rescore/scores.json")["candidates"]
    cards = common.read_json(root / "card_mutants/scores.json")["candidates"]
    groups = common.read_json(common.PHASE3_RESULTS / "manifest.json")["assignments"]["panel"]
    panel = [key for group in groups.values() for key in group]
    card_keys = {c["key"] for c in cards}
    issues = []
    for label, keys, expected in (
        ("rescore", [s["key"] for s in sources], 322),
        ("baseline", [s["key"] for s in sources if s["key"].startswith("baseline/")], 6),
        ("card", [c["key"] for c in cards], 187),
        ("panel", panel, 32),
    ):
        if len(keys) != expected or len(set(keys)) != expected:
            issues.append(f"{label}: expected {expected}, got {len(keys)} ({len(set(keys))} distinct)")

    rows = []
    for source in sorted(sources, key=lambda s: s["key"]):
        key = source["key"]
        for idx, (lhs, rhs) in enumerate(source["pairs"]):
            sid = struct_id(lhs, rhs)
            rows.append(dict(source_key=key, sub_idx=idx, lhs=lhs, rhs=rhs,
                             exact_id=exact_id(lhs, rhs), struct_id=sid,
                             struct_status="ok" if sid else "unknown_structure",
                             in_card187=key in card_keys, in_panel32=key in panel))

    known = {row["exact_id"] for row in rows}
    missing = sorted((c["key"], i) for c in cards for i, pair in enumerate(c["pairs"])
                     if exact_id(*pair) not in known)
    absent = sorted(set(panel) - card_keys)
    if missing:
        issues.append(f"missing card pairs: {missing}")
    if absent:
        issues.append(f"missing panel keys: {absent}")
    summary = dict(pairs=len(rows), struct_failures=sum(r["struct_id"] is None for r in rows),
                   card187_in_322=not missing, panel32_in_187=not absent, issues=issues)
    common.write_jsonl(args.results_dir / "known_pairs.jsonl", rows)
    common.atomic_write_json(args.results_dir / "known_pairs_summary.json", summary)
    print(json.dumps(summary, sort_keys=True))
    return 0
