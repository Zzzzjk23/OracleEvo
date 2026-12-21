"""Synthetic databases and base queries for 3.5G. Pure functions of (environment, scene, block, family, attempt).

The generator never reads a mutant, a location, an outcome or a reach count. Contents are ordinary mixed data:
two small tables with an integer key, a nullable number, text and a column of mixed type. The virtual environment uses
the built-in read-only json_each over short JSON documents. Its twin holds the same key/value rows in plain tables.
"""
from __future__ import annotations

import json
from dataclasses import dataclass

from . import common as c

SCENES = c.FROZEN["g"]["scenes"]
FAMILIES = ("single_source", "expression", "join_or_derived", "grouped_or_indexed")
TABLES = [("item", "tag"), ("ledger", "note"), ("part", "stock"), ("reading", "unit")]
COLUMNS = [("id", "num", "txt", "mix"), ("rid", "amount", "label", "val"), ("pk", "qty", "name", "extra"), ("no", "level", "code", "raw")]
NUMBERS = ["NULL", "0", "1", "2", "3", "-1", "7", "10", "12", "100", "1.5", "-2.25", "0.1", "2.0", "1e3", "-7", "99999999999", "0.001"]
WORDS = ["''", "'a'", "'A'", "'b'", "'B '", "'abc'", "'Abc'", "'b'", "'z'", "'a b'", "'NULL'"]
NUMERIC_TEXT = ["'12'", "'012'", "'1.5'", "'-3'", "'1e3'", "'2.50'", "' 7'", "'7 '", "'+4'", "'.5'", "'5.'", "'1e-2'", "'12abc'", "'0x1F'",
                "'9223372036854775808'", "'123456789012345678'", "'-0.0'", "'1E+2'", "'1e'", "'100'", "'0'"]
BLOBS = ["x''", "x'61'", "x'3132'"]
CONSTANTS = ["0", "1", "2", "7", "12", "100", "1.5", "-1", "'a'", "'b'", "'12'", "'1.5'", "'1e3'", "''", "NULL", "1000"]
DOCS = {
    "sparse_empty": ["[]", "{}", "[]", "[1]", '{"a":1}', "[]"],
    "duplicate_null": ["[1,1,2,2,null]", "[null,null]", '{"a":1,"b":1}', "[2,2,2]", '["x","x",null]', "[1,2,1]"],
    "mixed_collation": ['[1,"a",null,2.5,true]', '["12",12,"1e3",1000]', '{"a":"A","b":false,"c":0.5}', '["b","B","b "]', "[-1,0,1]", '[false,0,"0"]'],
    "indexed": ["[1,[2,3],4]", '{"a":{"b":1},"c":[5]}', '[[1],[1],{"k":2}]', "[3,1,2]", '{"x":[],"y":{}}', '[7,"7",[7]]'],
}


@dataclass(frozen=True)
class Database:
    db_id: str
    env: str
    scene: str
    block: int
    setup: tuple
    tables: tuple          # ((table, columns), (table, columns))
    docs: tuple = ()


def pick(rng, items):
    return items[int(rng.integers(len(items)))]


def quoted(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


# ---------------------------------------------------------------- databases
def cell(rng, kind: str, null: float) -> str:
    if rng.random() < null:
        return "NULL"
    if kind == "num":
        return pick(rng, NUMBERS[1:])
    if kind == "txt":
        return pick(rng, NUMERIC_TEXT if rng.random() < 0.6 else WORDS)
    return pick(rng, pick(rng, [NUMBERS[1:], NUMERIC_TEXT, WORDS, BLOBS]))


def rows_for(rng, scene: str, n: int) -> list:
    null = {"sparse_empty": 0.45, "duplicate_null": 0.35, "mixed_collation": 0.1, "indexed": 0.12}[scene]
    if scene == "duplicate_null":
        base = [tuple(cell(rng, k, null) for k in ("num", "txt", "mix")) for _ in range(5)]
        return [pick(rng, base) for _ in range(n)]
    return [tuple(cell(rng, k, null) for k in ("num", "txt", "mix")) for _ in range(n)]


def sizes(rng, scene: str, block: int) -> tuple[int, int]:
    """Main table 8 to 32 rows, second table 0 to 16. The two blocks use different ranges."""
    low, high = ((8, 16), (17, 32))[block]
    second = 0 if scene == "sparse_empty" else int(rng.integers(4, 9)) if block == 0 else int(rng.integers(9, 17))
    return int(rng.integers(low, high + 1)), second


def table_sql(name: str, cols: tuple, scene: str, second: bool) -> str:
    k, n, t, m = cols
    collate = {False: " COLLATE NOCASE", True: " COLLATE RTRIM"}[second] if scene == "mixed_collation" else ""
    number = "REAL" if second else "NUMERIC"
    return f'CREATE TABLE "{name}"("{k}" INTEGER PRIMARY KEY, "{n}" {number}, "{t}" TEXT{collate}, "{m}")'


def plain_tables(env: str, scene: str, block: int) -> tuple[list, tuple]:
    rng = c.rng("G.setup", env, scene, block)
    at = (SCENES.index(scene) + 2 * block) % len(TABLES)
    names, first, other = TABLES[at], COLUMNS[at], COLUMNS[(at + 1) % len(COLUMNS)]
    sql = [table_sql(names[0], first, scene, False), table_sql(names[1], other, scene, True)]
    for name, size in zip(names, sizes(rng, scene, block)):
        for i, row in enumerate(rows_for(rng, scene, size), 1):
            sql.append(f'INSERT INTO "{name}" VALUES({i}, {", ".join(row)})')
    if scene == "indexed":
        k, n, t, m = first
        sql += [f'CREATE INDEX "ix_num" ON "{names[0]}"("{n}")', f'CREATE INDEX "ix_expr" ON "{names[0]}"("{n}" * 2)',
                f'CREATE INDEX "ix_len" ON "{names[0]}"(length("{t}"), "{k}")', f'CREATE INDEX "ix_second" ON "{names[1]}"("{other[2]}", "{other[1]}")']
    return sql, ((names[0], first), (names[1], other))


def flat_rows(doc: str) -> list:
    """key, value, type, atom of json_each, computed here so that the twin setup never calls a virtual table."""
    x = json.loads(doc)
    out = []
    for key, v in (x.items() if isinstance(x, dict) else enumerate(x)):
        k = quoted(key) if isinstance(key, str) else str(key)
        if v is None:
            out.append((k, "NULL", "'null'", "NULL"))
        elif isinstance(v, bool):
            out.append((k, str(int(v)), f"'{str(v).lower()}'", str(int(v))))
        elif isinstance(v, (int, float)):
            out.append((k, repr(v), "'integer'" if isinstance(v, int) else "'real'", repr(v)))
        elif isinstance(v, str):
            out.append((k, quoted(v), "'text'", quoted(v)))
        else:
            out.append((k, quoted(json.dumps(v, separators=(",", ":"))), "'object'" if isinstance(v, dict) else "'array'", "NULL"))
    return out


def virtual_tables(scene: str, block: int) -> tuple[list, tuple, tuple]:
    """Plain tables, a document table `docs`, and `flat`, the same key/value rows as an ordinary table."""
    sql, tables = plain_tables("virtual", scene, block)
    rng = c.rng("G.docs", scene, block)
    pool = DOCS[scene]
    docs = tuple(pool[int(i)] for i in rng.permutation(len(pool))[:4 + 2 * block])
    sql += ['CREATE TABLE "docs"("did" INTEGER PRIMARY KEY, "doc" TEXT, "grp" INTEGER)',
            'CREATE TABLE "flat"("did" INTEGER, "key", "value", "type" TEXT, "atom")']
    for i, doc in enumerate(docs, 1):
        sql.append(f'INSERT INTO "docs" VALUES({i}, {quoted(doc)}, {int(rng.integers(1, 4))})')
        sql += [f'INSERT INTO "flat" VALUES({i}, {", ".join(r)})' for r in flat_rows(doc)]
    return sql, tables, docs


def databases(env: str) -> list:
    out = []
    for block in range(c.FROZEN["g"]["blocks"]):
        for scene in SCENES:
            if env == "ordinary":
                sql, tables = plain_tables(env, scene, block)
                docs = ()
            else:
                sql, tables, docs = virtual_tables(scene, block)
            out.append(Database(f"g-{env}-{block}-{scene}", env, scene, block, tuple(sql), tables, docs))
    return out


# ---------------------------------------------------------------- query parts
def refs(alias: str, cols: tuple) -> list:
    return [f'{alias}."{x}"' for x in cols]


def compare(rng, x: str, others: list) -> str:
    k, j = pick(rng, CONSTANTS), pick(rng, CONSTANTS)
    y = pick(rng, others)
    return pick(rng, [f"{x} IS NULL", f"{x} IS NOT NULL", f"{x} = {k}", f"{x} <> {k}", f"{x} < {k}", f"{x} >= {k}", f"{x} IN ({k}, {j})",
                      f"{x} NOT IN ({k}, {j})", f"{x} BETWEEN {k} AND {j}", f"{x} IS {k}", f"{x} = {y}", f"{x} LIKE 'a%'", f"NOT ({x} > {k})",
                      f"{x}", f"({x} > {k}) OR ({y} IS NULL)", f"({x} <> {k}) AND ({y} = {j})"])


def expression(rng, cols: list) -> str:
    """Casts, arithmetic, text and collation over one or two columns. All deterministic."""
    x, y = pick(rng, cols), pick(rng, cols)
    k = pick(rng, ["0", "1", "2", "1.5", "'1'", "'2.5'", "10"])
    return pick(rng, [f"{x} + 0", f"{x} * 1", f"{x} * 2", f"-{x}", f"{x} + {k}", f"{x} - {y}", f"{x} / 2", f"{x} % 3", f"CAST({x} AS REAL)",
                      f"CAST({x} AS INTEGER)", f"CAST({x} AS NUMERIC)", f"CAST({x} AS TEXT)", f"abs({x})", f"round({x}, 1)", f"length({x})",
                      f"upper({x})", f"typeof({x} + 0)", f"typeof({x})", f"{x} || ''", f"{x} || {y}", f"coalesce({x}, {y}, 0)", f"nullif({x}, {k})",
                      f"CASE WHEN {x} > {k} THEN {y} ELSE {x} END", f"({x} = {k})", f"{x} COLLATE NOCASE", f"substr({x}, 1, 2)", f"CAST({x} AS REAL) + 1",
                      f"min({x}, {y})", f"hex({x})", f"trim({x})"])


def condition(rng, cols: list) -> str:
    e = expression(rng, cols)
    k = pick(rng, CONSTANTS)
    return pick(rng, [f"{e} > {k}", f"{e} = {k}", f"{e} IS NOT NULL", f"{e} IS NULL", f"{e} <= {k}", f"{e} IN ({k}, 1, 'a')", f"NOT ({e} = {k})",
                      f"{pick(rng, cols)} = {k} COLLATE NOCASE", f"{e} <> {pick(rng, cols)}", f"CAST({pick(rng, cols)} AS NUMERIC) >= {k}"])


def projection(rng, cols: list) -> str:
    x, y = pick(rng, cols), pick(rng, cols)
    return pick(rng, ["*", "*", x, f"{x}, {y}", f"{cols[0]}, {x}", ", ".join(cols[:3])])


def single(rng, sources: list) -> tuple:
    from_, cols = pick(rng, sources)
    return projection(rng, cols), from_, None if rng.random() < 0.2 else compare(rng, pick(rng, cols), cols)


def computed(rng, sources: list) -> tuple:
    from_, cols = pick(rng, sources)
    out = ", ".join(expression(rng, cols) for _ in range(int(rng.integers(1, 3))))
    if rng.random() < 0.5:
        out = f"{cols[0]}, {out}"
    return out, from_, None if rng.random() < 0.25 else condition(rng, cols)


def grouped_source(rng, inner: str, cols: list, keys: list) -> tuple:
    """A bounded grouped derived table. Sums run over the integer key only, so row order cannot change them."""
    key, arg = pick(rng, keys), pick(rng, keys)
    where = f" WHERE {compare(rng, pick(rng, cols), cols)}" if rng.random() < 0.4 else ""
    having = pick(rng, ["", "", f" HAVING count(*) > 1", f" HAVING max({arg}) IS NOT NULL"])
    body = f"SELECT {key} AS k, count(*) AS n, count({arg}) AS m, max({arg}) AS hi, min({arg}) AS lo, sum({cols[0]}) AS s FROM {inner}{where} GROUP BY {key}{having}"
    return f"({body}) AS g", [f"g.{x}" for x in ("k", "n", "m", "hi", "lo", "s")]


def joined(rng, left: tuple, right: tuple, derived: list) -> tuple:
    (a, x), (b, y) = left, right
    shape = pick(rng, ["inner", "left", "comma", "derived", "derived_join", "inner_text", "left_constant"])
    if shape in ("derived", "derived_join"):
        body, cols = pick(rng, derived)
        if shape == "derived":
            return body, cols
        return f"{body} JOIN {b} ON {pick(rng, cols)} = {pick(rng, y)}", cols + y
    on = {"inner": f"{x[0]} = {y[0]}", "left": f"{pick(rng, x)} = {pick(rng, y)}", "inner_text": f"{x[2]} = {y[2]}",
          "left_constant": f"{x[0]} = {y[0]} AND {compare(rng, pick(rng, y), y)}"}
    if shape == "comma":
        return f"{a}, {b}", x + y
    return f"{a} {'LEFT JOIN' if shape.startswith('left') else 'JOIN'} {b} ON {on[shape]}", x + y


# ---------------------------------------------------------------- the two environments
def ordinary_query(rng, d: Database, family: int) -> tuple:
    (n1, c1), (n2, c2) = d.tables
    a, b = (f'"{n1}" AS qa', refs("qa", c1)), (f'"{n2}" AS qb', refs("qb", c2))
    if family == 0:
        return single(rng, [a, a, b])
    if family == 1:
        return computed(rng, [a, a, b])
    if family == 2:
        sub = (f'(SELECT * FROM "{n1}" WHERE {compare(rng, chr(34) + c1[1] + chr(34), [chr(34) + c1[3] + chr(34)])}) AS qd', refs("qd", c1))
        from_, cols = joined(rng, a, b, [sub, sub])
        return projection(rng, cols), from_, None if rng.random() < 0.3 else compare(rng, pick(rng, cols), cols)
    bare = [f'"{x}"' for x in c1]
    if rng.random() < 0.3:             # the indexed expression itself, in an ordinary query
        e = pick(rng, [f'qa."{c1[1]}" * 2', f'length(qa."{c1[2]}")'])
        return pick(rng, [f'{e}, qa."{c1[0]}"', "*", e]), a[0], f"{e} {pick(rng, ['>', '=', '<=', '<>'])} {pick(rng, ['2', '4', '20', '3', '1'])}"
    from_, cols = grouped_source(rng, f'"{n1}"', bare, [bare[1], bare[2], bare[3], f'"{c1[1]}" * 2', f'length("{c1[2]}")', f'"{c1[1]}" * 2'])
    return projection(rng, cols), from_, None if rng.random() < 0.4 else compare(rng, pick(rng, cols), cols)


def virtual_query(rng, d: Database, family: int, twin: bool) -> tuple:
    """Same random choices for both flavours. Only the text of the key/value source differs."""
    (n1, c1), _ = d.tables
    at = int(rng.integers(len(d.docs)))
    names = ("key", "value", "type", "atom")

    def source(alias: str, i: int) -> str:
        return (f'(SELECT "key", "value", "type", "atom" FROM "flat" WHERE "did" = {i + 1}) AS {alias}' if twin else
                f"json_each({quoted(d.docs[i])}) AS {alias}")
    linked = '"docs" AS qj JOIN "flat" AS qe ON qe."did" = qj."did"' if twin else '"docs" AS qj JOIN json_each(qj."doc") AS qe'
    e, linked_cols = refs("qe", names), refs("qj", ("did", "grp")) + refs("qe", names)
    one = (source("qe", at), e)

    def fixed(cols_text: str, cols: list) -> str:       # json_each has hidden and positional columns, so never use *
        return ", ".join(cols[:4]) if cols_text == "*" else cols_text
    if family == 0:
        cols, from_, p = single(rng, [one])
        return fixed(cols, e), from_, p
    if family == 1:
        cols, from_, p = computed(rng, [one])
        return cols, from_, p
    if family == 2:
        shape = pick(rng, ["linked", "linked", "plain", "two"])
        if shape == "linked":
            from_, cols = linked, linked_cols
        elif shape == "plain":
            from_, cols = f'"{n1}" AS qa JOIN {source("qe", at)} ON qa."{c1[0]}" = qe."value"', refs("qa", c1) + e
        else:
            from_, cols = f'{source("qe", at)} LEFT JOIN {source("qf", (at + 1) % len(d.docs))} ON qe."value" = qf."value"', e + refs("qf", names)
        return fixed(projection(rng, cols), cols), from_, None if rng.random() < 0.3 else compare(rng, pick(rng, cols), cols)
    bare = ['qj."did"', 'qe."value"', 'qe."type"', 'qe."key"']
    from_, cols = grouped_source(rng, linked, bare, [bare[1], bare[2], bare[3], 'length(qe."value")', 'qj."grp"'])
    return projection(rng, cols), from_, None if rng.random() < 0.4 else compare(rng, pick(rng, cols), cols)


def make(d: Database, family: int, attempt: int, twin: bool = False) -> tuple:
    """(cols, from, p) for one attempt. The virtual query and its twin share one random stream."""
    rng = c.rng("G.query", d.env, d.scene, d.block, family, attempt)
    return ordinary_query(rng, d, family) if d.env == "ordinary" else virtual_query(rng, d, family, twin)


def fits_slots(cols: str, from_: str, p: str | None) -> bool:
    """The assembled query must split back into exactly these three slots."""
    from phase2.query_parts import split_query
    got = split_query(f"SELECT {cols} FROM {from_}" + (f" WHERE {p}" if p else ""))
    return got is not None and (got.cols, got.from_, got.p) == (cols, from_, p)


def base_query(cols: str, from_: str, p: str | None) -> str:
    return f"SELECT {cols} FROM {from_}" + (f" WHERE {p}" if p else "")
