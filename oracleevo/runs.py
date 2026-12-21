"""A run: one directory, one configuration, one or more arms. Creates it, drives its arms, resumes it."""
from __future__ import annotations

import os
import platform
import subprocess
import sys
import time
from importlib import metadata
from pathlib import Path

from . import common as c
from . import config as config_mod
from . import prepare
from .controller import Arm, provider_ready
from .memory import State

OK, WAITING, BLOCKED = 0, 3, 4
PACKAGES = ("sqlglot", "duckdb", "pandas", "numpy", "PyYAML", "pytest")


class RunExists(ValueError):
    pass


def git_facts() -> dict:
    """Commit and a digest of uncommitted changes. Names of changed files only, no content."""
    def git(*args) -> str:
        return subprocess.run(["git", "-c", "safe.directory=*", "-C", str(c.REPO_ROOT), *args], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    diff, status = git("diff", "HEAD", "--", "oracleevo", "configs", "phase2", "phase3"), git("status", "--porcelain", "--", "oracleevo", "configs", "phase2", "phase3")
    return dict(commit=git("rev-parse", "HEAD").strip() or None, branch=git("rev-parse", "--abbrev-ref", "HEAD").strip() or None, changed=status.splitlines(), diff_digest=c.digest("diff", diff))


def versions() -> dict:
    out = dict(python=platform.python_version(), platform=platform.platform())
    for p in PACKAGES:
        try:
            out[p] = metadata.version(p)
        except metadata.PackageNotFoundError:
            out[p] = None
    return out


def create(run_id: str, cfg: dict, arms: list, splits: dict, **extra) -> Path:
    """Refuses an id that was used before. Writes the frozen facts of the run."""
    root = c.run_dir_of(run_id)
    if root.exists():
        raise RunExists(f"run {run_id} exists; use resume, or choose another id")
    root.mkdir(parents=True)
    p = cfg["provider"]
    c.write_json(root / "manifest.json", dict(schema="oracleevo.manifest.1", run_id=run_id, mode=cfg["mode"], seed=cfg["seed"], created=time.time(), arms=arms, config=cfg,
                                              config_digest=config_mod.digest(cfg), git=git_facts(), code=c.code_hashes(), dependencies=versions(), protocol=c.PROTOCOL,
                                              provider=dict(kind=p["kind"], model=(p.get("params") or {}).get("model"), key_env=(p.get("params") or {}).get("key_env")),
                                              splits_digest=c.digest("splits", splits), **extra))
    c.write_json(root / "splits.json", splits)
    c.write_json(root / "budget.json", dict(cfg["budget"], rounds=cfg["rounds"], new_inputs=cfg["rounds"] * cfg["fast"]["new_inputs_per_round"] + cfg["fast"]["final_new_inputs"],
                                            proposal_slots=cfg["rounds"] * cfg["slow"]["cards_per_round"] * sum(cfg["slow"]["slots"].values()), max_requests=p.get("max_requests", 0)))
    return root


def open_run(run_id: str) -> tuple[Path, dict]:
    root = c.run_dir_of(run_id)
    if not (root / "manifest.json").exists():
        raise ValueError(f"no run {run_id}")
    m = c.read_json(root / "manifest.json")
    now = c.code_hashes()
    changed = sorted(k for k in set(now) | set(m["code"]) if now.get(k) != m["code"].get(k))
    if changed:
        raise ValueError(f"code changed since the run started ({', '.join(changed[:5])}); start a new run")
    return root, m


def drive(root: Path, run_id: str, arm: str, cfg: dict, plan: dict | None) -> str:
    """Runs one arm to its end, or continues it. Status is recorded after every arm."""
    folder = root / "arms" / arm
    if not (folder / "config.json").exists():
        c.write_json(folder / "config.json", cfg)
    a = Arm(folder, c.read_json(folder / "config.json"), arm, run_id, plan)
    try:
        if a.st.has("finished", "run"):
            status = a.st.get_event("finished", "run")["payload"]["status"]
        else:
            status = a.run()
        blocked = a.st.count("requests", "status='blocked_provider'") and cfg["provider"]["kind"] == "live"
    finally:
        a.st.close()
    set_status(root, arm, "blocked_provider" if blocked else status)
    return "blocked_provider" if blocked else status


def set_status(root: Path, arm: str, status: str) -> None:
    path = root / "status.json"
    s = c.read_json(path) if path.exists() else dict(arms={})
    s["arms"][arm] = status
    values = set(s["arms"].values())
    s["status"] = next((x for x in ("waiting_for_import", "blocked_provider") if x in values), "finished_within_limits" if "finished_within_limits" in values else "finished")
    c.write_json(path, s)


def exit_code(root: Path) -> int:
    s = c.read_json(root / "status.json")["status"]
    return {"waiting_for_import": WAITING, "blocked_provider": BLOCKED}.get(s, OK)


# ---------------------------------------------------------------- production modes
def data_plan(cfg: dict) -> tuple[dict, dict]:
    return prepare.current(cfg) if cfg["mode"] == "current" else prepare.development(cfg)


def arm_configs(cfg: dict) -> dict:
    """arm -> configuration. A pilot has one arm, B5. A comparison has the arms named in its file."""
    if cfg["mode"] != "compare":
        return {"B5" if cfg["mode"] == "pilot" else "current": cfg}
    out = {}
    for name in cfg["compare"]["arms"]:
        for rep in range(cfg["compare"].get("repeats", 1)):
            own = config_mod.merge(cfg, cfg["compare"]["definitions"][name])
            own["seed"] = cfg["seed"] + rep                          # the same seeds for every arm, so repeats are paired
            out[name if cfg["compare"].get("repeats", 1) == 1 else f"{name}-s{rep + 1}"] = config_mod.check(own)
    return out


def start(run_id: str, cfg: dict) -> Path:
    why = provider_ready(cfg)
    if why:
        print(f"blocked_provider: {why}. The run continues without model answers.", file=sys.stderr)
    plan, splits = data_plan(cfg)
    arms = arm_configs(cfg)
    root = create(run_id, cfg, list(arms), splits)
    for arm, own in arms.items():
        print(f"arm {arm}", flush=True)
        print(f"arm {arm}: {drive(root, run_id, arm, own, plan)}", flush=True)
    return root


def resume(run_id: str) -> Path:
    """Continues every unfinished arm from its own files. Data is prepared again only for arms that never started."""
    root, m = open_run(run_id)
    plan = None
    for arm, own in arm_configs(m["config"]).items():
        folder = root / "arms" / arm
        if plan is None and not (folder / "private" / "plan.json").exists():
            plan = data_plan(m["config"])[0]
        print(f"arm {arm}: {drive(root, run_id, arm, own, plan)}", flush=True)
    return root


def export_answers(run_id: str, arm: str, out: Path) -> int:
    """Copies the received answers of one arm, in order, into a recording for rehearsals. Never used by a live run."""
    if out.exists():
        raise ValueError(f"{out} exists")
    st = State(c.run_dir_of(run_id) / "arms" / arm / "state.sqlite", readonly=True)
    try:
        ids = [e["key"] for e in st.events("response") if e["payload"]["status"] == "received"]
    finally:
        st.close()
    folder = c.run_dir_of(run_id) / "arms" / arm
    rows = []
    for rid in ids:
        a, q = c.read_json(folder / "responses" / f"{rid}.json"), c.read_json(folder / "requests" / f"{rid}.json")
        rows.append(dict(label=f"{run_id}/{arm}/{rid}", match=q["match"], content=a["content"], model=f"recorded from {a['model']}", original_usage=a["usage"]))
    c.write_json(out, dict(source=dict(run_id=run_id, arm=arm), entries=rows))
    return len(rows)


def child_environment(**extra) -> dict:
    return {**{k: v for k, v in os.environ.items() if k != "ORACLEEVO_CRASH_AT"}, **extra}
