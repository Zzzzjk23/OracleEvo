"""Builds the inputs of the fast loop: small databases, generated queries and variants, all from a fixed seed.

Everything here works on schema and text. No target result, reference result or label is read.
"""
from __future__ import annotations

import random
import re

from phase2 import query_pool, variants
from phase2.query_parts import split_query

from .. import common as c
from .. import pre, specs

INTS = ["0", "1", "-1", "2", "3", "7", "10", "9223372036854775807", "-9223372036854775808"]
REALS = ["0.0", "1.0", "1.5", "-0.5", "2.0", "1e3"]
TEXTS = ["''", "'a'", "'A'", "'b'", "'ab'", "'1'", "'01'", "'1.0'", "' 2'", "'1e3'", "'0x1'", "'NULL'"]
BLOBS = ["x''", "x'61'", "x'31'"]
SCENES = ("empty", "nulls", "duplicates", "mixed_types", "collation", "indexed", "view", "keyed")


def _value(rng: random.Random, kind: str, null: float) -> str:
    if rng.random() < null:
        return "NULL"
    if kind == "mixed":
        kind = rng.choice(["int", "real", "text", "blob"])
    return rng.choice({"int": INTS, "real": REALS, "text": TEXTS, "blob": BLOBS}[kind])


def _rows(rng, kinds, n, null, repeat=False) -> list[str]:
    rows = [tuple(_value(rng, k, null) for k in kinds) for _ in range(n)]
    if repeat and rows:
        rows = [rng.choice(rows[:2]) for _ in range(n)]
    return ["(" + ", ".join(r) + ")" for r in rows]


def scene(name: str, seed: str) -> tuple[list[str], dict]:
    """(ordered setup statements, {relation: columns}). Two base tables, so that joins are always possible."""
    rng = random.Random(f"{seed}/{name}")
    types = {"mixed_types": ["", "", "NUMERIC"], "collation": ["TEXT COLLATE NOCASE", "TEXT COLLATE RTRIM", "INTEGER"]}.get(name, ["INTEGER", "TEXT", "REAL"])
    kinds = {"mixed_types": ["mixed"] * 3, "collation": ["text", "text", "int"]}.get(name, ["int", "text", "real"])
    null = {"nulls": 0.5, "empty": 0.2}.get(name, 0.15)
    first = "INTEGER PRIMARY KEY" if name == "keyed" else types[0]
    setup = [f'CREATE TABLE g0(a {first}, b {types[1]}, c {types[2]})', f'CREATE TABLE g1(d {types[0]}, e {types[1]}, f {types[2]})']
    n0, n1 = (0 if name == "empty" and rng.random() < 0.5 else rng.randint(3, 9)), rng.randint(0 if name == "empty" else 2, 6)
    rows0 = _rows(rng, kinds, n0, null, name == "duplicates")
    if name == "keyed":
        rows0 = [re.sub(r"^\([^,]*,", f"({i},", r) for i, r in enumerate(rows0, 1)]
    for table, rows in (("g0", rows0), ("g1", _rows(rng, kinds, n1, null, name == "duplicates"))):
        if rows:
            setup.append(f"INSERT INTO {table} VALUES {', '.join(rows)}")
    relations = {"g0": ["a", "b", "c"], "g1": ["d", "e", "f"]}
    if name == "indexed":
        setup += ["CREATE INDEX i0 ON g0(b, a)", "CREATE INDEX i1 ON g0(a) WHERE a IS NOT NULL", "CREATE INDEX i2 ON g1(e COLLATE NOCASE)"]
    if name == "view":
        setup.append("CREATE VIEW g2 AS SELECT a AS h, b AS i FROM g0 WHERE a IS NOT NULL")
        relations["g2"] = ["h", "i"]
    return [s + ";" for s in setup], relations


def queries(relations: dict, setup: list, seed: str, n: int) -> list[dict]:
    """Base queries over a schema, then projection and predicate variants of some of them. Order matters and is fixed."""
    rng = random.Random(seed)
    consts = query_pool.constants(setup)
    relations = {k: v for k, v in relations.items() if v}
    out, seen = [], set()
    for _ in range(n * 6):
        if len(out) >= n or not relations:
            break
        if out and rng.random() < 0.35:
            base = rng.choice(out)
            slots = dict(base["slots"])
            if slots.get("p") and rng.random() < 0.6:
                slots["p"] = rng.choice([f"NOT ({slots['p']})", f"({slots['p']}) IS NULL", f"({slots['p']}) OR ({base['slots']['p']})"])
            else:
                slots["cols"] = "*"
            source = "generated_variant"
        else:
            from_, cols = query_pool.random_source(rng, relations, consts)
            slots, source = {"cols": query_pool.projection(rng, cols), "from": from_}, "generated"
            if rng.random() < 0.8:
                slots["p"] = query_pool.predicate(rng, cols, consts)
        key = c.canon(slots)
        if key in seen or pre.check(("deterministic", "order_free"), slots):
            continue
        seen.add(key)
        out.append(dict(slots=slots, source=source))
    return out


def groups(seed: int, label: str, n_inputs: int, per_group: int, handles: list, archive: dict, archive_share: float, save_setup) -> list[dict]:
    """`n_inputs` new work items in groups that share one target and one database.

    `archive` maps a handle to [(setup_ref, setup_hash, setup, relations)], the databases its training panel already uses.
    `save_setup(ref, setup)` stores a generated database and returns its hash.
    """
    items, seen = [], set()
    order = sorted(handles, key=lambda h: c.digest("rotate", seed, label, h))
    i = 0
    while len(items) < n_inputs and order and i < 8 * n_inputs:
        handle, key = order[i % len(order)], c.digest("group", seed, label, i)
        known = archive.get(handle) or []
        if known and c.fraction("share", key) < archive_share:
            ref, setup_hash, setup, relations = known[int(key[:8], 16) % len(known)]
        else:
            name = SCENES[int(key[:8], 16) % len(SCENES)]
            setup, relations = scene(name, key[:16])
            ref = f"gen:{name}:{key[:16]}"
            setup_hash = save_setup(ref, setup)
        for q in queries(relations, setup, key, min(per_group, n_inputs - len(items))):
            item = specs.work_item(handle, ref, setup_hash, q["slots"], q["source"])
            if item["input_id"] not in seen:
                seen.add(item["input_id"])
                items.append(item)
        i += 1
    return items


def children(slots: dict, setup: list, limit: int = 24) -> list[dict]:
    """Nearby inputs of one case: the query changed in one place, or the data changed in one place."""
    query = specs.base_query(slots)
    out = []
    for kind, text in variants.query_mutations(query):
        parts = split_query(text)
        if parts is not None:
            out.append(dict(kind="query:" + kind, slots=parts.slots(), setup=setup))
    for kind, changed in variants.data_mutations(setup):
        out.append(dict(kind="data:" + kind, slots=slots, setup=changed))
    seen, unique = {c.canon([setup, slots])}, []
    for x in out:
        key = c.canon([x["setup"], x["slots"]])
        if key not in seen and pre.check(("deterministic", "order_free", "row_projection"), x["slots"]) is None:
            seen.add(key)
            unique.append(x)
    # Alternate between kinds so that a short list still holds both query and data changes.
    nth, seen_kinds = [], {}
    for x in unique:
        nth.append(seen_kinds.get(x["kind"], 0))
        seen_kinds[x["kind"]] = nth[-1] + 1
    unique = [x for _, _, _, x in sorted((n, x["kind"], i, x) for i, (n, x) in enumerate(zip(nth, unique)))]
    return unique[:limit]
