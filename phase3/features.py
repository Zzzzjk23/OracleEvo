"""阶段 3.2A 场景特征。只看改写前的查询槽位和参考建库元数据。

不执行 SQLite，不调用模型。同输入同输出。
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import re
import sys

import sqlglot
from sqlglot import exp

FEATURE_VERSION = "3.2A-1"

_OUTER_SIDES = {"LEFT", "RIGHT", "FULL"}
_NULL_FUNCS = {"ISNULL", "NOTNULL"}
_QUOTED = re.compile(
    r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|`(?:``|[^`])*`|\[[^\]]*\]|--[^\n]*|/\*.*?\*/",
    re.S,
)
_COLLATE_WORD = re.compile(r"\bcollate\b", re.I)


def query_features(source, cols, from_, p) -> dict:
    """从改写前的 Query 槽位提取场景特征。解析失败时依赖语法树的字段为 unknown。"""
    sql = f"SELECT {cols} FROM {from_}"
    if p is not None:
        sql += f" WHERE {p}"
    try:
        tree = sqlglot.parse_one(sql, read="sqlite")
    except sqlglot.errors.SqlglotError:
        tree = None
    if tree is None:
        pred = "none" if p is None else "unknown"
        return {
            "parse_ok": False,
            "from_struct": "unknown",
            "pred": pred,
            "g": f"unknown|{pred}",
            "source": source,
            "projection": "unknown",
            "null_check": False,
            "collate": False,
            "cast": False,
            "in": False,
            "between": False,
            "like": False,
            "subquery": False,
            "n_tables": "unknown",
            "ast_bin": "unknown",
        }
    from_struct = _from_struct(tree)
    pred = _pred(p, tree)
    return {
        "parse_ok": True,
        "from_struct": from_struct,
        "pred": pred,
        "g": f"{from_struct}|{pred}",
        "source": source,
        "projection": _projection(tree),
        "null_check": _null_check(tree),
        "collate": tree.find(exp.Collate) is not None,
        "cast": tree.find(exp.Cast) is not None,
        "in": tree.find(exp.In) is not None,
        "between": tree.find(exp.Between) is not None,
        "like": tree.find(exp.Like) is not None,
        "subquery": _has_subquery(tree),
        "n_tables": _n_tables(tree),
        "ast_bin": _ast_bin(tree),
    }


def db_features(master_rows) -> dict:
    """参考构建 sqlite_master（及同格式的 temp master）行上的库特征。

    每行是 (type, name, tbl_name, sql)，或带这些键的映射。master_rows 为 None 时各字段为 missing。
    """
    if master_rows is None:
        return {
            "db_tables": "missing",
            "db_index": "missing",
            "db_view": "missing",
            "db_collation": "missing",
        }
    tables = indexes = views = 0
    collation = False
    for row in master_rows:
        kind, name, _tbl, sql = _master_fields(row)
        internal = str(name or "").startswith("sqlite_")
        if kind == "table" and not internal:
            tables += 1
        elif kind == "index" and not internal and str(sql or "").strip():
            indexes += 1
        elif kind == "view" and not internal:
            views += 1
        if not collation and _explicit_collate(sql):
            collation = True
    return {
        "db_tables": "2+" if tables >= 2 else str(tables),
        "db_index": indexes > 0,
        "db_view": views > 0,
        "db_collation": collation,
    }


def _master_fields(row):
    if isinstance(row, dict):
        return row.get("type"), row.get("name"), row.get("tbl_name"), row.get("sql")
    return row[0], row[1], row[2], row[3]


def _from_struct(tree: exp.Expression) -> str:
    """只看最外层 SELECT 的 FROM / JOIN。WHERE 里的子查询不参与。"""
    select = tree if isinstance(tree, exp.Select) else None
    if select is None:
        return "unknown"
    joins = select.args.get("joins") or []
    if any(j.side in _OUTER_SIDES for j in joins):
        return "outer_join"
    if joins:
        return "multi_join"
    frm = select.args.get("from_")
    if frm is None or frm.this is None:
        return "unknown"
    if isinstance(frm.this, exp.Subquery):
        return "from_subquery"
    if isinstance(frm.this, exp.Table):
        return "single"
    return "unknown"


def _pred(p, tree: exp.Expression) -> str:
    """无 p 为 none。WHERE 表达式树里的 AND/OR 为 compound；BETWEEN 的 AND 不是 And 节点。"""
    if p is None:
        return "none"
    wheres = [n for n in tree.walk() if isinstance(n, exp.Where)]
    if not wheres:
        return "unknown"
    for where in wheres:
        if where.find(exp.And) is not None or where.find(exp.Or) is not None:
            return "compound"
    return "simple"


def _projection(tree: exp.Expression) -> str:
    if not isinstance(tree, exp.Select) or not tree.expressions:
        return "unknown"
    kinds = [_proj_item(e) for e in tree.expressions]
    if all(k == "star" for k in kinds):
        return "star"
    if all(k == "column" for k in kinds):
        return "column"
    return "expression"


def _proj_item(node: exp.Expression) -> str:
    while isinstance(node, (exp.Alias, exp.Paren)):
        node = node.this
    if isinstance(node, exp.Star):
        return "star"
    if isinstance(node, exp.Column) and isinstance(node.this, exp.Star):
        return "star"
    if isinstance(node, exp.Column) and isinstance(node.this, exp.Identifier):
        return "column"
    return "expression"


def _null_check(tree: exp.Expression) -> bool:
    for node in tree.walk():
        if isinstance(node, exp.Is) and isinstance(node.args.get("expression"), exp.Null):
            return True
        if isinstance(node, exp.Anonymous) and str(node.this).upper() in _NULL_FUNCS:
            return True
    return False


def _has_subquery(tree: exp.Expression) -> bool:
    """标量子查询和 IN 子查询是 Subquery；EXISTS 直接包一层 Select，没有 Subquery 节点。"""
    for node in tree.walk():
        if node is tree:
            continue
        if isinstance(node, (exp.Subquery, exp.Exists, exp.Select)):
            return True
    return False


def _n_tables(tree: exp.Expression):
    """FROM/JOIN 的每个表、视图或子查询算 1。子查询内部的 FROM 继续计入；ON/WHERE 里的标量子查询不算。"""
    if not isinstance(tree, exp.Select):
        return "unknown"
    return _relation_count(tree)


def _relation_count(select: exp.Select) -> int:
    sources = []
    frm = select.args.get("from_")
    if frm is not None and frm.this is not None:
        sources.append(frm.this)
    for join in select.args.get("joins") or []:
        if join.this is not None:
            sources.append(join.this)
    total = 0
    for src in sources:
        total += 1
        if isinstance(src, exp.Subquery):
            total += _nested_relations(src.this)
    return total


def _nested_relations(body) -> int:
    if isinstance(body, exp.Select):
        return _relation_count(body)
    if isinstance(body, exp.Union):
        return _nested_relations(body.this) + _nested_relations(body.expression)
    return 0


def _ast_bin(tree: exp.Expression) -> str:
    n = sum(1 for _ in tree.walk())
    if n <= 15:
        return "1-15"
    if n <= 40:
        return "16-40"
    return "41+"


def _explicit_collate(sql) -> bool:
    if not isinstance(sql, str) or not sql.strip():
        return False
    tree = _parse_schema(sql)
    if tree is not None and any(isinstance(n, (exp.Collate, exp.CollateColumnConstraint)) for n in tree.walk()):
        return True
    # 解析成 Command（例如部分 TRIGGER）时 COLLATE 还在原文里；字面量里的 COLLATE 不算。
    if tree is not None and not any(isinstance(n, exp.Command) for n in tree.walk()):
        return False
    return _COLLATE_WORD.search(_QUOTED.sub(" ", sql)) is not None


def _parse_schema(sql: str):
    with contextlib.redirect_stderr(io.StringIO()):
        try:
            return sqlglot.parse_one(sql, read="sqlite", error_level=sqlglot.ErrorLevel.IGNORE)
        except sqlglot.errors.SqlglotError:
            return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="提取实验 3.2A 的场景特征（改写前的查询槽位；不执行 SQL）。",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    demo = sub.add_parser("demo", help="打印一条查询的特征 JSON")
    demo.add_argument("cols", help="投影槽位 cols")
    demo.add_argument("from_", help="FROM 槽位")
    demo.add_argument("p", nargs="?", default=None, help="谓词槽位 p；省略表示没有 WHERE")
    args = parser.parse_args(argv)
    features = query_features("original", args.cols, args.from_, args.p)
    json.dump(features, sys.stdout, ensure_ascii=False, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
