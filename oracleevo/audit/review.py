"""Independent review of fast-loop rows: reference side, repeats, neutral check, second opinion and reduction.

Four-sided outcomes follow the archived 3.5 rule (`phase3.exp35.score.outcome`). Without a reference build an equal row
stays unaudited and an alarm stays `suspected`.
"""
from __future__ import annotations

import time
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

from phase2 import falsifier, oracle as old_oracle, rescore
from phase3.exp35 import score

from .. import common as c
from ..fast import execute

RESOLUTION = {"Hit": "true_error", "F1": "clean", "F2": "shared_error", "ref_unknown": "undecidable", "target_unknown": "undecidable"}


def r2_differs(setup: list, lhs: str, rhs: str) -> bool | None:
    """The reference semantics R2. None when it does not support the statements."""
    from refsem.engine import Database
    try:
        engine = Database()
        for s in setup:
            engine.execute(s.rstrip().rstrip(";") + ";")
        a, b = engine.execute(lhs + ";"), engine.execute(rhs + ";")
    except Exception:  # noqa: BLE001 - unsupported syntax and internal errors both mean "no opinion"
        return None
    return sorted(map(repr, a)) != sorted(map(repr, b))


@lru_cache(maxsize=1)
def latest_build() -> dict:
    """The newest archived SQLite build, also used by the falsifier."""
    path = c.REPO_ROOT / "builds" / falsifier.LATEST / "sqlite3"
    return dict(binary=c.rel(path), sha256=c.sha256_file(path))


def adjudicate_alarm(setup: list, pair, reference: dict) -> dict:
    """Why does the relation fail on the reference build? Two independent witnesses are asked.

    invalid     R2 also sees a difference: the relation is wrong, a confirmed counterexample
    old_bug     an old reference fails, the newest build holds: the reference itself is suspect, only this scope is vetoed
    suspected   nobody can settle it: quarantine, never a confirmed false alarm
    """
    repeat = [old_oracle.holds(c.program(reference), setup, tuple(pair)) for _ in range(2)]
    if repeat != [False, False]:
        return dict(kind="unstable", r2=None, latest=None, repeats=repeat)
    r2 = r2_differs(setup, *pair)
    latest = latest_build()
    holds_latest = False if latest["sha256"] == reference["sha256"] else old_oracle.holds(c.program(latest), setup, tuple(pair))
    kind = "invalid" if r2 is True else "old_bug" if holds_latest is True else "suspected"
    return dict(kind=kind, r2=r2, latest=holds_latest, repeats=repeat)


def confirm(target: dict, reference: dict, setup: list, pair) -> bool:
    """Two clean repeats on both programs, the archived confirmation rule."""
    return rescore.confirm(c.program(target), c.program(reference), setup, tuple(pair))


def repeats(target: dict, reference: dict, setup: list, pair) -> list[dict]:
    """Two clean repeats on both programs, kept as statuses and hashes so that anybody can judge them again."""
    from phase3.exp35fgh.engine import holds_detail
    out = []
    for _ in range(2):
        got = {name: holds_detail(c.program(b), setup, tuple(pair)) for name, b in (("reference", reference), ("target", target))}
        out.append({name: [[s, None if rows is None else c.digest("rows", [list(r) if isinstance(r, tuple) else r for r in rows])] for s, rows in v] for name, v in got.items()})
    return out


def repeated_hit(runs: list) -> bool:
    """`rescore.confirm` on stored repeats: the reference side holds and the target side does not, every time."""
    ok = lambda v: all(s == "ok" for s, _ in v)  # noqa: E731
    return len(runs) == 2 and all(ok(r["reference"]) and ok(r["target"]) and r["reference"][0] == r["reference"][1] and r["target"][0] != r["target"][1] for r in runs)


def repeated_shared_error(runs: list) -> bool:
    """Each program agrees with itself and disagrees with the other, with the same values both times."""
    ok = lambda v: all(s == "ok" for s, _ in v)  # noqa: E731
    return len(runs) == 2 and runs[0] == runs[1] and all(ok(r["reference"]) and ok(r["target"]) and r["reference"][0] == r["reference"][1] and r["target"][0] == r["target"][1]
                                                        and r["reference"][0] != r["target"][0] for r in runs)


@lru_cache(maxsize=20000)
def neutral(lhs: str, rhs: str, target: str, reference: str) -> bool:
    """True when the template also fires on queries unrelated to any bug, so the failure is written into the template."""
    return falsifier.catches_neutral(old_oracle.Oracle("candidate", ((lhs, rhs),)), c.program(target), c.program(reference))


def sampled(input_id: str, rate: float, seed: int) -> bool:
    """Fixed before execution: depends on the input id and the seed only, never on a result."""
    return c.fraction("audit", seed, input_id) < rate


def _sides(got: dict, pair) -> list:
    return [got[q] for q in pair]


def review_rows(rows: list, templates: dict, registry: dict, setups, runner: execute.Runner, *, audit: str, rate: float, seed: int) -> list[dict]:
    """`audit` is 'all' or 'sample'. Alarms are always reviewed."""
    groups = defaultdict(list)
    for r in rows:
        if r["decision"] == "alarm" or (r["decision"] == "equal" and (audit == "all" or sampled(r["input_id"], rate, seed))):
            groups[r["target_handle"], r["setup_hash"]].append(r)
        elif audit == "all" and r["decision"] in ("unknown", "execution_error"):
            groups[r["target_handle"], r["setup_hash"]].append(r)
    out = []
    for (handle, setup_hash), members in sorted(groups.items()):
        info, setup = registry[handle], setups(setup_hash)
        if not info.get("reference"):
            out += [_without_reference(r, info, setup, runner) for r in members if r["decision"] == "alarm"]
            continue
        got = runner.run(info["reference"], setup_hash, setup, [q for r in members for q in r["sql"]], "audit")
        for r in members:
            ref = _sides(got, r["sql"])
            tgt = list(zip(r["side_status"], r["result_hashes"], r["n_rows"]))
            outcome = score.outcome(*((s, h) for s, h, _ in (*ref, *tgt)))
            row = _blank(r, "reference", outcome)
            row["reference_status"], row["reference_hashes"] = [s for s, _, _ in ref], [h for _, h, _ in ref]
            row["resolution"] = RESOLUTION.get(outcome, "undecidable")
            if outcome == "Hit":
                spec = templates[r["oracle_revision"]]
                row["repeat_results"] = repeats(info["target"], info["reference"], setup, r["sql"])
                row["confirmed"] = repeated_hit(row["repeat_results"])
                runner.counts["confirm", "sql"] += 8
                row["neutral"] = neutral(spec["lhs"], spec["rhs"], info["target"]["binary"], info["reference"]["binary"])
                row["resolution"] = "template_bound" if row["neutral"] else "true_error" if row["confirmed"] else "unstable"
            elif outcome == "F2":
                row["repeat_results"] = repeats(info["target"], info["reference"], setup, r["sql"])
                row["confirmed"] = repeated_shared_error(row["repeat_results"])
                runner.counts["confirm", "sql"] += 8
            elif outcome == "ref_alarm":
                row["adjudication"] = adjudicate_alarm(setup, r["sql"], info["reference"])
                runner.counts["confirm", "sql"] += 6
                row["resolution"] = {"invalid": "false_alarm", "old_bug": "reference_suspect"}.get(row["adjudication"]["kind"], "unresolved")
            out.append(row)
    return out


def _blank(r: dict, verifier: str, outcome: str | None) -> dict:
    return dict(review_id=c.short("rev", r["execution_id"], verifier), execution_id=r["execution_id"], batch_id=r["batch_id"], input_id=r["input_id"],
                case_id=r.get("case_id"), target_handle=r["target_handle"], setup_hash=r["setup_hash"], oracle_revision=r["oracle_revision"],
                pool_version=r["pool_version"], fast_decision=r["decision"], verifier=verifier, scope="this input", outcome=outcome, confirmed=None, neutral=None, repeat_results=None,
                reference_status=None, reference_hashes=None, adjudication=None, resolution=None, sql=r["sql"])


def _without_reference(r: dict, info: dict, setup: list, runner) -> dict:
    """No trusted answer exists. Repeat on the same build and ask R2; the result is never an error count."""
    binary = c.program(info["target"])
    repeats = [old_oracle.holds(binary, setup, tuple(r["sql"])) for _ in range(2)]
    runner.counts["confirm", "sql"] += 4
    row = _blank(r, "refsem", None)
    r2 = r2_differs(setup, *r["sql"])
    row["adjudication"] = dict(kind="no_reference", r2=r2, repeats=repeats)
    row["confirmed"] = repeats == [False, False]
    row["resolution"] = "unstable" if not row["confirmed"] else "false_alarm" if r2 is True else "suspected"
    return row


def witness_rows(reviews: list, extra: int) -> list:
    """The reviews to pack: one per target and resolution, always, then up to `extra` further relations that fired as well."""
    wanted = [r for r in reviews if r["resolution"] in ("true_error", "suspected", "false_alarm")]
    first, more = {}, {}
    for r in wanted:
        key = (r["target_handle"], r["resolution"])
        if key in first:
            if r["oracle_revision"] != first[key]["oracle_revision"]:
                more.setdefault((*key, r["oracle_revision"]), r)
        else:
            first[key] = r
    return [*first.values(), *list(more.values())[:extra]]


def review_batch(run_dir: str, batch_id: str) -> dict:
    """Worker entry. Reads one finished execution shard, writes one review shard and the witnesses it produced."""
    from . import minimize
    run_dir = Path(run_dir)
    batch = c.read_json(run_dir / "batches" / f"{batch_id}.json")
    path, mark = execute.shard_paths(run_dir, "executions", batch_id)
    executed = c.read_json(mark)
    stamp = c.digest("review", executed["sha256"], batch["audit"], batch["audit_rate"])
    info = execute.finished(run_dir, "reviews", batch_id, stamp)
    if info is not None:
        return info
    rows = c.read_jsonl(path)
    pool = c.read_json(run_dir / "pools" / f"pool_v{batch['pool_version']}.json")
    templates = {m["revision"]: m["spec"] for m in pool["members"]}
    registry, setups, runner = c.read_json(run_dir / "private" / "registry.json"), execute.setup_loader(run_dir), execute.shared_runner()
    runner.take_counts()
    start = time.time()
    reviews = review_rows(rows, templates, registry, setups, runner, audit=batch["audit"], rate=batch["audit_rate"], seed=batch["seed"])
    inputs = {i["input_id"]: i for i in batch["items"]}
    for r in witness_rows(reviews, batch.get("max_witnesses", 5)):
        w = minimize.witness(r, inputs[r["input_id"]], templates[r["oracle_revision"]], registry[r["target_handle"]], setups(r["setup_hash"]), runner)
        c.write_json(run_dir / "witnesses" / f"{w['witness_id']}.json", w)
        r["witness_id"] = w["witness_id"]
    return execute.save_shard(run_dir, "reviews", batch_id, stamp, reviews, pool_version=batch["pool_version"], outcomes=dict(Counter(str(r["outcome"]) for r in reviews)),
                              resolutions=dict(Counter(r["resolution"] for r in reviews)), costs=runner.take_counts(), started=start, ended=time.time())
