"""Paths, digests and file helpers shared by every OracleEvo module."""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import sys
from functools import lru_cache
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from phase3.common import atomic_write_text, sha256_file  # noqa: E402

if os.name == "posix":
    # Some mutants crash on many queries. WSL pipes every core dump to a collector, which takes seconds per crash and used to eat the
    # time budget of the target. For a piped core pattern the kernel skips the dump only when the limit is exactly 1 byte.
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (1, resource.getrlimit(resource.RLIMIT_CORE)[1]))

RUNS = REPO_ROOT / "builds" / "_oracleevo" / "v1"
SHELF = REPO_ROOT / "builds" / "_oracleevo" / "shelf"      # archived relations measured once per panel, shared by all runs
REPORTS = REPO_ROOT / "reports" / "oracleevo"
CONFIGS = REPO_ROOT / "configs" / "oracleevo"
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "oracleevo" / "v1.json"
PROTOCOL = "oracleevo.compare.bag.1"          # quote-mode rows, sorted multiset, full SHA-256
PACKAGE = Path(__file__).resolve().parent

__all__ = ["REPO_ROOT", "RUNS", "REPORTS", "CONFIGS", "FIXTURES", "PROTOCOL", "PACKAGE", "atomic_write_text", "sha256_file",
           "canon", "digest", "short", "read_json", "write_json", "write_jsonl", "read_jsonl", "rel", "crash_point",
           "code_hashes", "fraction", "program"]


def program(build) -> str:
    """Path to launch a build from. `build` is {binary, sha256} or a path under the repository. Starting a process from the
    mounted repository is several times slower than from the container's own disk, so on Linux each build is copied there once."""
    return _staged(build, None) if isinstance(build, str) else _staged(build["binary"], build["sha256"])


@lru_cache(maxsize=None)
def _staged(binary: str, sha256: str | None) -> str:
    source = REPO_ROOT / binary
    if os.name != "posix" or os.environ.get("ORACLEEVO_STAGE") == "off":
        return str(source)
    sha256 = sha256 or sha256_file(source)
    path = Path("/tmp/oracleevo-bin") / sha256 / "sqlite3"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name(f"part-{os.getpid()}")
        shutil.copy(source, part)
        os.replace(part, path)
    if sha256_file(path) != sha256:
        raise ValueError(f"{binary} is not the build that was recorded")
    return str(path)


def canon(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(*parts) -> str:
    return hashlib.sha256(canon(list(parts)).encode("utf-8")).hexdigest()


def short(prefix: str, *parts, n: int = 20) -> str:
    return f"{prefix}_{digest(prefix, *parts)[:n]}"


def fraction(*parts) -> float:
    """A fixed pseudo-random number in [0, 1) for one key. Used for sampling decisions that must not depend on order."""
    return int(digest(*parts)[:13], 16) / 16 ** 13


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_json(path, obj) -> None:
    atomic_write_text(Path(path), json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=False) + "\n")


def write_jsonl(path, rows) -> None:
    """Plain or .gz by suffix. Written to a temporary name first, so a partial file never carries the final name."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = "".join(canon(r) + "\n" for r in rows).encode("utf-8")
    if path.suffix == ".gz":
        data = gzip.compress(data, 5, mtime=0)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def read_jsonl(path) -> list:
    path = Path(path)
    data = gzip.decompress(path.read_bytes()) if path.suffix == ".gz" else path.read_bytes()
    return [json.loads(x) for x in data.decode("utf-8").split("\n") if x.strip()]


def rel(path) -> str:
    """Repository-relative POSIX path. Manifests must not depend on the mount point."""
    p = Path(path).resolve()
    return p.relative_to(REPO_ROOT).as_posix() if p.is_relative_to(REPO_ROOT) else p.as_posix()


def run_dir_of(run_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,60}", run_id):
        raise ValueError("a run id holds letters, digits, dot, dash and underscore")
    return RUNS / run_id


def code_hashes() -> dict:
    """Every file that can change a decision: this package and the archived modules it calls."""
    reused = ("phase2/oracle.py", "phase2/oracles.yaml", "phase2/query_parts.py", "phase2/query_pool.py", "phase2/falsifier.py",
              "phase2/rescore.py", "phase2/variants.py", "phase2/generalize.py", "phase2/divergence.py", "phase3/replay.py",
              "phase3/replay_capped.py", "phase3/common.py", "phase3/exp35/score.py", "phase3/exp35/structid.py",
              "phase3/exp35/validate.py", "phase3/exp35/generate.py", "phase3/exp35fgh/rules.py", "tools/run_sql.py", "tools/canon.py")
    own = [p for p in PACKAGE.rglob("*.py") if p.name not in AFTER_THE_FACT]
    return {rel(p): sha256_file(p) for p in sorted([*own, *(REPO_ROOT / n for n in reused)])}


# Reading results cannot change them, so these may be edited without making a run unresumable.
AFTER_THE_FACT = ("report.py", "verify.py", "trace.py", "doctor.py", "evaluate.py", "acceptance.py", "newbugs.py")


# ---------------------------------------------------------------- fault injection for the recovery tests
_HITS: dict = {}


def crash_point(name: str) -> None:
    """Kills the process at the n-th visit of the point named in ORACLEEVO_CRASH_AT ("name" or "name:n").

    Exit status 97 means an injected crash. Without the variable this does nothing.
    """
    want, _, n = os.environ.get("ORACLEEVO_CRASH_AT", "").partition(":")
    if want == name:
        _HITS[name] = _HITS.get(name, 0) + 1
        if _HITS[name] == int(n or 1):
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(97)
