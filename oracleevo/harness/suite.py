"""The acceptance suite: scenarios A, B and C, the arm without feedback, three crashes, and the archived panels of sample A.

It writes raw results only. Whether they are right is decided by `oracleevo.verify`, which reads the fixture again.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from .. import common as c
from .. import runs, specs
from ..adapters import archive
from ..slow import panel as panels
from . import scenario

ORDER = ("A", "A_nofeedback", "B", "C", *scenario.CRASHES)


def start(run_id: str, cfg: dict, fixtures: Path) -> Path:
    splits = dict(rule="fixed samples; not a measurement", arms=list(ORDER), independent=[])
    root = runs.create(run_id, cfg, list(ORDER), splits, fixtures=dict(path=c.rel(fixtures), sha256=c.sha256_file(fixtures)))
    return go(root, run_id, cfg, fixtures)


def resume(run_id: str) -> Path:
    root, m = runs.open_run(run_id)
    fixtures = c.REPO_ROOT / m["fixtures"]["path"]
    if c.sha256_file(fixtures) != m["fixtures"]["sha256"]:
        raise ValueError("the fixture file changed since the run started")
    return go(root, run_id, m["config"], fixtures)


def go(root: Path, run_id: str, cfg: dict, fixtures: Path) -> Path:
    arms = scenario.arms(cfg, fixtures, root)
    for arm in ORDER:
        own, plan = arms[arm]
        if arm in scenario.CRASHES:
            crash(root, run_id, arm, own, plan)
        else:
            runs.drive(root, run_id, arm, own, plan)
        print(f"arm {arm}: {c.read_json(root / 'status.json')['arms'][arm]}", flush=True)
    if not (root / "harness" / "panels_A.json").exists():
        c.write_json(root / "harness" / "panels_A.json", archived_panels(scenario.load(fixtures)))
    return root


def crash(root: Path, run_id: str, arm: str, cfg: dict, plan: dict) -> None:
    """First process dies at the injected point, the second one continues from what is on disk."""
    folder, note = root / "arms" / arm, root / "harness" / f"{arm}.json"
    if not note.exists():
        c.write_json(folder / "config.json", cfg)
        runs.Arm(folder, cfg, arm, run_id, plan).st.close()          # data only; the loop has not started
        command = [sys.executable, "-m", "oracleevo", "run-arm", "--run-id", run_id, "--arm", arm]
        first = subprocess.run(command, env=runs.child_environment(ORACLEEVO_CRASH_AT=scenario.CRASHES[arm]), cwd=c.REPO_ROOT, capture_output=True, text=True)
        left = dict(requests=len(list((folder / "requests").glob("*.json"))), responses=len(list((folder / "responses").glob("*.json"))), shards=len(list((folder / "executions").glob("*.done"))),
                    pools=sorted(p.stem for p in (folder / "pools").glob("pool_v*.json")), active=(c.read_json(folder / "pools/ACTIVE.json")["version"] if (folder / "pools/ACTIVE.json").exists() else None))
        second = subprocess.run(command, env=runs.child_environment(), cwd=c.REPO_ROOT, capture_output=True, text=True)
        c.write_json(note, dict(arm=arm, point=scenario.CRASHES[arm], first_exit=first.returncode, after_crash=left, second_exit=second.returncode, error=second.stderr[-2000:]))
    runs.drive(root, run_id, arm, cfg, None)


def archived_panels(fx: dict) -> dict:
    """Both relations of sample A on all 610 archived inputs, each executed now on both programs."""
    a = fx["A"]
    target = archive.g122({a["target_id"]})[0]
    handle, setups = specs.handle_of(a["target_id"]), {db: archive.setup_of(db) for db in target["inputs"]}
    hashes = {db: archive.setup_hash(s) for db, s in setups.items()}
    back = {h: setups[db] for db, h in hashes.items()}
    grid = panels.make("fixture", {handle: {hashes[db]: list(q) for db, q in target["inputs"].items()}}, {hashes[db]: q for db, q in target["inputs"].items()}, {h: db for db, h in hashes.items()})
    registry = {handle: {k: archive.build(c.REPO_ROOT / x["path"]) for k, x in a["builds"].items()}}
    old, new = (specs.make_spec(n, a[k]["lhs"], a[k]["rhs"]) for n, k in (("seed", "seed_template"), ("recorded", "recorded_proposal")))
    got = panels.evaluate([old, new], grid, registry, back.__getitem__, keep_codes=True)
    return dict(target_id=a["target_id"], old=got["verdicts"][old["revision"]][handle], new=got["verdicts"][new["revision"]][handle], costs=got["costs"])
