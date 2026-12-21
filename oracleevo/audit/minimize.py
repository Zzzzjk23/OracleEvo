"""Reduces a reviewed alarm and packs it as a replayable witness.

Order: setup statements, then rows inside multi-row INSERTs, then the query slots. Each step must keep the same verdict
on the same program(s); a step that does not is undone.
"""
from __future__ import annotations

import re

from phase2 import oracle as old_oracle

from .. import common as c
from .. import pre, specs

MAX_CHECKS = 120


class Judge:
    """Same verdict means: the target still breaks the relation, and the reference still holds it when there is one.

    For a false alarm the program under test is the reference itself, which must keep breaking the relation.
    """

    def __init__(self, info: dict, resolution: str, runner):
        self.info, self.resolution, self.runner, self.checks = info, resolution, runner, 0

    def __call__(self, setup: list, pair) -> bool:
        if self.checks >= MAX_CHECKS or not isinstance(pair, tuple):
            return False
        self.checks += 1
        self.runner.counts["minimize", "sql"] += 2
        target = str(c.REPO_ROOT / self.info["target"]["binary"])
        reference = self.info.get("reference")
        if self.resolution == "false_alarm" and reference:
            return old_oracle.holds(c.program(reference), setup, pair) is False
        if old_oracle.holds(target, setup, pair) is not False:
            return False
        if reference:
            self.runner.counts["minimize", "sql"] += 2
            return old_oracle.holds(c.program(reference), setup, pair) is True
        return True


def drop_statements(setup: list, pair, judge) -> list:
    """Last statement first. Statements that others depend on make the query fail, which changes the verdict."""
    kept = list(setup)
    for i in range(len(kept) - 1, -1, -1):
        trial = kept[:i] + kept[i + 1:]
        if judge(trial, pair):
            kept = trial
    return kept


def split_values(stmt: str) -> tuple[str, list[str]] | None:
    """'INSERT ... VALUES' head and its row texts, or None when the statement is something else."""
    from phase2.query_parts import mask
    m = re.match(r"\s*INSERT\b.*?\bVALUES\s*", mask(stmt), re.I | re.S)
    if not m:
        return None
    masked, rows, depth, start = mask(stmt), [], 0, None
    for i in range(m.end(), len(stmt)):
        ch = masked[i]
        if ch == "(":
            depth += 1
            start = i if depth == 1 else start
        elif ch == ")":
            depth -= 1
            if depth == 0:
                rows.append(stmt[start:i + 1])
        elif depth == 0 and ch not in ", \n\t;":
            return None                                  # ON CONFLICT, RETURNING: leave such statements alone
    return (stmt[:m.end()].rstrip() + " ", rows) if len(rows) > 1 else None


def drop_rows(setup: list, pair, judge) -> list:
    kept = list(setup)
    for i, stmt in enumerate(setup):
        parts = split_values(stmt)
        if not parts:
            continue
        head, rows = parts
        for j in range(len(rows) - 1, -1, -1):
            if len(rows) == 1:
                break
            trial = rows[:j] + rows[j + 1:]
            changed = [*kept[:i], head + ", ".join(trial), *kept[i + 1:]]
            if judge(changed, pair):
                kept, rows = changed, trial
    return kept


def simpler_slots(slots: dict) -> list[dict]:
    """Smaller versions of the same input, each changing one slot."""
    out = []
    p = slots.get("p")
    if p:
        out.append({k: v for k, v in slots.items() if k != "p"})
        m = re.fullmatch(r"\s*\((.*)\)\s+(?:AND|OR)\s+\((.*)\)\s*", p, re.S)
        if m:
            out += [{**slots, "p": m.group(1)}, {**slots, "p": m.group(2)}]
    if slots["cols"] != "*":
        out.append({**slots, "cols": "*"})
        if "," in slots["cols"] and "(" not in slots["cols"]:
            out += [{**slots, "cols": x.strip()} for x in slots["cols"].split(",")]
    return out


def simplify_query(setup: list, slots: dict, spec: dict, judge) -> dict:
    for _ in range(4):
        for trial in simpler_slots(slots):
            if pre.check(spec["pre"], trial) is None and judge(setup, specs.instantiate(spec, trial)):
                slots = trial
                break
        else:
            return slots
    return slots


def reduce(setup: list, slots: dict, spec: dict, info: dict, resolution: str, runner) -> dict:
    judge = Judge(info, resolution, runner)
    pair = specs.instantiate(spec, slots)
    if not judge(setup, pair):
        return dict(reproduced=False, setup=setup, slots=slots, sql=list(pair), checks=judge.checks)
    small = drop_rows(drop_statements(setup, pair, judge), pair, judge)
    slots = simplify_query(small, slots, spec, judge)
    pair = specs.instantiate(spec, slots)
    return dict(reproduced=True, setup=small, slots=slots, sql=list(pair), checks=judge.checks)


def signature(handle: str, setup: list, sql) -> str:
    """Two alarms with the same instantiated pair on the same program and data are one finding."""
    return c.digest("finding", handle, setup, sorted(sql))


def witness(review: dict, item: dict, spec: dict, info: dict, setup: list, runner) -> dict:
    small = reduce(list(setup), dict(item["slots"]), spec, info, review["resolution"], runner)
    return dict(witness_id=c.short("w", review["execution_id"], review["resolution"], n=16), execution_id=review["execution_id"], review_id=review["review_id"],
                resolution=review["resolution"], outcome=review["outcome"], target_handle=review["target_handle"], oracle_revision=review["oracle_revision"],
                template=dict(lhs=spec["lhs"], rhs=spec["rhs"], pre=spec["pre"]), original=dict(setup=list(setup), slots=item["slots"], sql=review["sql"]),
                reduced=small, finding=signature(review["target_handle"], small["setup"], small["sql"]),
                builds=dict(target=info["target"], reference=info.get("reference")))
