"""Verify the archived Phase 3 inputs and freeze their fingerprints."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path, PurePosixPath

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from phase3 import common
from phase3.phase3_preflight import audit

MANIFEST_FIELDS = ("status", "counts", "files", "assignments", "assignment_hash")
SCORES = Path("phase2/results/card_mutants/scores.json")
BINARIES = ("builds/_mutprobe/base_sqlite3", "builds/_divcov/cov_sqlite3")
SITES = "builds/_divcov/sites.txt"


def differences(frozen: dict, current: dict, path: str):
    for key in sorted(frozen.keys() | current.keys()):
        field = f"{path}.{key}"
        if key not in frozen:
            yield f"{field}: added {current[key]!r}"
        elif key not in current:
            yield f"{field}: missing (frozen {frozen[key]!r})"
        elif isinstance(frozen[key], dict) and isinstance(current[key], dict):
            yield from differences(frozen[key], current[key], field)
        elif frozen[key] != current[key]:
            yield f"{field}: frozen {frozen[key]!r}, current {current[key]!r}"


def git_revision(root: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True
        )
        if result.returncode == 0:
            return result.stdout.strip()
        error = result.stderr.strip()
    except FileNotFoundError:
        error = "git executable unavailable"
    revision = os.environ.get("PHASE3_GIT_REV", "").strip()
    if revision:
        return revision
    raise ValueError(f"Cannot resolve git HEAD ({error}). Supply PHASE3_GIT_REV.")


def freeze_inputs(root: Path, config_path: Path, manifest_sha256: str, mutant_count: int) -> dict:
    scores = json.loads((root / SCORES).read_text(encoding="utf-8-sig"))
    mutants = {}
    for mutant in sorted(scores["mutants"], key=lambda entry: entry["id"]):
        path = PurePosixPath(mutant["binary"].removeprefix("/work/"))
        if not path.is_relative_to("builds/_mutprobe") or ".." in path.parts:
            raise ValueError(f"Unexpected mutant binary path for {mutant['id']}: {path}")
        mutants[mutant["id"]] = common.sha256_file(root / path)
    if len(mutants) != mutant_count or len(scores["mutants"]) != mutant_count:
        raise ValueError(f"Expected {mutant_count} distinct mutant IDs, found {len(mutants)}")
    return {
        "protocol": common.PROTOCOL,
        "seed": common.SEED,
        "config_sha256": common.sha256_file(config_path),
        "manifest_sha256": manifest_sha256,
        "git_rev": git_revision(root),
        "binaries_sha256": {path: common.sha256_file(root / path) for path in BINARIES},
        "mutants_sha256": mutants,
        "sites_sha256": common.sha256_file(root / SITES),
        "versions": {
            "python": platform.python_version(),
            **{name: version(name) for name in ("numpy", "duckdb", "sqlglot")},
        },
    }


def json_bytes(data: dict) -> bytes:
    return (json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def write_new(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as output:
        output.write(content)


def verify(root: Path, check_only: bool) -> tuple[int, int]:
    manifest_path = root / common.MANIFEST.relative_to(common.REPO_ROOT)
    config_path = root / common.CONFIG.relative_to(common.REPO_ROOT)
    freeze_path = root / common.RESULTS.relative_to(common.REPO_ROOT) / "freeze.json"
    manifest_exists = manifest_path.exists()
    freeze_exists = freeze_path.exists()
    if check_only:
        missing = [str(path) for path in (manifest_path, freeze_path) if not path.exists()]
        if missing:
            raise ValueError("Missing frozen files: " + ", ".join(missing))

    observed = audit(root)
    manifest = common.load_manifest(manifest_path, verify=False) if manifest_exists else observed
    changes = list(differences(
        {key: manifest[key] for key in MANIFEST_FIELDS if key in manifest},
        {key: observed[key] for key in MANIFEST_FIELDS},
        "manifest",
    ))
    if observed["status"] != "OK":
        changes.extend(["Preflight status: " + observed["status"], *observed["checks"]])
    if observed["assignment_hash"] != common.EXPECTED_ASSIGNMENT_HASH:
        changes.append(f"Unexpected preflight assignment hash: {observed['assignment_hash']}")
    if changes:
        raise ValueError("\n".join(changes))
    for path, expected in sorted(manifest["files"].items()):
        current = common.sha256_file(root / path) if (root / path).is_file() else None
        if current != expected:
            changes.append(f"Archive {path}: frozen {expected}, current {current or 'missing'}")
    if changes:
        raise ValueError("\n".join(changes))

    manifest_bytes = manifest_path.read_bytes() if manifest_exists else json_bytes(manifest)
    current = freeze_inputs(
        root, config_path, hashlib.sha256(manifest_bytes).hexdigest(), manifest["counts"]["mutants"]
    )
    if freeze_exists:
        frozen = json.loads(freeze_path.read_text(encoding="utf-8"))
        changes = list(differences(frozen, current, "freeze"))
        if changes:
            raise ValueError("\n".join(changes))
    if not manifest_exists:
        write_new(manifest_path, manifest_bytes)
    if not freeze_exists:
        write_new(freeze_path, json_bytes(current))
    return len(manifest["files"]), len(current["mutants_sha256"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=common.REPO_ROOT, help="Repository root")
    parser.add_argument("--check-only", action="store_true", help="Require and verify existing files")
    args = parser.parse_args(argv)
    try:
        files, mutants = verify(args.root.resolve(), args.check_only)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Phase 3 audit failed: {exc}", file=sys.stderr)
        return 2
    print(f"Phase 3 audit OK: {files} archived files, {mutants} mutant binaries")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
