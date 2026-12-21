"""Oracle specifications and the other records of docs/oracleevo_contracts.md, as plain JSON-ready dicts."""
from __future__ import annotations

import re

from phase2 import oracle as old_oracle
from phase2.query_parts import mask
from phase3.exp35 import structid

from . import common as c
from . import pre as pre_rules

RELATION = "bag_equal"


def relation_family(lhs: str, rhs: str) -> str:
    """Coarse family from the template text alone. Used to rotate relations and to spread the slow loop's work."""
    a, b = (re.sub(r"\s+", " ", mask(s)).upper() for s in (lhs, rhs))
    both = a + " " + b
    if re.search(r"\b(?:COUNT|SUM|TOTAL|AVG|MIN|MAX)\s*\(", both):
        return "aggregate"
    if "UNION" in both or "EXCEPT" in both or "INTERSECT" in both:
        return "partition" if both.count("{P}") >= 3 and "UNION ALL" in both else "compound"

    def skeleton(s: str) -> str:
        return s.split(" WHERE ", 1)[0].strip()

    if skeleton(a) == skeleton(b) and "{P}" in both:
        return "predicate_rewrite"
    if re.search(r"\bWITH\b|\(\s*SELECT|\bJOIN\b", both):
        return "source_rewrite"
    return "other"


def make_spec(name: str, lhs: str, rhs: str, pre=(), intent: str = "", provenance: dict | None = None, parents=(),
              trust: str = "unvalidated") -> dict:
    """`exact_id` marks the text, `struct_id` the normalized structure, `revision` also the preconditions and comparison."""
    rules = pre_rules.normalize(pre)
    exact = structid.exact_id(lhs, rhs)
    return dict(oracle_id="or_" + exact[:20], revision=c.short("rv", exact, RELATION, rules, c.PROTOCOL), exact_id=exact,
                struct_id=structid.struct_id(lhs, rhs), name=name, lhs=lhs, rhs=rhs, relation=RELATION, pre=rules, intent=intent,
                family=relation_family(lhs, rhs), provenance=provenance or {}, parents=sorted(set(parents)), trust=trust)


def base_specs(names=None) -> list[dict]:
    """The five base relations: TLP, NoREC and the three EET rewrites, split into single pairs and billed separately."""
    out = []
    for o in old_oracle.load_oracles():
        for i, (lhs, rhs) in enumerate(o.pairs):
            label = o.name if len(o.pairs) == 1 else f"{o.name}#{i}"
            if names is None or label in names:
                out.append(make_spec(label, lhs, rhs, pre=["row_projection"], provenance=dict(kind="base", source=f"phase2/oracles.yaml:{label}"),
                                     trust="base"))
    return out


def scans(spec: dict) -> int:
    """How many times the two sides read the source. A deterministic stand-in for cost."""
    return spec["lhs"].count("{from}") + spec["rhs"].count("{from}")


def instantiate(spec: dict, slots: dict):
    """(lhs, rhs) as single-line read-only queries, or 'missing_slot' / 'invalid_sql'."""
    sides = [old_oracle.fill(s, slots) for s in (spec["lhs"], spec["rhs"])]
    if None in sides:
        return "missing_slot"
    try:
        return tuple(old_oracle.check_query(s) for s in sides)
    except old_oracle.InvalidOracle:
        return "invalid_sql"


def base_query(slots: dict) -> str:
    return f"SELECT {slots['cols']} FROM {slots['from']}" + (f" WHERE {slots['p']}" if slots.get("p") else "")


def handle_of(target_id: str) -> str:
    """Opaque name of a target. Nothing about the function, the fix or the split can be read from it."""
    return c.short("t", target_id, n=12)


def work_item(handle: str, setup_ref: str, setup_hash: str, slots: dict, source: str, q_id: str | None = None, case_id: str | None = None) -> dict:
    slots = {k: slots[k] for k in ("cols", "from", "p") if slots.get(k) is not None}
    return dict(input_id=c.short("in", handle, setup_hash, slots), setup_ref=setup_ref, setup_hash=setup_hash,
                q_id=q_id or c.digest("q", setup_hash, slots), slots=slots, source=source, target_handle=handle,
                feature_tags=pre_rules.features(slots), case_id=case_id)
