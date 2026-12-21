"""Primitive transformations: the parts relations are built from.

Three kinds. `predicate` rewrites {p} without changing which rows pass WHERE. `source` wraps {from} or the whole base
query. `partition` splits rows by the three truth values. A primitive is stored as text with a hole, so that the model,
the composer and the decomposer all read the same record.
"""
from __future__ import annotations

import re

from .. import common as c
from .. import specs

P, Q = "<P>", "<Q>"                    # holes: a predicate, a whole base query
BASE_ALL, BASE_P = "SELECT {cols} FROM {from}", "SELECT {cols} FROM {from} WHERE {p}"

# name -> (kind, text, pre, what it exercises). These hand-written seeds restate facts of SQL, not results of any run.
SEED = {
    "double_negation": ("predicate", "NOT (NOT (<P>))", [], "negation"),
    "case_when_one": ("predicate", "CASE WHEN 1 THEN (<P>) END", [], "case"),
    "and_one": ("predicate", "(<P>) AND 1", [], "conjunction"),
    "or_zero": ("predicate", "(<P>) OR 0", [], "disjunction"),
    "case_truth": ("predicate", "CASE WHEN <P> THEN 1 ELSE 0 END", [], "case"),
    "is_true": ("predicate", "(<P>) IS TRUE", [], "truth test"),
    "iif_truth": ("predicate", "iif(<P>, 1, 0)", [], "function"),
    "coalesce_false": ("predicate", "coalesce((<P>) <> 0, 0)", [], "null handling"),
    "in_truth": ("predicate", "(CASE WHEN <P> THEN 1 ELSE 0 END) IN (1)", [], "membership"),
    "derived_table": ("source", "SELECT * FROM (<Q>)", [], "subquery flattening"),
    "materialized_cte": ("source", "WITH __q AS MATERIALIZED (<Q>) SELECT * FROM __q", [], "materialization"),
    "limit_all": ("source", "<Q> LIMIT -1", [], "limit"),
    "union_all_empty": ("source", "SELECT * FROM (<Q>) UNION ALL SELECT * FROM (<Q>) WHERE 0", [], "compound"),
    "truth_partition": ("partition", "SELECT {cols} FROM {from} WHERE {p} UNION ALL SELECT {cols} FROM {from} WHERE NOT ({p}) "
                        "UNION ALL SELECT {cols} FROM {from} WHERE ({p}) IS NULL", ["predicate_present"], "three-valued logic"),
    "null_branch": ("repair", " UNION ALL SELECT {cols} FROM {from} WHERE ({p}) IS NULL", ["predicate_present"], "three-valued logic"),
    "count_sum": ("aggregate", "SELECT COALESCE(SUM(CASE WHEN {p} THEN 1 ELSE 0 END), 0) FROM {from}", ["predicate_present"], "aggregation"),
}


def record(name: str, kind: str, text: str, pre, exercises: str, source: str) -> dict:
    return dict(primitive_id=c.short("pr", kind, text, n=12), name=name, kind=kind, text=text, pre=sorted(pre), exercises=exercises, source=source)


def seeds() -> list[dict]:
    return [record(n, k, t, pre, e, "seed") for n, (k, t, pre, e) in SEED.items()]


def _normal(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _around(text: str, hole: str) -> str | None:
    """The text with every {p} turned into the hole. None when it has no predicate."""
    return text.replace("{p}", hole) if "{p}" in text else None


def decompose(spec: dict, known: list[dict]) -> tuple[list[str], list[dict]]:
    """Primitive ids this relation uses, and new primitives read off its text.

    Works on relations with one plain side. Anything else keeps an empty parent list instead of a guess.
    """
    lhs, rhs = _normal(spec["lhs"]), _normal(spec["rhs"])
    by_text = {(p["kind"], _normal(p["text"])): p for p in known}
    found, new = [], []
    for plain, other in ((lhs, rhs), (rhs, lhs)):
        if plain == BASE_P and other.startswith("SELECT {cols} FROM {from} WHERE "):
            body = _around(other.removeprefix("SELECT {cols} FROM {from} WHERE "), P)
            if body is None or re.search(r"\b(?:UNION|LIMIT|ORDER|GROUP)\b", body, re.I):
                continue
            p = by_text.get(("predicate", body))
            if p is None:
                p = record("from_" + spec["oracle_id"][3:11], "predicate", body, [r for r in spec["pre"] if r not in ("deterministic", "order_free", "row_projection")],
                           "read from a relation", spec["revision"])
                new.append(p)
            found.append(p["primitive_id"])
            break
        if plain == BASE_ALL:
            hits = [p for p in known if p["kind"] == "partition" and _normal(p["text"]) == other]
            if hits:
                found += [p["primitive_id"] for p in hits]
                break
    else:
        both = {lhs, rhs}
        found += [p["primitive_id"] for p in known if p["kind"] == "aggregate" and _normal(p["text"]) in both]
    return found, new


def compose(first: dict, second: dict | None = None) -> dict | None:
    """One candidate from one or two primitives: `BASE_P` against the rewritten query."""
    parts = [x for x in (first, second) if x]
    predicate, wrap = "{p}", "<Q>"
    for x in parts:
        if x["kind"] == "predicate":
            predicate = x["text"].replace(P, predicate)
        elif x["kind"] == "source":
            wrap = x["text"].replace(Q, wrap)
        else:
            return None
    rhs = wrap.replace(Q, f"SELECT {{cols}} FROM {{from}} WHERE {predicate}")
    return dict(name="compose_" + "_".join(x["name"] for x in parts)[:60], lhs=BASE_P, rhs=rhs,
                pre=sorted({"predicate_present", "row_projection", "no_limit", *(r for x in parts for r in x["pre"])}),
                intent="composition of " + " and ".join(x["name"] for x in parts), primitives=[x["primitive_id"] for x in parts])


def combinations(prims: list[dict]):
    """Ordered candidates to try: single predicate rewrites, predicate within source wrap, two predicate rewrites."""
    preds = [p for p in prims if p["kind"] == "predicate"]
    wraps = [p for p in prims if p["kind"] == "source"]
    yield from ((p, w) for p in preds for w in wraps)
    yield from ((p, q) for p in preds for q in preds if p is not q)


def untried(view: dict, key: str) -> list[dict]:
    """Every composition whose text and structure are new to this view, best primitives first.

    The order follows the statistics in the view: primitives of relations with a training success, then primitives that were
    never tried. Ties use `key`, so different gaps start from different compositions.
    """
    prims = [p for p in view["primitives"] if p["status"] == "active"]
    old = [*view["candidates"], *(m["spec"] for m in view["pool"]["members"])]
    seen = {x["exact_id"] for x in old} | {x["struct_id"] for x in old} - {None}
    out = []
    for a, b in combinations(sorted(prims, key=lambda p: (-p["successes"], p["uses"], c.digest("primitive", key, p["primitive_id"])))):
        x = compose(a, b)
        if x:
            spec = specs.make_spec(x["name"], x["lhs"], x["rhs"], x["pre"], provenance=dict(kind="compose"))
            if not {spec["exact_id"], spec["struct_id"]} & seen:
                seen |= {spec["exact_id"], spec["struct_id"]} - {None}
                out.append(dict(x, spec=spec))
    return out


def repair_partition(spec: dict, prims: list[dict]) -> dict | None:
    """Adds the missing NULL branch to a two-way partition. The only structural repair V1 knows."""
    lhs, rhs = _normal(spec["lhs"]), _normal(spec["rhs"])
    branch = next((p for p in prims if p["name"] == "null_branch"), None)
    two_way = "SELECT {cols} FROM {from} WHERE {p} UNION ALL SELECT {cols} FROM {from} WHERE NOT ({p})"
    if branch is None or lhs != BASE_ALL or rhs != two_way:
        return None
    return dict(name=spec["name"] + "_with_null", lhs=spec["lhs"], rhs=spec["rhs"].rstrip() + branch["text"], pre=sorted({*spec["pre"], "predicate_present"}),
                intent="add the rows whose predicate is NULL", primitives=[branch["primitive_id"]], parents=[spec["revision"]])


def is_relation_spec(x: dict) -> bool:
    return isinstance(specs.instantiate(x, {"cols": "*", "from": "t", "p": "1"}), tuple)
