"""One slow-loop round as a function of a frozen view. It reads files, writes files, and never opens the state database.

Input   rounds/r<N>_view.json   everything the round may know, cut at the watermark
Output  rounds/r<N>_result.json selection, cards, proposals, validations, counterexamples, new cases, reads and costs
"""
from __future__ import annotations

import time
from collections import defaultdict
from pathlib import Path

from .. import common as c
from .. import specs
from ..fast import execute
from ..specs import base_specs
from . import panel as panels
from . import population, synthesize, tasks, validate
from .providers import Provider


def merge_costs(total: dict, more: dict) -> None:
    for phase, v in more.items():
        for k, n in v.items():
            total.setdefault(phase, {})[k] = round(total.get(phase, {}).get(k, 0) + n, 6)


def run_round(run_dir: str, round_no: int) -> dict:
    run_dir = Path(run_dir)
    out_path = run_dir / "rounds" / f"r{round_no}_result.json"
    view = c.read_json(run_dir / "rounds" / f"r{round_no}_view.json")
    if out_path.exists():
        old = c.read_json(out_path)
        if old["view_digest"] != view["digest"]:
            raise ValueError("a result for another view exists")
        return old
    result = Round(run_dir, view).run()
    c.write_json(out_path, result)
    return result


class Round:
    def __init__(self, run_dir: Path, view: dict, provider: Provider | None = None):
        self.dir, self.view, self.cfg = run_dir, view, view["slow"]
        self.registry = c.read_json(run_dir / "private" / "registry.json")
        self.setups, self.runner = execute.setup_loader(run_dir), execute.shared_runner()
        self.provider = provider or Provider(view["provider"], run_dir)
        self.panels = {s: c.read_json(run_dir / "private" / f"panel_{s}.json") for s in ("train", "dev")}
        self.costs, self.reads, self.validations, self.cxs = {}, [], [], []
        shelf = [*c.read_json(run_dir / "private" / "library.json"), *base_specs()]
        self.known = dict(exact={x["exact_id"] for x in shelf}, struct={x["struct_id"] for x in shelf} - {None})
        self.pool = None

    def read(self, table: str, purpose: str, ids) -> None:
        if ids:
            self.reads.append(dict(table=table, purpose=purpose, ids=sorted(set(ids))))

    def run(self) -> dict:
        start, view = time.time(), self.view
        self.runner.take_counts()
        if self.cfg.get("delay_seconds"):
            time.sleep(self.cfg["delay_seconds"])
        self.pool = panels.worker_pool(self.cfg["jobs"])
        try:
            selection, counterfactual, cards, proposals, requests = self.tasks_and_proposals()
            proposals = self.portfolio() + proposals
            passed, tables = self.validate_all(proposals)
            new_cases = self.grow_bank()
        finally:
            if self.pool:
                self.pool.shutdown()
        merge_costs(self.costs, self.runner.take_counts())
        return dict(round=view["round"], watermark=view["watermark"], view_digest=view["digest"], base_version=view["pool"]["version"], selection=selection,
                    selection_without_fast_feedback=counterfactual, cards=cards, proposals=proposals, requests=requests, validations=self.validations, counterexamples=self.cxs,
                    passed=passed, tables=tables, new_cases=new_cases, reads=self.reads, costs=self.costs, started=start, ended=time.time())

    # ------------------------------------------------------------ choose, explain, propose
    def tasks_and_proposals(self):
        view, cfg = self.view, self.cfg
        if view["switches"]["reuse"] == "bulk":
            return self.reuse_only()
        one = view["switches"]["llm"] != "static"
        picked = tasks.select(view["gaps"], view["family_history"], view["round"], cfg["cards_per_round"], one)
        blind = tasks.select(tasks.without_fast_feedback(view["gaps"]), view["family_history"], view["round"], cfg["cards_per_round"], one)
        self.read("gaps", "choose tasks", [g["gap_id"] for g in view["gaps"]])
        by_id = {g["gap_id"]: g for g in view["gaps"]}
        cards, proposals, requests = [], [], []
        for gid in picked["chosen"]:
            card, spent = tasks.diagnose(by_id[gid], view, self.registry, self.setups, self.runner, cfg, self.pool, cfg["jobs"])
            merge_costs(self.costs, spent)
            self.read("evidence", "explain a gap", card["evidence_ids"])
            self.screen_reuse(card)
            cards.append(card)
        if not cards and cfg["explore_when_idle"] and view["switches"]["llm"] != "none":
            cards.append(tasks.exploration_card(view["round"], view))
        taken: set = set()
        for card in cards:
            if card["action"] != "synthesize":
                continue
            rows, request, response = synthesize.slots_for(card, view, cfg, self.provider, taken)
            proposals += rows
            if request:
                v = request["visible"]
                for table, ids in (("candidates", v["candidates"] + v["failed"]), ("counterexamples", v["counterexamples"]), ("primitives", v["primitives"])):
                    self.read(table, "write a prompt", ids)
                requests.append(dict(request_id=request["request_id"], gap_id=card["gap_id"], prompt_sha256=request["prompt_sha256"], visible=v, slots=request["slots"],
                                     **{k: response.get(k) for k in ("status", "provider", "model", "usage", "latency_seconds", "category", "http_status", "cost_usd_upper", "delivered",
                                                                     "recording", "finish_reason")}))
            for p in rows:
                if p["candidate"] and p["route"] in ("compose", "revise"):
                    self.read("primitives", "compose or revise", p["candidate"]["primitives"])
                    self.read("counterexamples", "revise a relation", [p["candidate"]["counterexample_id"]] if p["candidate"].get("counterexample_id") else [])
        for card in cards:                                       # the answer rows stay in the view; the result keeps the card readable
            card["reuse"] = [dict(x, lhs=x["lhs"][:400], rhs=x["rhs"][:400]) for x in card["reuse"]]
        return picked, blind, cards, proposals, requests

    def screen(self, x: dict) -> dict:
        """The finite checks on archived text, before it may take a slot. Archived text is reusable only when it is true."""
        spec, got = validate.static(x)
        cx = None
        for step in (lambda: validate.small_world(spec, self.view["safety_counterexamples"], self.runner), lambda: validate.finite(spec, self.runner)):
            if spec is not None and got["ok"]:
                got, cx = step()
        if cx:
            self.cxs.append(cx)
        return dict(name=x["name"], revision=spec["revision"] if spec else None, ok=got["ok"], reason=got["reason"], cx_id=cx["cx_id"] if cx else None)

    def screen_reuse(self, card: dict) -> None:
        """The first true hits fill the reuse slots, the others are named on the card. A chosen one is still fully validated."""
        want, kept = self.cfg["slots"].get("reuse", 0), []
        for x in card["reuse"]:
            if len(kept) >= want:
                break
            got = self.screen(x)
            if got["ok"]:
                kept.append(x)
            else:
                card["reuse_refused"].append(got)
        card["reuse"] = kept

    def portfolio(self) -> list:
        """Archived relations chosen on all training errors at once. They pass the same checks and the same gate as any other."""
        want = self.cfg["portfolio"]
        return self.pick(want) if want and self.view["switches"]["reuse"] is True else []

    def pick(self, want: int) -> list:
        view = self.view
        shelf = {s["revision"]: s for s in view["library"]}
        members = [m["spec"] for m in view["pool"]["members"]]
        verdicts, spent = panels.shelf(list(shelf.values()), self.panels["train"], self.registry, self.setups, jobs=self.cfg["jobs"], pool=self.pool)
        merge_costs(self.costs, spent)
        own, spent = panels.measured(members, self.panels["train"], self.registry, self.setups, self.dir / "panels", jobs=self.cfg["jobs"], pool=self.pool, phase="panel_train")
        merge_costs(self.costs, spent)
        verdicts = {**verdicts, **own}
        cover = {r: panels.covered(v) for r, v in verdicts.items()}
        # One look at the reference builds of the training side is free here: a relation that alarms on any of them would be refused later.
        clean = {r for r in shelf if not any(x["n_ref_alarm"] for x in verdicts[r].values())}
        seen = {r for r in shelf if r in view["archive_index"]}
        held = [cover[m["revision"]] for m in members] + [cover[r] for r in sorted(seen)]
        active = {m["exact_id"] for m in members}
        open_ = {r: cover[r] for r in shelf if r in clean and r not in seen and shelf[r]["exact_id"] not in active}
        picks = tasks.portfolio_order(open_, held, {r: specs.scans(shelf[r]) for r in open_}, want, lambda r: self.screen(shelf[r])["ok"])
        self.read("candidates", "skip what was proposed before", seen)
        rows = []
        for i in range(want):
            s = shelf[picks[i]] if i < len(picks) else None
            rows.append(dict(proposal_id=c.short("pp", "portfolio", view["round"], i + 1, n=16), gap_id="portfolio", round=view["round"], slot=i + 1, route="portfolio",
                             candidate=None if s is None else dict(name=s["name"], lhs=s["lhs"], rhs=s["rhs"], pre=s["pre"], provenance=s["provenance"], works_on=len(cover[s["revision"]])),
                             reason=None if s else "no_archived_relation_adds_anything"))
        return rows

    def reuse_only(self):
        """No card and no model: archived relations in greedy order, through the same admission path. With `portfolio` on it
        chooses from the same measurement on all training inputs as the other arms, else from the question bank."""
        want = self.cfg["cards_per_round"] * sum(self.cfg["slots"].values())
        if self.cfg["portfolio"]:
            found = [x["candidate"] for x in self.pick(want) if x["candidate"]]
        else:
            found, spent = tasks.bulk_reuse(self.view, self.registry, self.setups, want, lambda x: self.screen(x)["ok"], self.pool, self.cfg["jobs"])
            merge_costs(self.costs, spent)
        rows = [dict(proposal_id=c.short("pp", "bulk", self.view["round"], i + 1, n=16), gap_id="bulk-reuse", round=self.view["round"], slot=i + 1, route="reuse", candidate=x, reason=None)
                for i, x in enumerate(found)]
        rows += [dict(proposal_id=c.short("pp", "bulk", self.view["round"], i + 1, n=16), gap_id="bulk-reuse", round=self.view["round"], slot=i + 1, route="reuse", candidate=None,
                      reason="no_archived_relation_adds_anything") for i in range(len(found), want)]
        nothing = dict(chosen=[], skipped=[], resting=[])
        return nothing, nothing, [], rows, []

    # ------------------------------------------------------------ validate
    def validate_all(self, proposals: list) -> tuple[list, dict]:
        view, specs_now, seen = self.view, {}, {}
        active = {m["spec"]["exact_id"]: m["revision"] for m in view["pool"]["members"]}
        shapes = {m["spec"]["struct_id"]: m["revision"] for m in view["pool"]["members"] if m["spec"]["struct_id"]}
        for p in list(proposals):
            if not p["candidate"]:
                p["status"] = "empty"
                continue
            x = dict(p["candidate"])
            x["provenance"] = x.get("provenance") if p["route"] in ("reuse", "portfolio") else dict(kind=p["route"], gap_id=p["gap_id"], request_id=p.get("request_id"))
            spec, first = validate.static(x)
            if spec is None:
                p.update(status="rejected", reason=first["reason"], checks=[first])
                continue
            rev = p["revision"] = spec["revision"]
            spec["primitives"] = x.get("primitives", [])
            twin = active.get(spec["exact_id"]) or shapes.get(spec["struct_id"])
            if twin:
                p.update(status="duplicate_active", reason="already in the pool", duplicate_of=twin, checks=[first])
            elif rev in seen:
                p.update(status="duplicate_round", reason="proposed twice in this round", duplicate_of=seen[rev], checks=[first])
            elif view["archive_index"].get(rev, {}).get("status") in ("rejected", "quarantined"):
                old = view["archive_index"][rev]
                self.read("candidates", "recognise a known failure", [rev])
                self.read("counterexamples", "recognise a known failure", [old["cx_id"]] if old.get("cx_id") else [])
                p.update(status="duplicate_archived", reason=old["reason"], duplicate_of=rev, cx_id=old.get("cx_id"), checks=[first])
            else:
                seen[rev] = p["proposal_id"]
                p["status"] = "validating"
                specs_now[rev] = (spec, p, first)
        for w in view["shadow_waiting"]:                         # not a new proposal: it keeps its slot from the round that made it
            rev = w["spec"]["revision"]
            if rev not in seen and w["spec"]["exact_id"] not in active:
                p = dict(proposal_id=w["proposal_id"], route="shadow_continue", round=view["round"], candidate=None, revision=rev, status="validating", prior=w["prior"])
                proposals.append(p)
                specs_now[rev] = (w["spec"], p, validate.check("static", True))
        self.read("counterexamples", "replay before admission", [x["cx_id"] for x in view["safety_counterexamples"]])
        alive = {}
        for rev, (spec, p, first) in specs_now.items():
            checks, cx = [first], None
            for step in (lambda s=spec: validate.small_world(s, view["safety_counterexamples"], self.runner), lambda s=spec: validate.finite(s, self.runner)):
                got, cx = step()
                checks.append(got)
                if not got["ok"]:
                    break
            p["checks"] = checks
            if checks[-1]["ok"]:
                alive[rev] = (spec, p)
            else:
                self.reject(p, spec, checks[-1], cx)
        return self.score_and_shadow(alive)

    def reject(self, p: dict, spec: dict, failed: dict, cx: dict | None) -> None:
        if cx:
            self.cxs.append(cx)
        status = "quarantined" if failed["reason"] in ("suspected_counterexample", "unresolved_reference_alarm", "unresolved_alarm") else "rejected"
        p.update(status=status, reason=failed["reason"], cx_id=cx["cx_id"] if cx else None)
        self.record(p, spec)

    def record(self, p: dict, spec: dict, **extra) -> str:
        vid = c.short("val", p["proposal_id"], spec["revision"], n=16)
        p["validation_id"] = vid
        known = spec["exact_id"] in self.known["exact"] or spec["struct_id"] in self.known["struct"]
        novelty = "reuse" if known else "new" if spec["struct_id"] else "unknown"
        self.validations.append(dict(validation_id=vid, proposal_id=p["proposal_id"], route=p["route"], novelty=novelty, revision=spec["revision"], spec=spec, checks=p["checks"], status=p["status"],
                                     reason=p["reason"], trust="empirical" if all(x["ok"] for x in p["checks"]) else "unvalidated", cx_id=p.get("cx_id"), **extra))
        return vid

    def score_and_shadow(self, alive: dict) -> tuple[list, dict]:
        view = self.view
        batch = [m["spec"] for m in view["pool"]["members"]] + [s for s, _ in alive.values()]
        verdicts, tables = {}, {}
        for split, panel in self.panels.items():
            verdicts[split], spent = panels.measured(batch, panel, self.registry, self.setups, self.dir / "panels", jobs=self.cfg["jobs"], pool=self.pool, phase="panel_" + split)
            merge_costs(self.costs, spent)
            tables[split] = {rev: sorted(panels.covered(v)) for rev, v in verdicts[split].items()}
        tables["alarms"] = {s["revision"]: sum(v["n_ref_alarm"] for sp in ("train", "dev") for v in verdicts[sp][s["revision"]].values()) for s in batch}
        pool_now = [m["revision"] for m in view["pool"]["members"]]
        cover = {s: population.coverage(pool_now, {k: set(v) for k, v in tables[s].items()}) for s in ("train", "dev")}
        self.read("evidence", "measure the increment over the pool", pool_now)
        passed = []
        for rev, (spec, p) in alive.items():
            both = [x for s in ("train", "dev") for x in verdicts[s][rev].items()]
            alarm, cx = validate.panel_alarms(spec, both, self.registry, self.setups, self.runner)
            p["checks"].append(alarm)
            summary = {s: validate.summarize(verdicts[s][rev]) for s in ("train", "dev")}
            gain = {s: sorted(set(tables[s][rev]) - cover[s]) for s in ("train", "dev")}
            facts = dict(train=dict(summary["train"], new=gain["train"]), dev=dict(summary["dev"], new=gain["dev"]), revision_effect=self.revision_effect(spec, summary))
            if not alarm["ok"]:
                if cx:
                    self.cxs.append(cx)
                p.update(status="rejected" if cx else "quarantined", reason=alarm["reason"], cx_id=cx["cx_id"] if cx else None)
                self.record(p, spec, **facts)
                continue
            if not gain["dev"] and not (tables["train"][rev] or tables["dev"][rev]):
                p.update(status="archived", reason="covers no target of either panel")
                self.record(p, spec, **facts)
                continue
            got, rows, reviews = validate.shadow(spec, view["shadow_items"], self.registry, self.setups, self.runner, self.cfg, view["seed"], f"shadow-r{view['round']}-{rev}", p.get("prior"))
            c.write_jsonl(self.dir / "shadow" / f"r{view['round']}-{rev}.jsonl.gz", [dict(x, record="execution") for x in rows] + [dict(x, record="review") for x in reviews])
            p["checks"].append(got)
            if got["ok"]:
                p.update(status="passed", reason=None)
                passed.append(dict(spec=spec, validation_id=self.record(p, spec, **facts), median_ms=got["median_ms"], proposal_id=p["proposal_id"]))
            else:
                for r in reviews:
                    if r["resolution"] == "false_alarm":
                        cx = validate.counterexample(spec, self.setups(r["setup_hash"]), next(i["slots"] for i in view["shadow_items"] if i["input_id"] == r["input_id"]),
                                                     tuple(r["sql"]), self.registry[r["target_handle"]]["reference"], r["adjudication"], "shadow", self.runner)
                        self.cxs.append(cx)
                        p["cx_id"] = cx["cx_id"]
                        break
                p.update(status="shadow" if got["ok"] is None else "rejected" if got["reason"] in ("false_alarm", "template_bound") else "quarantined", reason=got["reason"])
                self.record(p, spec, **facts)
        return passed, tables

    def revision_effect(self, spec: dict, summary: dict) -> dict | None:
        """What a narrower precondition cost: inputs given up and solved targets lost against the parent."""
        old = [self.view["archive_index"].get(x) for x in spec["parents"]]
        old = [x for x in old if x and x["exact_id"] == spec["exact_id"]]
        if not old:
            return None
        lost = sorted(set(old[0].get("train_targets") or []) - set(summary["train"]["covered"]))
        return dict(parent=spec["parents"], excluded_inputs=summary["train"]["n_ineligible"] + summary["dev"]["n_ineligible"], lost_training_targets=lost)

    # ------------------------------------------------------------ question bank
    def grow_bank(self) -> list:
        view = self.view
        if not view["switches"]["expand_cases"] or not self.cfg["new_cases_per_round"]:
            return []
        parents = sorted((x for x in view["cases"] if x["split"] == "train" and x["source"] != "derived"), key=lambda x: c.digest("parent", view["seed"], view["round"], x["case_id"]))
        known, out, seen = {x["input_id"] for x in view["cases"]}, [], set()

        def save(ref, setup):
            c.write_json(self.dir / "setups" / f"{c.digest('setup', list(setup))}.json", list(setup))
        for p in parents:
            if len(out) >= self.cfg["new_cases_per_round"]:
                break
            if p["bug_id"] in seen:
                continue
            seen.add(p["bug_id"])
            out += population.derive(p, self.registry[p["target_ref"]], self.setups(p["item"]["setup_hash"]), self.runner, save, known, 1, view["round"])
        return out


def group(rows: list, key: str) -> dict:
    out = defaultdict(list)
    for r in rows:
        out[r[key]].append(r)
    return dict(out)
