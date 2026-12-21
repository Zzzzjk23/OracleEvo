"""OracleEvo 3.5D1/D2/E shared constants, paths, hashing and table IO (docs/OracleEvo_Phase35_D1_D2_E.md).

The four v1 directories are read-only here. Everything new goes to BUILD (private) and RESULTS (public).
Runs on the Windows host (pyarrow) and in the coevodb-phase0 container (duckdb, no pyarrow).
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from phase3.common import atomic_write_json, atomic_write_text, sha256_file  # noqa: E402

SPEC = "OracleEvo-3.5D1D2E-v1"
SEED = 20261217
R35 = REPO_ROOT / "phase3/results/35v1"
B35 = REPO_ROOT / "builds/_phase35/v1"
R3 = REPO_ROOT / "phase3/results/v1"
B3 = REPO_ROOT / "builds/_phase3/v1"
BUILD = REPO_ROOT / "builds/_phase35de/v1"
RESULTS = REPO_ROOT / "phase3/results/35de_v1"
REPORTS = REPO_ROOT / "reports/phase3"
PACKAGE = Path(__file__).resolve().parent
PREFLIGHT_SHA256 = "dd02d0b6d3a90c6bf597977d042ac16ee4f069788c42ddd529062aa47c8aabb6"
PREFLIGHT_DIGEST = "7e732d43ae2e1f6b3bc447eb21fc99d63ec712d3d7cd4e0573c4149563e1d15d"

K = ["mutant_id", "db_id", "q_idx"]
ARMS = ["M0", "M1", "M2", "M3", "M3S", "M4", "M5", "M5S"]
HIST = ["M1", "M2", "M3", "M4", "M5"]          # the five real-history arms, equal weight (design 2.3)
LABELS = ["missing_slot", "invalid_sql", "ref_unknown", "ref_alarm", "target_unknown", "F1", "F2", "Hit"]
CODE = {a: i for i, a in enumerate(LABELS)}
REF_UNKNOWN, ALARM, TARGET_UNKNOWN, F1, F2, HIT = (CODE[a] for a in LABELS[2:])
TIERS = ["N", "S", "C", "P", "U"]

# Every free parameter of this round. Hashed into plan_lock.json before any new result is read.
FROZEN = {
    "protocol": SPEC, "seed": SEED, "history_arms": HIST,
    "bootstrap": 10000, "min_functions": 5,
    "overlap_units": 1000,          # pre-measurement recheck, equal quota per target fold, hash order
    "confirm_tries": 5,             # same rule as 3.5 scoring
    "trace_f1_cap": 12,             # n = min(N, 12) per (target, exact_id) F1 stratum
    "trace_cluster_inputs": 20,     # fully measured inputs per target for the matched C-vs-S comparison
    "trace_control_units": 2000,    # archived trace vs fresh trace
    "d2_permutations": 500, "d2_rectangles": 2000, "d2_rectangle_draws": 20000,
    "d2_sub_row_min": 0.5,          # co-defined sub-matrix: rows defined on >= 50% of inputs
    "hr_resamples": 200,
}


def digest(*key) -> str:
    """SHA-256 of the compact UTF-8 JSON list. Keys may hold strings and integers only (design 5.1)."""
    if any(not isinstance(k, (str, int)) or isinstance(k, bool) for k in key):
        raise TypeError(f"digest keys must be str or int: {key!r}")
    return hashlib.sha256(json.dumps(list(key), ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def rng(stage: str, *key) -> np.random.Generator:
    return np.random.Generator(np.random.PCG64(int(digest(SEED, stage, *key)[:16], 16)))


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def read_jsonl(path) -> list:
    return [json.loads(s) for s in Path(path).read_text(encoding="utf-8-sig").splitlines() if s.strip()]


def write_jsonl(path, rows) -> None:
    atomic_write_text(Path(path), "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows))


def plain(x):
    """Numpy scalars and containers to JSON types. NaN becomes null."""
    if isinstance(x, dict):
        return {str(k): plain(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, np.ndarray)):
        return [plain(v) for v in x]
    if isinstance(x, (np.bool_,)):
        return bool(x)
    if isinstance(x, np.integer):
        return int(x)
    if isinstance(x, (float, np.floating)):
        return None if not np.isfinite(x) else float(x)
    return x


def write_json(path, obj) -> None:
    atomic_write_json(Path(path), plain(obj))


def read_table(path, columns=None) -> pd.DataFrame:
    from phase3.exp35 import score
    if score.USE_ARROW:
        import pyarrow.parquet as pq
        return pq.ParquetFile(path).read(columns=columns).to_pandas()     # never infers a fold partition
    frame = score._read(path)
    return frame if columns is None else frame[columns]


def write_table(path, frame, keys) -> None:
    from phase3.exp35 import score
    if frame.duplicated(keys).any():
        raise ValueError(f"duplicate key in {path}")
    score._write(Path(path), frame if "protocol" in frame else frame.assign(protocol=SPEC), keys)


def write_csv(path, frame, keys=None) -> None:
    """Fixed order, fixed float format, NA spelled out. No timestamps, so re-runs are byte-identical."""
    if keys:
        frame = frame.sort_values(keys, kind="stable", ignore_index=True)
    atomic_write_text(Path(path), frame.to_csv(index=False, lineterminator="\n", na_rep="NA", float_format="%.10g"))


def code_hashes() -> dict:
    return {p.name: sha256_file(p) for p in sorted(PACKAGE.glob("*.py"))}


def locked_files() -> dict:
    """SHA-256 of every frozen v1 file this round reads, to prove that nothing old changed."""
    from phase3.exp35de import phase35_d1d2e_preflight as pre
    out = {name: sha256_file(REPO_ROOT / name) for name in pre.LOCK}
    for folder in (R35, B35 / "score", B35 / "private", R3):
        for p in sorted(folder.rglob("*")):
            if p.is_file() and not p.name.startswith(("33_oof", "34_f2_oof")):
                out[p.relative_to(REPO_ROOT).as_posix()] = sha256_file(p)
    return out
