"""VeriEQL 适配器（OOPSLA 2024 artifact，Zenodo 10795614）。

VeriEQL 是有界验证：给定每张表的行数上界 k，找反例或断定「k 行以内没有反例」。
本适配器照 artifact 的 cli_within_timeout 做法，从 k=1 开始逐个加大边界，每个边界一个进程，
直到找到反例（NEQ）、遇到不支持/出错、到达上界 MAX_BOUND，或总时间用完（60 秒）。

判定映射：
  找到反例                         → NEQ
  k=1..K 都没有反例（K≥1）         → EQ，note 写 "bounded k<=K"（有界结论，不是证明）
  k=1 就超时                       → TIMEOUT
  SyntaxError / NotSupported / NotImplemented → UNSUPPORTED
  Symbolic reasoning: UNKNOWN      → UNKNOWN
  其它异常                         → ERROR

    python -m prover.adapters.verieql --q1 "SELECT ..." --q2 "SELECT ..." --schema nullable
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from prover.adapters.base import DEFAULT_TIMEOUT, ProverResult, run_cmd, tail

NAME = "verieql"
HOME = Path(os.environ.get("VERIEQL_HOME", "/opt/verieql"))
PYTHON = os.environ.get("VERIEQL_PYTHON", "/opt/verieql-venv/bin/python")
DRIVER = Path(__file__).resolve().parent / "verieql_driver.py"
# 与 SQLite 实测的随机数据库一致：每张表至多 5 行。
MAX_BOUND = 5
_MARK = "@@VERIEQL_RESULT@@"


def available() -> bool:
    return (HOME / "environment.pyc").exists() and Path(PYTHON).exists()


def _type(t: str) -> str:
    t = t.upper()
    if t.startswith("INT"):
        return "INT"
    if t.startswith("VARCHAR") or t.startswith("TEXT") or t.startswith("CHAR"):
        return "VARCHAR"
    raise ValueError(f"unmapped type {t}")


def verieql_schema(schema: dict) -> tuple[dict, list]:
    """把 schemas.yaml 的表结构转成 VeriEQL 的 schema 字典和约束列表（表名、列名大写）。"""
    tables, cons = {}, []
    for tname, t in schema["tables"].items():
        T = tname.upper()
        tables[T] = {c["name"].upper(): _type(c["type"]) for c in t["columns"]}
        pk = t.get("primary_key") or []
        if pk:
            cons.append({"primary": [{"value": f"{T}__{k.upper()}"} for k in pk]})
        for c in t["columns"]:
            if c.get("not_null") and c["name"] not in pk:
                cons.append({"not_null": {"value": f"{T}__{c['name'].upper()}"}})
        for k in pk:  # 主键列同样 NOT NULL（SQLite 不隐含，表结构里显式写了）
            cons.append({"not_null": {"value": f"{T}__{k.upper()}"}})
    return tables, cons


def parse_driver_output(stdout: str) -> dict | None:
    for line in reversed(stdout.splitlines()):
        if line.startswith(_MARK):
            return json.loads(line[len(_MARK):])
    return None


def map_state(state: str) -> tuple[str, str]:
    """VeriEQL 状态 → (统一判定, 原因类别)。EQUIV 由调用方按边界处理。"""
    return {
        "NON_EQUIV": ("NEQ", ""),
        "SYN_ERR": ("UNSUPPORTED", "syntax"),
        "NOT_SUP_ERR": ("UNSUPPORTED", "unsupported"),
        "NOT_IMPL_ERR": ("UNSUPPORTED", "unsupported"),
        "UNKNOWN": ("UNKNOWN", "incomplete"),
        "TIMEOUT": ("TIMEOUT", "timeout"),
        "OTHER_ERR": ("ERROR", "crash"),
    }.get(state, ("ERROR", "crash"))


def prove(q1: str, q2: str, ddl: list[str] | None = None, schema: dict | None = None,
          timeout: float = DEFAULT_TIMEOUT, max_bound: int = MAX_BOUND) -> ProverResult:
    if schema is None:
        raise ValueError("verieql adapter needs the structured schema")
    tables, cons = verieql_schema(schema)
    q1s, q2s = " ".join(q1.split()).rstrip(";"), " ".join(q2.split()).rstrip(";")
    spent, proven, per_bound = 0.0, 0, []
    with tempfile.TemporaryDirectory(prefix="verieql-") as tmp:
        for k in range(1, max_bound + 1):
            req = {"home": str(HOME), "schema": tables, "constraints": cons or None,
                   "q1": q1s, "q2": q2s, "bound": k}
            r = run_cmd([PYTHON, "-I", str(DRIVER)], timeout - spent, cwd=tmp, stdin=json.dumps(req))
            spent += r.seconds
            if r.timed_out:
                break
            out = parse_driver_output(r.stdout)
            if out is None:
                line = next((l for l in reversed(r.stderr.splitlines()) if l.strip()), "")
                return ProverResult("ERROR", round(spent, 3), note=line[:300], reason="crash",
                                    detail={"bound": k, "stderr": tail(r.stderr, 2000)})
            per_bound.append({"bound": k, "state": out["state"], "seconds": out.get("seconds")})
            if out["state"] == "EQUIV":
                proven = k
                continue
            v, reason = map_state(out["state"])
            return ProverResult(v, round(spent, 3), note=(out.get("err") or "")[:300], reason=reason,
                                detail={"bound": k, "per_bound": per_bound,
                                        "counterexample": out.get("counterexample")})
    if proven == 0:
        return ProverResult("TIMEOUT", round(spent, 3), note=f"bound 1 not finished in {timeout:.0f}s",
                            reason="timeout")
    return ProverResult("EQ", round(spent, 3), note=f"bounded k<={proven}", reason="bounded",
                        detail={"bound": proven, "per_bound": per_bound})


def main(argv: list[str] | None = None) -> int:
    import sys
    from prover.adapters.cli import adapter_main
    return adapter_main(sys.modules[__name__], argv)


if __name__ == "__main__":
    raise SystemExit(main())
