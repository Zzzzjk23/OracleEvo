"""T4：SQL 特征普查。查询结构用 sqlglot 的语法树判断，解析失败的语句用正则兜底。"""
from __future__ import annotations

import argparse
import logging
import re
import sys
from pathlib import Path

import sqlglot
from sqlglot import exp

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from tools import run_sql  # noqa: E402

logging.getLogger("sqlglot").setLevel(logging.ERROR)

# 建表、索引、视图等写法：直接在去掉字符串和注释的文本上匹配。
_ALWAYS = {
    "without_rowid": r"\bWITHOUT\s+ROWID\b",
    "generated_column": r"\bGENERATED\s+ALWAYS\b|\)\s*(STORED|VIRTUAL)\b|\bAS\s*\([^()]*(\([^()]*\)[^()]*)*\)\s*(STORED|VIRTUAL)\b",
    "view": r"\bCREATE\s+(TEMP\s+|TEMPORARY\s+)?VIEW\b",
    "index": r"\bCREATE\s+(UNIQUE\s+)?INDEX\b",
    "partial_index": r"\bCREATE\s+(UNIQUE\s+)?INDEX\b[^;]*\bWHERE\b",
    "expression_index": r"\bCREATE\s+(UNIQUE\s+)?INDEX\b[^;(]*\([^;]*?(\w\s*\(|[-+*/|]|\bIS\b|\bCASE\b)[^;]*\)",
    "virtual_table": r"\bCREATE\s+VIRTUAL\s+TABLE\b",
    "trigger": r"\bCREATE\s+(TEMP\s+|TEMPORARY\s+)?TRIGGER\b",
    "foreign_key": r"\bREFERENCES\b",
    "strict_table": r"\)\s*STRICT\b",
    "collate_nocase": r"\bCOLLATE\s+NOCASE\b",
    "collate_rtrim": r"\bCOLLATE\s+RTRIM\b",
    "collate": r"\bCOLLATE\b",
    "analyze": r"\bANALYZE\b",
    "pragma": r"\bPRAGMA\b",
    "upsert": r"\bON\s+CONFLICT\b[^;]*\bDO\s+(UPDATE|NOTHING)\b",
    "returning": r"\bRETURNING\b",
    "alter_table": r"\bALTER\s+TABLE\b",
    "dml_update": r"\bUPDATE\b[^;]*\bSET\b",
    "dml_delete": r"\bDELETE\s+FROM\b",
}
# 只在语法树解析不出来时使用。
_FALLBACK = {
    "join_left": r"\bLEFT\s+(OUTER\s+)?JOIN\b",
    "join_right": r"\bRIGHT\s+(OUTER\s+)?JOIN\b",
    "join_full": r"\bFULL\s+(OUTER\s+)?JOIN\b",
    "join_cross": r"\bCROSS\s+JOIN\b",
    "join_natural": r"\bNATURAL\b",
    "join": r"\bJOIN\b",
    "subquery": r"\(\s*SELECT\b",
    "exists": r"\bEXISTS\s*\(",
    "group_by": r"\bGROUP\s+BY\b",
    "having": r"\bHAVING\b",
    "distinct": r"\bDISTINCT\b",
    "order_by": r"\bORDER\s+BY\b",
    "limit": r"\bLIMIT\b",
    "compound": r"\b(UNION|INTERSECT|EXCEPT)\b",
    "cte": r"\bWITH\b[^;]*\bAS\s*\(",
    "window": r"\bOVER\s*[\(\w]",
    "cast": r"\bCAST\s*\(",
    "like": r"\bLIKE\b",
    "glob": r"\bGLOB\b",
    "case": r"\bCASE\b",
    "in": r"\bIN\s*\(",
    "between": r"\bBETWEEN\b",
    "aggregate": r"\b(count|sum|total|avg|min|max|group_concat|string_agg)\s*\(",
}
_AGGREGATES = {"count", "sum", "total", "avg", "min", "max", "group_concat", "string_agg"}
# SQLite 内置函数（含 JSON、日期、数学、窗口函数和常用扩展）。表名、列名后面跟括号不算函数。
_BUILTINS = frozenset("""
abs changes char coalesce concat concat_ws format glob hex ifnull iif if instr last_insert_rowid length like
likelihood likely load_extension lower ltrim max min nullif octet_length printf quote random randomblob
replace round rtrim sign soundex sqlite_compileoption_get sqlite_compileoption_used sqlite_offset
sqlite_source_id sqlite_version substr substring total_changes trim typeof unhex unicode unistr unistr_quote
unlikely upper zeroblob
avg count group_concat string_agg sum total median percentile percentile_cont percentile_disc
row_number rank dense_rank percent_rank cume_dist ntile lag lead first_value last_value nth_value
date time datetime julianday unixepoch strftime timediff
acos acosh asin asinh atan atan2 atanh ceil ceiling cos cosh degrees exp floor ln log log10 log2 mod pi pow
power radians sin sinh sqrt tan tanh trunc
json jsonb json_array jsonb_array json_array_length json_error_position json_extract jsonb_extract
json_insert jsonb_insert json_object jsonb_object json_patch jsonb_patch json_pretty json_remove
jsonb_remove json_replace jsonb_replace json_set jsonb_set json_type json_valid json_quote
json_group_array jsonb_group_array json_group_object jsonb_group_object json_each json_tree
regexp generate_series highlight snippet bm25 matchinfo offsets
geopoly_area geopoly_bbox geopoly_blob geopoly_contains_point geopoly_group_bbox geopoly_json
geopoly_overlap geopoly_regular geopoly_svg geopoly_within geopoly_xform geopoly_ccw
""".split())


def mask(sql: str) -> str:
    """去掉字符串和注释，保留引号标识符。"""
    return re.sub(r"'(?:[^']|'')*'|--[^\n]*|/\*.*?\*/",
                  lambda m: "''" if m.group(0).startswith("'") else " ", sql, flags=re.S)


def builtin_functions(masked: str) -> set[str]:
    """用到的内置函数名（名字紧跟左括号且在内置函数表里）。"""
    names = {m.group(1).lower() for m in re.finditer(r"\b([A-Za-z_]\w*)\s*\(", masked)}
    return names & _BUILTINS


def _tree_features(tree: exp.Expression) -> set[str]:
    found: set[str] = set()
    for node in tree.walk():
        if isinstance(node, exp.Join):
            side, kind = (node.side or "").lower(), (node.kind or "").lower()
            found.add("join")
            if side in ("left", "right", "full"):
                found.add(f"join_{side}")
            if kind == "cross":
                found.add("join_cross")
            if (node.method or "").lower() == "natural":
                found.add("join_natural")
        elif isinstance(node, exp.Select) and node.parent is not None and node.find_ancestor(exp.Select):
            found.add("subquery")
        if isinstance(node, exp.Exists):
            found.add("exists")
        elif isinstance(node, exp.Group):
            found.add("group_by")
        elif isinstance(node, exp.Having):
            found.add("having")
        elif isinstance(node, exp.Distinct):
            found.add("distinct")
        elif isinstance(node, exp.Order):
            found.add("order_by")
        elif isinstance(node, exp.Limit):
            found.add("limit")
        elif isinstance(node, (exp.Union, exp.Intersect, exp.Except)):
            found.add("compound")
        elif isinstance(node, exp.CTE):
            found.add("cte")
        elif isinstance(node, exp.Window):
            found.add("window")
        elif isinstance(node, exp.Cast):
            found.add("cast")
        elif isinstance(node, exp.Like):
            found.add("like")
        elif isinstance(node, exp.Case):
            found.add("case")
        elif isinstance(node, exp.In):
            found.add("in")
        elif isinstance(node, exp.Between):
            found.add("between")
        if isinstance(node, exp.AggFunc):
            found.add("aggregate")
    return found


def statement_features(stmt: str) -> tuple[set[str], bool]:
    """返回 (特征, 是否解析成功)。"""
    masked = mask(stmt)
    found = {name for name, p in _ALWAYS.items() if re.search(p, masked, re.I)}
    functions = builtin_functions(masked)
    found |= {f"fn:{n}" for n in functions}
    if re.search(r"\(\s*[^()]+,[^()]+\)\s*(=|<>|!=|<=|>=|<|>|\bIS\b|\bIN\b|\bBETWEEN\b)\s*\(", masked, re.I):
        found.add("row_value")
    if re.search(r"\bGLOB\b", masked, re.I):
        found.add("glob")
    try:
        tree = sqlglot.parse_one(stmt, read="sqlite")
        parsed = tree is not None and not isinstance(tree, exp.Command)
    except Exception:  # noqa: BLE001  sqlglot 对不认识的语法抛多种异常
        parsed = False
    if parsed:
        found |= _tree_features(tree)
    else:
        found |= {name for name, p in _FALLBACK.items() if re.search(p, masked, re.I)}
    if functions & _AGGREGATES - {"min", "max"}:
        found.add("aggregate")
    return found, parsed


def case_features(statements: list[str]) -> tuple[list[str], int]:
    """整个用例的特征（排序后）和解析失败的语句数。"""
    found: set[str] = set()
    failed = 0
    for s in statements:
        if s.startswith("."):
            continue
        f, parsed = statement_features(s)
        found |= f
        failed += not parsed
    return sorted(found), failed


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("file", type=Path, help="SQL 文件")
    a = ap.parse_args(argv)
    found, failed = case_features(run_sql.split_statements(a.file.read_text(encoding="utf-8")))
    print("\n".join(found))
    print(f"({failed} statements not parsed)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
