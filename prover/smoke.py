"""T8.3 冒烟测试：用 prover/smoke/pairs.yaml 的 5 对等价、5 对非等价手写对测试每个可用的适配器。

结果写 prover/results/smoke.csv（每个证明器 × 每对一行）并打印汇总。给了 --binary 时，
先用 SQLite 随机库（与 sqlite_check.py 相同的生成器）核对手写预期：NEQ 对应找得到反例、EQ 对不应有差异。

    python prover/smoke.py --binary builds/<sha>/sqlite3
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from prover import adapters  # noqa: E402
from prover.adapters.cli import load_schema  # noqa: E402
from prover.instantiate import Instance, schema_ddl  # noqa: E402

HERE = Path(__file__).resolve().parent


def load_pairs(path: Path = HERE / "smoke" / "pairs.yaml") -> tuple[str, list[dict]]:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    return doc["schema"], doc["pairs"]


def label_check(pairs: list[dict], schema_name: str, binary: str) -> dict[str, str]:
    from prover.sqlite_check import DEFAULT_N, DEFAULT_SEED, check_all
    schema = load_schema(schema_name)
    insts = [Instance(p["id"], "SMOKE", p["id"], "-", "-", schema_name,
                      "positive" if p["expected"] == "EQ" else "negative", False,
                      p["q1"], p["q2"], schema_ddl(schema)) for p in pairs]
    run = check_all(insts, {schema_name: schema}, binary, DEFAULT_N, DEFAULT_SEED, engines=("sqlite",))
    return {p["id"]: run.get(p["id"], "sqlite").verdict for p in pairs}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--provers", nargs="+", default=list(adapters.PROVERS), choices=adapters.PROVERS)
    ap.add_argument("--binary", help="sqlite3 CLI，用来核对手写预期（可选）")
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--out", type=Path, default=HERE / "results" / "smoke.csv")
    a = ap.parse_args(argv)
    schema_name, pairs = load_pairs()
    schema = load_schema(schema_name)
    ddl = schema_ddl(schema)
    labels = label_check(pairs, schema_name, a.binary) if a.binary else {}
    rows = []
    for name in a.provers:
        mod = adapters.get(name)
        if not mod.available():
            print(f"[{name}] not available")
            continue
        for p in pairs:
            r = mod.prove(p["q1"], p["q2"], ddl, schema, timeout=a.timeout)
            rows.append({"prover": name, "pair_id": p["id"], "expected": p["expected"],
                         "sqlite_random_db": labels.get(p["id"], ""), "verdict": r.verdict,
                         "seconds": r.seconds, "reason": r.reason, "note": r.note})
            print(json.dumps(rows[-1], ensure_ascii=False), flush=True)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    with open(a.out, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["prover", "pair_id", "expected", "sqlite_random_db",
                                           "verdict", "seconds", "reason", "note"])
        w.writeheader()
        w.writerows(rows)
    status = {}
    for name in a.provers:
        mine = [r for r in rows if r["prover"] == name]
        if not mine:
            status[name] = "不可用（镜像里没有可执行文件）"
            continue
        n_eq = sum(r["expected"] == "EQ" for r in mine)
        ok_eq = sum(r["verdict"] == "EQ" for r in mine if r["expected"] == "EQ")
        bad_eq = sum(r["verdict"] == "EQ" for r in mine if r["expected"] == "NEQ")
        neq = sum(r["verdict"] == "NEQ" for r in mine if r["expected"] == "NEQ")
        status[name] = (f"可用；冒烟：等价对判 EQ {ok_eq}/{n_eq}，非等价对判 EQ {bad_eq}/{len(mine) - n_eq}、"
                        f"判 NEQ {neq}/{len(mine) - n_eq}")
        print(f"[{name}] {status[name]}")
    if "qed" in status:  # QED 的解析器与证明器是两个组件
        status["qed-prover"] = status["qed-parser"] = status.pop("qed")
    (a.out.parent / "install_status.json").write_text(json.dumps(status, ensure_ascii=False, indent=2),
                                                      encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
