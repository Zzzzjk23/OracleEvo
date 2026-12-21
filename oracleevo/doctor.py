"""Checks before a run. Prints one line per check and returns 1 when a required one fails. Changes nothing."""
from __future__ import annotations

import os
import shutil
from pathlib import Path

from . import common as c
from . import config as config_mod


def checks(cfg: dict, fixtures: Path):
    """Yields (name, ok, detail). ok None means "not needed or not available, but the run can start"."""
    from importlib import metadata
    for p in ("sqlglot", "duckdb", "numpy", "PyYAML"):
        try:
            yield f"package {p}", True, metadata.version(p)
        except metadata.PackageNotFoundError:
            yield f"package {p}", False, "not installed"
    free = shutil.disk_usage(c.REPO_ROOT).free >> 20
    yield "disk", free > cfg["budget"]["disk_mb"], f"{free} MB free, the limit of a run is {cfg['budget']['disk_mb']} MB"
    yield from _builds(fixtures)
    yield from _samples(fixtures)
    if cfg["mode"] in ("pilot", "compare"):
        yield from _development(cfg)
    if cfg["mode"] == "current":
        from .adapters import archive
        try:
            got = archive.build(c.REPO_ROOT / cfg["current"]["binary"])
            yield "current build", got["sha256"] == cfg["current"].get("sha256", got["sha256"]), f"{got['binary']} {cfg['current'].get('version', '')}"
        except OSError as e:
            yield "current build", False, str(e)
    p = cfg["provider"]
    if p["kind"] == "live":
        name = p["params"]["key_env"]
        yield "model credentials", None if not os.environ.get(name) else True, f"{name} is {'set' if os.environ.get(name) else 'not set: model slots will be blocked_provider'}"
    elif p["kind"] == "recorded":
        path = c.REPO_ROOT / p["recorded"]
        yield "recorded answers", path.exists(), c.rel(path)


def _builds(fixtures: Path):
    from .adapters import archive
    from .audit import review
    for x in c.read_json(fixtures)["cases"]:
        for side, b in (x.get("builds") or {}).items():
            path = c.REPO_ROOT / b["path"]
            ok = path.exists() and c.sha256_file(path) == b["sha256"]
            yield f"build {x['id']}/{side}", ok, b["path"] + ("" if ok else ": missing or changed")
    latest = review.latest_build()
    yield "newest archived build", (c.REPO_ROOT / latest["binary"]).exists(), latest["binary"]
    yield "base build", archive.BASE_BUILD.exists(), c.rel(archive.BASE_BUILD)


def _samples(fixtures: Path):
    """Loading a scenario checks template ids, setup digest, input order and fix commit against the fixture."""
    from .harness import scenario
    fx = scenario.load(fixtures)
    for name, make in (("A", scenario.sample_a), ("B", scenario.sample_b), ("C", scenario.sample_c)):
        try:
            plan = make(fx)
            yield f"sample {name}", True, f"{len(plan['setups'])} databases, {sum(len(b) for v in plan['fixed_batches'].values() for b in v)} fixed inputs"
        except (ValueError, KeyError, OSError) as e:
            yield f"sample {name}", False, str(e)
    from .adapters import archive
    b = fx["B"]
    same = archive.rebuilt_pool(b["db_id"], b["input_pool"]["seed"]) == archive.d25_pool(b["db_id"])
    yield "sample B inputs rebuilt from the old seed", same, f"seed {b['input_pool']['seed']}"


def _development(cfg: dict):
    from . import prepare
    try:
        targets, left = prepare.development_targets(cfg["data"], cfg["seed"])
        n = {s: sum(t["split"] == s for t in targets) for s in ("train", "dev")}
        yield "development data", True, f"train {n['train']}, dev {n['dev']}, left out {len(left)}"
    except (ValueError, KeyError, OSError) as e:
        yield "development data", False, str(e)


def fingerprint(path: Path | None, against: Path | None, result: Path | None = None) -> bool:
    from .adapters import archive
    now = archive.fingerprint()
    if path:
        if path.exists():
            raise ValueError(f"{path} exists")
        c.write_json(path, now)
        print(f"{len(now)} archived files -> {path}")
    if not against:
        return True
    old = c.read_json(against)
    changed = sorted(k for k in old if now.get(k) != old[k])
    added = sorted(set(now) - set(old))
    print(f"{'ok  ' if not changed else 'FAIL'} archived files: {len(old)} before, {len(changed)} changed or missing, {len(added)} new")
    if result:
        c.write_json(result, dict(before=len(old), changed=changed, added=added, against=c.rel(against)))
    for k in (changed + added)[:20]:
        print("     ", k)
    return not changed


def main(args) -> int:
    cfg = config_mod.load(args.config)
    bad = 0
    for name, ok, detail in checks(cfg, args.fixtures):
        print(f"{'ok  ' if ok else 'note' if ok is None else 'FAIL'} {name}: {detail}", flush=True)
        bad += ok is False
    if args.fingerprint or args.against:
        bad += not fingerprint(args.fingerprint, args.against, args.result)
    print("ready" if not bad else f"{bad} check(s) failed")
    return int(bad > 0)
