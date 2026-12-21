"""Exercise Phase 3 audit using small, synthetic archive inputs."""
import copy
import json

import pytest

from phase3 import audit
from phase3 import common


@pytest.fixture
def archive(tmp_path, monkeypatch):
    results = tmp_path / "phase3/results/v1"
    results.mkdir(parents=True)
    (results / "config.json").write_text("{}", encoding="utf-8")
    binaries = {
        "a": "builds/_mutprobe/m/a/sqlite3",
        "z": "builds/_mutprobe/m/z/sqlite3",
    }
    for name in (*binaries.values(), *audit.BINARIES, audit.SITES):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(name.encode("utf-8"))

    scores = tmp_path / audit.SCORES
    scores.parent.mkdir(parents=True)
    scores.write_text(json.dumps({
        "mutants": [
            {"id": name, "binary": f"/work/{binaries[name]}"} for name in ("z", "a")
        ],
    }), encoding="utf-8")
    assignments = {"function_fold": {"f": 0}}
    assignment_hash = common.digest(json.dumps(assignments, sort_keys=True))
    observed = {
        "status": "OK",
        "counts": {"mutants": len(binaries)},
        "files": {audit.SCORES.as_posix(): common.sha256_file(scores)},
        "assignments": assignments,
        "assignment_hash": assignment_hash,
    }
    monkeypatch.setattr(common, "EXPECTED_ASSIGNMENT_HASH", assignment_hash)
    monkeypatch.setattr(audit, "audit", lambda root: copy.deepcopy(observed))
    monkeypatch.setattr(audit, "git_revision", lambda root: "test-revision")
    monkeypatch.setattr(audit, "version", lambda name: f"test-{name}")
    return observed, results / "manifest.json", results / "freeze.json"


def test_creates_missing_manifest_and_freeze_and_rechecks(tmp_path, archive, capsys):
    observed, manifest_path, freeze_path = archive
    args = ["--root", str(tmp_path)]
    assert audit.main([*args, "--check-only"]) == 2
    assert not manifest_path.exists()
    assert not freeze_path.exists()
    assert "Missing frozen files" in capsys.readouterr().err

    assert audit.main(args) == 0
    manifest_bytes = manifest_path.read_bytes()
    freeze_bytes = freeze_path.read_bytes()
    assert json.loads(manifest_bytes) == observed
    frozen = json.loads(freeze_bytes)
    assert frozen["manifest_sha256"] == common.sha256_file(manifest_path)
    assert frozen["config_sha256"] == common.sha256_file(manifest_path.with_name("config.json"))
    assert list(frozen["mutants_sha256"]) == ["a", "z"]
    assert frozen["mutants_sha256"]["a"] == common.sha256_file(
        tmp_path / "builds/_mutprobe/m/a/sqlite3"
    )

    assert audit.main(args) == 0
    assert audit.main([*args, "--check-only"]) == 0
    assert manifest_path.read_bytes() == manifest_bytes
    assert freeze_path.read_bytes() == freeze_bytes


@pytest.mark.parametrize(("source", "diagnostic"), [
    ("counts", "manifest.counts.extra"),
    ("archive", "Archive phase2/results/card_mutants/scores.json"),
    ("binary", "freeze.mutants_sha256.a"),
])
def test_mismatch_leaves_frozen_files_untouched(tmp_path, archive, capsys, source, diagnostic):
    observed, manifest_path, freeze_path = archive
    args = ["--root", str(tmp_path)]
    # Start with a manifest from preflight, then create only the freeze file.
    manifest_path.write_text(json.dumps(observed), encoding="utf-8")
    manifest_bytes = manifest_path.read_bytes()
    assert audit.main(args) == 0
    freeze_bytes = freeze_path.read_bytes()

    if source == "counts":
        observed["counts"]["extra"] = 1
    elif source == "archive":
        # Simulate a change after the mocked preflight snapshot.
        (tmp_path / audit.SCORES).write_text("{}", encoding="utf-8")
    else:
        (tmp_path / "builds/_mutprobe/m/a/sqlite3").write_bytes(b"changed")

    assert audit.main(args) == 2
    assert diagnostic in capsys.readouterr().err
    assert manifest_path.read_bytes() == manifest_bytes
    assert freeze_path.read_bytes() == freeze_bytes
