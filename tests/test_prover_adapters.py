"""适配器里不依赖证明器二进制的部分：输入格式、输出解析、原因归类、判定映射。"""
import sys

import pytest

from prover.adapters import base, qed, sqlsolver, verieql


def test_prover_result_rejects_unknown_verdict():
    with pytest.raises(ValueError):
        base.ProverResult("MAYBE", 1.0)
    assert base.ProverResult("EQ", 1.0).to_dict()["verdict"] == "EQ"


@pytest.mark.skipif(sys.platform == "win32", reason="process groups are POSIX-only")
def test_run_cmd_timeout_kills():
    r = base.run_cmd(["sh", "-c", "sleep 5"], timeout=0.5)
    assert r.timed_out and r.seconds < 4
    r = base.run_cmd(["sh", "-c", "cat"], timeout=5, stdin="hi")
    assert not r.timed_out and r.stdout == "hi" and r.returncode == 0


def test_sqlsolver_one_line_and_inputs(tmp_path):
    assert sqlsolver.one_line("SELECT *\n FROM t0;") == "SELECT * FROM t0"
    f1, f2, fs = sqlsolver.write_inputs(tmp_path, "SELECT 1;", "SELECT\n2", ["CREATE TABLE t0 (c0 INT)"])
    assert f1.read_text() == "SELECT 1\n" and f2.read_text() == "SELECT 2\n"
    assert fs.read_text() == "CREATE TABLE t0 (c0 INT);\n"


def test_sqlsolver_parse_verdict():
    out = "SLF4J: x\nVerifying pair 1\n1 EQ\n[EQ]\n"
    assert sqlsolver.parse_verdict(out) == "EQ"
    assert sqlsolver.parse_verdict("[NEQ]\n") == "NEQ"
    assert sqlsolver.parse_verdict("[UNKNOWN]") == "UNKNOWN"
    assert sqlsolver.parse_verdict("Exception in thread main") is None


def test_sqlsolver_classify_unknown():
    cat, line = sqlsolver.classify_unknown(
        "SLF4J: noise\nConversion to relational algebra failed to preserve datatypes:\n"
        "Rule id: 1 has wrong query at line 2 \n[UNKNOWN]")
    assert cat == "frontend" and "has wrong query" in line and "Conversion" in line
    assert sqlsolver.classify_unknown("Rule id: 1 has unsupported query at line 1")[0] == "syntax"
    assert sqlsolver.classify_unknown("java.lang.UnsupportedOperationException: x")[0] == "unsupported"
    assert sqlsolver.classify_unknown("[UNKNOWN]")[0] == "incomplete"


def test_qed_case_sql_and_parse():
    s = qed.case_sql("SELECT *\nFROM t0", "SELECT * FROM t0;", ["CREATE TABLE t0 (c0 INT)"])
    assert s == "CREATE TABLE t0 (c0 INT);\nSELECT * FROM t0;\nSELECT * FROM t0;\n"
    assert qed.parse_prover_output("#0: /x/case.json\nEquivalence is provable for case.json\n") == "EQ"
    assert qed.parse_prover_output("Equivalence is not provable for case.json") == "UNKNOWN"
    assert qed.parse_prover_output("thread 'main' panicked") is None
    err = "In file:\n\t/tmp/case.sql\njava.lang.Exception: In statement:\n\tSELECT\nFrom line 1: bad\n"
    assert qed.parser_error(err).startswith("java.lang.Exception")


def test_verieql_schema_and_constraints():
    schema = {"tables": {"t0": {"columns": [{"name": "c0", "type": "INT", "not_null": True},
                                            {"name": "c1", "type": "INT", "not_null": True},
                                            {"name": "c2", "type": "VARCHAR(20)", "not_null": False}],
                                "primary_key": ["c0"]}}}
    tables, cons = verieql.verieql_schema(schema)
    assert tables == {"T0": {"C0": "INT", "C1": "INT", "C2": "VARCHAR"}}
    assert {"primary": [{"value": "T0__C0"}]} in cons
    assert {"not_null": {"value": "T0__C1"}} in cons
    assert {"not_null": {"value": "T0__C0"}} in cons
    assert not any(c.get("not_null") == {"value": "T0__C2"} for c in cons)


def test_verieql_output_and_state_mapping():
    out = "noise\n@@VERIEQL_RESULT@@{\"state\": \"EQUIV\", \"err\": null}\n"
    assert verieql.parse_driver_output(out)["state"] == "EQUIV"
    assert verieql.parse_driver_output("nothing") is None
    assert verieql.map_state("NON_EQUIV") == ("NEQ", "")
    assert verieql.map_state("SYN_ERR") == ("UNSUPPORTED", "syntax")
    assert verieql.map_state("NOT_SUP_ERR")[0] == "UNSUPPORTED"
    assert verieql.map_state("UNKNOWN") == ("UNKNOWN", "incomplete")
    assert verieql.map_state("weird") == ("ERROR", "crash")
