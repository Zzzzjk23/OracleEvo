"""OracleEvo 3.5F/G/H shared constants, paths, hash order and table IO (docs/OracleEvo_Phase35_FGH.md).

Every older directory is read-only here. New private files go to BUILD, public tables to RESULTS.
The host has pyarrow but no sqlglot, the container has duckdb and sqlglot but no pyarrow. Table IO works in both.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from phase3.common import sha256_file  # noqa: E402
from phase3.exp35de import common as de  # noqa: E402
from phase3.exp35de.common import plain, read_json, read_jsonl, read_table, write_json, write_jsonl  # noqa: E402,F401

SPEC = "OracleEvo-3.5FGH-v1"
SEED = 20261218
R35, B35, R3, B3, RDE, BDE = de.R35, de.B35, de.R3, de.B3, de.RESULTS, de.BUILD
BUILD = REPO_ROOT / "builds/_phase35fgh/v1"
RESULTS = REPO_ROOT / "phase3/results/35fgh_v1"
REPORTS = REPO_ROOT / "reports/phase3"
PACKAGE = Path(__file__).resolve().parent
DESIGN = REPO_ROOT / "docs/OracleEvo_Phase35_FGH.md"
DESIGN_SHA256 = "ef1cedc94ea7e2a49d8f7d8e34f253e56b47b9942e24af9346eb79c5e2f4e897"
PREFLIGHT_SHA256 = "c5159676cd92587d2e6c05e89d08556627df9c0f114196d602debc64d2ec3263"
PREFLIGHT_DIGEST = "f45ff0542ab768990294c2aff35d34b19d8a9a96bcdcabf6cf6aa39e6f8a1d0c"

ARMS, HIST, LABELS, CODE = de.ARMS, de.HIST, de.LABELS, de.CODE
REF_UNKNOWN, ALARM, TARGET_UNKNOWN, F1, F2, HIT = (CODE[a] for a in LABELS[2:])
INVALID = (CODE["missing_slot"], CODE["invalid_sql"])
COUNT_NAMES = ["n_" + ("hit" if a == "Hit" else a) for a in LABELS]
TIERS = ["N", "S", "C", "P", "U"]
TIER_CODE = {a: i for i, a in enumerate(TIERS)}
NOT_MEASURED = 255                       # a cell outside the measured domain, never a synonym of U
K = ["target_id", "db_id", "q_idx"]
X = ["target_id", "exact_id"]
CELL = ["exact_id", "target_id", "db_id", "q_idx"]
F24_FUNCTIONS = ["computeNumericType", "sqlite3AtoF", "sqlite3ExprCollSeq"]
OUTSIDE_FUNCTIONS = ["sqlite3DeleteFrom", "sqlite3GenerateConstraintChecks", "convertToWithoutRowidTable"]
CONTEXT_MUTANT = "mech2:sqlite3ExprCodeTarget#046"      # card label depends on earlier queries (3.5D1 label probe)
B2_TEMPLATE_PREFIX = "c93ada823031"
OLD_WITNESS_PREFIX = "dfe5676ebf17"

# Every free parameter of this round. Hashed into design_lock.json before any new result exists.
FROZEN = {
    "protocol": SPEC, "seed": SEED, "history_arms": HIST, "slots": 5,
    "units_per_check": 4,                  # two queries on two programs, as in 3.5 scoring
    "confirm_tries": 5, "confirm_repeats": 2,
    "pilot_cells": 1000, "pilot_tiers": 500,
    "f": {"functions": F24_FUNCTIONS, "old_recheck_keys": 10, "detail_runs": ["forward", "forward", "backward"]},
    "g": {"scenes": ["sparse_empty", "duplicate_null", "mixed_collation", "indexed"], "blocks": 2,
          "families": 4, "per_family": 32, "attempts": 320, "pick": 4, "random_draws": 20,
          "max_base_rows": 600, "virtual_order": ["json_each", "json_tree"],
          "archive_texts_per_target": 40, "confirm": "every raw Hit of a scored cell"},
    "h": {"copy_slots": 5, "trace_domain": "all definable cells of C and Copy5, 19 cont_logic targets stay U",
          "fallback_inputs": 20},
    "stats": {"bootstrap": 10000, "min_functions": 5, "practical_pp": 3.0, "alarm_warn_pp": 0.5,
              "cost_warn_ratio": 1.25},
    "limits": {"model_requests": 0, "g_target_inputs": 26624, "f59_cells": 903349, "f_expand_cells": 3414353,
               "copy_cells": 104406, "jobs": 14, "mutant_budget_seconds": 900.0},
}


# ---------------------------------------------------------------- hash order and randomness (design 1)
def digest(stage: str, *parts) -> str:
    """SHA256(json([20261218, stage, *parts])). Strings and Python integers only, so numpy scalars must be cast."""
    return de.digest(SEED, stage, *parts)


def text_digest(*parts) -> str:
    return de.digest(*parts)


def rng(stage: str, *parts) -> np.random.Generator:
    return np.random.Generator(np.random.PCG64(int(digest(stage, *parts)[:16], 16)))


# ---------------------------------------------------------------- tables
def write_table(path, frame: pd.DataFrame, keys) -> None:
    from phase3.exp35 import score
    if frame.duplicated(keys).any():
        raise ValueError(f"duplicate key in {path}")
    lowered = [x.lower() for x in frame.columns]
    if len(set(lowered)) != len(lowered):
        raise ValueError("column names may not differ by case only (duckdb folds case)")
    frame = frame if "protocol" in frame else frame.assign(protocol=SPEC)
    for name in frame.columns:
        if frame[name].dtype == object:
            frame[name] = frame[name].astype("string")
    score._write(Path(path), frame, list(keys))


def write_csv(path, frame: pd.DataFrame, keys=None) -> None:
    de.write_csv(path, frame, keys)


def sql_table(path, select: str, where: str = "true", params=()) -> pd.DataFrame:
    """Filtered parquet read that works without pyarrow. Never selects the case-colliding N and n together."""
    import duckdb
    return duckdb.execute(f"select {select} from read_parquet(?, hive_partitioning=false) where {where}",
                          [str(path), *params]).df()


def stamp(path) -> str:
    return sha256_file(Path(path))


def code_hashes() -> dict:
    return {p.name: sha256_file(p) for p in sorted(PACKAGE.glob("*.py"))}


def need_lock(stage: str) -> dict:
    """Design lock before any new measurement, selection lock before any mutant sees the new inputs."""
    path = RESULTS / f"{stage}_lock.json"
    if not path.exists():
        raise SystemExit(f"{path.name} is missing: run `lock --stage {stage}` first")
    lock = read_json(path)
    for name, sha in lock["private"].items():
        if stamp(BUILD / name) != sha:
            raise ValueError(f"{name} changed after the {stage} lock")
    changed = unrecorded(lock)
    if changed:
        raise ValueError(f"code changed after the {stage} lock without an amendment: {changed}. Use `lock --stage amend`")
    return lock


# Writing and checking reports changes no measurement, score or selection.
AFTER_LOCK = ("report.py", "report_f.py", "report_g.py", "report_h.py", "verify.py", "recompute.py")


def amendments() -> list:
    path = RESULTS / "amendments.json"
    return read_json(path) if path.exists() else []


def unrecorded(lock: dict) -> list:
    """Files whose content is neither the locked one nor the latest recorded amendment."""
    allowed = {x["file"]: x["sha256"] for x in amendments()}
    return sorted(k for k, v in code_hashes().items() if k not in AFTER_LOCK and v not in (lock["code"].get(k), allowed.get(k)))


def short(text: str) -> str:
    """16 hex characters of the SHA-256 of one SQL text."""
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
