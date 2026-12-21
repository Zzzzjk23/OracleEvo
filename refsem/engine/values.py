"""SQLite 的值语义：存储类、类型亲和、比较与排序规则、类型转换。

依据：https://www.sqlite.org/datatype3.html（Datatypes In SQLite）。
Python 对应关系：NULL=None，INTEGER=int，REAL=float，TEXT=str，BLOB=bytes。
"""
from __future__ import annotations

import math
import re

from refsem.common import Unsupported

INT_MIN, INT_MAX = -(2 ** 63), 2 ** 63 - 1
NUMERIC_AFFINITIES = ("INTEGER", "REAL", "NUMERIC")
_SPACE = " \t\n\f\r"
_NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"


def affinity_of_type(declared: str) -> str:
    """按声明类型名决定列亲和（文档 3.1 节的五条规则，顺序有关）。"""
    t = declared.upper()
    if "INT" in t:
        return "INTEGER"
    if "CHAR" in t or "CLOB" in t or "TEXT" in t:
        return "TEXT"
    if "BLOB" in t or not t.strip():
        return "BLOB"
    if "REAL" in t or "FLOA" in t or "DOUB" in t:
        return "REAL"
    return "NUMERIC"


def _parse_number(text: str) -> int | float:
    if re.fullmatch(r"[+-]?\d+", text):
        v = int(text)
        if INT_MIN <= v <= INT_MAX:
            return v
    return float(text)


def well_formed_number(s: str) -> int | float | None:
    """整个字符串（忽略首尾空白）是一个数时返回它的值。"""
    t = s.strip(_SPACE)
    return _parse_number(t) if re.fullmatch(_NUMBER, t) else None


def to_numeric(v) -> int | float:
    """算术运算里把操作数当数用：文本和 BLOB 取最长的数字前缀，没有则为 0。"""
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, bytes):
        v = v.decode("utf-8", "replace")
    m = re.match(_NUMBER, v.lstrip(_SPACE))
    return _parse_number(m.group(0)) if m else 0


def clamp_int(v: float) -> int:
    if math.isnan(v):
        return 0
    if v >= INT_MAX:
        return INT_MAX
    if v <= INT_MIN:
        return INT_MIN
    return int(v)


def to_integer(v) -> int:
    """CAST(v AS INTEGER)：文本只取整数前缀。"""
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return clamp_int(v)
    if isinstance(v, bytes):
        v = v.decode("utf-8", "replace")
    m = re.match(r"[+-]?\d+", v.lstrip(_SPACE))
    return max(INT_MIN, min(INT_MAX, int(m.group(0)))) if m else 0


def real_to_text(v: float) -> str:
    """SQLite 把实数转成文本的写法（%!.15g）：总带小数点。"""
    if math.isinf(v):
        return "Inf" if v > 0 else "-Inf"
    s = "%.15g" % v
    if "e" in s:
        mantissa, exponent = s.split("e")
        if "." not in mantissa:
            mantissa += ".0"
        return f"{mantissa}e{exponent}"
    return s if "." in s else s + ".0"


def to_text(v) -> str:
    if isinstance(v, str):
        return v
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return real_to_text(v)
    try:
        return v.decode("utf-8")
    except UnicodeDecodeError:
        raise Unsupported("BLOB that is not valid UTF-8 used as text") from None


def _lossless_int(v: float) -> int | float:
    if not math.isinf(v) and v == int(v) and -(2 ** 51) <= v < 2 ** 51:
        return int(v)
    return v


def apply_affinity(v, affinity: str | None):
    """存入某亲和的列（或比较前转换）时的值变换。"""
    if v is None or affinity in (None, "BLOB"):
        return v
    if affinity == "TEXT":
        return to_text(v) if isinstance(v, (int, float)) else v
    if isinstance(v, str):
        n = well_formed_number(v)
        if n is None:
            return v
        v = n
    if isinstance(v, bytes):
        return v
    if affinity == "REAL":
        return float(v)
    return _lossless_int(v) if isinstance(v, float) else v


def cast(v, affinity: str):
    """CAST 表达式（文档「CAST expressions」一节）。"""
    if v is None:
        return None
    if affinity == "BLOB":
        return v if isinstance(v, bytes) else to_text(v).encode("utf-8")
    if affinity == "TEXT":
        return to_text(v)
    if affinity == "INTEGER":
        return to_integer(v)
    if affinity == "REAL":
        return float(to_numeric(v))
    if isinstance(v, (int, float)):
        return v
    n = to_numeric(v)
    return _lossless_int(n) if isinstance(n, float) else n


def truth(v) -> bool | None:
    """值在布尔上下文里的真假；NULL 返回 None。"""
    if v is None:
        return None
    return to_numeric(v) != 0


def boolean(b: bool | None) -> int | None:
    return None if b is None else int(b)


_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def ascii_lower(s: str) -> str:
    return s.translate(_ASCII_LOWER)


def collation_name(name: str | None) -> str:
    n = (name or "BINARY").upper()
    if n not in ("BINARY", "NOCASE", "RTRIM"):
        raise Unsupported(f"collation {n}")
    return n


def sort_key(v, collation: str = "BINARY") -> tuple:
    """跨存储类的全序：NULL < 数值 < 文本 < BLOB。"""
    if v is None:
        return (0, 0)
    if isinstance(v, (int, float)):
        return (1, v)
    if isinstance(v, str):
        if collation == "NOCASE":
            v = ascii_lower(v)
        elif collation == "RTRIM":
            v = v.rstrip(" ")
        return (2, v.encode("utf-8", "surrogatepass"))
    return (3, v)


def compare(a, b, collation: str = "BINARY") -> int | None:
    """-1、0、1；任一为 NULL 时返回 None。"""
    if a is None or b is None:
        return None
    x, y = sort_key(a, collation), sort_key(b, collation)
    return (x > y) - (x < y)


def comparison_affinity(a: str | None, b: str | None) -> str | None:
    """比较两个表达式前要施加的亲和（None 表示不转换）。"""
    if a is not None and b is not None:
        return "NUMERIC" if a in NUMERIC_AFFINITIES or b in NUMERIC_AFFINITIES else None
    one = a if a is not None else b
    if one in NUMERIC_AFFINITIES:
        return "NUMERIC"
    return "TEXT" if one == "TEXT" else None
