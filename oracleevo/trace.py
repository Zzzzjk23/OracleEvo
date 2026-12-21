"""Reads a run back: the causal chain of one case, and one stored witness executed again."""
from __future__ import annotations

import json
import sys
from collections import deque
from pathlib import Path

from . import common as c
from .memory import State

SHOW = ("decision", "outcome", "confirmed", "resolution", "status", "reason", "before", "after", "route", "revision", "version", "added", "removed", "failure_mode", "action",
        "batch_id", "input_id", "provider", "model", "duplicate_of", "trust", "new_train", "new_dev", "bug_id", "source", "parent_case", "solved")


def pick_arm(root: Path, case: str, arm: str | None) -> str:
    arms = sorted(p.name for p in (root / "arms").iterdir())
    if arm or case in arms:
        return arm or case
    if len(arms) == 1:
        return arms[0]
    for name in arms:
        if related(load(root, name), case):
            return name
    raise ValueError(f"{case} is in none of {arms}")


def load(root: Path, arm: str) -> list:
    st = State(root / "arms" / arm / "state.sqlite", readonly=True)
    try:
        return st.events()
    finally:
        st.close()


def related(events: list, ref: str) -> set:
    """Events whose key or payload names the reference."""
    return {e["event_id"] for e in events if ref in e["key"] or ref in json.dumps(e["payload"], ensure_ascii=False)}


def chain(events: list, start: set) -> list:
    """The named events with all their ancestors, in order. Rows that only bring in other cases are left out."""
    by_id, seen, todo = {e["event_id"]: e for e in events}, set(start), deque(start)
    while todo:
        for p in by_id[todo.popleft()]["parent_ids"]:
            if p in by_id and p not in seen:
                seen.add(p)
                todo.append(p)
    return [e for e in events if e["event_id"] in seen]


def describe(e: dict) -> str:
    p = e["payload"]
    facts = ", ".join(f"{k}={p[k]}" for k in SHOW if p.get(k) not in (None, [], ""))
    return f"{e['seq']:>6}  {e['type']:<18} {facts[:260]}"


def main(run_id: str, case: str, arm: str | None = None) -> int:
    root = c.run_dir_of(run_id)
    if not (root / "arms").is_dir():
        raise ValueError(f"no run {run_id}")
    name = pick_arm(root, case, arm)
    events = load(root, name)
    start = {e["event_id"] for e in events} if case == name else related(events, case)
    if not start:
        raise ValueError(f"{case} does not occur in arm {name}")
    print(f"run {run_id}, arm {name}, {case}")
    short = {e["event_id"]: e["seq"] for e in events}
    for e in chain(events, start):
        print(describe(e) + (f"   <- {', '.join(str(short[p]) for p in e['parent_ids'] if p in short)}" if e["parent_ids"] else ""))
    return 0


def find_witness(root: Path, witness_id: str) -> dict:
    hits = sorted((root / "arms").glob(f"*/witnesses/{witness_id}.json"))
    if not hits:
        raise ValueError(f"no witness {witness_id}")
    return c.read_json(hits[0])


def replay_witness(run_id: str, witness_id: str) -> int:
    """Runs the original and the reduced example again. Returns 0 when both still show the recorded difference."""
    from phase2 import oracle as old_oracle

    w = find_witness(c.run_dir_of(run_id), witness_id)
    for side, b in w["builds"].items():
        if b and c.sha256_file(c.REPO_ROOT / b["binary"]) != b["sha256"]:
            raise ValueError(f"{side} build changed since the witness was stored")
    good = True
    for form in ("original", "reduced"):
        x = w.get(form)
        if not x:
            continue
        print(form)
        print("\n".join("  " + s for s in [*x["setup"], *(q + ";" for q in x["sql"])]))
        for side, b in w["builds"].items():
            if b:
                same = old_oracle.holds(c.program(b), x["setup"], tuple(x["sql"]))
                want = {"Hit": {"target": False, "reference": True}, "ref_alarm": {"reference": False}}.get(w["outcome"], {"target": False}).get(side)
                good &= want is None or same is want
                print(f"  {side}: {'equal' if same else 'different' if same is False else 'not comparable'}")
    print("reproduced" if good else "NOT reproduced")
    return 0 if good else 1


def recheck(run_id: str) -> int:
    """Runs the first strict success of every bug twice more on both programs, with the neutral check, from the stored reviews."""
    from .audit import review

    root, rows = c.run_dir_of(run_id), []
    for arm in sorted(p.parent for p in (root / "arms").glob("*/state.sqlite")):
        registry, seen = c.read_json(arm / "private" / "registry.json"), set()
        st = State(arm / "state.sqlite", readonly=True)
        try:
            reviews, specs_now = st.rows("reviews"), {x["revision"]: x for x in st.rows("candidates")}
        finally:
            st.close()
        veto = {(r["oracle_revision"], r["target_handle"]) for r in reviews if r["outcome"] == "ref_alarm"}
        for r in reviews:
            info, pair = registry[r["target_handle"]], (r["oracle_revision"], r["target_handle"])
            if r["outcome"] != "Hit" or r["confirmed"] is not True or r["neutral"] is not False or pair in veto or info["bug_id"] in seen:
                continue
            seen.add(info["bug_id"])
            for side in ("target", "reference"):
                if c.sha256_file(c.REPO_ROOT / info[side]["binary"]) != info[side]["sha256"]:
                    raise ValueError(f"the {side} build of {info['bug_id']} changed since the run")
            setup, spec = c.read_json(arm / "setups" / f"{r['setup_hash']}.json"), specs_now[r["oracle_revision"]]
            runs = review.repeats(info["target"], info["reference"], setup, r["sql"])
            neutral = review.neutral(spec["lhs"], spec["rhs"], info["target"]["binary"], info["reference"]["binary"])
            rows.append(dict(arm=arm.name, review_id=r["review_id"], bug_id=info["bug_id"], repeat_results=runs, neutral=neutral, reproduced=review.repeated_hit(runs) and not neutral))
    c.write_json(root / "recheck.json", dict(run_id=run_id, rows=rows))
    good = sum(r["reproduced"] for r in rows)
    print(f"{good}/{len(rows)} strict successes reproduced -> {c.rel(root / 'recheck.json')}")
    return 0 if good == len(rows) else 1


if __name__ == "__main__":
    sys.exit("use: python -m oracleevo trace --help")
