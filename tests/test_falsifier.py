from phase2 import falsifier, oracle
from prover.instantiate import DEFAULT_TEMPLATES, load_catalog
from prover.sqlite_check import check_constraints


def test_trap_databases_respect_constraints():
    _, _, schemas = load_catalog(DEFAULT_TEMPLATES)
    for schema in schemas.values():
        dbs = falsifier.trap_databases(schema)
        assert {"t0": [], "t1": []} in dbs
        for db in dbs:
            assert check_constraints(schema, db) == []


def test_decide():
    assert falsifier.decide([]) == "passed"
    assert falsifier.decide([False, True]) == "rejected"
    assert falsifier.decide([False, None]) == "rejected_suspected"
    assert falsifier.decide([False, False]) == "sqlite_bug_suspected"


def test_shadow_cases_cover_both_schemas_without_duplicates():
    _, preds, schemas = load_catalog(DEFAULT_TEMPLATES)
    tlp = next(o for o in oracle.load_oracles() if o.name == "TLP")
    cases = falsifier.shadow_cases(tlp, preds, schemas)
    assert {c.schema for c in cases} == set(schemas)
    assert len({(c.schema, c.lhs, c.rhs) for c in cases}) == len(cases)


def test_r2_adjudicates_a_wrong_claim():
    _, _, schemas = load_catalog(DEFAULT_TEMPLATES)
    db = {"t0": [(None, 1, "a")], "t1": []}
    from prover.instantiate import schema_ddl

    ddl = schema_ddl(schemas["nullable"])
    wrong = falsifier.Case("nullable", "SELECT * FROM t0", "SELECT * FROM t0 WHERE c0 = c0")
    right = falsifier.Case("nullable", "SELECT * FROM t0", "SELECT * FROM t0 WHERE 1")
    assert falsifier.differs_on_r2(ddl, db, wrong) is True
    assert falsifier.differs_on_r2(ddl, db, right) is False
