"""Configuration: defaults, YAML file, command-line overrides, checks, digest."""
from __future__ import annotations

import copy
from pathlib import Path

import yaml

from . import common as c

DEFAULTS = {
    "schema": "oracleevo.config.1", "mode": None, "seed": 20261220, "schedule": "barrier", "rounds": 2,
    "data": {"train_folds": [0, 1, 2, 3], "dev_folds": [4], "use_d25_for_dev": True, "regression_bugs": 12, "cases_per_bug": 3,
             "exclude_targets": ["mech2:sqlite3ExprCollSeq#016", "sqlite-0137"], "exclude_functions": ["sqlite3ExprCollSeq"], "max_targets": None},
    "fast": {"workers": 2, "max_relations": 5, "explore_slots": 1, "new_inputs_per_round": 500, "batch_size": 50, "inputs_per_group": 10, "archive_share": 0.5,
             "cost_mode": "units", "final_new_inputs": 100, "slow_starts_after": 0.5},
    "audit": {"rate": 0.05, "max_witnesses": 5, "max_review_backlog": 40},
    "bank": {"gap": 10, "regression": 5, "new": 5, "fill": True},
    "slow": {"portfolio": 0, "cards_per_round": 2, "slots": {"reuse": 1, "compose": 1, "llm": 3}, "jobs": 4, "explore_when_idle": True, "new_cases_per_round": 5, "delay_seconds": 0,
             "shadow_inputs": 96, "shadow_min_inputs": 32, "shadow_min_states": 2},
    "pool": {"max_members": 12},
    "switches": {"feedback": True, "history": True, "expand_cases": True, "reuse": True, "llm": "iterative", "pool_updates": True},
    "provider": {"kind": "none"},
    "budget": {"wall_seconds": 3600, "reserve_seconds": 600, "sql": 60_000_000, "input_tokens": 200_000, "output_tokens": 60_000, "disk_mb": 4096},
    "compare": {}, "current": {}, "replay": {},
}
MODES = ("replay", "pilot", "current", "compare")


class ConfigError(ValueError):
    pass


def merge(base: dict, extra: dict, path: str = "") -> dict:
    """Deep merge that refuses unknown keys outside the free-form sections, so that a typo cannot silently do nothing."""
    out = copy.deepcopy(base)
    for k, v in (extra or {}).items():
        free = path.split(".")[0] in ("provider", "compare", "current", "replay")
        if k not in out and not free:
            raise ConfigError(f"unknown setting {path + '.' if path else ''}{k}")
        out[k] = merge(out[k], v, f"{path}.{k}".strip(".")) if isinstance(out.get(k), dict) and isinstance(v, dict) and (not free or out[k]) else copy.deepcopy(v)
    return out


def load(path, overrides: dict | None = None) -> dict:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return check(merge(merge(DEFAULTS, raw), overrides or {}))


def check(cfg: dict) -> dict:
    if cfg["mode"] not in MODES:
        raise ConfigError(f"mode must be one of {MODES}")
    if cfg["schedule"] not in ("barrier", "async"):
        raise ConfigError("schedule must be barrier or async")
    if cfg["switches"]["llm"] not in ("iterative", "static", "none"):
        raise ConfigError("switches.llm must be iterative, static or none")
    p = cfg["provider"]
    if p["kind"] == "recorded" and cfg["mode"] not in ("replay", "compare"):
        raise ConfigError("recorded answers are accepted in replay and rehearsal runs only")
    if p["kind"] == "recorded" and not p.get("recorded"):
        raise ConfigError("provider.recorded names no file")
    if p.get("by_order") and cfg["mode"] != "compare":
        raise ConfigError("answers by order are accepted in a comparison rehearsal only")
    if p["kind"] == "live":
        missing = [k for k in ("params", "max_requests") if k not in p]
        if missing:
            raise ConfigError(f"live provider lacks {missing}")
    if cfg["fast"]["max_relations"] < 1 or cfg["pool"]["max_members"] < 1:
        raise ConfigError("budgets must be positive")
    return cfg


def digest(cfg: dict) -> str:
    """Everything that can change a decision. Wall-clock limits and worker counts are left out on purpose."""
    body = copy.deepcopy(cfg)
    for section, key in (("budget", "wall_seconds"), ("budget", "reserve_seconds"), ("fast", "workers"), ("slow", "jobs")):
        body[section].pop(key, None)
    return c.digest("config", body)
