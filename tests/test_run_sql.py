import shutil

import pytest

from tools import run_sql as rs

SQLITE = shutil.which("sqlite3")
needs_bin = pytest.mark.skipif(SQLITE is None, reason="sqlite3 not found")


def test_split_basic_and_trailing_comment():
    sql = "CREATE TABLE t(a);\nINSERT INTO t VALUES (1); -- c\nSELECT a FROM t; -- only one row\n"
    assert rs.split_statements(sql) == [
        "CREATE TABLE t(a);", "INSERT INTO t VALUES (1);", "SELECT a FROM t;"]


def test_split_semicolon_in_string():
    assert rs.split_statements("SELECT 'a;b'; SELECT 2;") == ["SELECT 'a;b';", "SELECT 2;"]


def test_split_trigger():
    sql = ("CREATE TRIGGER r AFTER INSERT ON t BEGIN\n"
           "UPDATE t SET a=1; DELETE FROM t WHERE a=2;\nEND;\nSELECT 1;")
    st = rs.split_statements(sql)
    assert len(st) == 2 and st[0].startswith("CREATE TRIGGER") and st[0].endswith("END;")


def test_split_dot_command_and_leading_comment():
    st = rs.split_statements(".mode list\n-- hi\nSELECT 1;\n")
    assert st == [".mode list", "SELECT 1;"]


def test_split_empty():
    assert rs.split_statements("  \n-- nothing\n") == []


@needs_bin
def test_null_and_quotes():
    r = rs.run_sql(SQLITE, "SELECT NULL, 'x', 1, 2.5;")
    assert r.per_statement == ["NULL,'x',1,2.5"]
    assert not r.timed_out and r.returncode == 0


@needs_bin
def test_per_statement_attribution():
    r = rs.run_sql(SQLITE, "CREATE TABLE t(a);\nINSERT INTO t VALUES (1),(2);\n"
                           "SELECT a FROM t;\nSELECT count(*) FROM t;")
    assert len(r.per_statement) == len(r.statements) == 4
    assert r.per_statement == ["", "", "1\n2", "2"]
    assert "##STMT" not in "".join(r.per_statement)


@needs_bin
def test_error_does_not_stop():
    r = rs.run_sql(SQLITE, "SELECT 1;\nSELECT * FROM nope;\nSELECT 3;")
    assert r.per_statement == ["1", "", "3"]
    assert "nope" in r.stderr


@needs_bin
def test_timeout():
    sql = "SELECT 1;\nWITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) SELECT count(*) FROM c;"
    r = rs.run_sql(SQLITE, sql, timeout=1)
    assert r.timed_out and r.returncode is None


@needs_bin
def test_cli_json(tmp_path, capsys):
    f = tmp_path / "t.sql"
    f.write_text("SELECT 1;")
    assert rs.main([SQLITE, str(f), "--json"]) == 0
    assert '"per_statement"' in capsys.readouterr().out
