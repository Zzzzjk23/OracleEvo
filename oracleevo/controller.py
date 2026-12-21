"""The controller: the only writer of memory and the only publisher of pool versions.

One loop serves both schedules. `barrier` runs every worker inline and starts the slow round after all of the round's
batches were reviewed. `async` runs workers in processes and starts the slow round part-way, while the fast loop keeps
going on the old version.

Restart: work is a function of files on disk and commits carry business keys, so running the same loop again skips what
was committed and reuses finished shards and received answers.
"""
from __future__ import annotations

import math
import os
import time
from collections import Counter, deque
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from multiprocessing import get_context
from pathlib import Path

from . import common as c
from . import config as config_mod
from . import recorder
from .adapters import archive
from .audit import review
from .fast import execute, workload
from .feedback import Absorber, gap_id_of, move_gap
from .memory import State
from .slow import population, worker
from .slow.providers import AwaitingImport
from .specs import work_item

FOLDERS = ("events", "pools", "rounds", "requests", "responses", "executions", "reviews", "witnesses", "batches", "setups", "private", "shadow", "panels")


class Inline:
    """Runs a job at submission. Order of execution equals order of submission."""
    capacity = 1

    def __init__(self):
        execute.forget_runner()                                  # arms of one process must not pay for each other's queries

    def submit(self, role: str, fn, *args) -> Future:
        f: Future = Future()
        try:
            f.set_result(fn(*args))
        except Exception as e:  # noqa: BLE001 - handed to the caller through the future, like a process pool does
            f.set_exception(e)
        return f

    def close(self):
        pass


def _warm() -> None:
    """Runs once in every worker process. Its imports are done before the first batch, so start-up is not billed to one."""


class Processes:
    """Fresh interpreters, so no worker inherits the state connection."""

    def __init__(self, fast_workers: int):
        ctx = get_context("spawn")
        self.capacity = fast_workers * 2
        self.pools = dict(fast=ProcessPoolExecutor(fast_workers, mp_context=ctx), review=ProcessPoolExecutor(1, mp_context=ctx),
                          slow=ProcessPoolExecutor(1, mp_context=ctx))
        for f in [p.submit(_warm) for p in self.pools.values() for _ in range(p._max_workers)]:
            f.result()

    def submit(self, role: str, fn, *args) -> Future:
        return self.pools[role].submit(fn, *args)

    def close(self):
        for p in self.pools.values():
            p.shutdown(cancel_futures=True)


class Arm:
    """One experimental arm in its own directory: memory, pools, shards, requests and costs are never shared."""

    def __init__(self, root: Path, cfg: dict, arm: str, run_id: str, plan: dict | None = None):
        self.dir, self.cfg, self.arm, self.run_id = Path(root), cfg, arm, run_id
        self.sw = cfg["switches"]
        for d in FOLDERS:
            (self.dir / d).mkdir(parents=True, exist_ok=True)
        if plan is not None and not (self.dir / "private" / "plan.json").exists():
            self.write_plan(plan)
        self.plan = c.read_json(self.dir / "private" / "plan.json")
        self.registry = c.read_json(self.dir / "private" / "registry.json")
        identity = dict(run_id=run_id, arm=arm, seed=cfg["seed"], config_digest=config_mod.digest(cfg), build_digest=self.plan["build_digest"],
                        code_digest=c.digest("code", c.code_hashes()))
        self.st = State(self.dir / "state.sqlite", identity)
        self.setups = execute.setup_loader(self.dir)
        self.back = None
        self.clock = time.time()
        self.elapsed_before = self.st.meta("elapsed") or 0.0

    # ------------------------------------------------------------ data
    def write_plan(self, plan: dict) -> None:
        """Splits what the fast loop may read (targets.json, setups) from what only review and the slow loop read (private/)."""
        for ref, setup in plan["setups"].values():
            self.save_setup(ref, setup)
        reg = plan["registry"]
        c.write_json(self.dir / "targets.json", {h: x["target"] for h, x in reg.items()})
        c.write_json(self.dir / "private" / "registry.json", reg)
        for split in ("train", "dev"):
            c.write_json(self.dir / "private" / f"panel_{split}.json", plan["panels"][split])
        c.write_json(self.dir / "private" / "library.json", plan.get("library", []))
        keep = {k: v for k, v in plan.items() if k not in ("setups", "registry", "panels", "library")}
        keep["build_digest"] = c.digest("data", reg, {s: p["id"] for s, p in plan["panels"].items()}, keep, [x["revision"] for x in plan.get("library", [])])
        c.write_json(self.dir / "private" / "plan.json", keep)

    def save_setup(self, ref: str, setup: list) -> str:
        h = archive.setup_hash(setup)
        path = self.dir / "setups" / f"{h}.json"
        if not path.exists():
            c.write_json(path, list(setup))
        return h

    def panel(self, split: str) -> dict:
        return c.read_json(self.dir / "private" / f"panel_{split}.json")

    def charge(self, key: str, costs: dict) -> None:
        for phase, v in costs.items():
            self.st.charge(f"{key}:{phase}", phase, **v)

    # ------------------------------------------------------------ pools
    @property
    def version(self) -> int:
        v = self.st.meta("active_version")
        return -1 if v is None else v

    def pool(self, version: int | None = None) -> dict:
        return c.read_json(self.dir / "pools" / f"pool_v{self.version if version is None else version}.json")

    def publish(self, members: list, reason: str, parents: list, removed=(), round_no: int | None = None, before=None, after=None) -> str:
        """Write, read back, then switch inside one transaction together with the records of `before` and `after`.

        Batches bind a version when they are issued, so a running batch keeps the old one.
        """
        old = self.version
        snap = population.snapshot(old + 1, None if old < 0 else old, members, reason, parents, removed)
        path = self.dir / "pools" / f"pool_v{snap['version']}.json"
        c.write_json(path, snap)
        back = c.read_json(path)
        if back["digest"] != c.digest("pool", {k: v for k, v in back.items() if k != "digest"}):
            raise ValueError("pool snapshot is damaged")
        c.crash_point("published")
        had = {m["revision"] for m in self.pool(old)["members"]} if old >= 0 else set()
        now = {m["revision"] for m in members}
        added, gone = sorted(now - had), sorted(had - now)
        with self.st.tx():
            if before:
                parents = [*parents, *before()]
            facts = dict(version=snap["version"], parent=snap["parent"], digest=snap["digest"], added=added, removed=gone, reason=reason)
            eid = self.st.event("release", f"v{snap['version']}", dict(facts, rollback_to=snap["parent"]), parents, round_no, "train", snap["version"])
            self.st.put("releases", f"v{snap['version']}", dict(facts, release_id=f"v{snap['version']}", round=round_no, event_id=eid, status="published", consumed_by=None),
                        kind=reason.split(" ")[0], status="published", round=round_no)
            for rev in gone:
                x = self.st.get("candidates", rev)
                x.update(status="quarantined" if reason.startswith("counterexample") else "retired", reason=reason)
                self.st.put("candidates", rev, x, kind=x["route"], status=x["status"], round=x["first_round"])
            self.st.set_meta("active_version", snap["version"])
            if after:
                after()
        c.write_json(self.dir / "pools" / "ACTIVE.json", dict(version=snap["version"], digest=snap["digest"]))
        return eid

    def release_event(self, version: int) -> str:
        return self.st.get_event("release", f"v{version}")["event_id"]

    # ------------------------------------------------------------ start
    def start(self) -> None:
        st, plan = self.st, self.plan
        members = [population.member(s, s["revision"] in plan["base_revisions"], 0) for s in plan["pool0"]]
        if st.has("started", "run"):
            st.event("resumed", f"{time.time():.3f}", dict(version=self.version))
        else:
            opening = recorder.cold_start(self) if plan["cold_start"] else None
            with st.tx():
                e = st.event("started", "run", dict(mode=self.cfg["mode"], schedule=self.cfg["schedule"], switches=self.sw))
                recorder.initial_memory(st, plan)
                if opening:
                    opening(e)
        if self.version < 0:
            self.publish(members, "initial pool", [st.get_event("started", "run")["event_id"]], round_no=0)

    # ------------------------------------------------------------ batches of one round
    def plan_round(self, r: int, final: bool) -> list[dict]:
        """Drafts without a version. Saved once, so a restart sees the same list even though memory has moved on."""
        path = self.dir / "rounds" / f"r{r}_plan.json"
        if path.exists():
            return c.read_json(path)["batches"]
        st, f, seed, out = self.st, self.cfg["fast"], self.cfg["seed"], []

        def add(kind: str, items: list, audit: str, **extra):
            if items:
                n = sum(d["kind"] == kind for d in out)
                out.append(dict(dict(batch_id=f"b{r:02d}-{kind}-{n:03d}", kind=kind, round=r, items=items, audit=audit, audit_rate=self.cfg["audit"]["rate"], seed=seed,
                                     max_relations=f["max_relations"], explore_slots=f["explore_slots"], cost_mode=f["cost_mode"],
                                     max_witnesses=self.cfg["audit"]["max_witnesses"]), **extra))
        everything = max(self.cfg["pool"]["max_members"], len(self.plan["pool0"]))          # the pool may have grown by the time a batch is issued
        # 1 inputs of gaps that wait for a release, and of gaps whose relation exists but was not scheduled
        waiting = [g for g in st.rows("gaps") if g["status"] == "assigned"]
        for missed in (False, True):
            rows = [g for g in waiting if (g["failure_mode"] == "scheduling_miss") == missed]
            items = _unique([dict(e["item"], case_id=e["case_id"]) for g in rows for e in _latest(g["evidence"], 3)])
            limit = everything if missed else f["max_relations"]
            add("recheck", items, "all", gap_ids=[g["gap_id"] for g in rows], max_relations=limit)
        # 2 inputs fixed by the scenario
        for items in self.plan["fixed_batches"].get(str(r), []):
            add("archive", items, self.plan["fixed_audit"])
        # 3 the question bank. It asks whether the pool still solves a question, so every member runs; the tight budget applies to new inputs
        b, info = self.cfg["bank"], None
        if b["gap"] + b["regression"] + b["new"]:
            info = population.draw(st.rows("cases"), seed, r, (b["gap"], b["regression"], b["new"]), b["fill"])
            add("bank", [st.get("cases", i)["item"] for i in info["case_ids"]], "all", max_relations=everything)
        # 4 new inputs
        n = f["final_new_inputs"] if final else f["new_inputs_per_round"]
        if n and self.plan["train_handles"]:
            new = workload.groups(seed, f"r{r}", n, f["inputs_per_group"], self.plan["train_handles"], self.archive_databases("train"), f["archive_share"], self.save_setup)
            for i in range(0, len(new), f["batch_size"]):
                add("new", new[i:i + f["batch_size"]], "sample")
        with st.tx():
            st.event("round_planned", str(r), dict(round=r, final=final, batches=[d["batch_id"] for d in out], bank=info,
                                                   new_inputs=sum(len(d["items"]) for d in out if d["kind"] == "new")), round=r)
            if info:
                st.touch("gaps", "read", "controller", "draw questions", [gap_id_of(st.get("cases", i)["bug_id"]) for i in info["case_ids"]], r)
        c.write_json(path, dict(round=r, final=final, batches=out, bank=info))
        return out

    def archive_databases(self, split: str) -> dict:
        """handle -> its own panel databases with their relations. Schema only."""
        rel, panel = self.plan.get("relations", {}), self.panel(split)
        return {h: [(panel["order"][s], s, self.setups(s), rel[s]) for s in v if rel.get(s)] for h, v in panel["cells"].items()}

    def issue(self, draft: dict) -> str:
        """Binds the draft to the active version. The batch file never changes afterwards."""
        path = self.dir / "batches" / f"{draft['batch_id']}.json"
        if not path.exists():
            c.write_json(path, dict({k: v for k, v in draft.items() if k != "gap_ids"}, pool_version=self.version))
        version = c.read_json(path)["pool_version"]
        self.st.event("batch_issued", draft["batch_id"], dict(batch_id=draft["batch_id"], kind=draft["kind"], pool_version=version), [self.release_event(version)], draft["round"], "train", version)
        return draft["batch_id"]

    # ------------------------------------------------------------ the loop
    def run(self) -> str:
        self.back = Inline() if self.cfg["schedule"] == "barrier" else Processes(self.cfg["fast"]["workers"])
        try:
            self.start()
            self.withdraw_refuted()
            last = self.cfg["rounds"]
            for r in range(last + 1):
                if not self.st.has("round_done", str(r)):
                    self.round(r, final=r == last)
            return self.finish()
        except AwaitingImport as e:
            self.st.event("waiting_for_import", f"{e.ids[0]}:{time.time():.3f}", dict(request_ids=e.ids))
            return "waiting_for_import"
        finally:
            self.back.close()
            self.st.set_meta("elapsed", self.elapsed())

    def elapsed(self) -> float:
        return self.elapsed_before + time.time() - self.clock

    def limit_reached(self, reserve: bool) -> str | None:
        """The reserve is kept for final consumption and review."""
        b = self.cfg["budget"]
        if self.elapsed() > b["wall_seconds"] - (b["reserve_seconds"] if reserve else 0):
            return "wall_seconds"
        for metric in ("sql", "input_tokens", "output_tokens"):
            if self.st.spent(metric) >= b[metric]:
                return metric
        if sum(p.stat().st_size for p in self.dir.rglob("*") if p.is_file()) > b["disk_mb"] << 20:
            return "disk_mb"
        return None

    def slow_wanted(self, r: int, final: bool) -> bool:
        return not final and self.plan.get("slow", True) and self.sw["pool_updates"] and not (r and self.one_shot) and not self.st.has("slow_committed", str(r))

    @property
    def one_shot(self) -> bool:
        """Arms that spend all their proposals at the start, on what the cold start showed."""
        return self.sw["llm"] == "static" or self.sw["reuse"] == "bulk"

    def round(self, r: int, final: bool = False) -> None:
        drafts = self.plan_round(r, final)
        by_id = {d["batch_id"]: d for d in drafts}
        queue = deque(d for d in drafts if not self.st.has("batch_reviewed", d["batch_id"]))
        done, want_slow, stopped = len(drafts) - len(queue), self.slow_wanted(r, final), None
        trigger = 0 if self.one_shot and want_slow else len(drafts) if self.cfg["schedule"] == "barrier" else max(1, math.ceil(len(drafts) * self.cfg["fast"]["slow_starts_after"]))
        running: dict = {}

        def busy(role: str) -> int:
            return sum(k == role for k, _ in running.values())
        while True:
            stopped = stopped or self.limit_reached(reserve=not final)
            if stopped and queue:
                self.st.event("budget_stop", f"{r}:{stopped}", dict(limit=stopped, unfinished=[d["batch_id"] for d in queue]), round=r)
                queue.clear()
            # Later batches wait until the slow round has started, so that both loops really run side by side in `async`.
            held = want_slow and not busy("slow")
            while queue and busy("fast") < self.back.capacity and busy("review") < self.cfg["audit"]["max_review_backlog"] and not (held and len(drafts) - len(queue) >= trigger):
                bid = self.issue(queue.popleft())
                running[self.back.submit("fast", execute.run_batch, str(self.dir), bid)] = ("fast", bid)
            if want_slow and not busy("slow") and (done >= trigger or (not queue and not running)):
                if stopped:
                    self.st.event("slow_skipped", str(r), dict(reason=stopped), round=r)
                    want_slow = False
                else:
                    self.freeze_view(r)
                    running[self.back.submit("slow", worker.run_round, str(self.dir), r)] = ("slow", r)
                    if queue:
                        continue
            if not running:
                break
            finished, _ = wait(list(running), return_when=FIRST_COMPLETED)
            for f in sorted(finished, key=lambda f: ("fast", "review", "slow").index(running[f][0])):
                role, ref = running.pop(f)
                value = f.result()
                if role == "fast":
                    running[self.back.submit("review", review.review_batch, str(self.dir), ref)] = ("review", ref)
                elif role == "review":
                    self.absorb(ref, by_id[ref], value)
                    done += 1
                else:
                    self.commit_slow(r, value)
                    want_slow = False
        with self.st.tx():
            self.st.put("rounds", str(r), dict(round=r, final=final, version=self.version, batches=done, stopped=stopped), status="done", round=r)
            self.st.event("round_done", str(r), dict(round=r, version=self.version, final=final, stopped=stopped), round=r, pool_version=self.version)
        self.st.set_meta("elapsed", self.elapsed())

    # ------------------------------------------------------------ commit of fast work
    def absorb(self, bid: str, draft: dict, review_info: dict) -> None:
        """Execution shard, review shard and their consequences in memory become visible together."""
        st = self.st
        if st.has("batch_reviewed", bid):
            return
        batch = c.read_json(self.dir / "batches" / f"{bid}.json")
        ex_path, ex_mark = execute.shard_paths(self.dir, "executions", bid)
        info, rows = c.read_json(ex_mark), c.read_jsonl(ex_path)
        reviews = c.read_jsonl(execute.shard_paths(self.dir, "reviews", bid)[0])
        wrong = {r["input_id"] for r in reviews if r["resolution"] == "false_alarm"}
        for i in batch["items"]:                             # a counterexample keeps its data, not only the hash
            i["setup"] = self.setups(i["setup_hash"]) if i["input_id"] in wrong else None
        version, r = batch["pool_version"], batch["round"]
        absorber = Absorber(st, self.registry, self.sw, self.cfg["data"]["cases_per_bug"])
        with st.tx():
            rel = self.release_event(version)
            reasons = [g["last_event"] for g in (st.get("gaps", i) for i in draft.get("gap_ids", [])) if g]
            facts = dict(batch_id=bid, kind=batch["kind"], pool_version=version, decisions=info["decisions"], started=info["started"], ended=info["ended"])
            e = st.event("batch_executed", bid, dict(facts, rows=info["rows"], sha256=info["sha256"]), [rel, *reasons], r, "train", version)
            st.put("batches", bid, dict(facts, round=r, inputs=len(batch["items"]), outcomes=review_info["outcomes"], resolutions=review_info["resolutions"],
                                        reviewed=review_info["ended"]), kind=batch["kind"], status="reviewed", round=r)
            self.charge(bid, info["costs"])
            self.charge(bid + ":review", review_info["costs"])
            self.consume(rows, version, bid, e)
            counts = absorber.batch(batch, rows, reviews, rel, e)
            st.event("batch_reviewed", bid, dict(batch_id=bid, sha256=review_info["sha256"], reviews=len(reviews), outcomes=review_info["outcomes"],
                                                 resolutions=review_info["resolutions"], **counts), [e], r, "train", version)
            self.after_recheck(draft, rows, e, r)
        c.crash_point("reviewed")
        for rev, cx_id, event in absorber.to_quarantine:
            self.quarantine(rev, cx_id, event, r)
        st.set_meta("elapsed", self.elapsed())

    def consume(self, rows: list, version: int, bid: str, event: str) -> None:
        """A release counts as used when one of its new members really ran in a batch bound to that version or a later one."""
        ran = {r["oracle_revision"]: r["execution_id"] for r in rows if r["decision"] in ("equal", "alarm")}
        for x in self.st.rows("releases", "status='published'"):
            hit = sorted(set(x["added"]) & set(ran)) if x["version"] <= version else []
            if hit:
                x.update(status="consumed", consumed_by=dict(batch_id=bid, execution_id=ran[hit[0]], revisions=hit))
                self.st.put("releases", x["release_id"], x, kind=x["reason"].split(" ")[0], status="consumed", round=x["round"])
                self.st.event("release_consumed", x["release_id"], dict(version=x["version"], batch_id=bid, revisions=hit, execution_id=ran[hit[0]]), [event, x["event_id"]],
                              pool_version=version)

    def after_recheck(self, draft: dict, rows: list, event: str, r: int) -> None:
        """A gap that is still `assigned` after its recheck goes back to open, with the reason."""
        for gid in draft.get("gap_ids", []):
            g = self.st.get("gaps", gid)
            if g["status"] != "assigned":
                continue
            ran = {x["oracle_revision"] for x in rows if x["target_handle"] == g["target_handle"] and x["decision"] in ("equal", "alarm")}
            missed = g["waiting"] and not set(g["waiting"]) & ran
            move_gap(self.st, g, "open", r, [event], "the released relation was not scheduled on this input" if missed else "the relations ran and do not separate the programs here",
                     f"recheck-{r}")

    def withdraw_refuted(self) -> None:
        """A process may die between storing a counterexample and withdrawing its relation. The restart does it before any batch."""
        for rev in sorted({m["revision"] for m in self.pool()["members"]}):
            for x in self.st.rows("counterexamples", "status='confirmed' AND json_extract(body,'$.revision')=?", (rev,))[:1]:
                event = x.get("event_id") or self.st.get_event("counterexample", x["cx_id"])["event_id"]
                done = [int(e["key"]) for e in self.st.events("round_done")]
                self.quarantine(rev, x["cx_id"], event, max(done, default=-1) + 1)

    def quarantine(self, rev: str, cx_id: str, event: str, r: int) -> None:
        """A confirmed counterexample removes the revision at once, base or not. New batches cannot get it any more."""
        members = self.pool()["members"]
        if rev in {m["revision"] for m in members}:
            self.publish([m for m in members if m["revision"] != rev], f"counterexample {cx_id}", [event], [rev], r)

    # ------------------------------------------------------------ slow loop hand-over
    def freeze_view(self, r: int) -> None:
        """Everything the slow round may read, cut at the watermark. Reviews that arrive later belong to the next round."""
        path, st = self.dir / "rounds" / f"r{r}_view.json", self.st
        if not path.exists():
            c.write_json(path, self.make_view(r))
        v = c.read_json(path)
        st.event("round_frozen", str(r), dict(round=r, watermark=v["watermark"], view_digest=v["digest"], pool_version=v["pool"]["version"],
                                              open_gaps=sum(g["status"] == "open" for g in v["gaps"])), round=r, pool_version=v["pool"]["version"])

    def make_view(self, r: int) -> dict:
        st, cfg, history = self.st, self.cfg, self.sw["history"]
        cands, prims, cxs = st.rows("candidates"), st.rows("primitives"), st.rows("counterexamples")
        active = {m["revision"] for m in self.pool()["members"]}
        slow = dict(cfg["slow"])
        if self.one_shot:                                        # one round spends what the other arms spend over all rounds
            slow["cards_per_round"] *= cfg["rounds"]
        shadow = self.plan.get("shadow_items")
        if shadow is None:
            known = self.panel_inputs()
            made = workload.groups(cfg["seed"], f"shadow-r{r}", slow["shadow_inputs"], cfg["fast"]["inputs_per_group"], self.plan["dev_handles"], self.archive_databases("dev"),
                                   cfg["fast"]["archive_share"], self.save_setup)
            shadow = [i for i in made if i["input_id"] not in known]
        view = dict(round=r, watermark=st.last_seq(), seed=cfg["seed"], slow=slow, switches=self.sw, provider=cfg["provider"], pool=self.pool(), gaps=st.rows("gaps"),
                    cases=st.rows("cases"), family_history=self.family_history(), shadow_items=shadow,
                    candidates=cands if history else [x for x in cands if x["revision"] in active],
                    counterexamples=cxs if history else [], safety_counterexamples=cxs,
                    archive_index={x["revision"]: {k: x.get(k) for k in ("status", "reason", "exact_id", "cx_id", "train_targets")} for x in cands},
                    primitives=prims if history else [dict(p, uses=0, successes=0) for p in prims if p["source"] == "seed"],
                    library=c.read_json(self.dir / "private" / "library.json") if self.sw["reuse"] else [],
                    shadow_waiting=[self.waiting(x) for x in cands if x["status"] == "shadow"])
        return dict(view, digest=c.digest("view", view))

    def waiting(self, x: dict) -> dict:
        """A relation that has not seen enough shadow inputs yet."""
        v = self.st.get("validations", x["validation_id"])
        last = v["checks"][-1]
        return dict(spec=v["spec"], proposal_id=v["proposal_id"], prior=dict(inputs=last["comparable_inputs"], states=last["states"]))

    def panel_inputs(self) -> set:
        out = set()
        for p in map(self.panel, ("train", "dev")):
            for h, v in p["cells"].items():
                for s, qs in v.items():
                    out |= {work_item(h, "", s, p["inputs"][s][str(q)], "")["input_id"] for q in qs}
        return out

    def family_history(self) -> list:
        """[round, family, progressed]. Progressed means the gap picked then is closed, or waits for its recheck."""
        out = []
        for e in self.st.events("gap_picked"):
            g = self.st.get("gaps", e["payload"]["gap_id"])
            if g:
                out.append([e["round"], g["family"], g["status"] in ("assigned", "verified", "regression")])
        return out

    def commit_slow(self, r: int, result: dict) -> None:
        """Writes the round's records and, when the gate lets something through, switches the pool in the same transaction.

        The release decision is taken here against the pool as it is now: a quarantine may have happened meanwhile.
        """
        st = self.st
        if st.has("slow_committed", str(r)):
            return
        tables = {s: {k: set(v) for k, v in result["tables"][s].items()} for s in ("train", "dev")}
        withdrawn = {x["revision"] for x in st.rows("counterexamples", "status='confirmed'")}
        members, decisions, removed = population.choose_release(self.pool(), result["passed"], tables["train"], tables["dev"], result["tables"]["alarms"],
                                                                {h: x["family"] for h, x in self.registry.items()}, self.cfg["pool"]["max_members"], withdrawn, r,
                                                                self.sw["pool_updates"], "train" if self.sw["reuse"] == "bulk" else "dev")
        promoted = {d["revision"]: d for d in decisions if d["decision"] == "promoted"}

        def closing() -> None:
            recorder.settle_gaps(st, r, result, promoted, self.version)
            st.event("slow_committed", str(r), dict(round=r, watermark=result["watermark"], base_version=result["base_version"], version=self.version, promoted=sorted(promoted),
                                                    decisions=decisions, started=result["started"], ended=result["ended"],
                                                    proposals=dict(Counter(p["status"] for p in result["proposals"]))),
                     [st.get_event("round_frozen", str(r))["event_id"]], r, "train", self.version)
        if promoted:
            self.publish(members, "promotion", [], removed, r, before=lambda: recorder.write_round(st, r, result, decisions), after=closing)
        else:
            with st.tx():
                recorder.write_round(st, r, result, decisions)
                closing()

    # ------------------------------------------------------------ end
    def finish(self) -> str:
        from . import report
        st = self.st
        limits = sorted({e["payload"]["limit"] for e in st.events("budget_stop")} | {e["payload"]["reason"] for e in st.events("slow_skipped")})
        status = "finished_within_limits" if limits else "finished"
        unanswered = Counter(q["status"] for q in st.rows("requests") if q["status"] != "received")
        st.event("finished", "run", dict(status=status, version=self.version, limits=limits, unanswered=dict(unanswered)), pool_version=self.version)
        st.set_meta("elapsed", self.elapsed())
        report.arm_outputs(self.dir)
        return status


def _latest(evidence: list, n: int) -> list:
    return sorted(evidence, key=lambda e: (e["origin"] != "fast_audit", -e["seq"], e["input_id"]))[:n]


def _unique(items: list) -> list:
    seen: dict = {}
    for i in items:
        seen.setdefault(i["input_id"], i)
    return list(seen.values())


def provider_ready(cfg: dict) -> str | None:
    """None when the configured provider can be used now, else the reason."""
    p = cfg["provider"]
    if p["kind"] == "live" and not os.environ.get(p["params"]["key_env"]):
        return f"environment variable {p['params']['key_env']} is not set"
    return None
