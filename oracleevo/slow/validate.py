"""One admission path for every candidate, whatever wrote it.

1 static   2 known counterexamples and trap bank   3 archived finite falsifier   4 training and development panels
5 confirmation and shadow execution   6 capacity (population.choose_release)
A step that could not compare anything is a failure, not a pass.
"""
from __future__ import annotations

from phase2 import falsifier, oracle as old_oracle
from phase3.exp35 import structid
from phase3.exp35.validate import static_check
from prover.instantiate import DEFAULT_TEMPLATES, load_catalog, render_predicate, schema_ddl
from prover.sqlite_check import insert_statements

from .. import common as c
from .. import pre, specs
from ..audit import review
from ..fast import execute
from . import panel as panels
from . import traps


def check(name: str, ok: bool | None, reason: str | None = None, **detail) -> dict:
    return dict(step=name, ok=ok, reason=reason, **detail)


# ---------------------------------------------------------------- 1 static
def static(candidate: dict) -> tuple[dict | None, dict]:
    """(spec, check). The archived checker sees one name and one pair; preconditions are checked against the whitelist."""
    try:
        rules = pre.normalize(candidate.get("pre"))
    except pre.UnsupportedPre as e:
        return None, check("static", False, "unsupported_pre", detail=str(e))
    lhs, rhs = candidate["lhs"], candidate["rhs"]
    try:
        reason, info = static_check(candidate["name"], lhs, rhs)
    except (ValueError, RecursionError) as e:
        return None, check("static", False, "unreadable_structure", detail=str(e)[:200])
    if reason:
        return None, check("static", False, reason)
    if info["trivial"]:
        return None, check("static", False, "trivial")
    if "{p}" in lhs + rhs and "predicate_present" not in rules:
        rules = pre.normalize([*rules, "predicate_present"])
    spec = specs.make_spec(candidate["name"], lhs, rhs, rules, candidate.get("intent", ""), candidate.get("provenance"), candidate.get("parents", ()))
    return spec, check("static", True, struct_status="ok" if spec["struct_id"] else "unknown_structure", sqlglot=structid.sqlglot.__version__)


# ---------------------------------------------------------------- 2 counterexamples and traps
def counterexample(spec: dict, setup: list, slots: dict | None, pair, build: dict, adjudication: dict, source: str, runner) -> dict:
    rows = [runner.rows(build, setup, q, "falsify")[1] for q in pair]
    return dict(cx_id=c.short("cx", spec["revision"], setup, list(pair), n=16), revision=spec["revision"], exact_id=spec["exact_id"], struct_id=spec["struct_id"],
                family=spec["family"], lhs=spec["lhs"], rhs=spec["rhs"], setup=list(setup), slots=slots, sql=list(pair), rows=[list(r) if r is not None else None for r in rows],
                n_rows=[None if r is None else len(r) for r in rows], status="confirmed" if adjudication["kind"] == "invalid" else "suspected",
                adjudication=adjudication, source=source)


def small_world(spec: dict, known: list, runner) -> tuple[dict, dict | None]:
    """Known counterexample databases first, then the trap bank, all on the newest build. Only data and slots are
    replayed, so an old counterexample says nothing about a similar relation unless that relation fails on it too."""
    build = review.latest_build()
    worlds = [dict(name=x["cx_id"], setup=x["setup"], slots=[x["slots"]]) for x in known if x.get("slots")] + traps.BANK
    compared = skipped = 0
    for w in worlds:
        pairs = []
        for slots in w["slots"]:
            p = specs.instantiate(spec, slots)
            if pre.check(spec["pre"], slots) or isinstance(p, str):
                skipped += 1
            else:
                pairs.append((slots, p))
        got = runner.run(build, c.digest("setup", w["setup"]), w["setup"], [q for _, p in pairs for q in p], "falsify")
        for slots, p in pairs:
            verdict = execute.compare(*(got[q] for q in p))
            compared += verdict in ("equal", "alarm")
            if verdict == "alarm":
                adj = review.adjudicate_alarm(w["setup"], p, build)
                cx = counterexample(spec, w["setup"], slots, p, build, adj, "trap:" + w["name"], runner)
                return check("small_world", False, "counterexample" if cx["status"] == "confirmed" else "suspected_counterexample", world=w["name"],
                             compared=compared, cx_id=cx["cx_id"]), cx
    if not compared:
        return check("small_world", False, "nothing_comparable", compared=0, skipped=skipped), None
    return check("small_world", True, compared=compared, skipped=skipped), None


# ---------------------------------------------------------------- 3 archived falsifier, restricted to the preconditions
def finite(spec: dict, runner) -> tuple[dict, dict | None]:
    """`phase2.falsifier` on the standard schemas. Cases outside the preconditions are dropped before execution.

    For a relation without extra preconditions the case list is the archived one, which a test checks.
    """
    _, preds, schemas = load_catalog(DEFAULT_TEMPLATES)
    oracle, cases, where, dropped = old_oracle.Oracle(spec["name"], ((spec["lhs"], spec["rhs"]),)), [], [], 0
    for schema in schemas:
        for p in preds:
            for from_ in falsifier.FROMS:
                for cols in falsifier.COLS:
                    slots = {"cols": cols, "from": from_, "p": render_predicate(p["sql"])}
                    for lhs, rhs in old_oracle.instantiate(oracle, slots):
                        case = falsifier.Case(schema, lhs, rhs)
                        if pre.check(spec["pre"], slots):
                            dropped += 1
                        elif case not in cases:
                            cases.append(case)
                            where.append(slots)
    if not cases:
        return check("finite", False, "nothing_comparable", cases=0, outside_pre=dropped), None
    build = review.latest_build()
    found, ran = falsifier.search(cases, schemas, c.program(build), falsifier.RANDOM_DBS)
    runner.counts["falsify", "sql"] += 2 * len(cases) * (falsifier.RANDOM_DBS + 15)
    info = dict(cases=len(cases), cases_run=len(ran), counterexamples=len(found), outside_pre=dropped, random_dbs=falsifier.RANDOM_DBS, seed=falsifier.SEED,
                prover="not available in this image", scope="4 standard schemas, 15 predicates, 2 sources, 2 projections")
    if not ran:
        return check("finite", False, "nothing_comparable", **info), None
    verdicts, best = [], None
    for i in sorted(found)[:falsifier.ADJUDICATE]:
        name, db = found[i]
        verdicts.append(falsifier.differs_on_r2(schema_ddl(schemas[name]), db, cases[i]))
        if best is None or verdicts[-1]:
            setup = [s.rstrip(";") + ";" for s in [*schema_ddl(schemas[name]), *insert_statements(db)]]
            best = (setup, where[i], (cases[i].lhs, cases[i].rhs), verdicts[-1])
        if verdicts[-1]:
            break
    verdict = falsifier.decide(verdicts)
    if verdict == "passed":
        return check("finite", True, evidence="empirical", **info), None
    setup, slots, pair, r2 = best
    kind = {"rejected": "invalid"}.get(verdict, "suspected")
    cx = counterexample(spec, setup, slots, pair, build, dict(kind=kind, r2=r2, latest=False, repeats=None), "finite falsifier", runner)
    return check("finite", False, {"rejected": "counterexample", "rejected_suspected": "suspected_counterexample"}.get(verdict, verdict), cx_id=cx["cx_id"], **info), cx


# ---------------------------------------------------------------- 4 panels
def panel_alarms(spec: dict, verdicts: list, registry: dict, setups, runner, limit: int = 6) -> tuple[dict, dict | None]:
    """Every reference alarm on a panel needs an explanation. One example per target is settled, at most `limit`.

    `verdicts` is a list of (handle, verdict): the same target may sit in both panels with different inputs.
    """
    kinds, cx = [], None
    items = [(h, a) for h, v in sorted(verdicts, key=lambda x: x[0]) for a in v["alarms"][:1]]
    for h, a in items[:limit]:
        setup = setups(a["setup_hash"])
        adj = review.adjudicate_alarm(setup, a["sql"], registry[h]["reference"])
        runner.counts["confirm", "sql"] += 6
        kinds.append(adj["kind"])
        if adj["kind"] == "invalid":
            cx = counterexample(spec, setup, None, tuple(a["sql"]), registry[h]["reference"], adj, "panel", runner)
            break
    total = sum(v["n_ref_alarm"] for _, v in verdicts)
    if "invalid" in kinds:
        return check("panel_alarms", False, "counterexample", reference_alarms=total, kinds=kinds, cx_id=cx["cx_id"]), cx
    if any(k in ("suspected", "unstable") for k in kinds) or len(items) > limit:
        return check("panel_alarms", False, "unresolved_reference_alarm", reference_alarms=total, kinds=kinds), None
    return check("panel_alarms", True, reference_alarms=total, kinds=kinds), None


def summarize(verdicts: dict) -> dict:
    """Counts over one panel. Cells that were skipped, undecidable or invalid are separate from executed ones."""
    names = ("n_inputs", "n_ineligible", "n_missing_slot", "n_invalid_sql", "n_ref_unknown", "n_ref_alarm", "n_target_unknown", "n_F1", "n_F2", "n_hit")
    out = {k: sum(v[k] for v in verdicts.values()) for k in names}
    out["n_missing_slot"] -= out["n_ineligible"]
    out["applicable_share"] = round(1 - (out["n_ineligible"] + out["n_missing_slot"] + out["n_invalid_sql"]) / out["n_inputs"], 4) if out["n_inputs"] else None
    return dict(out, covered=sorted(panels.covered(verdicts)), raw_hit_targets=sorted(h for h, v in verdicts.items() if v["n_hit"]))


# ---------------------------------------------------------------- 5 shadow
def shadow(spec: dict, items: list, registry: dict, setups, runner, cfg: dict, seed: int, batch_id: str,
           prior: dict | None = None) -> tuple[dict, list, list]:
    """Runs the relation on inputs no other step used. Its alarms go to review only.

    `prior` carries the inputs and database states of earlier rounds for a relation that is still in shadow. An input counts once,
    in whatever round it ran.
    """
    pool = dict(version=-1, members=[dict(revision=spec["revision"], spec=spec)])
    targets = {h: registry[h]["target"] for h in {i["target_handle"] for i in items}}
    rows = execute.run_items(items, pool, targets, setups, runner, batch_id=batch_id, placement="shadow", seed=seed, max_relations=1)
    reviews = review.review_rows(rows, {spec["revision"]: spec}, registry, setups, runner, audit="sample", rate=0.0, seed=seed)
    ran = [r for r in rows if r["decision"] in ("equal", "alarm")]
    prior = prior or dict(inputs=[], states=[])
    counted = sorted({r["input_id"] for r in ran} | set(prior["inputs"]))
    states = sorted({r["setup_hash"] for r in ran} | set(prior["states"]))
    seen = {k: sum(r["resolution"] == k for r in reviews) for k in sorted({r["resolution"] for r in reviews})}
    times = sorted(r["duration_ms"] for r in ran)
    info = dict(inputs=len(items), comparable=len(counted), comparable_inputs=counted, database_states=len(states), states=states, alarms=len(reviews), resolutions=seen, median_ms=times[len(times) // 2] if times else None)
    if seen.get("false_alarm"):
        return check("shadow", False, "false_alarm", **info), rows, reviews
    if seen.get("template_bound"):
        return check("shadow", False, "template_bound", **info), rows, reviews
    if any(seen.get(k) for k in ("unresolved", "undecidable", "unstable", "suspected")):
        return check("shadow", False, "unresolved_alarm", **info), rows, reviews
    if info["comparable"] < cfg["shadow_min_inputs"] or len(states) < cfg["shadow_min_states"]:
        return check("shadow", None, "not_enough_shadow_inputs", **info), rows, reviews
    return check("shadow", True, **info), rows, reviews
