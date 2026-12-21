"""各适配器共用的命令行：对一对查询跑一个证明器，打印 JSON 结果。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import yaml

from prover.adapters.base import DEFAULT_TIMEOUT
from prover.instantiate import DEFAULT_TEMPLATES, schema_ddl


def load_schema(name: str, templates: Path = DEFAULT_TEMPLATES) -> dict:
    return yaml.safe_load((templates / "schemas.yaml").read_text(encoding="utf-8"))["schemas"][name]


def adapter_main(module, argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=f"Run prover adapter '{module.NAME}' on one query pair "
                                 "and print the unified verdict (EQ/NEQ/UNKNOWN/TIMEOUT/UNSUPPORTED/ERROR).")
    ap.add_argument("--q1", required=True, help="first query")
    ap.add_argument("--q2", required=True, help="second query")
    ap.add_argument("--schema", default="nullable", help="schema variant in prover/templates/schemas.yaml")
    ap.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="seconds per pair (default 60)")
    a = ap.parse_args(argv)
    schema = load_schema(a.schema)
    res = module.prove(a.q1, a.q2, schema_ddl(schema), schema, timeout=a.timeout)
    print(json.dumps(res.to_dict(), ensure_ascii=False, indent=2))
    return 0
