"""Writes slow-loop results and the opening state into memory. Called by the controller inside its transactions."""
from __future__ import annotations

from collections import defaultdict

from . import common as c
from .fast import execute
from .feedback import gap_evidence, move_gap, open_gap
from .memory import State
from .slow import panel as panels
from .slow import population, primitives, worker
from .specs import work_item


# ---------------------------------------------------------------- opening
def initial_memory(st: State, plan: dict) -> None:
    """Seed primitives, then the initial pool taken apart into the primitives it uses."""
    for p in primitives.seeds():
        st.put("primitives", p["primitive_id"], dict(p, uses=0, successes=0, status="active"), kind=p["kind"], status="active", round=0)
    for s in plan["pool0"]:
        found, new = primitives.decompose(s, st.rows("primitives"))
        for p in new:
            st.put("primitives", p["primitive_id"], dict(p, uses=0, successes=0, status="active"), kind=p["kind"], status="active", round=0)
        base = s["revision"] in plan["base_revisions"]
        status = "base" if base else "active"
        st.put("candidates", s["revision"], dict(s, primitives=sorted({*found, *(p["primitive_id"] for p in new)}), route="base" if base else "initial", status=status, reason="initial pool",
                                                 first_round=0, gap_ids=[], train_cover=0, train_targets=[]), kind="base" if base else "initial", status=status, round=0)
    st.touch("primitives", "write", "decomposer", "initial relations", [p["primitive_id"] for p in st.rows("primitives")], 0)
    st.touch("candidates", "write", "controller", "initial pool", [s["revision"] for s in plan["pool0"]], 0)


def cold_start(arm):
    """Measures what the initial pool covers, finds inputs whose plain query is already wrong, and fills the bank.

    Returns a function that commits the findings. Nothing is written to memory before it is called.
    """
    cfg, registry, plan = arm.cfg, arm.registry, arm.plan
    jobs, batch = cfg["slow"]["jobs"], plan["pool0"]
    costs, verdicts, pool = {}, {}, panels.worker_pool(jobs)
    grids = {s: arm.panel(s) for s in ("train", "dev")}
    try:
        for split, grid in grids.items():
            verdicts[split], spent = panels.measured(batch, grid, registry, arm.setups, arm.dir / "panels", jobs=jobs, pool=pool, phase="cold_start")
            worker.merge_costs(costs, spent)
        wrong, spent = population.deviations(grids["train"], registry, arm.setups, pool)
        worker.merge_costs(costs, spent)
    finally:
        if pool:
            pool.shutdown()
    train, runner = grids["train"], execute.shared_runner()
    runner.take_counts()
    covered = {s: population.coverage(list(v), {r: panels.covered(x) for r, x in v.items()}) for s, v in verdicts.items()}
    cases, invisible, unstable = [], [], []
    for h in sorted(train["cells"]):
        info, found = registry[h], []
        hit = next((v[h]["hit_example"] for v in verdicts["train"].values() if v[h]["covers"]), None)
        if hit:
            found.append((archived_item(h, train, hit["setup_hash"], hit["key"][1]), "solved"))
        for s, q in sorted(wrong.get(h, []), key=lambda x: c.digest("case", cfg["seed"], h, *x)):
            if len(found) >= cfg["data"]["cases_per_bug"] or h in covered["train"]:
                break
            item = archived_item(h, train, s, q)
            if population.proves_error(info, arm.setups(s), item["slots"], runner):
                found.append((item, "unsolved"))
            else:
                unstable.append([h, s, q])
        if not found:
            invisible.append(h)
        for item, status in found:
            x = population.case(h, info["bug_id"], info["family"], item, "train", "cold_start", "two repeated runs on both programs", status=status)
            x["item"]["case_id"] = x["case_id"]
            cases.append(x)
    worker.merge_costs(costs, runner.take_counts())
    facts = dict(train_targets=len(train["cells"]), dev_targets=len(grids["dev"]["cells"]), base_covered=sorted(covered["train"]), base_covered_dev=sorted(covered["dev"]),
                 no_visible_error=invisible, unstable=unstable[:50], cases=len(cases))

    def commit(parent: str) -> None:
        st = arm.st
        arm.charge("cold-start", costs)
        e = st.event("cold_start", "run", facts, [parent], 0, "train")
        groups = defaultdict(list)
        for x in cases:
            st.put("cases", x["case_id"], x, kind=x["source"], status=x["status"], round=0)
            if x["status"] == "unsolved":
                groups[x["bug_id"]].append(x)
        for bug, rows in sorted(groups.items()):
            ev = [gap_evidence(x["item"], x["case_id"], "cold_start", e, st.last_seq()) for x in rows]
            open_gap(st, dict(bug_id=bug, family=rows[0]["family_id"], handle=rows[0]["target_ref"]), ev, 0, [e], "cold_start")
    return commit


def archived_item(handle: str, panel: dict, setup_hash: str, q) -> dict:
    return work_item(handle, panel["order"][setup_hash], setup_hash, panel["inputs"][setup_hash][str(q)], "archived")


# ---------------------------------------------------------------- one slow round
def write_round(st: State, r: int, result: dict, decisions: list) -> list:
    """Cards, requests, answers, proposals, validations, archive, new questions. Returns the validation events of promoted relations."""
    frozen = st.get_event("round_frozen", str(r))["event_id"]
    for phase, v in result["costs"].items():
        st.charge(f"slow-{r}:{phase}", phase, **v)
    cards = _cards(st, r, result, frozen)
    answers = _requests(st, r, result, cards)
    for x in result["counterexamples"]:
        st.put("counterexamples", x["cx_id"], dict(x, round=r), kind="validation", status=x["status"], round=r)
    by_rev, val, out = {d["revision"]: d for d in decisions}, {v["validation_id"]: v for v in result["validations"]}, []
    for p in result["proposals"]:
        parents = [answers.get(p.get("request_id")) or cards.get(p.get("gap_id")) or frozen]
        x = p["candidate"] or {}
        e = st.event("proposal", f"{r}:{p['proposal_id']}", dict({k: p.get(k) for k in ("proposal_id", "gap_id", "request_id", "slot", "route", "revision", "status", "reason", "duplicate_of", "cx_id")},
                                                                  parents=x.get("parents", []), primitives=x.get("primitives", [])), parents, r, "train")
        if p["route"] != "shadow_continue":
            st.put("proposals", p["proposal_id"], dict(p, event_id=e), kind=p["route"], status=p["status"], round=r)
        if p.get("validation_id"):
            v, d = val[p["validation_id"]], by_rev.get(p["revision"])
            if d:
                v = dict(v, status=d["decision"], reason=d["reason"], release=d)
            e2 = st.event("validation", f"{r}:{v['validation_id']}", dict({k: v.get(k) for k in ("validation_id", "proposal_id", "revision", "status", "reason", "trust", "cx_id")},
                                                                         checks=[dict(step=k["step"], ok=k["ok"], reason=k["reason"]) for k in v["checks"]],
                                                                         new_train=(v.get("train") or {}).get("new"), new_dev=(v.get("dev") or {}).get("new")), [e], r, "dev")
            st.put("validations", v["validation_id"], dict(v, event_id=e2, round=r), kind=p["route"], status=v["status"], round=r)
            if v["status"] == "promoted":
                out.append(e2)
            _archive(st, r, p, v)
        elif p["status"].startswith("duplicate"):
            _support(st, r, p, e)
    for x in result["new_cases"]:
        st.put("cases", x["case_id"], x, kind=x["source"], status=x["status"], round=r)
        st.event("case_added", x["case_id"], {k: x[k] for k in ("case_id", "bug_id", "source", "parent_case", "derivation", "evidence_ref")}, [frozen], r, "train")
    for t in result["reads"]:
        st.touch(t["table"], "read", "slow", t["purpose"], t["ids"], r)
    st.touch("counterexamples", "write", "validator", "admission", [x["cx_id"] for x in result["counterexamples"]], r)
    return out


def _cards(st: State, r: int, result: dict, frozen: str) -> dict:
    """gap id -> event of its card. Parents are the gap's last change and the findings the card was built from."""
    out = {}
    for card in result["cards"]:
        g = st.get("gaps", card["gap_id"])
        why = [g["last_event"], *(x["event_id"] for x in g["evidence"] if x["evidence_id"] in card["evidence_ids"])] if g else []
        keys = ("gap_id", "family", "failure_mode", "missing_property", "tried", "evidence_ids", "library_probed", "library_hits", "reuse_refused", "action", "task")
        out[card["gap_id"]] = st.event("gap_picked", f"{r}:{card['gap_id']}", {k: card[k] for k in keys}, [frozen, *why], r, "train")
    return out


def _requests(st: State, r: int, result: dict, cards: dict) -> dict:
    """request id -> event of its answer. Costs are keyed by request, so a restart cannot bill one twice."""
    out = {}
    for q in result["requests"]:
        rid, use = q["request_id"], q["usage"] or {}
        e = st.event("request", rid, {k: q[k] for k in ("request_id", "gap_id", "prompt_sha256", "visible", "slots", "provider")}, [cards[q["gap_id"]]], r, "train")
        out[rid] = st.event("response", rid, {k: q[k] for k in ("request_id", "status", "model", "usage", "category", "http_status", "recording", "finish_reason", "delivered")}, [e], r, "train")
        st.put("requests", rid, dict(q, round=r), kind=q["provider"], status=q["status"], round=r)
        live = q["provider"] == "live" and q["status"] not in ("blocked_provider", "blocked_budget")
        st.charge(rid, "model", requests=1, live_requests=int(live), input_tokens=use.get("input_tokens", 0), output_tokens=use.get("output_tokens", 0),
                  cost_usd_upper=q["cost_usd_upper"] or 0, seconds=q["latency_seconds"] or 0)
    return out


def _archive(st: State, r: int, p: dict, v: dict) -> None:
    """Every validated candidate is kept with its outcome. Promoted ones are taken apart into primitives."""
    spec, old = v["spec"], st.get("candidates", v["spec"]["revision"]) or {}
    status = {"promoted": "active", "passed": "archived"}.get(v["status"], v["status"])
    used, train = set(spec.get("primitives") or []), v.get("train") or {}
    if status == "active":
        found, new = primitives.decompose(spec, st.rows("primitives"))
        for x in new:
            st.put("primitives", x["primitive_id"], dict(x, uses=0, successes=0, status="active"), kind=x["kind"], status="active", round=r)
        st.touch("primitives", "write", "decomposer", "approved relation", [x["primitive_id"] for x in new], r)
        used |= set(found)
    for pid in sorted(used):
        x = st.get("primitives", pid)
        if x:
            x.update(uses=x["uses"] + 1, successes=x["successes"] + int(bool(train.get("covered"))))
            st.put("primitives", pid, x, kind=x["kind"], status=x["status"])
    st.touch("primitives", "write", "validator", "use and success counts", used, r)
    body = dict(spec, primitives=sorted(used), route=old.get("route", p["route"]), status=status, reason=v["reason"], validation_id=v["validation_id"], trust=v["trust"], cx_id=v.get("cx_id"),
                first_round=old.get("first_round", r), gap_ids=sorted({*old.get("gap_ids", []), *([p["gap_id"]] if p.get("gap_id") else [])}),
                train_cover=len(train.get("covered", [])), train_targets=train.get("covered", []))
    st.put("candidates", spec["revision"], body, kind=body["route"], status=status, round=r)
    st.touch("candidates", "write", "validator", "archive", [spec["revision"]], r)


def _support(st: State, r: int, p: dict, event: str) -> None:
    """A repeat is evidence that the relation is asked for again. It is never a promotion."""
    eid = c.short("evi", event, n=16)
    st.put("evidence", eid, dict(evidence_id=eid, kind="repeat", revision=p["duplicate_of"], proposal_id=p["proposal_id"], event_id=event, split="train", outcome=None),
           kind="repeat", status=p["status"], round=r)
    st.touch("candidates", "read", "validator", "recognise a repeat", [p["duplicate_of"]], r)


def settle_gaps(st: State, r: int, result: dict, promoted: dict, version: int) -> None:
    """Picked gaps wait for their release. Without one they are open again, with what was tried."""
    for card in result["cards"]:
        g = st.get("gaps", card["gap_id"])
        if g is None or g["status"] != "open":
            continue
        mine = [p for p in result["proposals"] if p.get("gap_id") == g["gap_id"]]
        got = sorted({p["revision"] for p in mine if p.get("revision") in promoted})
        picked = st.get_event("gap_picked", f"{r}:{g['gap_id']}")["event_id"]
        release = [st.get_event("release", f"v{version}")["event_id"]] if got else []
        g.update(failure_mode=card["failure_mode"], missing_property=card["missing_property"], attempts=g["attempts"] + 1, waiting=got)
        move_gap(st, g, "assigned", r, [picked, *release], card["action"], f"pick-{r}")
        if not got and card["action"] != "reschedule":
            g["failed_attempts"] += [dict(round=r, revision=p.get("revision"), reason=p["reason"]) for p in mine if p["candidate"]][:10]
            move_gap(st, g, "open", r, [picked], "no relation was released for it" if card["action"] == "synthesize" else "evidence is not sufficient", f"back-{r}")
    st.touch("gaps", "write", "controller", "settle picked gaps", [x["gap_id"] for x in result["cards"] if x["task"] == "gap"], r)
