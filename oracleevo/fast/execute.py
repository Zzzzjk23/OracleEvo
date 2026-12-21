"""Runs SQL on one build, caches by content, and executes a batch under one pool version.

This module receives target binaries only. It has no parameter through which a reference build, an expected value or a
label could arrive.
"""
from __future__ import annotations

import time
from collections import Counter, defaultdict
from pathlib import Path

from phase3 import replay_capped

from .. import common as c
from .. import specs
from . import dispatch

STATUS_DECISION = {"sql_error": "execution_error", "timeout": "unknown", "crash": "unknown", "budget": "unknown", "UNKNOWN_EXEC": "unknown"}


def result_hash(rows) -> str | None:
    return None if rows is None else c.digest("rows", list(rows))


class Runner:
    """Executes read-only queries. Each call rebuilds the in-memory database from `setup`, so no state leaks between calls."""

    def __init__(self, capacity: int = 300_000):
        self.cache: dict = {}
        self.capacity = capacity
        self.counts: Counter = Counter()

    def run(self, build: dict, setup_hash: str, setup: list, sqls, phase: str, cached: bool = True, budget: float = 120.0) -> dict:
        """sql -> (status, full hash or None, row count). `phase` is the account the executed statements are charged to."""
        out, todo = {}, []
        for q in sorted(set(sqls), key=lambda t: c.digest("order", t)):
            key = c.digest(build["sha256"], setup_hash, q, c.PROTOCOL)[:32]
            if cached and key in self.cache:
                out[q] = self.cache[key]
                self.counts[phase, "cache_hits"] += 1
            else:
                todo.append((q, key))
        if todo:
            start = time.monotonic()
            got = replay_capped.run_queries_budget(c.program(build), list(setup), [q for q, _ in todo], budget=budget)
            self.counts[phase, "sql"] += len(todo)
            self.counts[phase, "seconds"] += time.monotonic() - start
            for q, key in todo:
                status, rows = got[q]
                out[q] = (status, result_hash(rows), None if rows is None else len(rows))
                if cached and status != "budget":
                    if len(self.cache) >= self.capacity:
                        self.cache.pop(next(iter(self.cache)))
                    self.cache[key] = out[q]
        return out

    def rows(self, build: dict, setup: list, sql: str, phase: str) -> tuple[str, tuple | None]:
        """One query alone on a fresh database, with its rows."""
        self.counts[phase, "sql"] += 1
        return replay_capped.run_queries_budget(c.program(build), list(setup), [sql])[sql]

    def take_counts(self) -> dict:
        """Costs since the last call, as {phase: {metric: amount}}."""
        out: dict = defaultdict(dict)
        for (phase, metric), n in self.counts.items():
            out[phase][metric] = round(n, 6)
        self.counts.clear()
        return dict(out)


def side_status(status: str) -> str:
    return "ok" if status == "ok" else status


def compare(left: tuple, right: tuple) -> str:
    """What the fast loop may conclude from two results of one program. It cannot say whether a shared value is right."""
    for status, _, _ in (left, right):
        if status != "ok":
            return STATUS_DECISION.get(status, "unknown")
    return "equal" if left[1] == right[1] else "alarm"


def run_items(items: list, pool: dict, targets: dict, setups, runner: Runner, *, batch_id: str, placement: str, seed: int,
              max_relations: int, explore_slots: int = 1, cost_mode: str = "units", attempt: int = 0) -> list[dict]:
    """One row per (input, pool member): either an execution or the reason it was skipped."""
    rows, groups = [], defaultdict(list)
    for item in items:
        for d in dispatch.plan(item, pool, seed, max_relations, explore_slots, cost_mode):
            spec = d.pop("spec")
            row = dict(execution_id=c.short("x", batch_id, item["input_id"], spec["revision"], placement, attempt), batch_id=batch_id,
                       input_id=item["input_id"], case_id=item.get("case_id"), target_handle=item["target_handle"], setup_hash=item["setup_hash"],
                       oracle_revision=spec["revision"], exact_id=spec["exact_id"], family=spec["family"], placement=placement,
                       pool_version=pool["version"], attempt=attempt, role=d["role"], pre_reason=d["reason"], decision=d["decision"],
                       sql=None, side_status=None, result_hashes=None, n_rows=None, duration_ms=None, cache_hit=None)
            rows.append(row)
            if d["decision"] != "selected":
                continue
            pair = specs.instantiate(spec, item["slots"])
            if isinstance(pair, str):
                row["decision"] = pair
            else:
                row["sql"] = list(pair)
                groups[item["target_handle"], item["setup_hash"]].append(row)
    for (handle, setup_hash), members in sorted(groups.items()):
        before = runner.counts["fast" if placement == "active" else placement, "sql"]
        start = time.monotonic()
        phase = "fast" if placement == "active" else placement
        got = runner.run(targets[handle], setup_hash, setups(setup_hash), [q for r in members for q in r["sql"]], phase)
        spent = (time.monotonic() - start) * 1000 / len(members)
        fresh = runner.counts[phase, "sql"] - before
        for r in members:
            left, right = (got[q] for q in r["sql"])
            r.update(decision=compare(left, right), side_status=[left[0], right[0]], result_hashes=[left[1], right[1]], n_rows=[left[2], right[2]],
                     duration_ms=round(spent, 3), cache_hit=fresh == 0)
    return rows


def setup_loader(run_dir: Path):
    """setup_hash -> statements, from the run directory, checked against the hash."""
    memo: dict = {}

    def load(setup_hash: str) -> list:
        if setup_hash not in memo:
            setup = c.read_json(Path(run_dir) / "setups" / f"{setup_hash}.json")
            if c.digest("setup", setup) != setup_hash:
                raise ValueError(f"setup {setup_hash[:12]} does not match its name")
            memo[setup_hash] = setup
        return memo[setup_hash]
    return load


def shard_paths(run_dir: Path, folder: str, batch_id: str) -> tuple[Path, Path]:
    base = Path(run_dir) / folder
    return base / f"{batch_id}.jsonl.gz", base / f"{batch_id}.done"


def finished(run_dir: Path, folder: str, batch_id: str, stamp: str) -> dict | None:
    """The marker of an intact shard made from the same input, else None. A shard made from other input is refused."""
    path, mark = shard_paths(run_dir, folder, batch_id)
    if not mark.exists() or not path.exists():
        return None
    info = c.read_json(mark)
    if info["stamp"] != stamp:
        raise ValueError(f"{path.name} was made from different input; refuse to mix")
    if info["sha256"] != c.sha256_file(path):
        raise ValueError(f"{path.name} changed after it was written")
    return info


def save_shard(run_dir: Path, folder: str, batch_id: str, stamp: str, rows: list, **extra) -> dict:
    path, mark = shard_paths(run_dir, folder, batch_id)
    c.write_jsonl(path, rows)
    info = dict(stamp=stamp, sha256=c.sha256_file(path), rows=len(rows), batch_id=batch_id, **extra)
    c.write_json(mark, info)
    return info


_RUNNER: Runner | None = None


def shared_runner() -> Runner:
    """One runner per worker process, so its cache survives between batches."""
    global _RUNNER
    if _RUNNER is None:
        _RUNNER = Runner()
    return _RUNNER


def forget_runner() -> None:
    """The next user of this process starts with an empty result cache."""
    global _RUNNER
    _RUNNER = None


def run_batch(run_dir: str, batch_id: str) -> dict:
    """Worker entry. Reads the immutable batch and its pool version from disk, writes one shard, returns its marker."""
    run_dir = Path(run_dir)
    batch = c.read_json(run_dir / "batches" / f"{batch_id}.json")
    pool = c.read_json(run_dir / "pools" / f"pool_v{batch['pool_version']}.json")
    stamp = c.digest("batch", batch, pool["digest"])
    info = finished(run_dir, "executions", batch_id, stamp)
    if info is None:
        runner = shared_runner()
        runner.take_counts()
        start = time.time()
        targets = c.read_json(run_dir / "targets.json")
        rows = run_items(batch["items"], pool, targets, setup_loader(run_dir), runner, batch_id=batch_id, placement="active", seed=batch["seed"],
                         max_relations=batch["max_relations"], explore_slots=batch["explore_slots"], cost_mode=batch["cost_mode"])
        info = save_shard(run_dir, "executions", batch_id, stamp, rows, pool_version=pool["version"], decisions=dict(Counter(r["decision"] for r in rows)),
                          costs=runner.take_counts(), started=start, ended=time.time())
    c.crash_point("shard_written")
    return info
