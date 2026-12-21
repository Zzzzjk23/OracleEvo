"""表达式求值。不认识的节点或参数一律抛 Unsupported，不做猜测。"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from sqlglot import exp

from refsem.common import SqlError, Unsupported
from refsem.engine import values as V


@dataclass
class Column:
    table: str | None          # 来源表（别名），小写
    name: str                  # 列名，小写
    affinity: str | None = None
    collation: str | None = None
    hidden: bool = False       # USING/NATURAL 合并掉的右侧列：不参与 * 和无限定名查找
    is_rowid: bool = False
    label: str = ""            # 原始写法，用于输出列名


@dataclass
class Scope:
    """一行数据及其列；parent 用于相关子查询。"""
    columns: list
    row: list
    env: object                        # query.Env
    parent: "Scope | None" = None
    group: list | None = None          # 聚合查询中当前组的全部行
    aliases: dict = field(default_factory=dict)  # 结果列别名 → 表达式

    def with_row(self, row: list) -> "Scope":
        return Scope(self.columns, row, self.env, self.parent, None, self.aliases)

    def find(self, table: str | None, name: str) -> tuple["Scope", int] | None:
        s = self
        while s is not None:
            hits = [i for i, c in enumerate(s.columns)
                    if c.name == name and not c.is_rowid
                    and (c.table == table if table else not c.hidden)]
            if not hits and name in ("rowid", "_rowid_", "oid"):
                hits = [i for i, c in enumerate(s.columns)
                        if c.is_rowid and (table is None or c.table == table)]
            if len(hits) > 1:
                raise SqlError(f"ambiguous column name: {name}")
            if hits:
                return s, hits[0]
            s = s.parent
        return None


class SourceColumn(exp.Column):
    """* 展开出的列：直接按位置取值，避免同名列的歧义。"""
    arg_types = {"this": True, "index": True}


AGGREGATE_CLASSES = (exp.Count, exp.Sum, exp.Avg, exp.GroupConcat)
_AGGREGATE_NAMES = {"total", "string_agg"}


def is_aggregate(node: exp.Expression) -> bool:
    if isinstance(node, AGGREGATE_CLASSES):
        return True
    if isinstance(node, (exp.Min, exp.Max)):
        return not node.expressions
    return isinstance(node, exp.Anonymous) and node.name.lower() in _AGGREGATE_NAMES


def find_aggregates(node) -> list:
    """属于本层查询的聚合调用（不进子查询）。"""
    out: list = []
    stack = [node]
    while stack:
        n = stack.pop()
        if isinstance(n, exp.Window):
            raise Unsupported("window function")
        if isinstance(n, exp.Query):
            continue
        if is_aggregate(n):
            out.append(n)
            continue
        stack.extend(c for c in n.iter_expressions())
    return out


# ---------------------------------------------------------------- 表达式的亲和与排序规则

def affinity(node, scope: Scope) -> str | None:
    if isinstance(node, SourceColumn):
        return scope.columns[node.args["index"]].affinity
    if isinstance(node, (exp.Paren, exp.Collate, exp.Alias)):
        return affinity(node.this, scope)
    if isinstance(node, exp.Column):
        found = _lookup(node, scope)
        if found is None:
            alias = _alias_for(node, scope)
            return affinity(alias, _without_aliases(scope)) if alias is not None else None
        return found[0].columns[found[1]].affinity
    if isinstance(node, exp.Cast):
        return V.affinity_of_type(declared_type(node.to))
    if isinstance(node, exp.Subquery):
        return scope.env.static_columns(node.this, scope)[0].affinity
    return None


def _explicit_collation(node) -> str | None:
    """子树里最靠左的显式 COLLATE。"""
    if isinstance(node, exp.Collate):
        return V.collation_name(node.expression.name)
    if isinstance(node, exp.Query):
        return None
    for child in node.iter_expressions():
        found = _explicit_collation(child)
        if found:
            return found
    return None


def _column_collation(node, scope: Scope) -> str | None:
    while isinstance(node, (exp.Paren, exp.Alias, exp.Cast, exp.Pos)):
        node = node.this
    if isinstance(node, SourceColumn):
        return scope.columns[node.args["index"]].collation or "BINARY"
    if isinstance(node, exp.Column):
        found = _lookup(node, scope)
        if found is None:
            alias = _alias_for(node, scope)
            return _column_collation(alias, _without_aliases(scope)) if alias is not None else None
        return found[0].columns[found[1]].collation or "BINARY"
    return None


def collation_for(scope: Scope, *nodes) -> str:
    """比较用的排序规则：显式 COLLATE 优先（左先），其次列的排序规则（左先）。"""
    for n in nodes:
        found = _explicit_collation(n)
        if found:
            return found
    for n in nodes:
        found = _column_collation(n, scope)
        if found:
            return found
    return "BINARY"


def declared_type(data_type: exp.DataType) -> str:
    """把 sqlglot 归一过的类型还原成能套亲和规则的名字。"""
    kind = data_type.this
    name = kind.value if hasattr(kind, "value") else str(kind)
    if name == "USER-DEFINED":
        return str(data_type.args.get("kind", ""))
    return {"VARBINARY": "BLOB", "BINARY": "BLOB", "DECIMAL": "NUMERIC", "DOUBLE": "REAL",
            "FLOAT": "REAL"}.get(name, name)


# ---------------------------------------------------------------- 列引用

def _lookup(node: exp.Column, scope: Scope):
    db = node.args.get("db")
    if db is not None and db.name.lower() not in ("main", "temp"):
        raise Unsupported(f"schema {db.name}")
    table = node.table.lower() or None
    return scope.find(table, node.name.lower())


def _alias_for(node: exp.Column, scope: Scope):
    if node.table:
        return None
    s = scope
    while s is not None:
        if node.name.lower() in s.aliases:
            return s.aliases[node.name.lower()]
        s = s.parent
    return None


def _without_aliases(scope: Scope) -> Scope:
    parent = _without_aliases(scope.parent) if scope.parent else None
    return Scope(scope.columns, scope.row, scope.env, parent, scope.group, {})


def _column(node: exp.Column, scope: Scope):
    if isinstance(node.this, exp.Star):
        raise Unsupported("* in expression")
    found = _lookup(node, scope)
    if found:
        s, i = found
        return s.row[i]
    alias = _alias_for(node, scope)
    if alias is not None:
        return evaluate(alias, _without_aliases(scope) if scope.group is None else
                        Scope(scope.columns, scope.row, scope.env, scope.parent, scope.group, {}))
    if node.this.quoted and not node.table:  # 找不到的双引号名字按字符串处理
        return node.name
    raise SqlError(f"no such column: {node.sql()}")


# ---------------------------------------------------------------- 比较

def compare_nodes(left, right, scope: Scope, lv=..., rv=...) -> int | None:
    """按 SQLite 规则比较两个表达式：先施加亲和，再用排序规则比。"""
    if isinstance(_unparen(left), exp.Tuple) or isinstance(_unparen(right), exp.Tuple):
        raise Unsupported("row value in this context")
    a = evaluate(left, scope) if lv is ... else lv
    b = evaluate(right, scope) if rv is ... else rv
    aff = V.comparison_affinity(affinity(left, scope), affinity(right, scope))
    return V.compare(V.apply_affinity(a, aff), V.apply_affinity(b, aff), collation_for(scope, left, right))


def _unparen(node):
    while isinstance(node, exp.Paren):
        node = node.this
    return node


_COMPARISONS = {
    exp.EQ: lambda c: c == 0, exp.NEQ: lambda c: c != 0, exp.LT: lambda c: c < 0,
    exp.LTE: lambda c: c <= 0, exp.GT: lambda c: c > 0, exp.GTE: lambda c: c >= 0,
}


def row_values(node) -> list | None:
    node = _unparen(node)
    return list(node.expressions) if isinstance(node, exp.Tuple) else None


def _row_compare(kind, node, scope: Scope):
    """(a, b) <op> (c, d)：逐项比较，遇到 NULL 且结果未定时返回 NULL。"""
    left, right = row_values(node.this), row_values(node.expression)
    if left is None or right is None or len(left) != len(right):
        raise Unsupported("row value against a non-row")
    results = [compare_nodes(a, b, scope) for a, b in zip(left, right)]
    if kind in (exp.EQ, exp.NEQ):
        if any(c is not None and c != 0 for c in results):
            return int(kind is exp.NEQ)
        if any(c is None for c in results):
            return None
        return int(kind is exp.EQ)
    for c in results:
        if c is None:
            return None
        if c != 0:
            return int(_COMPARISONS[kind](c))
    return int(_COMPARISONS[kind](0))


def _is_same(node: exp.Expression, scope: Scope) -> bool:
    """x IS y：NULL 与 NULL 相等。"""
    left, right = node.this, node.expression
    if row_values(left) is not None or row_values(right) is not None:
        raise Unsupported("row value IS")
    a, b = evaluate(left, scope), evaluate(right, scope)
    if a is None or b is None:
        return a is None and b is None
    return compare_nodes(left, right, scope, a, b) == 0


def _in(node: exp.In, scope: Scope):
    left = node.this
    for key in ("unnest", "is_global"):
        if node.args.get(key):
            raise Unsupported(f"IN with {key}")
    if isinstance(_unparen(left), exp.Tuple):
        raise Unsupported("row value IN")
    value = evaluate(left, scope)
    coll = collation_for(scope, left)
    query, table = node.args.get("query"), node.args.get("field")
    if query is not None or table is not None:
        if table is not None:
            result = scope.env.table(table.name, scope)
        else:
            result = scope.env.run(query.this if isinstance(query, exp.Subquery) else query, scope)
        if len(result.columns) != 1:
            raise SqlError("sub-select returns more than one column")
        aff = V.comparison_affinity(affinity(left, scope), result.columns[0].affinity)
        candidates = [r[0] for r in result.rows]
        if _explicit_collation(left) is None and _column_collation(left, scope) is None:
            coll = result.columns[0].collation or "BINARY"
    else:
        aff = affinity(left, scope)
        aff = {"BLOB": None, "INTEGER": "NUMERIC"}.get(aff, aff)
        candidates = [evaluate(e, scope) for e in node.expressions]
    if not candidates:
        return 0
    if value is None:
        return None
    saw_null = False
    for c in candidates:
        if c is None:
            saw_null = True
        elif V.compare(V.apply_affinity(value, aff), V.apply_affinity(c, aff), coll) == 0:
            return 1
    return None if saw_null else 0


def _between(node: exp.Between, scope: Scope):
    if node.args.get("symmetric"):
        raise Unsupported("BETWEEN SYMMETRIC")
    low = compare_nodes(node.this, node.args["low"], scope)
    high = compare_nodes(node.this, node.args["high"], scope)
    a = None if low is None else low >= 0
    b = None if high is None else high <= 0
    return V.boolean(_and(a, b))


def _and(a, b):
    if a is False or b is False:
        return False
    return None if a is None or b is None else True


def _or(a, b):
    if a is True or b is True:
        return True
    return None if a is None or b is None else False


# ---------------------------------------------------------------- LIKE / GLOB

def like_regex(pattern: str, escape: str | None) -> str:
    out, i = [], 0
    while i < len(pattern):
        c = pattern[i]
        if escape is not None and c == escape:
            i += 1
            if i >= len(pattern):
                return r"(?!)"  # 以转义符结尾的模式什么都不匹配
            out.append(re.escape(pattern[i]))
        elif c == "%":
            out.append(".*")
        elif c == "_":
            out.append(".")
        else:
            out.append(re.escape(c))
        i += 1
    return "".join(out)


def glob_regex(pattern: str) -> str:
    out, i = [], 0
    while i < len(pattern):
        c = pattern[i]
        if c == "*":
            out.append(".*")
        elif c == "?":
            out.append(".")
        elif c == "[":
            j = i + 1
            negate = j < len(pattern) and pattern[j] == "^"
            j += negate
            start = j
            if j < len(pattern) and pattern[j] == "]":
                j += 1
            while j < len(pattern) and pattern[j] != "]":
                j += 1
            if j >= len(pattern):
                return r"(?!)"
            body = "".join("\\" + ch if ch in "\\[]^&|~" else ch for ch in pattern[start:j])
            out.append(f"[{'^' if negate else ''}{body}]")
            i = j
        else:
            out.append(re.escape(c))
        i += 1
    return "".join(out)


def _like(node, scope: Scope, escape_node=None):
    value, pattern = evaluate(node.this, scope), evaluate(node.expression, scope)
    escape = None
    if escape_node is not None:
        escape = evaluate(escape_node, scope)
        if escape is None:
            return None
        escape = V.to_text(escape)
        if len(escape) != 1:
            raise SqlError("ESCAPE expression must be a single character")
    if value is None or pattern is None:
        return None
    value, pattern = V.to_text(value), V.to_text(pattern)
    if isinstance(node, exp.Glob):
        matched = re.fullmatch(glob_regex(pattern), value, re.S) is not None
    else:
        if not scope.env.db.case_sensitive_like:
            value, pattern = V.ascii_lower(value), V.ascii_lower(pattern)
            escape = V.ascii_lower(escape) if escape else escape
        matched = re.fullmatch(like_regex(pattern, escape), value, re.S) is not None
    if node.args.get("negate"):
        matched = not matched
    return int(matched)


# ---------------------------------------------------------------- 算术

def _checked(v: int):
    return v if V.INT_MIN <= v <= V.INT_MAX else float(v)


def _real(v: float):
    return None if math.isnan(v) else v


def arithmetic(op: str, a, b):
    if a is None or b is None:
        return None
    x, y = V.to_numeric(a), V.to_numeric(b)
    both_int = isinstance(x, int) and isinstance(y, int)
    if op in "+-*":
        r = x + y if op == "+" else x - y if op == "-" else x * y
        if both_int:
            return _checked(r) if V.INT_MIN <= r <= V.INT_MAX else _real(
                float(x) + float(y) if op == "+" else float(x) - float(y) if op == "-" else float(x) * float(y))
        return _real(r)
    if op == "/":
        if y == 0:
            return None
        if both_int:
            q = abs(x) // abs(y)
            return _checked(q if (x < 0) == (y < 0) else -q)
        return _real(x / y)
    if op == "%":
        i, j = V.to_integer(x), V.to_integer(y)
        if j == 0:
            return None
        r = abs(i) % abs(j)
        r = r if i >= 0 else -r
        return r if both_int else float(r)
    raise Unsupported(f"operator {op}")


def _signed(v: int) -> int:
    v &= (1 << 64) - 1
    return v - (1 << 64) if v >= 1 << 63 else v


def bitwise(op: str, a, b):
    if a is None or b is None:
        return None
    x, y = V.to_integer(V.to_numeric(a)), V.to_integer(V.to_numeric(b))
    if op == "&":
        return x & y
    if op == "|":
        return x | y
    if y < 0:
        op, y = ("<<" if op == ">>" else ">>"), -y
    if op == "<<":
        return 0 if y >= 64 else _signed(x << y)
    return (-1 if x < 0 else 0) if y >= 64 else x >> y


_ARITHMETIC = {exp.Add: "+", exp.Sub: "-", exp.Mul: "*", exp.Div: "/", exp.Mod: "%"}
_BITWISE = {exp.BitwiseAnd: "&", exp.BitwiseOr: "|", exp.BitwiseLeftShift: "<<", exp.BitwiseRightShift: ">>"}


def number_literal(text: str):
    if re.fullmatch(r"\d+", text):
        v = int(text)
        return v if v <= V.INT_MAX else float(v)
    try:
        return float(text)
    except ValueError:
        raise Unsupported(f"numeric literal {text}") from None


# ---------------------------------------------------------------- 入口

def evaluate(node, scope: Scope):
    t = type(node)
    if t is exp.Literal:
        return node.this if node.is_string else number_literal(node.this)
    if t is exp.Null:
        return None
    if t is exp.Boolean:
        return int(bool(node.this))
    if t is exp.Column:
        return _column(node, scope)
    if t is SourceColumn:
        return scope.row[node.args["index"]]
    if t is exp.Identifier:
        return _column(exp.Column(this=node.copy()), scope)
    if t in (exp.Paren, exp.Alias):
        return evaluate(node.this, scope)
    if t is exp.Collate:
        V.collation_name(node.expression.name)
        return evaluate(node.this, scope)
    if t in _COMPARISONS:
        if row_values(node.this) is not None or row_values(node.expression) is not None:
            return _row_compare(t, node, scope)
        c = compare_nodes(node.this, node.expression, scope)
        return None if c is None else int(_COMPARISONS[t](c))
    if t in (exp.Is, exp.NullSafeEQ, exp.NullSafeNEQ):
        right = node.expression
        while isinstance(right, (exp.Collate, exp.Paren)):
            right = right.this
        if isinstance(right, exp.Boolean):
            tv = V.truth(evaluate(node.this, scope))
            same = tv is bool(right.this)
        else:
            same = _is_same(node, scope)
        return int(not same if t is exp.NullSafeNEQ else same)
    if t is exp.Not:
        tv = V.truth(evaluate(node.this, scope))
        return None if tv is None else int(not tv)
    if t is exp.And or t is exp.Or:
        a = V.truth(evaluate(node.this, scope))
        b = V.truth(evaluate(node.expression, scope))
        return V.boolean(_and(a, b) if t is exp.And else _or(a, b))
    if t is exp.In:
        return _in(node, scope)
    if t is exp.Between:
        return _between(node, scope)
    if t in (exp.Like, exp.Glob):
        return _like(node, scope)
    if t is exp.Escape:
        if not isinstance(node.this, exp.Like):
            raise Unsupported("ESCAPE without LIKE")
        return _like(node.this, scope, node.expression)
    if t in _ARITHMETIC:
        return arithmetic(_ARITHMETIC[t], evaluate(node.this, scope), evaluate(node.expression, scope))
    if t in _BITWISE:
        return bitwise(_BITWISE[t], evaluate(node.this, scope), evaluate(node.expression, scope))
    if t is exp.BitwiseNot:
        v = evaluate(node.this, scope)
        return None if v is None else ~V.to_integer(V.to_numeric(v))
    if t is exp.Neg:
        inner = node.this
        if isinstance(inner, exp.Literal) and not inner.is_string and inner.this == str(-V.INT_MIN):
            return V.INT_MIN
        v = evaluate(inner, scope)
        if v is None:
            return None
        n = V.to_numeric(v)
        return _checked(-n) if isinstance(n, int) else -n
    if t.__name__ == "Pos":
        return evaluate(node.this, scope)
    if t is exp.DPipe:
        a, b = evaluate(node.this, scope), evaluate(node.expression, scope)
        return None if a is None or b is None else V.to_text(a) + V.to_text(b)
    if t is exp.Case:
        return _case(node, scope)
    if t is exp.Cast:
        return V.cast(evaluate(node.this, scope), V.affinity_of_type(declared_type(node.to)))
    if t is exp.Exists:
        return int(bool(scope.env.run(node.this, scope).rows))
    if t is exp.Subquery:
        result = scope.env.run(node.this, scope)
        if len(result.columns) != 1:
            raise SqlError("sub-select returns more than one column")
        return result.rows[0][0] if result.rows else None
    if t is exp.HexString:
        text = node.this
        try:
            return bytes.fromhex(text)
        except ValueError:
            raise SqlError("malformed blob literal") from None
    from refsem.engine import functions

    return functions.call(node, scope)


def _case(node: exp.Case, scope: Scope):
    base = node.this
    base_value = evaluate(base, scope) if base is not None else None
    for branch in node.args.get("ifs", []):
        if base is None:
            hit = V.truth(evaluate(branch.this, scope)) is True
        else:
            hit = compare_nodes(base, branch.this, scope, base_value) == 0
        if hit:
            return evaluate(branch.args["true"], scope)
    default = node.args.get("default")
    return evaluate(default, scope) if default is not None else None
