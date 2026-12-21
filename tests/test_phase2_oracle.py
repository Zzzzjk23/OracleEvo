import sqlite3

import pytest

from phase2 import cards, oracle, variants
from phase2.query_parts import split_query


def test_split_simple_query():
    p = split_query("SELECT a, b FROM t1 LEFT JOIN t2 ON a=x WHERE b>1 AND a IN (SELECT 1) ORDER BY a;")
    assert (p.cols, p.from_, p.p) == ("a, b", "t1 LEFT JOIN t2 ON a=x", "b>1 AND a IN (SELECT 1)")


def test_split_ignores_keywords_inside_quotes_and_parens():
    p = split_query("SELECT 'from where', (SELECT max(x) FROM u) FROM t WHERE c = 'order by'")
    assert p.from_ == "t" and p.p == "c = 'order by'"


def test_split_drops_comments():
    p = split_query("SELECT a FROM t WHERE a -- why\n;")
    assert p.p == "a"


@pytest.mark.parametrize("sql", [
    "SELECT count(*) FROM t", "SELECT DISTINCT a FROM t", "SELECT a FROM t GROUP BY a",
    "SELECT a FROM t UNION SELECT 1", "SELECT a FROM t LIMIT 1", "SELECT 1",
    "WITH c AS (SELECT 1) SELECT * FROM c", "SELECT sum(a) OVER () FROM t"])
def test_split_rejects_shapes_templates_cannot_use(sql):
    assert split_query(sql) is None


def run(setup, query):
    con = sqlite3.connect(":memory:")
    for s in setup:
        con.execute(s)
    return sorted(map(repr, con.execute(query).fetchall()))


def test_builtin_oracles_hold_on_a_correct_database():
    setup = ["CREATE TABLE t(a, b)", "INSERT INTO t VALUES (1, 2), (NULL, 3), (5, NULL), (1, 2)"]
    parts = split_query("SELECT a, b FROM t WHERE a > 1")
    for o in oracle.load_oracles():
        pairs = oracle.instantiate(o, parts.slots())
        assert pairs, o.name
        for lhs, rhs in pairs:
            assert run(setup, lhs) == run(setup, rhs), (o.name, lhs, rhs)


def test_missing_slot_makes_template_inapplicable():
    parts = split_query("SELECT a FROM t")
    tlp = next(o for o in oracle.load_oracles() if o.name == "TLP")
    assert oracle.instantiate(tlp, parts.slots()) == []


@pytest.mark.parametrize("sql", [
    "DELETE FROM t", "SELECT 1; DROP TABLE t", ".shell dir", "SELECT writefile('x', 'y')",
    "SELECT load_extension('x')", "ATTACH 'x' AS y"])
def test_check_query_rejects_anything_but_one_harmless_select(sql):
    with pytest.raises(oracle.InvalidOracle):
        oracle.check_query(sql)


def test_check_query_joins_lines():
    assert oracle.check_query("SELECT 1\n.shell x") == "SELECT 1 .shell x"


def test_parse_oracle_rejects_unknown_slot():
    with pytest.raises(oracle.InvalidOracle):
        oracle.parse_oracle({"name": "x", "pairs": [{"lhs": "SELECT {q}", "rhs": "SELECT 1"}]})


def test_query_mutations_change_one_thing_and_leave_quotes_alone():
    muts = dict.fromkeys(q for _, q in variants.query_mutations("SELECT a FROM t WHERE a >= 1 AND b = 'x=1';"))
    assert "SELECT a FROM t WHERE a > 1 AND b = 'x=1';" in muts
    assert "SELECT a FROM t WHERE a >= 2 AND b = 'x=1';" in muts
    assert "SELECT a FROM t WHERE a >= 1 OR b = 'x=1';" in muts
    assert all("'x=1'" in q or "count" in q for q in muts)


def test_shape():
    assert cards.shape(["1"], ["1", "2"]) == "extra"
    assert cards.shape(["1", "2"], ["1"]) == "missing"
    assert cards.shape(["1"], ["2"]) == "values"
    assert cards.shape(["1"], ["2", "3"]) == "mixed"


def test_select_prefers_dense_functions_and_limits_duplicates():
    def e(i, caught="no_divergence"):
        runs = {n: "no_divergence" for n in cards.TEMPLATE_ORACLES} | {cards.OPT_OFF: caught}
        return {"id": i, "usable": True, "variants": [1, 2], "oracles": runs}

    funcs = {"a": ["src/x.c:hot"], "b": ["src/x.c:hot"], "c": ["src/y.c:cold"], "d": ["src/z.c:mid"]}
    density = {"src/x.c:hot": 5, "src/y.c:cold": 1, "src/z.c:mid": 3}
    chosen = cards.select([e("a"), e("b"), e("c"), e("d", "caught")], funcs, density, count=3)
    assert [c["id"] for c in chosen] == ["a", "c", "d"]


def test_derive_and_minimize_drop_irrelevant_changes(monkeypatch):
    # 假的「两个版本」：修复版返回 t 的行数，出错版少一行；其他表不影响结果
    def outputs(binary, setup, query):
        n = sum(s.startswith("INSERT INTO t ") for s in setup)
        return [str(n if binary == "fixed" else n - 1)]

    monkeypatch.setattr(variants, "outputs", outputs)
    setup = ["CREATE TABLE t(a);", "CREATE TABLE u(a);", "INSERT INTO t VALUES(1);", "INSERT INTO u VALUES(1);"]
    kept = variants.minimize("buggy", "fixed", setup, "SELECT 1;")
    assert kept == ["INSERT INTO t VALUES(1);"]
    found = variants.derive("buggy", "fixed", setup, "SELECT a FROM t;")
    data = [f for f in found if f["mutation"].startswith("data")]
    # 往 t 加一行的两种改动结果相同，只留一个；往 u 加行的改动不改变结果，一个都不留
    assert len(data) == 1
    assert sum(s.startswith("INSERT INTO t ") for s in data[0]["setup"]) == 2


def test_join_mutation_does_not_stack_join_types():
    muts = [q for k, q in variants.query_mutations(
        "SELECT * FROM a FULL JOIN b ON 1 RIGHT JOIN c ON 1 CROSS JOIN d JOIN e;") if k == "join"]
    assert muts == ["SELECT * FROM a FULL JOIN b ON 1 RIGHT JOIN c ON 1 CROSS JOIN d LEFT JOIN e;"]
