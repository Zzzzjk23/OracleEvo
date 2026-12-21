"""OracleEvo 3.5 v1 shared constants, paths and helpers (docs/OracleEvo_Phase35_ABC.md, docs/exp35_impl.md).

Every module of phase3/exp35 imports its paths and frozen parameters from here. Changing anything in
FROZEN after freeze0 requires a new protocol version (design 8.1 "冻结后修改任一项必须另开版本").
"""
from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from phase3.common import atomic_write_json, atomic_write_text, sha256_file  # noqa: E402
from phase3.phase35_preflight import ARMS, PROTOCOL, SEED, digest  # noqa: E402

__all__ = ["REPO_ROOT", "PROTOCOL", "SEED", "ARMS", "digest", "atomic_write_json", "atomic_write_text",
           "sha256_file", "BUILD", "PRIVATE", "RESULTS", "REPORTS", "PLAN", "PROMPT_TEMPLATE_FILE", "FROZEN",
           "read_json", "write_jsonl", "read_jsonl", "request_id", "request_order", "api_seed", "sha256_text",
           "budget_cap", "PHASE3_BUILD", "PHASE3_RESULTS"]

# ---------------------------------------------------------------- paths
BUILD = REPO_ROOT / "builds" / "_phase35" / "v1"            # git-ignored: caches, events, raw responses
PRIVATE = BUILD / "private"                                  # plan, prompts, raw responses: never committed
RESULTS = REPO_ROOT / "phase3" / "results" / "35v1"          # sanitized config, hashes, aggregates (committed)
REPORTS = REPO_ROOT / "reports" / "phase3"
PLAN = PRIVATE / "plan.json"                                 # written by the preflight PowerShell block
PROMPT_TEMPLATE_FILE = Path(__file__).resolve().parent / "prompt_template.txt"
PHASE3_BUILD = REPO_ROOT / "builds" / "_phase3" / "v1"       # read-only Phase 3 archive
PHASE3_RESULTS = REPO_ROOT / "phase3" / "results" / "v1"     # read-only Phase 3 frozen results

# ---------------------------------------------------------------- frozen parameters (lock 0)
FROZEN = {
    "protocol": PROTOCOL,
    "seed": SEED,
    "arms": list(ARMS),
    "plan_digest": "d54acb0f9ec4f67c167f315ccd7d1450bddd6914d727fb0fab83a54d797cd9d3",
    "preflight_sha256": "f565656c6aff576fe30163b3cc5eae2dddb75546cd78fe393cba614ccdbaaa44",
    "prompt_template_sha256": "bd3519bf00e716b550ada1d58ed1e84db8e0b660e674ffdc7f38233d5d230875",
    "slots_per_request": 5,
    "requests": 120,
    "model": {
        "provider": "n1n",
        "url": "https://api.n1n.ai/v1/chat/completions",
        "key_env": "N1N_API_KEY",
        "model": "deepseek-v4.1-flash",
        "temperature": 0.7,
        "top_p": 1,
        "max_tokens": 3072,
        "extra": {"thinking": {"type": "disabled"}},
        "send_seed": True,              # plan seed % 2147483647, identical across arms of a batch; honoring unverified
        "timeout_seconds": 600,
        "price_usd_per_mtok": {"input": 0.60, "output": 2.40},   # unverified upper bound used since 2.x
        "max_cost_usd": 10.0,
    },
    "token_budget": {"input_per_request": 8192, "output_per_request": 3072,
                     "input_total": 983040, "output_total": 368640},
    "validation": {"falsifier_seed": 7, "random_dbs": 100, "adjudicate": 12,
                   "latest": "693d3460f96ac790bca11e4923a52f4835d342c3", "half_cases_sensitivity": 0.5},
    "scoring": {
        "confirm_tries": 5,              # distinct hit inputs checked, in input-key order
        "confirm_repeats": 2,            # rescore.confirm: two independent replays
        "mutant_budget_seconds": 900.0,  # per (fold, mutant, db) mutant-side wall clock (replay_capped mechanism)
        "d25_seed": 20261210,
        "units_per_check": 4,
    },
    "stats": {"bootstrap": 10000, "bootstrap_seed": SEED, "practical_pp": 3.0, "alarm_warn_pp": 0.5,
              "cost_warn_ratio": 1.25, "min_functions": 5},
    "contrasts": {
        "primary": ["M3", "M2"],
        "A": [["M2", "M1"], ["M1", "M0"], ["M2", "M0"]],
        "B": [["M3", "M2"], ["M3", "M3S"], ["M3S", "M2"]],
        "C": [["M4", "M3"], ["M5", "M4"], ["M5", "M5S"], ["M5", "M3"], ["M5", "M0"]],
    },
}


# ---------------------------------------------------------------- helpers
def read_json(path: Path):
    """PowerShell writes UTF-8 with BOM; always read with utf-8-sig."""
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_jsonl(path: Path, rows) -> None:
    atomic_write_text(Path(path), "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows))


def read_jsonl(path: Path) -> list:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8-sig").splitlines() if line.strip()]


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def request_id(fold: int, rep: int, arm: str) -> str:
    """Stable private request ID. Contains the arm name: never shown to the model."""
    return f"f{fold}r{rep}-{arm}"


def request_order(plans: list[dict]) -> list[tuple[int, int, str]]:
    """Design 5.1: repeat 0, 1, 2; each repeat covers folds 0..4; inside a batch use plan request_order."""
    by = {(p["fold"], p["rep"]): p for p in plans}
    return [(f, r, arm) for r in range(3) for f in range(5) for arm in by[f, r]["request_order"]]


def api_seed(plan_seed: int) -> int:
    return int(plan_seed) % 2147483647


def budget_cap(n_inputs: int, units: int = 4, slots: int = 5) -> int:
    """Design 6.3: per-target common execution cap 4 x 5 x ceil(n/2)."""
    return units * slots * math.ceil(n_inputs / 2)
