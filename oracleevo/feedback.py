"""Turns reviews into memory: evidence, solved and reopened questions, gaps, counterexamples.

Called by the controller inside one transaction per batch. Every change is an event whose parents are the review or the
release that caused it, so a decision can be walked back to one execution.
"""
from __future__ import annotations

from collections import defaultdict

from . import common as c
from .memory import State


def gap_id_of(bug_id: str) -> str:
    return c.short("gap", bug_id, n=16)


# ---------------------------------------------------------------- gaps
def move_gap(st: State, gap: dict, to: str, round_no: int, parents, reason: str, key: str) -> str:
    """One status change with its event. `key` makes a repeat harmless."""
    eid = st.event("gap_" + to, f"{gap['gap_id']}:{key}", dict(gap_id=gap["gap_id"], before=gap["status"], after=to, reason=reason), parents, round_no, "train")
    gap["history"].append(dict(before=gap["status"], after=to, round=round_no, event_id=eid, reason=reason))
    gap.update(status=to, last_event=eid)
    if to != "open":
        gap["reopened_open"] = False
    save_gap(st, gap)
    return eid


def save_gap(st: State, gap: dict) -> None:
    st.put("gaps", gap["gap_id"], gap, kind=gap["origin"], status=gap["status"], round=gap["opened_round"])


def gap_evidence(item: dict, case_id: str, origin: str, event_id: str, seq: int, split: str = "train", outcome: str | None = None) -> dict:
    return dict(evidence_id=c.short("evi", event_id, item["input_id"], n=16), input_id=item["input_id"], case_id=case_id, setup_hash=item["setup_hash"], slots=item["slots"],
                q_id=item["q_id"], item=item, origin=origin, event_id=event_id, seq=seq, split=split, outcome=outcome)


def open_gap(st: State, bug: dict, evidence: list, round_no: int, parents, origin: str) -> dict:
    """Creates the gap of one error, or adds evidence to it. One error has one gap however many inputs show it."""
    gid = gap_id_of(bug["bug_id"])
    gap = st.get("gaps", gid)
    if gap is None:
        gap = dict(gap_id=gid, bug_id=bug["bug_id"], target_handle=bug["handle"], family=bug["family"], failure_mode=None, missing_property=None, status="new", evidence=[],
                   evidence_ids=[], attempts=0, failed_attempts=[], origin=origin, opened_round=round_no, reopened=0, reopened_open=False, history=[], last_event=None, waiting=[])
    known = {e["input_id"] for e in gap["evidence"] if e["origin"] == origin}
    fresh = [e for e in evidence if e["input_id"] not in known]
    if fresh and len(gap["evidence"]) < 40:
        gap["evidence"] += fresh
        gap["evidence_ids"] = [e["evidence_id"] for e in gap["evidence"]]
        for e in fresh:
            st.put("evidence", e["evidence_id"], dict({k: v for k, v in e.items() if k != "item"}, gap_id=gid, bug_id=bug["bug_id"], target_handle=bug["handle"]),
                   kind="gap_" + origin, status=e["split"], round=round_no)
    if gap["status"] == "new":
        move_gap(st, gap, "open", round_no, parents, origin, "first")
    elif fresh:
        st.event("gap_evidence", f"{gid}:{fresh[0]['evidence_id']}", dict(gap_id=gid, evidence_ids=[e["evidence_id"] for e in fresh], origin=origin), parents, round_no, "train")
        save_gap(st, gap)
    st.touch("gaps", "write", "controller", "open or extend", [gid], round_no)
    return gap


def solve_gap(st: State, gap: dict | None, round_no: int, parents, case_id: str, execution_id: str) -> None:
    """assigned/open -> verified -> regression. The second step happens when the solving input joins the regression set."""
    if gap is None or gap["status"] == "regression":
        return
    scope = f"input of {case_id}"
    move_gap(st, gap, "verified", round_no, parents, f"confirmed hit on {scope}", execution_id + ":v")
    move_gap(st, gap, "regression", round_no, [gap["last_event"]], f"{case_id} joined the regression set", execution_id + ":r")
    st.touch("gaps", "write", "controller", "close", [gap["gap_id"]], round_no)


# ---------------------------------------------------------------- one reviewed batch
class Absorber:
    def __init__(self, st: State, registry: dict, switches: dict, cases_per_bug: int):
        self.st, self.registry, self.switches, self.cases_per_bug = st, registry, switches, cases_per_bug
        self.to_quarantine: list = []

    def bug(self, handle: str) -> dict:
        x = self.registry[handle]
        return dict(bug_id=x["bug_id"], family=x["family"], handle=handle)

    def strict(self, r: dict) -> bool:
        """A confirmed, non-neutral hit of a relation that never failed on this target's reference in this run."""
        if r["outcome"] != "Hit" or r["confirmed"] is not True or r["neutral"] is not False:
            return False
        return not self.st.count("evidence", "kind='ref_alarm' AND json_extract(body,'$.oracle_revision')=? AND json_extract(body,'$.target_handle')=?",
                                 (r["oracle_revision"], r["target_handle"]))

    def batch(self, batch: dict, rows: list, reviews: list, release_event: str, batch_event: str) -> dict:
        """Writes execution, review and evidence events for every reviewed row, then updates cases and gaps per input."""
        st, round_no = self.st, batch["round"]
        executions, items = {r["execution_id"]: r for r in rows}, {i["input_id"]: i for i in batch["items"]}
        by_input = defaultdict(list)
        for r in reviews:
            x = executions[r["execution_id"]]
            e1 = st.event("execution", x["execution_id"], {k: x[k] for k in ("execution_id", "batch_id", "input_id", "case_id", "target_handle", "oracle_revision", "decision", "role",
                                                                           "placement", "result_hashes", "pool_version")}, [batch_event, release_event], round_no, "train", x["pool_version"])
            e2 = st.event("review", r["review_id"], {k: r[k] for k in ("review_id", "execution_id", "input_id", "outcome", "confirmed", "neutral", "resolution", "reference_hashes",
                                                                      "adjudication", "verifier")} | dict(witness_id=r.get("witness_id")), [e1], round_no, "train", x["pool_version"])
            st.put("reviews", r["review_id"], r, kind=str(r["outcome"]), status=r["resolution"], round=round_no)
            st.put("evidence", c.short("evi", r["review_id"], n=16), dict(evidence_id=c.short("evi", r["review_id"], n=16), review_id=r["review_id"], execution_id=r["execution_id"],
                   oracle_revision=r["oracle_revision"], target_handle=r["target_handle"], bug_id=self.registry[r["target_handle"]]["bug_id"], input_id=r["input_id"],
                   outcome=r["outcome"], resolution=r["resolution"], split="train", batch_kind=batch["kind"], event_id=e2), kind=r["outcome"] or "no_reference", status=r["resolution"], round=round_no)
            by_input[r["input_id"]].append((r, e2))
            if r["resolution"] == "false_alarm":
                self.false_alarm(r, items[r["input_id"]], e2, round_no)
        st.touch("evidence", "write", "review", batch["kind"], [c.short("evi", r["review_id"], n=16) for r in reviews], round_no)
        counts = dict(solved=0, reopened=0, gaps=0, blocked=0)
        for input_id, pairs in sorted(by_input.items()):
            mine = [x for x in rows if x["input_id"] == input_id]
            self.one_input(batch, items[input_id], mine, pairs, counts)
        for r, e in [x for pairs in by_input.values() for x in pairs if x[0]["outcome"] == "ref_alarm"]:
            self.revoke(batch, r, e, counts)
        return counts

    def revoke(self, batch: dict, r: dict, event: str, counts: dict) -> None:
        """The relation failed on this target's reference, so what it solved there before is no longer a strict success."""
        st, rev, handle = self.st, r["oracle_revision"], r["target_handle"]
        for case in st.rows("cases", "status='solved' AND json_extract(body,'$.solved_by')=? AND json_extract(body,'$.target_ref')=?", (rev, handle)):
            case.update(solved_by=None)
            self.reopen(batch, case, case["item"], [event], "complete", f"{case['case_id']}:{r['execution_id']}", "its relation failed on the reference", counts)

    def reopen(self, batch: dict, case: dict, item: dict, parents: list, tried: str, key: str, why: str, counts: dict) -> None:
        """A solved question is open again, and so is its gap."""
        st, round_no = self.st, batch["round"]
        case.update(status="unsolved", reopened=case.get("reopened", 0) + 1)
        st.put("cases", case["case_id"], case, kind=case["source"], status="unsolved", round=case["round"])
        e = st.event("case_regressed", key, dict(case_id=case["case_id"], pool_version=batch["pool_version"], pool_tried=tried, reason=why), parents, round_no, "train")
        gap = open_gap(st, self.bug(item["target_handle"]), [gap_evidence(item, case["case_id"], "regression", e, st.last_seq())], round_no, [e], "regression")
        if gap["status"] != "open":
            gap.update(reopened=gap["reopened"] + 1, reopened_open=True)
            move_gap(st, gap, "open", round_no, [e], f"{case['case_id']} {why}", key + ":re")
            gap["reopened_open"] = True
            save_gap(st, gap)
        counts["reopened"] += 1

    def false_alarm(self, r: dict, item: dict, event: str, round_no: int) -> None:
        """The relation itself is wrong. Store the counterexample and ask the controller to withdraw the revision."""
        st, rev = self.st, r["oracle_revision"]
        x = st.get("candidates", rev) or {}
        cx = dict(cx_id=c.short("cx", rev, r["setup_hash"], r["sql"], n=16), revision=rev, exact_id=x.get("exact_id"), struct_id=x.get("struct_id"), family=x.get("family"), lhs=x.get("lhs"),
                  rhs=x.get("rhs"), setup=item_setup(r, item), slots=item["slots"], sql=r["sql"], rows=None, n_rows=None, status="confirmed", adjudication=r["adjudication"], source="fast loop",
                  event_id=event)
        st.put("counterexamples", cx["cx_id"], cx, kind="fast", status="confirmed", round=round_no)
        st.event("counterexample", cx["cx_id"], dict(cx_id=cx["cx_id"], revision=rev), [event], round_no, "train")
        st.touch("counterexamples", "write", "review", "confirmed false alarm", [cx["cx_id"]], round_no)
        self.to_quarantine.append((rev, cx["cx_id"], event))

    def one_input(self, batch: dict, item: dict, rows: list, pairs: list, counts: dict) -> None:
        st, round_no, handle = self.st, batch["round"], item["target_handle"]
        if not self.registry[handle].get("reference"):
            return
        gap = st.get("gaps", gap_id_of(self.registry[handle]["bug_id"]))
        case = st.get("cases", item["case_id"]) if item.get("case_id") else None
        hits = [(r, e) for r, e in pairs if self.strict(r)]
        blocked = batch["kind"] not in ("bank", "recheck") and not self.switches["feedback"]
        if blocked:
            if hits or any(r["outcome"] == "F2" for r, _ in pairs):
                counts["blocked"] += 1
                st.event("feedback_blocked", f"{batch['batch_id']}:{item['input_id']}", dict(input_id=item["input_id"], outcomes=sorted({str(r["outcome"]) for r, _ in pairs})),
                         [e for _, e in pairs], round_no, "train")
            return
        if hits:
            r, e = hits[0]
            if case is None:
                case = self.new_case(item, r, "fast_new", round_no, e)
            if case is not None and case["status"] != "solved":
                case.update(status="solved", solved_by=r["oracle_revision"], solved_round=round_no)
                st.put("cases", case["case_id"], case, kind=case["source"], status="solved", round=case["round"])
                st.event("case_solved", f"{case['case_id']}:{r['execution_id']}", dict(case_id=case["case_id"], bug_id=case["bug_id"], revision=r["oracle_revision"]), [e], round_no, "train")
                counts["solved"] += 1
            solve_gap(st, gap, round_no, [e], case["case_id"] if case else item["input_id"], r["execution_id"])
            return
        shared = [(r, e) for r, e in pairs if r["outcome"] == "F2" and r["confirmed"]]
        decided = [r for r, _ in pairs if r["outcome"] in ("F1", "F2")]
        # How much of the pool really ran here. A miss under a tight budget is a scheduling question, not a missing relation.
        tried = "partial" if any(x["decision"] == "budget_skip" for x in rows) else "complete"
        if case is not None and case["status"] == "solved" and decided:
            self.reopen(batch, case, item, [e for _, e in pairs], tried, f"{case['case_id']}:{batch['batch_id']}", "is missed again", counts)
            return
        if shared:
            r, e = shared[0]
            origin = "bank" if case is not None else "fast_audit"
            if case is None:
                case = self.new_case(item, r, "fast_audit", round_no, e)
                if case is None and not self.switches["expand_cases"]:
                    return                                       # a fixed bank takes no new example, not even through its gap
            if gap is not None and gap["status"] == "regression":
                return                                       # the error is already caught on another input; this input is only recorded
            seq = st.con.execute("SELECT seq FROM events WHERE event_id=?", (e,)).fetchone()[0]
            ev = gap_evidence(item, case["case_id"] if case else item["input_id"], origin, e, seq, outcome="F2")
            ev["pool_tried"] = tried
            open_gap(st, self.bug(handle), [ev], round_no, [e], origin)
            counts["gaps"] += 1

    def new_case(self, item: dict, r: dict, source: str, round_no: int, event: str) -> dict | None:
        """A reviewed input of a known build joins the bank. The same error keeps one `bug_id`; extra inputs are capped."""
        from .slow.population import case as make
        x = self.registry[item["target_handle"]]
        if not self.switches["expand_cases"]:
            return None
        if self.st.count("cases", "json_extract(body,'$.bug_id')=? AND kind<>'derived'", (x["bug_id"],)) >= self.cases_per_bug + 3:
            return None
        new = make(item["target_handle"], x["bug_id"], x["family"], {**item, "case_id": None}, "train", source, r["review_id"], round_no=round_no)
        new["item"]["case_id"] = new["case_id"]
        self.st.put("cases", new["case_id"], new, kind=source, status="unsolved", round=round_no)
        self.st.event("case_added", new["case_id"], dict(case_id=new["case_id"], bug_id=x["bug_id"], source=source, parent_case=None), [event], round_no, "train")
        return new


def item_setup(r: dict, item: dict) -> list | None:
    return item.get("setup")
