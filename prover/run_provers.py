"""把全部实例送给各证明器（T9.1），原始结果逐条追加到 prover/results/raw/<prover>.jsonl。

可中断、可续跑：已有结果的 (实例, 证明器) 默认跳过；--rerun 清空该证明器的原始结果重跑。
单对超时 60 秒（适配器内部计时，超时杀掉整个进程组）。

    python prover/run_provers.py --provers sqlsolver qed verieql --jobs 6
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from prover import adapters  # noqa: E402
from prover.adapters.base import DEFAULT_TIMEOUT, ProverResult  # noqa: E402
from prover.adapters.cli import load_schema  # noqa: E402
from prover.instantiate import DEFAULT_OUT, load_instances  # noqa: E402

RAW_DIR = Path(__file__).resolve().parent / "results" / "raw"


def load_raw(path: Path) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if path.exists():
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    d = json.loads(line)
                    out[d["instance_id"]] = d  # 同一实例多条时取最后一条
    return out


def run_one(module, inst, schemas: dict, timeout: float) -> dict:
    schema = schemas[inst.schema_variant]
    t0 = time.monotonic()
    try:
        res = module.prove(inst.q1, inst.q2, inst.ddl, schema, timeout=timeout)
    except Exception as e:  # noqa: BLE001 - 适配器自身的异常记 ERROR，不中断整批
        res = ProverResult("ERROR", round(time.monotonic() - t0, 3), note=f"adapter: {type(e).__name__}: {e}"[:300],
                           reason="adapter")
    d = {"instance_id": inst.instance_id, "prover": module.NAME, **res.to_dict(),
         "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    return d


def run(provers: list[str], jobs: int, timeout: float, instances_path: Path, raw_dir: Path,
        rerun: bool = False, only: list[str] | None = None) -> dict:
    instances = load_instances(instances_path)
    if only:
        instances = [i for i in instances if i.instance_id in set(only)]
    schemas = {n: load_schema(n) for n in sorted({i.schema_variant for i in instances})}
    raw_dir.mkdir(parents=True, exist_ok=True)
    summary = {}
    for name in provers:
        mod = adapters.get(name)
        if not mod.available():
            print(f"[{name}] not available, skipped", flush=True)
            summary[name] = "unavailable"
            continue
        path = raw_dir / f"{name}.jsonl"
        if rerun and path.exists():
            path.unlink()
        done = load_raw(path)
        todo = [i for i in instances if i.instance_id not in done]
        print(f"[{name}] {len(done)} cached, {len(todo)} to run", flush=True)
        lock = threading.Lock()
        n = 0
        with open(path, "a", encoding="utf-8", newline="\n") as fh, ThreadPoolExecutor(jobs) as ex:
            futs = [ex.submit(run_one, mod, i, schemas, timeout) for i in todo]
            for f in as_completed(futs):
                d = f.result()
                with lock:
                    fh.write(json.dumps(d, ensure_ascii=False) + "\n")
                    fh.flush()
                    n += 1
                    if n % 25 == 0 or n == len(todo):
                        print(f"[{name}] {n}/{len(todo)}", flush=True)
        summary[name] = "done"
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--provers", nargs="+", default=list(adapters.PROVERS), choices=adapters.PROVERS)
    ap.add_argument("--jobs", type=int, default=6, help="并行的证明器进程数")
    ap.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="单对超时（秒）")
    ap.add_argument("--instances", type=Path, default=DEFAULT_OUT / "instances.jsonl")
    ap.add_argument("--raw-dir", type=Path, default=RAW_DIR)
    ap.add_argument("--rerun", action="store_true", help="清空所选证明器的原始结果后重跑")
    ap.add_argument("--only", nargs="*", help="只跑这些实例（调试用）")
    a = ap.parse_args(argv)
    print(json.dumps(run(a.provers, a.jobs, a.timeout, a.instances, a.raw_dir, a.rerun, a.only)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
