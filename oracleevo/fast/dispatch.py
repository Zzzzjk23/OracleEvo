"""Chooses which pool members run on one input, under a fixed budget, without any model call.

Allowed signals: the input text, the pool members' own text and preconditions, their training statistics stored in the
pool snapshot, and the seed. The function takes no other argument, so nothing hidden can influence the order.
"""
from __future__ import annotations

from collections import defaultdict

from .. import common as c
from .. import pre, specs


def rank_key(member: dict, cost_mode: str):
    """Training increment first, then cost, then a stable tie-break."""
    stats = member.get("stats", {})
    cost = stats.get("median_ms") if cost_mode == "measured" and stats.get("median_ms") is not None else specs.scans(member["spec"])
    return -stats.get("train_cover", 0), cost, member["revision"]


def plan(item: dict, pool: dict, seed: int, max_relations: int, explore_slots: int = 1, cost_mode: str = "units") -> list[dict]:
    """Every pool member appears once: selected with its role, or skipped with a reason."""
    usable, out = [], []
    for m in pool["members"]:
        spec = m["spec"]
        if any("{" + k + "}" in spec["lhs"] + spec["rhs"] and item["slots"].get(k) is None for k in ("cols", "from", "p")):
            out.append(dict(spec=spec, decision="missing_slot", reason="missing_slot", role=None))
            continue
        why = pre.check(spec["pre"], item["slots"])
        if why:
            out.append(dict(spec=spec, decision="ineligible", reason=why, role=None))
        else:
            usable.append(m)
    chosen: dict = {}
    explore = min(explore_slots, max(0, max_relations - 1)) if len(usable) > max_relations else 0
    by_family = defaultdict(list)
    for m in sorted(usable, key=lambda x: rank_key(x, cost_mode)):
        by_family[m["spec"]["family"]].append(m)
    # A fixed rotation per input, so that no family is starved when there are more families than slots.
    families = sorted(by_family, key=lambda f: c.digest("family", seed, item["input_id"], f))
    for f in families:
        if len(chosen) < max_relations - explore:
            chosen[by_family[f][0]["revision"]] = "family"
    for m in sorted(usable, key=lambda x: rank_key(x, cost_mode)):
        if len(chosen) < max_relations - explore and m["revision"] not in chosen:
            chosen[m["revision"]] = "rank"
    # The exploration slot goes to members admitted by this very version first: a release must be tried to count as used.
    rest = sorted((m for m in usable if m["revision"] not in chosen),
                  key=lambda m: (m.get("admitted_version", 0) != pool["version"], c.digest("explore", seed, item["input_id"], m["revision"])))
    for m in rest[:explore]:
        chosen[m["revision"]] = "explore"
    for m in usable:
        role = chosen.get(m["revision"])
        out.append(dict(spec=m["spec"], decision="selected" if role else "budget_skip", reason=None if role else "budget_skip", role=role))
    return out
