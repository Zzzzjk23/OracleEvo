"""内置标量函数和聚合函数。依据 https://www.sqlite.org/lang_corefunc.html 和 lang_aggfunc.html。"""
from __future__ import annotations

import math

from sqlglot import exp

from refsem.common import SqlError, Unsupported
from refsem.engine import expressions as E
from refsem.engine import values as V


def _only(node, *allowed) -> None:
    """节点上出现没处理的参数时拒绝。"""
    for key, value in node.args.items():
        if key not in allowed and value not in (None, False, []):
            raise Unsupported(f"{type(node).__name__} with {key}")


def _text(v):
    return None if v is None else V.to_text(v)


def _length(v):
    if v is None:
        return None
    if isinstance(v, bytes):
        return len(v)
    return len(V.to_text(v).split("\x00")[0])


def _typeof(v):
    return {type(None): "null", int: "integer", float: "real", str: "text", bytes: "blob"}[type(v)]


def quote(v) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if math.isinf(v):
            return "9.0e+999" if v > 0 else "-9.0e+999"
        s = V.real_to_text(v)
        if float(s) != v:
            raise Unsupported("quote() of a real needing more than 15 digits")
        return s
    if isinstance(v, bytes):
        return "X'" + v.hex().upper() + "'"
    return "'" + v.split("\x00")[0].replace("'", "''") + "'"


def substr(v, start, length=...):
    if v is None or start is None or length is None:
        return None
    data = v if isinstance(v, bytes) else V.to_text(v)
    p1, n = V.to_integer(start), len(data)
    p2 = 10 ** 9 if length is ... else V.to_integer(length)
    negative = p2 < 0
    p2 = abs(p2)
    if p1 < 0:
        p1 += n
        if p1 < 0:
            p2 = max(p2 + p1, 0)
            p1 = 0
    elif p1 > 0:
        p1 -= 1
    elif p2 > 0:
        p2 -= 1
    if negative:
        p1 -= p2
        if p1 < 0:
            p2 += p1
            p1 = 0
    return data[p1:p1 + max(p2, 0)]


def instr(haystack, needle):
    if haystack is None or needle is None:
        return None
    if isinstance(haystack, bytes) and isinstance(needle, bytes):
        return haystack.find(needle) + 1
    return V.to_text(haystack).find(V.to_text(needle)) + 1


def round_(v, digits=0):
    if v is None or digits is None:
        return None
    x = float(V.to_numeric(v))
    d = max(0, min(30, V.to_integer(digits)))
    if abs(x) >= 2 ** 52 or math.isinf(x):
        return x
    if d == 0:
        return float(math.floor(abs(x) + 0.5)) * (1 if x >= 0 else -1)
    return float("%.*f" % (d, x))


def _extreme(args: list, scope, pick_max: bool):
    """多参数的 min()/max()。"""
    values = [E.evaluate(a, scope) for a in args]
    if any(v is None for v in values):
        return None
    coll = E.collation_for(scope, *args)
    return (max if pick_max else min)(values, key=lambda v: V.sort_key(v, coll))


def _trim(node: exp.Trim, scope):
    _only(node, "this", "expression", "position")
    value = _text(E.evaluate(node.this, scope))
    chars = " "
    if node.expression is not None:
        chars = _text(E.evaluate(node.expression, scope))
    if value is None or chars is None:
        return None
    side = str(node.args.get("position") or "").upper()
    if side == "LEADING":
        return value.lstrip(chars)
    if side == "TRAILING":
        return value.rstrip(chars)
    return value.strip(chars)


def _abs(v):
    if v is None:
        return None
    if isinstance(v, int):
        if v == V.INT_MIN:
            raise SqlError("integer overflow")
        return abs(v)
    return abs(float(V.to_numeric(v)))


def _hex(v):
    if v is None:
        return ""
    return (v if isinstance(v, bytes) else V.to_text(v).encode("utf-8")).hex().upper()


def _sign(v):
    if v is None:
        return None
    if not isinstance(v, (int, float)):
        v = V.well_formed_number(v) if isinstance(v, str) else None
        if v is None:
            return None
    return (v > 0) - (v < 0)


def _unicode(v):
    s = _text(v)
    return ord(s[0]) if s else None


def _zeroblob(n):
    size = 0 if n is None else V.to_integer(n)
    if size > 1_000_000:
        raise Unsupported("very large zeroblob")
    return bytes(max(size, 0))


def _replace(a, b, c):
    if a is None or b is None:
        return None
    a, b = V.to_text(a), V.to_text(b)
    if not b:
        return a
    return None if c is None else a.replace(b, V.to_text(c))


# 名字 → (最少参数, 最多参数, 实现)，参数已经求值
_NAMED = {
    "quote": (1, 1, quote),
    "total": None,
    "zeroblob": (1, 1, _zeroblob),
    "likely": (1, 1, lambda v: v),
    "unlikely": (1, 1, lambda v: v),
    "likelihood": (2, 2, lambda v, p: v),
    "instr": (2, 2, instr),
    "substr": (2, 3, substr),
    "typeof": (1, 1, _typeof),
    "length": (1, 1, _length),
    "unicode": (1, 1, _unicode),
    "sign": (1, 1, _sign),
    "hex": (1, 1, _hex),
}


def call(node, scope):
    if E.is_aggregate(node) or isinstance(node, exp.Filter):
        return aggregate(node, scope)
    t = type(node)
    ev = lambda n: E.evaluate(n, scope)
    if t is exp.Anonymous:
        name = node.name.lower()
        spec = _NAMED.get(name)
        if not spec:
            raise Unsupported(f"function {name}()")
        low, high, impl = spec
        if not low <= len(node.expressions) <= high:
            raise SqlError(f"wrong number of arguments to function {name}()")
        return impl(*[ev(a) for a in node.expressions])
    if t is exp.Coalesce:
        _only(node, "this", "expressions", "is_nvl", "is_null")
        for a in [node.this, *node.expressions]:
            v = ev(a)
            if v is not None:
                return v
        return None
    if t is exp.Least or t is exp.Greatest:
        return _extreme([node.this, *node.expressions], scope, t is exp.Greatest)
    if t is exp.If:
        _only(node, "this", "true", "false")
        if V.truth(ev(node.this)) is True:
            return ev(node.args["true"])
        other = node.args.get("false")
        return ev(other) if other is not None else None
    if t is exp.Nullif:
        a, b = ev(node.this), ev(node.expression)
        if a is not None and b is not None and V.compare(a, b, E.collation_for(scope, node.this, node.expression)) == 0:
            return None
        return a
    if t is exp.Length:
        _only(node, "this", "binary", "encoding", "null_terminated")
        return _length(ev(node.this))
    if t is exp.Typeof:
        return _typeof(ev(node.this))
    if t is exp.Abs:
        return _abs(ev(node.this))
    if t is exp.Upper or t is exp.Lower:
        s = _text(ev(node.this))
        if s is None:
            return None
        if t is exp.Lower:
            return V.ascii_lower(s)
        return "".join(c.upper() if "a" <= c <= "z" else c for c in s)
    if t is exp.Substring:
        _only(node, "this", "start", "length")
        start, length = node.args.get("start"), node.args.get("length")
        if start is None:
            raise Unsupported("substr without start")
        return substr(ev(node.this), ev(start), ev(length) if length is not None else ...)
    if t is exp.StrPosition:
        _only(node, "this", "substr")
        return instr(ev(node.this), ev(node.args["substr"]))
    if t is exp.Round:
        _only(node, "this", "decimals", "negative_decimals_are_zero")
        digits = node.args.get("decimals")
        return round_(ev(node.this), ev(digits) if digits is not None else 0)
    if t is exp.Trim:
        return _trim(node, scope)
    if t is exp.Hex:
        return _hex(ev(node.this))
    if t is exp.Replace:
        return _replace(ev(node.this), ev(node.expression), ev(node.args.get("replacement")))
    if t is exp.Unicode:
        return _unicode(ev(node.this))
    if t is exp.Sign:
        return _sign(ev(node.this))
    if t is exp.Chr:
        out = []
        for a in node.expressions:
            code = V.to_integer(ev(a) or 0)
            out.append(chr(code) if 0 < code <= 0x10FFFF and not 0xD800 <= code <= 0xDFFF else "�")
        return "".join(out)
    raise Unsupported(f"expression {t.__name__}")


# ---------------------------------------------------------------- 聚合

def aggregate_argument(node):
    """返回 (参数表达式, 是否 DISTINCT)；count(*) 的参数是 None。"""
    arg = node.expressions[0] if isinstance(node, exp.Anonymous) else node.this
    if isinstance(node, exp.Anonymous) and len(node.expressions) != 1 and node.name.lower() == "total":
        raise SqlError("wrong number of arguments to function total()")
    if isinstance(arg, exp.Distinct):
        if len(arg.expressions) != 1:
            raise Unsupported("DISTINCT with several arguments")
        return arg.expressions[0], True
    if arg is None or isinstance(arg, exp.Star):
        return None, False
    return arg, False


def _sum_operand(v):
    """文本整体是一个数时按它的类型算，否则取数字前缀并按实数算。"""
    if isinstance(v, (int, float)):
        return v
    n = V.well_formed_number(v) if isinstance(v, str) else None
    return n if n is not None else float(V.to_numeric(v))


def aggregate(node, scope):
    condition = None
    if isinstance(node, exp.Filter):
        condition, node = node.expression.this, node.this
        if not E.is_aggregate(node):
            raise Unsupported("FILTER on non-aggregate")
    if scope.group is None:
        # 子查询里引用外层聚合
        s = scope.parent
        if s is not None and s.group is not None:
            return aggregate(node, s)
        raise SqlError("misuse of aggregate function")
    rows = [scope.with_row(r) for r in scope.group]
    if condition is not None:
        rows = [s for s in rows if V.truth(E.evaluate(condition, s)) is True]
    arg, distinct = aggregate_argument(node)
    if isinstance(node, exp.Count) and arg is None:
        return len(rows)
    if arg is None:
        raise SqlError("wrong number of arguments to aggregate")
    pairs = [(E.evaluate(arg, s), s) for s in rows]
    pairs = [(v, s) for v, s in pairs if v is not None]
    coll = E.collation_for(scope, arg)
    if distinct:
        seen, unique = set(), []
        for v, s in pairs:
            key = V.sort_key(v, coll)
            if key not in seen:
                seen.add(key)
                unique.append((v, s))
        pairs = unique
    values = [v for v, _ in pairs]
    if isinstance(node, exp.Count):
        return len(values)
    if isinstance(node, (exp.Min, exp.Max)):
        if not values:
            return None
        return (max if isinstance(node, exp.Max) else min)(values, key=lambda v: V.sort_key(v, coll))
    if isinstance(node, exp.GroupConcat):
        _only(node, "this", "separator", "null_separator_is_empty")
        if not pairs:
            return None
        sep = node.args.get("separator")
        out = V.to_text(pairs[0][0])
        for v, s in pairs[1:]:
            glue = "," if sep is None else E.evaluate(sep, s)
            out += ("" if glue is None else V.to_text(glue)) + V.to_text(v)
        return out
    numbers = [_sum_operand(v) for v in values]
    if isinstance(node, exp.Sum):
        if not numbers:
            return None
        if all(isinstance(n, int) for n in numbers):
            total = sum(numbers)
            if not V.INT_MIN <= total <= V.INT_MAX:
                raise SqlError("integer overflow")
            return total
        return math.fsum(numbers)
    if isinstance(node, exp.Avg):
        return math.fsum(numbers) / len(numbers) if numbers else None
    if isinstance(node, exp.Anonymous) and node.name.lower() == "total":
        return float(math.fsum(numbers))
    raise Unsupported(f"aggregate {type(node).__name__}")
