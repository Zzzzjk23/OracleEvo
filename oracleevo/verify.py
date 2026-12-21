"""Independently reconcile OracleEvo runs from immutable files and read-only event history."""
from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from functools import cached_property
from pathlib import Path

import yaml

from . import common as c

DEFAULTS = {"replay": ("feedback", "replay", "negative", "recovery"), "pilot": ("live", "async", "consumption"), "compare": (), "current": ()}
GROUPS = {"accounts", *DEFAULTS["replay"], *DEFAULTS["pilot"]}
MISSING = "insufficient_evidence"


class Missing(ValueError):
    """Required raw evidence is unavailable."""


def need(value, label):
    """Require a nonempty collection or identifier."""
    if not value:
        raise Missing(label)
    return value


def first(rows, label):
    """Explain which record was missing when a lookup has no matches."""
    return need(next(iter(rows), None), label)


class Check:
    """Accumulate all differences for a named test."""

    def __init__(self, name):
        """Start with no observations."""
        self.name = name
        self.data = {}
        self.diffs = []
        self.status = "pass"
        self.note = ""

    def compare(self, field, expected, actual):
        """Keep mismatches with their exact source or row identifier."""
        if expected != actual:
            self.diffs.append(dict(field=field, expected=expected, actual=actual))

    def fields(self, label, expected, actual):
        """Check required fields in a larger record."""
        for key, value in expected.items():
            self.compare(f"{label}.{key}", value, actual[key])


class Report(list):
    """Keep independent checks running even when one source is incomplete."""

    @contextmanager
    def check(self, name, informational=False):
        """Translate data errors to evidence gaps and unexpected errors to failures."""
        test = Check(name)
        try:
            yield test
        except (Missing, FileNotFoundError, KeyError, IndexError, sqlite3.OperationalError) as exc:
            test.status, test.note = MISSING, f"missing evidence ({type(exc).__name__}) {exc}"
        except Exception as exc:
            test.status, test.note = "fail", f"{type(exc).__name__} {exc}"
        if test.diffs:
            test.status = "fail"
            test.note = f"{len(test.diffs)} differences, first at {test.diffs[0]['field']} " + test.note
        if not test.note:
            short = [f"{k}={v}" if len(str(v)) <= 55 else f"{k} in verify.json" for k, v in test.data.items()]
            test.note = ", ".join(short) or "no discrepancies"
        message = " ".join(test.note.split())
        print(f"{test.status}  {name}  {message}")
        self.append(dict(name=name, status=test.status, message=message, evidence=test.data, differences=test.diffs, informational=informational))


def files(folder, pattern="*.json"):
    """Index files by stem, preserving deterministic order."""
    return {p.stem: c.read_json(p) for p in sorted(folder.glob(pattern))}


class Arm:
    """Read raw data lazily so a missing source only affects dependent checks."""

    def __init__(self, path):
        """Locate one arm."""
        self.path = path
        self.name = path.name

    def query(self, sql):
        """Open a short-lived, read-only connection."""
        path = self.path / "state.sqlite"
        if not path.is_file():
            raise Missing(str(path))
        uri = path.resolve().as_uri()
        with closing(sqlite3.connect(uri + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            return db.execute(sql).fetchall()

    def table(self, name):
        """Keep both the indexed status and the JSON body."""
        rows = self.query(f"SELECT id,status,body FROM {name} ORDER BY round,id")
        return {r["id"]: dict(json.loads(r["body"]), db_status=r["status"]) for r in rows}

    @cached_property
    def events(self):
        """Decode events in durable sequence order."""
        return [dict(r, parents=json.loads(r["parent_ids"]), p=json.loads(r["payload"])) for r in self.query("SELECT * FROM events ORDER BY seq")]

    @cached_property
    def index(self):
        """Group events by type and business key."""
        out = defaultdict(dict)
        for e in self.events:
            out[e["type"]][e["key"]] = e
        return out

    def of(self, kind):
        """Return events of one kind in commit order."""
        return self.index[kind].values()

    @cached_property
    def active(self):
        """Read the authoritative active version."""
        return int(need(self.query("SELECT value FROM meta WHERE key='active_version'"), "meta.active_version")[0][0])

    @cached_property
    def config(self):
        """Read the effective arm configuration."""
        return c.read_json(self.path / "config.json")

    @cached_property
    def pools(self):
        """Index snapshots by filename version."""
        return {int(k[6:]): v for k, v in need(files(self.path / "pools", "pool_v*.json"), "pools/pool_v*.json").items()}

    @cached_property
    def registry(self):
        """Resolve target handles to bug identifiers and builds."""
        return c.read_json(self.path / "private/registry.json")

    @cached_property
    def batches(self):
        """Read immutable batch bindings."""
        return files(self.path / "batches")

    @cached_property
    def requests(self):
        """Read request files."""
        return files(self.path / "requests")

    @cached_property
    def responses(self):
        """Read response files."""
        return files(self.path / "responses")

    @cached_property
    def sent(self):
        """Count sent markers even if a request was lost."""
        return {p.stem for p in (self.path / "requests").glob("*.sent")}

    @cached_property
    def costs(self):
        """Sum charges independently across phases."""
        return Counter(dict(self.query("SELECT metric,sum(amount) FROM ledger GROUP BY metric")))

    def shard(self, bid, kind="executions"):
        """Read one compressed shard."""
        return c.read_jsonl(self.path / kind / (bid + ".jsonl.gz"))


def classify(side_status, result_hashes, reference_status, reference_hashes):
    """Classify four results, giving reference uncertainty and disagreement priority."""
    if reference_status is None and reference_hashes is None:
        return None
    for status, hashes, unknown in ((reference_status, reference_hashes, "ref_unknown"), (side_status, result_hashes, "target_unknown")):
        if not status or len(status) != 2:
            raise Missing(f"{unknown} needs two statuses and hashes")
        if list(status) != ["ok", "ok"]:
            return unknown
        if not hashes or len(hashes) != 2 or not all(hashes):
            raise Missing(f"{unknown} missing successful result hash")
        if hashes[0] != hashes[1]:
            return "ref_alarm" if unknown == "ref_unknown" else "Hit"
    return "F1" if result_hashes[0] == reference_hashes[0] else "F2"


def outcome(x, review):
    """Take only status and hash fields from the matched rows."""
    return classify(x["side_status"], x["result_hashes"], review["reference_status"], review["reference_hashes"])


def exact(pair):
    """Hash a direction-independent single SQL pair."""
    return c.digest("tpl", [sorted((pair["lhs"], pair["rhs"]))])


def accounts(a, report):
    """Reconcile disjoint sources for one arm."""
    prefix = f"accounts.{a.name}."
    with report.check(prefix + "parents") as t:
        seen = {}
        for e in a.events:
            for pid in e["parents"]:
                t.compare(f"seq {e['seq']} parent {pid}", True, pid in seen and seen[pid] < e["seq"])
            seen[e["event_id"]] = e["seq"]
        t.data.update(events=len(need(seen, "events")))
    with report.check(prefix + "pools") as t:
        releases = list(need(a.of("release"), "release events"))
        need(0 in a.pools, "pool_v0.json")
        for e in releases:
            need(e["p"]["version"] in a.pools, f"snapshot for {e['key']}")
        t.compare("versions", sorted(a.pools), [e["p"]["version"] for e in releases])
        t.compare("active_version", releases[-1]["p"]["version"], a.active)
        previous = set()
        for version, pool in sorted(a.pools.items()):
            label = f"pool_v{version}"
            sha = c.digest("pool", {k: v for k, v in pool.items() if k != "digest"})
            t.fields(label, dict(version=version, digest=sha), pool)
            members = {m["revision"] for m in pool["members"]}
            t.compare(label + ".unique", len(pool["members"]), len(members))
            facts = dict(digest=sha, added=sorted(members - previous), removed=sorted(previous - members))
            t.fields(label + ".release", facts, a.index["release"][f"v{version}"]["p"])
            previous = members
        t.data.update(versions=sorted(a.pools), active=a.active)
    with report.check(prefix + "shards") as t:
        reconcile_shards(a, t)
    with report.check(prefix + "reviews") as t:
        reconcile_reviews(a, t)
    with report.check(prefix + "repeats") as t:
        reconcile_repeats(a, t)
    with report.check(prefix + "requests") as t:
        reconcile_requests(a, t)
    with report.check(prefix + "slots") as t:
        reconcile_slots(a, t)


def reconcile_shards(a, t):
    """Check byte integrity first, then counts, decisions and the input cross product."""
    totals = Counter()
    ids = sorted(a.batches)
    for bid in a.index["batch_executed"]:
        need(bid in a.batches, f"batches/{bid}.json")
    for kind, event in (("executions", "batch_executed"), ("reviews", "batch_reviewed")):
        folder = a.path / kind
        t.compare(event, ids, sorted(a.index[event]))
        for suffix in (".jsonl.gz", ".done"):
            found = sorted(p.name[:-len(suffix)] for p in folder.glob("*" + suffix))
            if set(ids) - set(found):
                raise Missing(f"{kind} {sorted(set(ids) - set(found))} {suffix}")
            t.compare(kind + suffix, ids, found)
        for bid, batch in a.batches.items():
            label = f"{kind}/{bid}"
            t.compare(label + ".batch_id", bid, batch["batch_id"])
            done = c.read_json(folder / (bid + ".done"))
            ev = a.index[event][bid]["p"]
            sha = c.sha256_file(folder / (bid + ".jsonl.gz"))
            version = batch["pool_version"]
            t.fields(label + ".done", dict(sha256=sha, batch_id=bid, pool_version=version), done)
            t.fields(label + ".event", dict(sha256=sha, batch_id=bid), ev)
            rows = a.shard(bid, kind)
            totals[kind] += len(rows)
            t.compare(label + ".rows", len(rows), done["rows"])
            if kind == "executions":
                counts = dict(decisions=dict(Counter(x["decision"] for x in rows)))
                totals.update(counts["decisions"])
                t.fields(label, dict(rows=len(rows), pool_version=version, started=done["started"], ended=done["ended"]), ev)
                members = a.pools[version]["members"]
                t.compare(label + ".unique_ids", len(rows), len({x["execution_id"] for x in rows}))
                expected = Counter((i["input_id"], m["revision"]) for i in batch["items"] for m in members)
                actual = Counter((x["input_id"], x["oracle_revision"]) for x in rows)
                t.compare(label + ".product", len(batch["items"]) * len(members), len(rows))
                t.compare(label + ".missing", [], list((expected - actual).elements()))
                t.compare(label + ".extra", [], list((actual - expected).elements()))
            else:
                counts = dict(outcomes=dict(Counter(str(x["outcome"]) for x in rows)), resolutions=dict(Counter(x["resolution"] for x in rows)))
                t.compare(label + ".reviews", len(rows), ev["reviews"])
            for x in rows:
                t.fields(x["execution_id"], dict(batch_id=bid, pool_version=version), x)
            t.fields(label + ".done", counts, done)
            t.fields(label + ".event", counts, ev)
    t.data.update(batches=len(ids), totals=dict(totals))
    t.note = f"{len(ids)} batches, {totals['executions']} executions, {totals['reviews']} reviews"


def reconcile_reviews(a, t):
    """Join rows to events and qualify successes only after collecting all vetoes."""
    veto, hits, reviewed, executions = set(), [], set(), set()
    counts = Counter()
    for bid in a.batches:
        xs = {x["execution_id"]: x for x in a.shard(bid)}
        alarms = set()
        for xid, x in xs.items():
            if x["side_status"] == ["ok", "ok"]:
                left, right = x["result_hashes"]
                need(left and right, f"{xid} missing target hashes")
                t.compare(xid, "equal" if left == right else "alarm", x["decision"])
            elif x["decision"] in ("alarm", "equal"):
                t.compare(xid, ["ok", "ok"], x["side_status"])
            elif x["decision"] not in ("unknown", "execution_error", "missing_slot", "ineligible", "budget_skip", "invalid_sql"):
                t.compare(xid + ".decision", "known decision", x["decision"])
            if x["decision"] == "alarm":
                alarms.add(xid)
        for r in a.shard(bid, "reviews"):
            xid, rid = r["execution_id"], r["review_id"]
            if xid not in xs or xid in executions or rid in reviewed:
                t.compare(rid + ".unique_execution", True, False)
                continue
            x = xs[xid]
            reviewed.add(rid)
            executions.add(xid)
            alarms.discard(xid)
            key = (x["target_handle"], x["oracle_revision"])
            result = outcome(x, r)
            t.compare(rid + ".reference", bool(a.registry[key[0]]["reference"]), result is not None)
            t.fields(rid, dict(input_id=x["input_id"], target_handle=key[0], oracle_revision=key[1], outcome=result, fast_decision=x["decision"]), r)
            xe, re = a.index["execution"][xid], a.index["review"][rid]
            t.fields(xid, {k: x[k] for k in ("execution_id", "input_id", "batch_id", "pool_version", "oracle_revision", "decision", "target_handle")}, xe["p"])
            t.fields(rid, {k: r[k] for k in ("review_id", "execution_id", "input_id", "confirmed", "neutral", "outcome", "resolution")}, re["p"])
            t.compare(rid + ".parent", True, xe["event_id"] in re["parents"])
            counts[str(result)] += 1
            if result == "ref_alarm":
                veto.add(key)
            if result == "Hit" and r["confirmed"] is True and r["neutral"] is False:
                hits.append((key, x["input_id"], re["event_id"]))
        t.compare(bid + ".unreviewed_alarms", [], sorted(alarms))
    t.compare("review events", sorted(reviewed), sorted(a.index["review"]))
    t.compare("execution events", sorted(executions), sorted(a.index["execution"]))
    strict = {eid: (a.registry[h]["bug_id"], iid, rev) for (h, rev), iid, eid in hits if (h, rev) not in veto}
    solved = set()
    for cid, row in a.table("cases").items():
        t.compare(cid, row["status"], row["db_status"])
        if row["status"] != "solved":
            continue
        bug = row["bug_id"]
        solved.add(bug)
        cold = row["source"] == "cold_start" and any(row["target_ref"] in e["p"]["base_covered"] for e in a.of("cold_start"))
        if not cold:
            proof = (bug, row["input_id"], row["solved_by"])
            valid = any(e["p"]["case_id"] == cid and e["p"]["bug_id"] == bug and e["p"]["revision"] == row["solved_by"]
                        and any(strict.get(p) == proof for p in e["parents"]) for e in a.of("case_solved"))
            t.compare(cid + ".strict_review", True, valid)
    t.data.update(outcomes=dict(counts), strict_bugs=sorted({v[0] for v in strict.values()}), solved_bugs=sorted(solved))
    t.note = f"{len(reviewed)} reviews, {len(t.data['strict_bugs'])} strict bugs, {len(solved)} solved bugs"


def reconcile_repeats(a, t):
    """Judge the raw repeats behind every strict bug. They sit in the review shard, or in recheck.json for older runs."""
    path = a.path.parents[1] / "recheck.json"
    again = {r["review_id"]: r for r in c.read_json(path)["rows"] if r["arm"] == a.name} if path.exists() else {}
    veto, hits = set(), []
    for bid in a.batches:
        xs = {x["execution_id"]: x for x in a.shard(bid)}
        for r in a.shard(bid, "reviews"):
            x = xs[r["execution_id"]]
            key, result = (x["target_handle"], x["oracle_revision"]), outcome(x, r)
            veto |= {key} if result == "ref_alarm" else set()
            if result == "Hit" and r["confirmed"] is True and r["neutral"] is False:
                hits.append((key, r))
    proven, unproven, source = set(), set(), Counter()
    for key, r in hits:
        if key in veto:
            continue
        bug, extra = a.registry[key[0]]["bug_id"], again.get(r["review_id"])
        runs = r.get("repeat_results") or (extra or {}).get("repeat_results")
        unproven.add(bug)
        if not runs:
            continue
        sides = [[[s for s, _ in one[k]] for k in ("target", "reference")] + [[h for _, h in one[k]] for k in ("target", "reference")] for one in runs]
        t.compare(r["review_id"] + ".repeats", ["Hit", "Hit"], [classify(ts, th, rs, rh) for ts, rs, th, rh in sides])
        if extra:
            t.compare(r["review_id"] + ".neutral_again", False, extra["neutral"])
        proven.add(bug)
        source["recheck.json" if not r.get("repeat_results") else "review shard"] += 1
    t.data.update(bugs=len(unproven), proven=len(proven), source=dict(source))
    if unproven - proven:
        raise Missing(f"raw repeats of {len(unproven - proven)} strict bugs, first {min(unproven - proven)}; run the recheck command")
    t.note = f"{len(proven)} strict bugs with two raw repeats each, from {dict(source)}"


def reconcile_requests(a, t):
    """Rebuild request and token charges from the on-disk exchange."""
    ids = sorted(a.requests)
    for rid in a.index["request"]:
        need(rid in a.requests, f"requests/{rid}.json")
    if set(ids) - a.responses.keys():
        raise Missing(f"responses for {sorted(set(ids) - a.responses.keys())}")
    t.compare("response files", ids, sorted(a.responses))
    table = a.table("requests")
    for label, source in (("requests", table), ("request events", a.index["request"]), ("response events", a.index["response"])):
        t.compare(label, ids, sorted(source))
    costs = dict(requests=len(ids), live_requests=len(a.sent), input_tokens=0, output_tokens=0)
    expected_sent = set()
    for rid, q in a.requests.items():
        answer = a.responses[rid]
        facts = dict(request_id=rid, provider=q["provider"], prompt_sha256=c.digest("prompt", q["prompt"]))
        t.fields(rid, facts, q)
        t.fields(rid + ".response", facts, answer)
        t.fields(rid + ".request_event", facts, a.index["request"][rid]["p"])
        status = dict(status=answer["status"], usage=answer["usage"])
        t.fields(rid + ".response_event", status, a.index["response"][rid]["p"])
        t.fields(rid + ".table", dict(facts, **status), table[rid])
        if q["provider"] == "live" and answer["status"] not in ("blocked_budget", "blocked_provider"):
            expected_sent.add(rid)
        if answer["usage"] is not None:
            for k in ("input_tokens", "output_tokens"):
                costs[k] += answer["usage"][k]
    t.compare("sent", sorted(expected_sent), sorted(a.sent))
    t.fields("ledger", costs, a.costs)
    t.data.update(costs)


def reconcile_slots(a, t):
    """Count paid slots per round, excluding shadow continuations."""
    cfg = a.config
    bulk = cfg["switches"]["reuse"] == "bulk"
    slots = sum(cfg["slow"]["slots"].values())
    expected, actual = Counter(), Counter()
    cards = defaultdict(list)
    for e in a.of("gap_picked"):
        cards[e["round"]].append(e["p"]["gap_id"])
        expected[e["round"]] += slots
    for e in a.of("slow_committed"):
        number = e["round"]
        result = c.read_json(a.path / "rounds" / f"r{number}_result.json")
        t.compare(f"round {number} cards", sorted(card["gap_id"] for card in result["cards"]), sorted(cards[number]))
    if bulk:
        t.compare("bulk.cards", 0, len(a.index["gap_picked"]))
        for e in a.of("slow_committed"):
            expected[e["round"]] = cfg["rounds"] * cfg["slow"]["cards_per_round"] * slots
    elif cfg["slow"].get("portfolio") and cfg["switches"]["reuse"]:
        for e in a.of("slow_committed"):
            expected[e["round"]] += cfg["slow"]["portfolio"]
    events = {}
    for e in a.of("proposal"):
        p = e["p"]
        if p["route"] != "shadow_continue":
            events[p["proposal_id"]] = e["round"]
    for pid, p in a.table("proposals").items():
        if p["route"] != "shadow_continue":
            actual[p["round"]] += 1
            t.compare(pid, p["round"], events.pop(pid, None))
    t.compare("orphan proposals", [], sorted(events))
    t.compare("slots per round", dict(+expected), dict(+actual))
    t.data.update(bulk=bulk, expected=dict(expected), actual=dict(actual))


def first_batch(a):
    """Read the first committed execution shard."""
    return a.shard(first(a.of("batch_executed"), "batch_executed")["key"])


def first_hit(a):
    """Identify the earliest post-release Hit from the raw sides in review order."""
    seq = a.index["release"]["v1"]["seq"]
    for event in a.of("review"):
        if event["seq"] <= seq:
            continue
        xid = event["p"]["execution_id"]
        bid = a.index["execution"][xid]["p"]["batch_id"]
        x = first((x for x in a.shard(bid) if x["execution_id"] == xid), xid)
        r = first((r for r in a.shard(bid, "reviews") if r["review_id"] == event["key"]), event["key"])
        if outcome(x, r) == "Hit":
            return event
    raise Missing("post-v1 Hit")


def feedback(a, control, fixture, report):
    """Trace one actual hit back to its originating shared error along a single path."""
    with report.check("feedback.path") as t:
        by_id = {e["event_id"]: e for e in a.events}
        release = a.index["release"]["v1"]
        hit = first_hit(a)
        path = [hit]
        for kind in ("execution", "release", "validation", "proposal", "response", "request", "gap_picked", "gap_open", "review"):
            choices = [by_id[i] for i in path[-1]["parents"] if by_id[i]["type"] == kind]
            if kind == "validation":
                choices = [e for e in choices if e["p"]["revision"] == path[1]["p"]["oracle_revision"]]
            if not choices:
                t.compare(f"seq {path[-1]['seq']} parent", kind, None)
                raise Missing(kind)
            path.append(choices[0])
        _, execution, rel, val, prop, resp, req, picked, opened, before = path
        t.data.update(path=[(e["type"], e["seq"]) for e in path])
        t.compare("release", release["event_id"], rel["event_id"])
        t.compare("order", True, req["seq"] > before["seq"])
        t.compare("gap", [opened["p"]["gap_id"]] * 3, [e["p"]["gap_id"] for e in (picked, req, prop)])
        t.compare("request", [req["key"]] * 2, [resp["key"], prop["p"]["request_id"]])
        t.compare("proposal", prop["p"]["proposal_id"], val["p"]["proposal_id"])
        proposal = a.table("proposals")[prop["p"]["proposal_id"]]
        t.compare("candidate", fixture["recorded_proposal"]["exact_id"], exact(proposal["candidate"]))
        t.fields("response", dict(status="received", provider="recorded"), a.responses[req["key"]])
        t.compare("revision", execution["p"]["oracle_revision"], prop["p"]["revision"])
        t.compare("added", True, prop["p"]["revision"] in rel["p"]["added"])
        t.compare("before", "F2", before["p"]["outcome"])
        origin = a.index["execution"][before["p"]["execution_id"]]["p"]
        t.fields("origin", dict(pool_version=0, decision="equal"), origin)
        t.compare("input", hit["p"]["input_id"], before["p"]["input_id"])
        t.note = " <- ".join(f"{e['type']}#{e['seq']}" for e in path)
    with report.check("feedback.same_input") as t:
        rel = a.index["release"]["v1"]
        bid = first((e["key"] for e in a.of("batch_executed") if e["seq"] > rel["seq"]), "post-release batch")
        hit = first_hit(a)
        new = first((x for x in a.shard(bid) if x["execution_id"] == hit["p"]["execution_id"]), f"first Hit in {bid}")
        seed = fixture["seed_template"]["exact_id"]
        old = first((x for x in first_batch(a) if x["input_id"] == new["input_id"] and x["exact_id"] == seed), "same v0 input")
        for x, version, decision, result in ((old, 0, "equal", "F2"), (new, 1, "alarm", "Hit")):
            review = first((r for r in a.shard(x["batch_id"], "reviews") if r["execution_id"] == x["execution_id"]), f"review {x['execution_id']}")
            t.fields(x["execution_id"], dict(pool_version=version, decision=decision), x)
            t.compare(review["review_id"], result, outcome(x, review))
            t.data[f"v{version}"] = [x["execution_id"], result]
        item = first((i for i in a.batches[bid]["items"] if i["input_id"] == new["input_id"]), "rechecked input")
        t.compare("q_id", fixture["q_id"], item["q_id"])
        spec = first((m["spec"] for m in a.pools[1]["members"] if m["revision"] == new["oracle_revision"]), "pool_v1 promoted spec")
        t.compare("exact_id", [fixture["recorded_proposal"]["exact_id"]] * 3, [new["exact_id"], spec["exact_id"], exact(spec)])
    with report.check("feedback.regression") as t:
        gaps = a.table("gaps")
        for e in need(a.of("gap_open"), "gap_open"):
            gid = e["p"]["gap_id"]
            t.fields(gid, dict(status="regression", db_status="regression"), gaps[gid])
            t.data[gid] = gaps[gid]["status"]
    with report.check("feedback.disabled") as t:
        counts = {k: len(control.table(k)) for k in ("requests", "gaps", "proposals")}
        counts.update(request_files=len(control.requests), events=sum(e["type"].startswith(("gap_", "request", "proposal")) for e in control.events))
        t.compare("forbidden", dict.fromkeys(counts, 0), counts)
        t.compare("versions", [0], list(control.pools))
        t.compare("blocked", True, bool(control.of("feedback_blocked")))
        t.data.update(counts, blocked=[e["seq"] for e in control.of("feedback_blocked")])
    with report.check("feedback.control_batch") as t:
        rows = [[{k: v for k, v in x.items() if k not in ("duration_ms", "cache_hit")} for x in first_batch(arm)] for arm in (a, control)]
        t.compare("first batch", need(rows[0], "first batch rows"), rows[1])
        t.data.update(rows=len(rows[0]))


def panel_counts(codes):
    """Translate outcome frequencies to archive column names."""
    counts = Counter(codes)
    keys = ("missing", "missing_slot", "invalid_sql", "ref_unknown", "ref_alarm", "target_unknown", "F1", "F2")
    return dict(n_inputs=len(codes), n_hit=counts["Hit"], **{"n_" + k: counts[k] for k in keys})


def replay(root, arms, fixtures, report):
    """Verify archived build identities and recompute panel statistics."""
    for name in ("A", "B"):
        with report.check(f"replay.{name}.builds") as t:
            case = fixtures[name]
            info = first((i for i in arms[name].registry.values() if i["target_id"] == case["target_id"]), case["target_id"])
            for side, build in case["builds"].items():
                t.fields(side, dict(binary=build["path"], sha256=build["sha256"]), info[side])
                actual = c.sha256_file(c.REPO_ROOT / build["path"])
                t.compare(side, build["sha256"], actual)
                t.data[side] = actual
    for which in ("old", "new"):
        with report.check(f"replay.A.{which}_panel") as t:
            panel = c.read_json(root / "harness/panels_A.json")[which]
            codes = panel["codes"]
            actual = panel_counts([code for _, _, code in codes])
            hits = [[db, q] for db, q, code in codes if code == "Hit"]
            t.compare("first_hits", hits[:fixtures["tries"]], panel["first_hits"])
            actual.update(n_confirm_tried=len(panel["first_hits"]), confirmed=panel["confirmed"], neutral=panel["neutral"])
            strict = bool(actual["n_hit"] and actual["confirmed"] and not actual["neutral"] and not actual["n_ref_alarm"])
            actual.update(covers=strict, exit="strict" if strict else "no_raw_hit" if not hits else "not_strict")
            expected = fixtures["A"]["expect"][which + "_panel"]
            t.fields(which, {k: v for k, v in expected.items() if k != "scope"}, actual)
            t.data.update(actual=actual, skipped={"scope": "absent from raw codes"}, observations=["confirmed", "neutral"])
            t.note = f"{len(codes)} codes, {len(hits)} hits, scope unavailable in raw codes"
    with report.check("replay.B.archive") as t:
        archive(arms["B"], fixtures["B"], t)


def archive(a, fixture, t):
    """Use archive order, never review order, as q_idx."""
    batch, = need([b for b in a.batches.values() if b["kind"] == "archive"], "B archive batch")
    bid = batch["batch_id"]
    rows = a.shard(bid)
    t.compare("input order", [i["input_id"] for i in batch["items"]], [x["input_id"] for x in rows])
    for spot in fixture["input_pool"]["spot_checks"]:
        t.compare(f"slots {spot['q_idx']}", spot["slots"], batch["items"][spot["q_idx"]]["slots"])
    reviews = {r["execution_id"]: r for r in a.shard(bid, "reviews")}
    codes, hits, bugs = [], [], set()
    for idx, x in enumerate(rows):
        t.compare(f"template {idx}", fixture["template"]["exact_id"], x["exact_id"])
        t.compare(f"target {idx}", fixture["target_id"], a.registry[x["target_handle"]]["target_id"])
        if x["decision"] in ("missing_slot", "invalid_sql"):
            codes.append(x["decision"])
            continue
        r = reviews[x["execution_id"]]
        code = outcome(x, r)
        t.compare(f"q_idx {idx}", code, r["outcome"])
        codes.append(code)
        if code == "Hit":
            hits.append((idx, r))
            if r["confirmed"] is True and r["neutral"] is False:
                bugs.add(a.registry[x["target_handle"]]["bug_id"])
    if "ref_alarm" in codes:
        bugs.clear()
    actual = panel_counts(codes)
    actual.pop("n_missing")
    actual.update(n_confirm_tried=sum(r["confirmed"] is not None for _, r in hits), confirmed=any(r["confirmed"] is True for _, r in hits),
                  hardcoded=any(r["neutral"] is True for _, r in hits), covers=bool(bugs))
    indices = [i for i, _ in hits]
    t.fields("panel", fixture["expect"]["panel"], actual)
    t.compare("hit_q_idx", fixture["expect"]["hit_q_idx"], indices)
    t.compare("strict bugs", [fixture["fix"]["git_fixed"]], sorted(bugs))
    t.data.update(panel=actual, hit_q_idx=indices, strict_bugs=sorted(bugs))
    t.note = f"{len(rows)} inputs, hits {indices}, {len(bugs)} strict bugs"


def negative(a, fixture, report):
    """Identify the bad and repaired proposals by their SQL, independently of status."""
    bad = fixture["invalid_proposal"]
    fixed = dict(bad, rhs=bad["rhs"] + fixture["repair_append"])
    with report.check("negative.counterexample") as t:
        proposals = list(a.table("proposals").values())
        wrong = [p for p in proposals if p["candidate"] and exact(p["candidate"]) == exact(bad)]
        original = first(wrong, "invalid proposal")
        t.fields("first", dict(status="rejected", db_status="rejected"), original)
        cx = a.table("counterexamples")[original["cx_id"]]
        sizes = fixture["expect"]["before_rows"]
        t.fields("counterexample", dict(cx_id=original["cx_id"], status="confirmed", db_status="confirmed", revision=original["revision"],
                                        exact_id=exact(bad), n_rows=sizes), cx)
        t.compare("actual rows", sizes, list(map(len, cx["rows"])))
        t.data.update(cx_id=cx["cx_id"], sizes=sizes)
    with report.check("negative.duplicate") as t:
        wrong = [p for p in a.table("proposals").values() if p["candidate"] and exact(p["candidate"]) == exact(bad)]
        need(len(wrong) >= 2, "second invalid proposal")
        original, second = wrong[:2]
        t.fields("second", dict(status="duplicate_archived", db_status="duplicate_archived", duplicate_of=original["revision"],
                                revision=original["revision"], cx_id=original["cx_id"]), second)
        t.data.update(first=original["proposal_id"], second=second["proposal_id"], cx_id=second["cx_id"])
    with report.check("negative.repair") as t:
        proposals = list(a.table("proposals").values())
        original = first((p for p in proposals if p["candidate"] and exact(p["candidate"]) == exact(bad)), "invalid proposal")
        repair = first((p for p in proposals if p["candidate"] and exact(p["candidate"]) == exact(fixed)), "repair proposal")
        val = a.table("validations")[repair["validation_id"]]
        t.compare("fresh validation", True, original["validation_id"] != repair["validation_id"])
        t.compare("fresh revision", True, original["revision"] != repair["revision"])
        t.fields("validation", dict(proposal_id=repair["proposal_id"], revision=repair["revision"], validation_id=repair["validation_id"]), val)
        for label, obj in (("candidate", repair["candidate"]), ("spec", val["spec"]), ("archive", a.table("candidates")[repair["revision"]])):
            t.compare(label + ".parents", True, original["revision"] in obj["parents"])
            t.compare(label + ".text", exact(fixed), exact(obj))
        for check in need(val["checks"], "validation checks"):
            t.compare(check["step"], True, check["ok"])
        t.data.update(revision=repair["revision"], validation_id=repair["validation_id"], checks=len(val["checks"]))
    with report.check("negative.novelty") as t:
        data = yaml.safe_load((c.REPO_ROOT / "phase2/oracles.yaml").read_text(encoding="utf-8"))
        tlp = exact(first((o for o in data["oracles"] if o["name"] == "TLP"), "TLP")["pairs"][0])
        val = first((v for v in a.table("validations").values() if v["spec"] and exact(v["spec"]) == exact(fixed)), "repair validation")
        t.compare("repair exact_id", exact(fixed), val["spec"]["exact_id"])
        if exact(fixed) == tlp:
            t.compare("novelty", "reuse", val["novelty"])
        t.data.update(tlp=tlp, novelty=val["novelty"])
    with report.check("negative.pools") as t:
        keep = {m["revision"] for m in need(a.pools[0]["members"], "pool_v0 members")}
        keep.update(k for k, v in a.table("candidates").items() if v["route"] == "base")
        for version, pool in sorted(a.pools.items()):
            revisions = {m["revision"] for m in pool["members"]}
            t.compare(f"v{version}.lost", [], sorted(keep - revisions))
            for m in pool["members"]:
                t.compare(m["revision"], False, exact(bad) in (exact(m["spec"]), m["spec"]["exact_id"]))
            keep.update(revisions)
        t.data.update(versions=sorted(a.pools), retained=len(keep))


def stable(value):
    """Remove timing and volatile log positions from nested decision records."""
    if isinstance(value, list):
        return [stable(x) for x in value]
    if isinstance(value, dict):
        omit = {"at", "created", "updated", "started", "ended", "seconds", "seq"}
        return {k: stable(v) for k, v in value.items() if k not in omit and not k.endswith(("_ms", "_seconds"))}
    return value


def decisions(a):
    """Extract semantic state without using a controller digest."""
    result = dict(version=a.active, pools={v: stable(p["members"]) for v, p in a.pools.items()})
    for table in ("cases", "gaps", "evidence", "candidates", "counterexamples", "proposals"):
        result[table] = stable(a.table(table))
    result["requests"] = {rid: [q["status"], q["prompt_sha256"]] for rid, q in a.table("requests").items()}
    result["model"] = {k: a.costs[k] for k in ("requests", "live_requests", "input_tokens", "output_tokens", "cost_usd_upper")}
    charges = a.query("SELECT key,metric,amount FROM ledger WHERE phase='model' AND metric!='seconds' ORDER BY key,metric")
    result["charges"] = [list(row) for row in charges]
    result["sql"] = a.costs["sql"] + a.costs["cache_hits"]
    return result


def recovery(root, arms, report):
    """Verify injection boundaries and compare every recovered decision with A."""
    for kind, point in (("response", "response_received:1"), ("shard", "shard_written:1"), ("publish", "published:2")):
        name = "A_crash_" + kind
        with report.check(f"recovery.{kind}.boundary") as t:
            witness = c.read_json(root / "harness" / (name + ".json"))
            t.fields(name, dict(arm=name, point=point, first_exit=97, second_exit=0), witness)
            received = int(kind != "shard")
            pools = ["pool_v0", "pool_v1"] if kind == "publish" else ["pool_v0"]
            t.fields("after_crash", dict(active=0, requests=received, responses=received, shards=1, pools=pools), witness["after_crash"])
            t.data.update(point=point, after_crash=witness["after_crash"])
        with report.check(f"recovery.{kind}.decisions") as t:
            expected, actual = decisions(arms["A"]), decisions(arms[name])
            t.fields(name, expected, actual)
            t.data.update({k: dict(expected=c.digest(v), actual=c.digest(actual[k])) for k, v in expected.items()})
            t.note = f"{len(expected)} categories, v{actual['version']}, {len(actual['requests'])} requests, SQL + cache {actual['sql']}"


def genuine(answer):
    """Reject recorded responses even when the provider label has changed."""
    return answer["provider"] == "live" and answer["status"] == "received" and not answer.get("recording") and answer.get("model") != "recorded"


def live(a, manifest, report):
    """Check provenance, dispatch bounds and the path from each answer to a decision."""
    prefix = f"live.{a.name}."
    with report.check(prefix + "received") as t:
        received = [rid for rid, ans in a.responses.items() if genuine(ans)]
        t.data.update(received=received)
        if not received:
            status = c.read_json(a.path.parent.parent / "status.json")
            blocked = status.get("arms", {}).get(a.name, status.get("status")) == "blocked_provider"
            t.status = "blocked" if blocked else MISSING
            t.note = "no received live response"
    with report.check(prefix + "provenance") as t:
        for rid, ans in a.responses.items():
            t.compare(rid + ".provider", "live", ans["provider"])
            t.compare(rid + ".recorded", False, bool(ans.get("recording")) or ans.get("model") == "recorded")
            t.compare(rid + ".request", "live", a.requests[rid]["provider"])
            event = a.index["response"][rid]["p"]
            t.compare(rid + ".event", False, bool(event.get("recording")) or event.get("model") == "recorded")
        t.data.update(responses=len(a.responses))
    with report.check(prefix + "sent") as t:
        ids = sorted(rid for rid, req in a.requests.items() if req["provider"] == "live")
        t.compare("markers", ids, sorted(a.sent))
        t.data.update(requests=len(ids), sent=len(a.sent))
    with report.check(prefix + "limits") as t:
        cfg = manifest["config"]
        t.data.update(sent=len(a.sent), max_requests=cfg["provider"]["max_requests"], cards=cfg["rounds"] * cfg["slow"]["cards_per_round"])
        for bound in ("max_requests", "cards"):
            t.compare(bound, True, len(a.sent) <= t.data[bound])
    with report.check(prefix + "decisions") as t:
        linked = 0
        for rid, ans in a.responses.items():
            if ans["status"] != "received":
                continue
            response = a.index["response"][rid]
            t.compare(rid + ".request", True, a.index["request"][rid]["event_id"] in response["parents"])
            proposals = [e for e in a.of("proposal") if e["p"].get("request_id") == rid]
            t.compare(rid + ".proposals", True, bool(proposals))
            for e in proposals:
                p = e["p"]
                t.compare(e["key"] + ".response", True, response["event_id"] in e["parents"])
                t.compare(e["key"] + ".route", "llm", p["route"])
                linked += 1
                if p["status"] == "empty" and not p["revision"]:
                    continue
                verified = any(e["event_id"] in v["parents"] and v["p"]["proposal_id"] == p["proposal_id"]
                               and v["p"]["revision"] == p["revision"] for v in a.of("validation"))
                explained = (p["status"] == "rejected" or p["status"].startswith("duplicate")) and bool(p.get("reason") or p.get("duplicate_of"))
                t.compare(e["key"] + ".decision", True, verified or explained)
        t.data.update(linked=linked)


def asynchronous(a, report):
    """Test temporal overlap and immutable version binding across a rollback."""
    prefix = f"async.{a.name}."
    with report.check(prefix + "schedule") as t:
        t.compare("schedule", "async", a.config["schedule"])
        t.compare("started", "async", a.index["started"]["run"]["p"]["schedule"])
        t.data.update(schedule=a.config["schedule"])
    with report.check(prefix + "overlap") as t:
        overlaps = []
        for slow in a.of("slow_committed"):
            s = c.read_json(a.path / "rounds" / f"r{slow['round']}_result.json")
            t.fields(f"slow {slow['seq']}", {k: s[k] for k in ("started", "ended", "base_version")}, slow["p"])
            prior = [e["p"]["version"] for e in a.of("release") if e["at"] <= s["started"]]
            base = need(prior, "release at slow start")[-1]
            t.compare(f"slow {slow['seq']}.base_version", base, s["base_version"])
            for e in a.of("batch_executed"):
                b = e["p"]
                if s["started"] <= b["started"] <= b["ended"] <= s["ended"]:
                    overlaps.append([slow["seq"], e["seq"], base, a.batches[e["key"]]["pool_version"]])
        t.data.update(overlaps=overlaps)
        need(overlaps, "no complete batch within a slow interval")
        t.compare("old pool used", True, any(base == bound for _, _, base, bound in overlaps))
    with report.check(prefix + "versions") as t:
        for bid, b in need(a.batches, "batches").items():
            versions = sorted({x["pool_version"] for x in a.shard(bid)})
            t.compare(bid, [b["pool_version"]], versions)
        t.data.update(batches=len(a.batches))
    with report.check(prefix + "withdrawals") as t:
        removed = [(e["seq"], rev) for e in a.of("release") for rev in e["p"]["removed"]]
        for bid in a.batches:
            issued = need(a.index["batch_issued"].get(bid), f"batch_issued {bid}")["seq"]
            excluded = {rev for seq, rev in removed if seq < issued}
            if excluded:
                t.compare(bid, [], sorted(excluded & {x["oracle_revision"] for x in a.shard(bid)}))
        t.data.update(withdrawals=removed)


def live_origin(a, release, revision):
    """Follow release parents to the live request for this exact revision."""
    for val in a.of("validation"):
        if val["event_id"] not in release["parents"] or val["p"]["revision"] != revision:
            continue
        for event in a.of("proposal"):
            p = event["p"]
            if p["route"] != "llm" or p["revision"] != revision or p["proposal_id"] != val["p"]["proposal_id"]:
                continue
            rid = p["request_id"]
            if event["event_id"] not in val["parents"] and not any(e["event_id"] in val["parents"] and e["p"]["route"] == "shadow_continue"
                                                                   and e["p"]["proposal_id"] == p["proposal_id"] for e in a.of("proposal")):
                continue
            response = a.index["response"][rid]
            if response["event_id"] not in event["parents"] or a.index["request"][rid]["event_id"] not in response["parents"]:
                continue
            if rid in a.sent and a.requests[rid]["provider"] == "live" and genuine(a.responses[rid]):
                return rid
    return None


def consumption(arms, report):
    """Locate actual execution witnesses before inspecting consumption claims."""
    chains = []
    for a in arms.values():
        with report.check(f"consumption.{a.name}.releases") as t:
            releases = {e["key"]: e for e in need(a.of("release"), "release events") if e["p"]["version"] and e["p"]["added"]}
            claims = {e["key"]: e for e in a.of("release_consumed") if e["p"]["version"]}
            t.compare("consumption claims", sorted(releases), sorted(claims))
            witnesses, seen = {}, set()
            for e in a.of("batch_executed"):
                pending = [k for k, rel in releases.items() if rel["seq"] < e["seq"] and rel["p"]["version"] <= e["p"]["pool_version"]
                           and any((k, rev) not in seen for rev in rel["p"]["added"])]
                if not pending:
                    continue
                rows = a.shard(e["key"])
                for key in pending:
                    added = releases[key]["p"]["added"]
                    ran = {x["execution_id"]: x["oracle_revision"] for x in rows if x["decision"] in ("equal", "alarm")
                           and x["pool_version"] >= releases[key]["p"]["version"] and x["oracle_revision"] in added}
                    if ran:
                        witnesses.setdefault(key, (e, ran))
                        for rev in sorted(set(ran.values())):
                            if (key, rev) not in seen:
                                chains.append((a, releases[key], rev, e["key"]))
                                seen.add((key, rev))
            t.compare("executed releases", sorted(releases), sorted(witnesses))
            for key, (e, ran) in witnesses.items():
                rel = releases[key]
                revisions = sorted(set(ran.values()))
                t.data[key] = dict(batch=e["key"], revisions=revisions)
                if key in claims:
                    claim = claims[key]
                    t.fields(key, dict(batch_id=e["key"], version=rel["p"]["version"], revisions=revisions), claim["p"])
                    t.compare(key + ".execution_id", True, claim["p"]["execution_id"] in ran)
                    t.compare(key + ".parents", True, {e["event_id"], rel["event_id"]}.issubset(claim["parents"]))
            if not releases:
                t.note = "没有晋升"
    with report.check("live_relation_full_chain", informational=True) as t:
        for a, release, rev, bid in chains:
            rid = live_origin(a, release, rev)
            if rid:
                t.data.update(arm=a.name, request=rid, revision=rev, batch=bid)
                break
        if not t.data:
            t.status, t.note = MISSING, "no executed promotion from a live model response"


def main(run_id: str, require: list[str] | None = None) -> int:
    """Run mandatory accounting and the requested acceptance groups."""
    groups = {"accounts", *(require or [])}
    if groups - GROUPS:
        print(f"Unknown verification groups {sorted(groups - GROUPS)}")
        return 2
    if not run_id or Path(run_id).name != run_id or run_id == "..":
        print("Invalid run id")
        return 2
    root = c.RUNS / run_id
    report = Report()
    manifest, names = {}, set()
    with report.check("accounts.manifest") as t:
        manifest = c.read_json(root / "manifest.json")
        if not require:
            groups.update(DEFAULTS[manifest["mode"]])
        names.update(need(manifest["arms"], "manifest.arms"))
        t.data.update(mode=manifest["mode"], arms=sorted(names))
    names.update(p.name for p in (root / "arms").glob("*") if p.is_dir())
    arms = {name: Arm(root / "arms" / name) for name in sorted(names) if Path(name).name == name and name != ".."}
    if not arms or len(arms) != len(names):
        with report.check("accounts.arms") as t:
            raise Missing("valid arm directories")
    for a in arms.values():
        accounts(a, report)
        if "live" in groups:
            live(a, manifest, report)
        if "async" in groups:
            asynchronous(a, report)
    if "consumption" in groups:
        consumption(arms, report)
    if groups.intersection(("feedback", "replay", "negative")):
        with report.check("accounts.fixtures") as t:
            raw = c.read_json(c.FIXTURES)
            fixtures = {case["id"]: case for case in raw["cases"]}
            fixtures["tries"] = raw["archive_rules"]["confirm_tries"]
            for name in ("A", "B", "C"):
                need(name in fixtures, f"fixture {name}")
            if "negative" in groups:
                need(fixtures["C"]["invalid_proposal"]["lhs"] and fixtures["C"]["invalid_proposal"]["rhs"] and fixtures["C"]["repair_append"], "C SQL")
            t.data.update(schema=raw["schema"])
        if report[-1]["status"] == "pass":
            if "feedback" in groups:
                feedback(Arm(root / "arms/A"), Arm(root / "arms/A_nofeedback"), fixtures["A"], report)
            if "replay" in groups:
                replay(root, arms, fixtures, report)
            if "negative" in groups:
                negative(Arm(root / "arms/C"), fixtures["C"], report)
    if "recovery" in groups:
        recovery(root, arms, report)
    failed = any(row["status"] != "pass" and not row["informational"] for row in report)
    if root.is_dir():
        c.write_json(root / "verify.json", dict(run_id=run_id, require=sorted(groups), checks=report))
    return int(failed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--require", help="Comma-separated groups")
    args = parser.parse_args()
    raise SystemExit(main(args.run_id, args.require.split(",") if args.require else None))
