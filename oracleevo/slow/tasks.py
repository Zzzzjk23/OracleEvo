"""Chooses gaps, explains why each is still open, and builds the task card from training evidence only."""
from __future__ import annotations

from collections import Counter, defaultdict

from .. import common as c
from .. import pre, specs
from . import panel as panels
from . import primitives

MODES = ("no_applicable", "scheduling_miss", "shared_error", "no_deviation", "insufficient")
MAX_EXAMPLES, MAX_REUSE = 3, 8


# ---------------------------------------------------------------- choosing
def priority(gap: dict) -> tuple:
    """Regressions first, then gaps never tried, then the number of fast-loop findings behind them, then a stable hash."""
    fast = sum(e["origin"] == "fast_audit" for e in gap["evidence"])
    return not gap.get("reopened_open", False), gap["attempts"] > 0, -min(fast, 5), gap["attempts"], c.digest("gap", gap["gap_id"])


def resting(history: list, round_no: int) -> set:
    """Families picked in the two preceding picks without progress rest for one round. `history` is [(round, family, progressed)]."""
    by = defaultdict(list)
    for r, family, ok in sorted(history):
        by[family].append((r, ok))
    return {f for f, v in by.items() if len(v) >= 2 and not v[-1][1] and not v[-2][1] and v[-1][0] == round_no - 1 and v[-2][0] == round_no - 2}


def select(gaps: list, history: list, round_no: int, limit: int, one_per_family: bool = True) -> dict:
    """At most `limit` gaps, one per family. Every open gap that is passed over gets a reason."""
    tired, chosen, skipped, used = resting(history, round_no), [], [], set()
    for g in sorted((g for g in gaps if g["status"] == "open"), key=priority):
        why = ("family_resting" if g["family"] in tired else "family_already_chosen" if one_per_family and g["family"] in used else "round_limit" if len(chosen) >= limit else None)
        if why:
            skipped.append(dict(gap_id=g["gap_id"], reason=why))
        else:
            used.add(g["family"])
            chosen.append(g["gap_id"])
    return dict(chosen=chosen, skipped=skipped, resting=sorted(tired))


def without_fast_feedback(gaps: list) -> list:
    """The same gap list as if no fast-loop review had arrived. Used to show which feedback changed the choice."""
    out = []
    for g in gaps:
        rest = [e for e in g["evidence"] if e["origin"] != "fast_audit"]
        if rest:
            out.append({**g, "evidence": rest, "reopened_open": False})
    return out


# ---------------------------------------------------------------- explaining
def evidence_panel(gap: dict, limit: int = MAX_EXAMPLES) -> dict:
    """The gap's own inputs as a panel. Fast-loop findings first, newest first. Raises when a non-training input slips in."""
    items = sorted(gap["evidence"], key=lambda e: (e["origin"] != "fast_audit", -e["seq"], e["input_id"]))[:limit]
    if any(e["split"] != "train" for e in items):
        raise ValueError("gap evidence must come from the training split")
    cells, inputs, order = defaultdict(lambda: defaultdict(list)), defaultdict(dict), {}
    for i, e in enumerate(items):
        cells[gap["target_handle"]][e["setup_hash"]].append(i)
        inputs[e["setup_hash"]][i] = e["slots"]
        order[e["setup_hash"]] = e["setup_hash"]
    return dict(panels.make("train", cells, inputs, order), items=items)


def failure_mode(verdicts: dict, handle: str) -> tuple[str, dict]:
    """Why the pool does not catch this error on inputs where the error is confirmed. Also what each relation did there."""
    tried = {}
    for rev, v in verdicts.items():
        x = v[handle]
        tried[rev] = ("catches" if x["covers"] else "reference_alarm" if x["n_ref_alarm"] else "hit_not_confirmed" if x["n_hit"] else "both_sides_wrong" if x["n_F2"]
                      else "error_not_visible" if x["n_F1"] else "undecidable" if x["n_ref_unknown"] + x["n_target_unknown"] else "not_applicable")
    n = Counter(tried.values())
    mode = ("scheduling_miss" if n["catches"] else "shared_error" if n["both_sides_wrong"] else "no_deviation" if n["error_not_visible"]
            else "insufficient" if n["undecidable"] + n["hit_not_confirmed"] + n["reference_alarm"] else "no_applicable")
    return mode, tried


PROPERTY = {
    "shared_error": "Both sides of every applicable relation return the same wrong rows. A useful relation must obtain the rows in two different "
                    "ways, through the predicate, the projected expressions or the source, so that the error reaches one side only.",
    "no_applicable": "No current relation applies to these queries. A useful relation needs weaker preconditions.",
    "no_deviation": "The relations apply but none of their queries shows the error that the plain query shows. A useful relation must keep the plain query as one side.",
    "scheduling_miss": "A relation in the pool catches the error but was not scheduled.",
    "insufficient": "The executions could not be decided.",
}


def visible_error(slots: dict, wrong: list, info: dict, setup: list, runner) -> dict | None:
    """The shortest story that shows the error: the plain query, else the query without its predicate, else one side of a
    relation whose two sides are wrong. Gives the rows that only one program returns."""
    queries = [specs.base_query(slots), specs.base_query({**slots, "p": None})]
    for m in wrong:
        pair = specs.instantiate(m, slots)
        queries += pair if isinstance(pair, tuple) else []
    for q in dict.fromkeys(queries):
        (s1, bad), (s2, good) = (runner.rows(info[k], setup, q, "diagnose") for k in ("target", "reference"))
        if s1 == s2 == "ok" and sorted(bad) != sorted(good):
            a, b = Counter(bad), Counter(good)
            return dict(query=q, wrong=sorted((a - b).elements()), right=sorted((b - a).elements()), same=sum((a & b).values()))
    return None


def add_costs(total: dict, more: dict) -> None:
    """Adds one {phase: {metric: amount}} tree into another."""
    for phase, v in more.items():
        for k, n in v.items():
            total.setdefault(phase, {})[k] = round(total.get(phase, {}).get(k, 0) + n, 6)


def diagnose(gap: dict, view: dict, registry: dict, setups, runner, cfg: dict, pool=None, jobs: int = 1) -> tuple[dict, dict]:
    """(card, costs). Tries the whole active pool and then the archived library on the gap's inputs, before any synthesis."""
    small = evidence_panel(gap)
    handle, items = gap["target_handle"], small.pop("items")
    members = [m["spec"] for m in view["pool"]["members"]]
    got = panels.evaluate(members, small, registry, setups, phase="diagnose")
    costs = got["costs"]
    mode, tried = failure_mode(got["verdicts"], handle)
    info, examples = registry[handle], []
    for e in items[:2]:
        setup = setups(e["setup_hash"])
        shown = visible_error(e["slots"], [m for m in members if tried[m["revision"]] == "both_sides_wrong"], info, setup, runner)
        if shown:
            examples.append(dict(shown, case_id=e["case_id"], q_id=e["q_id"], split=e["split"], setup=setup, slots=e["slots"], tried={m["name"]: tried[m["revision"]] for m in members}))
    reuse, probed, hits = [], 0, []
    if mode not in ("scheduling_miss", "insufficient") and view["switches"]["reuse"]:
        blocked = {x["exact_id"] for x in view["candidates"] if x["status"] in ("rejected", "quarantined", "active", "base")} if view["switches"]["history"] else set()
        blocked |= {m["exact_id"] for m in members}
        shelf = [s for s in view["library"] if s["exact_id"] not in blocked]
        found = panels.evaluate(shelf, small, registry, setups, phase="diagnose", pool=pool, jobs=jobs)
        probed = len(shelf)
        add_costs(costs, found["costs"])
        hits = [(s, found["verdicts"][s["revision"]][handle]) for s in shelf]
        hits = sorted((x for x in hits if x[1]["covers"]), key=lambda x: (-x[1]["n_hit"], specs.scans(x[0]), x[0]["revision"]))
        reuse = [dict(name=s["name"], lhs=s["lhs"], rhs=s["rhs"], pre=s["pre"], provenance=s["provenance"], works_on=v["n_hit"]) for s, v in hits[:MAX_REUSE]]
    options = primitives.untried(view, gap["gap_id"]) if mode not in ("scheduling_miss", "insufficient") else []
    if options:                                              # which untried compositions separate the programs on these very inputs
        found = panels.evaluate([x["spec"] for x in options], small, registry, setups, phase="diagnose", pool=pool, jobs=jobs)
        add_costs(costs, found["costs"])
        works = {x["spec"]["revision"]: found["verdicts"][x["spec"]["revision"]][handle] for x in options}
        options = sorted(options, key=lambda x: not works[x["spec"]["revision"]]["covers"])
        options = [dict({k: v for k, v in x.items() if k != "spec"}, works_on=works[x["spec"]["revision"]]["n_hit"] if works[x["spec"]["revision"]]["covers"] else 0) for x in options[:MAX_REUSE]]
    tags = sorted({t for e in items for t in pre.features(e["slots"])})
    card = dict(gap_id=gap["gap_id"], task="gap", family=gap["family"], attempt=gap["attempts"], failure_mode=mode, missing_property=PROPERTY[mode] + f" Input features: {', '.join(tags) or 'none'}.",
                tried=tried, examples=examples, evidence_ids=[e["evidence_id"] for e in items], reuse=reuse, reuse_refused=[], compositions=options, library_probed=probed, library_hits=len(hits),
                action="reschedule" if mode == "scheduling_miss" else "review" if mode == "insufficient" else "synthesize")
    return card, costs


def portfolio_order(cover: dict, held: list, cost: dict, want: int, usable) -> list[str]:
    """Up to `want` archived relations for the whole training side, not for one card.

    `cover` maps a revision to the training errors it catches. `held` lists the covers that are already spoken for: the pool
    and everything proposed before. Each pick adds the most errors that nobody catches. When no pick adds one, the errors
    caught by the fewest relations count most, so later rounds still get relations that behave differently.
    """
    times: Counter = Counter(h for v in held for h in v)
    rest, out = {r: v for r, v in cover.items() if v}, []
    while rest and len(out) < want:
        rev = min(rest, key=lambda r: (-sum(not times[h] for h in rest[r]), -round(sum(1 / (1 + times[h]) for h in rest[r]), 9), cost[r], r))
        own = rest.pop(rev)
        if usable(rev):
            out.append(rev)
            times.update(own)
    return out


def bulk_reuse(view: dict, registry: dict, setups, want: int, usable, pool=None, jobs: int = 1) -> tuple[list, dict]:
    """The reuse-only arm: archived relations picked greedily by how many training errors they add, on the bank's inputs.

    `usable(relation)` runs the finite checks. A false relation is passed over, so this baseline is as strong as it can be.
    """
    cells, inputs, order = defaultdict(lambda: defaultdict(list)), defaultdict(dict), {}
    for i, x in enumerate(y for y in view["cases"] if y["split"] == "train"):
        h = x["item"]["setup_hash"]
        cells[x["target_ref"]][h].append(i)
        inputs[h][i], order[h] = x["item"]["slots"], h
    small = panels.make("train", cells, inputs, order)
    have = panels.evaluate([m["spec"] for m in view["pool"]["members"]], small, registry, setups, phase="diagnose")
    found = panels.evaluate(view["library"], small, registry, setups, phase="diagnose", pool=pool, jobs=jobs)
    covered = set().union(*(panels.covered(v) for v in have["verdicts"].values()))
    sets = {s["revision"]: panels.covered(found["verdicts"][s["revision"]]) for s in view["library"]}
    out, rest = [], list(view["library"])
    while rest and len(out) < want:
        best = min(rest, key=lambda s: (-len(sets[s["revision"]] - covered), specs.scans(s), s["revision"]))
        if not sets[best["revision"]] - covered:
            break
        rest.remove(best)
        if not usable(best):
            continue
        covered |= sets[best["revision"]]
        out.append(dict(name=best["name"], lhs=best["lhs"], rhs=best["rhs"], pre=best["pre"], provenance=best["provenance"], works_on=len(sets[best["revision"]])))
    return out, found["costs"]


def exploration_card(round_no: int, view: dict) -> dict:
    """The preset task for a round without an open gap. It carries no example, so it cannot leak one."""
    options = [{k: v for k, v in x.items() if k != "spec"} for x in primitives.untried(view, f"explore-{round_no}")[:MAX_REUSE]]
    return dict(gap_id=f"explore-{round_no}", task="explore", family="exploration", attempt=0, failure_mode="none",
                missing_property="There is no open gap. Propose relations that differ in structure from the working relations.", tried={}, examples=[], evidence_ids=[],
                reuse=[], reuse_refused=[], compositions=options, library_probed=0, library_hits=0, action="synthesize")
