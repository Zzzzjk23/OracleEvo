"""Run phase3/replay.py with a wall-clock budget per (mutant, database) on the mutant side.

Why: some R-only (mutant, database) pairs hang on most statements. The original chunk-and-bisect executor
isolates each hanging statement with a 2.5 s timeout, so one such pair can take ~a day (16k statements).
This driver leaves phase3/replay.py byte-for-byte unchanged (its hash is part of every shard fingerprint)
and patches, in this process and its forked workers only:

* run_queries_ex for mutant binaries (never the reference build): identical chunking and bisection, but once
  BUDGET seconds have elapsed for that call, every statement not yet resolved gets status "budget" and no
  result (it counts as an undefined mutant side, MUT_UNKNOWN, exactly like a timeout);
* fingerprint: adds this file's sha256 and the budget, so shards made here are distinguishable and only
  resume under the same driver;
* collect: records the guard and the per-mutant number of budget-marked statements in db_meta.json.

    python phase3/replay_capped.py run --jobs 3 --resume --only-db sqlite-0050 sqlite-0077 sqlite-0143
"""
from __future__ import annotations

import sys
import time
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from phase3 import common, replay  # noqa: E402

BUDGET = 600.0
GUARD = dict(driver="phase3/replay_capped.py", sha256=common.sha256_file(Path(__file__)), budget_seconds=BUDGET)
_original = replay.run_queries_ex
_budget_hits: Counter = Counter()


def run_queries_budget(binary, setup, queries, budget=BUDGET, clock=time.monotonic):
    """Same as replay.run_queries_ex (and rescore.run_queries) until the budget is spent."""
    from phase2 import rescore
    from tools import canon
    from tools.run_sql import run_sql

    out = {}
    deadline = clock() + budget

    def go(block, timeout):
        if clock() > deadline:
            for q in block:
                out[q] = "budget", None
            return
        r = run_sql(binary, [*setup, *block], timeout=timeout)
        if r.timed_out or r.returncode is None or r.returncode < 0:
            if len(block) == 1:
                status = "timeout" if r.timed_out else "crash" if r.returncode is not None else "UNKNOWN_EXEC"
                out[block[0]] = status, None
                return
            half = len(block) // 2
            shorter = timeout / 2 if timeout > 4 else timeout
            go(block[:half], shorter)
            go(block[half:], shorter)
            return
        for i, q in enumerate(block, len(setup)):
            out[q] = (("sql_error", None) if r.errors[i] else
                      ("ok", tuple(sorted(canon.rows(r.per_statement[i])))))

    for start in range(0, len(queries), rescore.CHUNK):
        go(queries[start:start + rescore.CHUNK], rescore.CHUNK_TIMEOUT)
    return out


def _patched(binary, setup, queries):
    if Path(binary).name == "base_sqlite3":
        return _original(binary, setup, queries)
    got = run_queries_budget(binary, setup, queries)
    n = sum(status == "budget" for status, _ in got.values())
    if n:
        _budget_hits[binary] += n
    return got


_fingerprint = replay.fingerprint
_collect = replay.collect


def _fp(db, jobs, inputs):
    return _fingerprint(db, jobs, dict(inputs, guard=GUARD))


def _collect_with_guard(con, db, jobs, *args, **kw):
    _budget_hits.clear()
    meta, summary = _collect(con, db, jobs, *args, **kw)
    by_id = {j["binary"]: j["mutant_id"] for j in jobs}
    meta["guard"] = dict(GUARD, budget_statements={by_id[b]: n for b, n in sorted(_budget_hits.items())})
    return meta, summary


def install():
    replay.run_queries_ex = _patched
    replay.fingerprint = _fp
    replay.collect = _collect_with_guard


if __name__ == "__main__":
    install()
    raise SystemExit(replay.main(sys.argv[1:]))
