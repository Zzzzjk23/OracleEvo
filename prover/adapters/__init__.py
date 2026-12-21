"""证明器适配器：每个模块提供 NAME、available() 和 prove(q1, q2, schema, timeout)。"""
from __future__ import annotations

from importlib import import_module

PROVERS = ("sqlsolver", "qed", "verieql")


def get(name: str):
    if name not in PROVERS:
        raise KeyError(name)
    return import_module(f"prover.adapters.{name}")
