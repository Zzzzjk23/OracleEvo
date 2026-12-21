import pytest

from prover.instantiate import (DEFAULT_TEMPLATES, fill_template, instantiate, load_catalog,
                                render_predicate, schema_ddl, uses_predicate)


def test_render_predicate_column_and_constant():
    assert render_predicate("{c0} > 1 AND c1 < 3") == "c0 > 1 AND c1 < 3"
    assert render_predicate("{c0} > 1 AND c1 < 3", "5") == "5 > 1 AND c1 < 3"
    p = "EXISTS (SELECT 1 FROM t1 WHERE t1.c0 = {t0.c0})"
    assert render_predicate(p) == "EXISTS (SELECT 1 FROM t1 WHERE t1.c0 = t0.c0)"
    assert render_predicate(p, "5") == "EXISTS (SELECT 1 FROM t1 WHERE t1.c0 = 5)"
    # t1.c0 不是外层列，不能被替换
    assert render_predicate("{c0} > (SELECT MIN(t1.c0) FROM t1)", "5") == "5 > (SELECT MIN(t1.c0) FROM t1)"


def test_fill_template_slots_and_whitespace():
    q = fill_template("SELECT * FROM t0 WHERE c0 = 5 AND ({P_c0=5})\n  AND ({P})", "{c0} IS NULL")
    assert q == "SELECT * FROM t0 WHERE c0 = 5 AND (5 IS NULL) AND (c0 IS NULL)"
    with pytest.raises(ValueError):
        fill_template("SELECT {P}", None)
    with pytest.raises(ValueError):
        fill_template("SELECT {X}", "c0 > 1")


def test_uses_predicate():
    assert uses_predicate({"q1": "SELECT 1", "q2": "SELECT * FROM t0 WHERE {P}"})
    assert not uses_predicate({"q1": "SELECT * FROM t0 WHERE c0 = c0", "q2": "SELECT * FROM t0"})


def test_schema_ddl():
    schema = {"tables": {"t0": {"columns": [{"name": "c0", "type": "INT", "not_null": True},
                                            {"name": "c2", "type": "VARCHAR(20)"}],
                                "primary_key": ["c0"]}}}
    assert schema_ddl(schema) == ["CREATE TABLE t0 (c0 INT NOT NULL, c2 VARCHAR(20), PRIMARY KEY (c0))"]


def test_catalog_covers_plan():
    families, preds, schemas = load_catalog(DEFAULT_TEMPLATES)
    names = {f["family"] for f in families}
    assert names == {"TLP-WHERE", "TLP-DISTINCT", "TLP-AGG", "NoREC", "EET", "CONSTPROP", "TRAP"}
    assert len(preds) == 15 and set(schemas) == {"nullable", "pk_notnull"}
    # 每个家族（除 CONSTPROP、TRAP）同时有正例和负对照
    for f in families:
        pols = {t["polarity"] for t in f["templates"]}
        if f["family"] == "CONSTPROP":
            assert pols == {"positive"} and f["dialect_sensitive"]
        elif f["family"] == "TRAP":
            assert pols == {"negative"}
        else:
            assert pols == {"positive", "negative"}


def test_instantiate_counts_and_ids_unique():
    insts = instantiate(*load_catalog(DEFAULT_TEMPLATES))
    ids = [i.instance_id for i in insts]
    assert len(ids) == len(set(ids))
    pos = [i for i in insts if i.polarity == "positive"]
    neg = [i for i in insts if i.polarity == "negative"]
    # 11 个正例模板 × 15 谓词 × 2 表结构；7 个带谓词的负对照模板 × 30 + eet_neg × 2
    assert len(pos) == 330 and len(neg) == 212
    for i in insts:
        assert "{" not in i.q1 + i.q2
    cp = next(i for i in insts if i.instance_id == "constprop__p02__nullable")
    assert cp.q1.endswith("AND (c0 = c1)") and cp.q2.endswith("AND (5 = c1)")
    assert cp.dialect_sensitive
