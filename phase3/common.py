"""Phase 3 (OracleEvo-3-v1) shared helpers: paths, frozen config/manifest, digests and seeds.

Every seed and tie-break is derived from SHA-256 digests (never Python's process-dependent hash()).
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from phase3.phase3_preflight import SEED, digest, template  # noqa: E402  (re-exported)

PROTOCOL = "OracleEvo-3-v1"
RESULTS = REPO_ROOT / "phase3" / "results" / "v1"          # small, machine-readable, committed
BUILD = REPO_ROOT / "builds" / "_phase3" / "v1"            # regenerable shards and caches (git-ignored)
REPORTS = REPO_ROOT / "reports" / "phase3"
CONFIG = RESULTS / "config.json"
MANIFEST = RESULTS / "manifest.json"
EXPECTED_ASSIGNMENT_HASH = "51404eb29ab128aea3beb8d2a6522c636d86f32f262ff64a8f28116d02261015"

BASELINE_PREFIX = "baseline/"
BASELINES = tuple(BASELINE_PREFIX + n for n in
                  ("CountWrap", "DistinctUnion", "EET", "NoREC", "SubqueryBarrier", "TLP"))

__all__ = ["SEED", "digest", "template", "PROTOCOL", "RESULTS", "BUILD", "REPORTS", "CONFIG", "MANIFEST",
           "BASELINES", "BASELINE_PREFIX", "load_config", "load_manifest", "subseed", "rng", "q_id", "pair_id",
           "tie_key", "atomic_write_text", "atomic_write_json", "sha256_file"]


def load_config(path: Path = CONFIG) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def load_manifest(path: Path = MANIFEST, verify: bool = True) -> dict:
    """Frozen preflight manifest. Verifies the assignment hash against the value fixed in the design."""
    m = json.loads(path.read_text(encoding="utf-8"))
    if verify:
        got = digest(json.dumps(m["assignments"], sort_keys=True))
        if got != m["assignment_hash"] or got != EXPECTED_ASSIGNMENT_HASH:
            raise ValueError(f"assignment hash mismatch: {got}")
    return m


def subseed(*parts) -> int:
    """int(digest(SEED, experiment, cohort, split_axis, repeat)[:16], 16) -- callers pass the parts after SEED."""
    return int(digest(SEED, *parts)[:16], 16)


def rng(*parts):
    """NumPy PCG64 generator seeded by subseed(*parts)."""
    import numpy as np
    return np.random.Generator(np.random.PCG64(subseed(*parts)))


def q_id(db: str, cols: str, from_: str, p: str | None) -> str:
    return digest("q", db, cols, from_, p)


def pair_id(db: str, lhs: str, rhs: str) -> str:
    return digest("pair", db, sorted([lhs, rhs]))


def tie_key(template_id: str) -> str:
    """Final tie-break shared by 3.1 Top/Greedy and 3.2 Global/Conditional: ascending digest."""
    return digest(SEED, "tie", template_id)


def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                return h.hexdigest()
            h.update(b)


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def atomic_write_json(path: Path, obj) -> None:
    atomic_write_text(path, json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
