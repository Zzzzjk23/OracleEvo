"""候选求值器。

每个求值器接收语句列表和「修复版报错的语句下标」，返回逐条语句的结果；不支持时抛
Unsupported。修复版在某条语句上报错时，求值器在该语句上报错是允许的，继续往下执行；
修复版没报错而求值器报错，算不支持。
"""
from __future__ import annotations

import datetime
import decimal
import math
import re
import subprocess
from functools import lru_cache

import sqlglot
from sqlglot import exp

from refsem.common import SqlError, StatementResult, Unsupported, cell, parse_cli_rows
from tools import run_sql

OPTIMIZATIONS_OFF = ".testctrl optimizations 0xffffffff"


def skip_trivia(stmt: str) -> str:
    return run_sql._skip_trivia(stmt)


def is_create_index(stmt: str) -> bool:
    return bool(re.match(r"CREATE\s+(UNIQUE\s+)?INDEX\b", skip_trivia(stmt), re.I))


# ---------------------------------------------------------------- R0

@lru_cache(maxsize=None)
def _unsafe_args(binary: str) -> tuple[str, ...]:
    """新版 CLI 要加 --unsafe-testing 才允许 .testctrl。"""
    p = subprocess.run([binary, "--unsafe-testing", ":memory:", "select 1"], capture_output=True)
    return ("--unsafe-testing",) if p.returncode == 0 else ()


def run_r0(binary: str, statements: list[str]) -> list[StatementResult]:
    """关闭全部可关的优化、去掉建索引语句后用给定的 CLI 执行。"""
    kept = ["" if is_create_index(s) else s for s in statements]
    r = run_sql.run_sql(binary, [OPTIMIZATIONS_OFF] + kept, extra_args=_unsafe_args(binary))
    if r.timed_out or (r.returncode is not None and r.returncode < 0):
        raise Unsupported("CLI crashed or timed out")
    if "testctrl" in r.stderr.lower():
        raise Unsupported(f".testctrl failed: {r.stderr.strip()[:200]}")
    out = []
    for stmt, text, error in zip(statements, r.per_statement[1:], r.errors[1:]):
        if error:
            out.append(StatementResult([], error))
            continue
        # EXPLAIN 的输出是表格文本，不是结果行，也不会是被比较的查询
        rows = [] if skip_trivia(stmt).upper().startswith("EXPLAIN") else parse_cli_rows(text)
        if rows is None:
            raise Unsupported(f"cannot parse CLI output of: {stmt[:100]}")
        out.append(StatementResult(rows))
    return out


# ---------------------------------------------------------------- R1

class SqlglotExecutor:
    """sqlglot 自带的 Python 执行器。它只会执行查询，建表和插常量在这里维护。"""

    def __init__(self):
        self.tables: dict[str, tuple[list[str], list[tuple]]] = {}
        self.views: dict[str, tuple[list[str], exp.Expression]] = {}

    def execute(self, stmt: str) -> list:
        if is_create_index(stmt):
            return []
        tree = sqlglot.parse_one(stmt, read="sqlite")
        if isinstance(tree, exp.Create):
            return self._create(tree)
        if isinstance(tree, exp.Insert):
            return self._insert(tree)
        if isinstance(tree, exp.Drop):
            for t in tree.find_all(exp.Table):
                self.tables.pop(t.name.lower(), None)
                self.views.pop(t.name.lower(), None)
            return []
        if isinstance(tree, (exp.Select, exp.SetOperation)):
            return [tuple(cell(v) for v in row) for row in self._query(tree).rows]
        raise Unsupported(f"statement type {type(tree).__name__}")

    def _create(self, tree: exp.Create) -> list:
        kind = str(tree.args.get("kind", "")).upper()
        target = tree.this
        if kind == "TABLE" and isinstance(target, exp.Schema) and not tree.expression:
            columns = []
            for c in target.expressions:
                if isinstance(c, exp.ColumnDef):
                    if any(not isinstance(k.kind, (exp.NotNullColumnConstraint, exp.CollateColumnConstraint))
                           for k in c.constraints):
                        raise Unsupported("column constraint")
                    columns.append(c.name.lower())
                elif isinstance(c, exp.Identifier):
                    columns.append(c.name.lower())
                else:
                    raise Unsupported(f"table constraint {type(c).__name__}")
            self.tables[target.this.name.lower()] = (columns, [])
            return []
        if kind == "VIEW":
            if isinstance(target, exp.Schema):
                names, name = [c.name.lower() for c in target.expressions], target.this.name.lower()
            else:
                names, name = [], target.name.lower()
            self.views[name] = (names, tree.expression)
            return []
        raise Unsupported(f"CREATE {kind}")

    def _insert(self, tree: exp.Insert) -> list:
        if tree.args.get("alternative") or tree.args.get("conflict"):
            raise Unsupported("INSERT OR / upsert")
        target = tree.this
        if isinstance(target, exp.Schema):
            name, cols = target.this.name.lower(), [c.name.lower() for c in target.expressions]
        else:
            name, cols = target.name.lower(), None
        if name not in self.tables:
            raise Unsupported(f"unknown table {name}")
        columns, rows = self.tables[name]
        cols = cols or columns
        if not isinstance(tree.expression, exp.Values):
            raise Unsupported("INSERT without VALUES")
        for tup in tree.expression.expressions:
            values = dict(zip(cols, (_literal(e) for e in tup.expressions)))
            rows.append(tuple(values.get(c) for c in columns))
        return []

    def _query(self, tree: exp.Expression):
        from sqlglot.executor import execute

        tables = {n: [dict(zip(c, r)) for r in rows] for n, (c, rows) in self.tables.items()}
        schema = {n: {c: _column_type(rows, i) for i, c in enumerate(cols)}
                  for n, (cols, rows) in self.tables.items()}
        used = {t.name.lower() for t in tree.find_all(exp.Table)}
        for name in used & set(self.views):
            names, select = self.views[name]
            result = self._query(select.copy())
            cols = names or [c.lower() for c in result.columns]
            tables[name] = [dict(zip(cols, r)) for r in result.rows]
            schema[name] = {c: _column_type(result.rows, i) for i, c in enumerate(cols)}
        return execute(tree.copy(), schema=schema, tables=tables, dialect="sqlite")


def _literal(e: exp.Expression):
    if isinstance(e, exp.Null):
        return None
    if isinstance(e, exp.Boolean):
        return int(e.this)
    if isinstance(e, exp.Neg):
        v = _literal(e.this)
        if isinstance(v, (int, float)):
            return -v
    if isinstance(e, exp.Literal):
        if e.is_string:
            return e.this
        try:
            return int(e.this)
        except ValueError:
            return float(e.this)
    raise Unsupported(f"non-literal value in INSERT: {type(e).__name__}")


def _column_type(rows: list, i: int) -> str:
    kinds = {type(r[i]) for r in rows if r[i] is not None}
    if kinds and kinds <= {int}:
        return "bigint"
    if kinds and kinds <= {int, float}:
        return "double"
    return "text"


# ---------------------------------------------------------------- R3

class DuckDB:
    """把语句用 sqlglot 转成 DuckDB 方言后执行。"""

    def __init__(self):
        import duckdb

        self.con = duckdb.connect(":memory:")

    def execute(self, stmt: str) -> list:
        if is_create_index(stmt):
            return []
        tree = sqlglot.parse_one(stmt, read="sqlite")
        if isinstance(tree, exp.Command):
            raise Unsupported(f"sqlglot cannot parse: {stmt[:60]}")
        sql = tree.sql(dialect="duckdb")
        cursor = self.con.execute(sql)
        if not isinstance(tree, (exp.Select, exp.SetOperation, exp.Values)):
            return []
        return [tuple(_duck_cell(v) for v in row) for row in cursor.fetchall()]


def _duck_cell(v):
    if isinstance(v, decimal.Decimal):
        v = int(v) if v.as_tuple().exponent >= 0 else float(v)
    elif isinstance(v, (datetime.date, datetime.time)):
        v = str(v)
    elif isinstance(v, float) and math.isnan(v):
        v = None
    return cell(v)


# ---------------------------------------------------------------- 进程内求值器的统一入口

def run_in_process(engine, statements: list[str], fixed_errors: set[int]) -> list[StatementResult]:
    out = []
    for i, stmt in enumerate(statements):
        try:
            out.append(StatementResult(engine.execute(stmt)))
        except Unsupported as e:
            raise Unsupported(f"statement {i + 1}: {e}") from None
        except RecursionError:
            raise Unsupported(f"statement {i + 1}: recursion limit") from None
        except Exception as e:  # SqlError 或第三方库的任何异常
            if i not in fixed_errors:
                kind = "error" if isinstance(e, SqlError) else type(e).__name__
                raise Unsupported(f"statement {i + 1}: {kind}: {str(e).strip()[:200]}") from None
            out.append(StatementResult([], str(e)[:200]))
    return out
