"""The two populations: the question bank (bugs with their inputs) and the relation pool."""
from __future__ import annotations

from collections import defaultdict

from phase2 import variants

from .. import common as c
from .. import specs
from ..fast import execute, workload


# ---------------------------------------------------------------- pool snapshots
def snapshot(version: int, parent: int | None, members: list, reason: str, evidence=(), removed=()) -> dict:
    """Full immutable pool. The digest covers everything the dispatcher reads."""
    members = sorted(members, key=lambda m: (not m["base"], m["admitted_version"], m["revision"]))
    body = dict(version=version, parent=parent, members=members, reason=reason, evidence=sorted(evidence), removed=sorted(removed))
    return dict(body, digest=c.digest("pool", body))


def member(spec: dict, base: bool, version: int, stats: dict | None = None, validation_id: str | None = None, round_no: int | None = None) -> dict:
    return dict(revision=spec["revision"], spec=spec, base=base, admitted_version=version, admitted_round=round_no, validation_id=validation_id, stats=stats or {})


def coverage(revisions, table: dict) -> set:
    """Union of strictly covered targets. `table` maps a revision to its covered set."""
    return set().union(*(table.get(r, set()) for r in revisions)) if revisions else set()


def with_stats(members: list, train: dict) -> list:
    """`train_cover` is what a member adds to the members before it, so near-duplicates do not all rank high."""
    out, seen = [], set()
    for m in sorted(members, key=lambda m: (not m["base"], m["admitted_version"], m["revision"])):
        own = train.get(m["revision"], set())
        out.append({**m, "stats": {**m["stats"], "train_cover": len(own - seen)}})
        seen |= own
    return out


def choose_release(pool: dict, passed: list, train: dict, dev: dict, alarms: dict, families: dict, cap: int, quarantined=(), round_no: int | None = None,
                   allow_growth: bool = True, gate: str = "dev") -> tuple[list, list, list]:
    """(members, decisions, removed). `passed` holds validated candidates: {spec, validation_id, median_ms}.

    A candidate enters when it adds a development target, or when it replaces an equal-coverage member at lower cost without
    more reference alarms. A full pool tries every non-base member as the one to drop and refuses any loss.

    `gate="train"` is the reuse-only baseline: a fixed choice by training increment, in the order given, until the pool is full.
    """
    members = [m for m in pool["members"] if m["revision"] not in quarantined]
    removed = [m["revision"] for m in pool["members"] if m["revision"] in quarantined]
    version, decisions = pool["version"] + 1, []

    def dev_gain(x):
        return len(dev.get(x["spec"]["revision"], set()) - coverage([m["revision"] for m in members], dev))

    waiting = list(passed) if gate == "train" else sorted(passed, key=lambda x: (-dev_gain(x), specs.scans(x["spec"]), x["spec"]["revision"]))
    for x in waiting:
        rev = x["spec"]["revision"]
        now = [m["revision"] for m in members]
        new_dev, new_train = dev.get(rev, set()) - coverage(now, dev), train.get(rev, set()) - coverage(now, train)
        fresh = member(x["spec"], False, version, dict(median_ms=x.get("median_ms")), x["validation_id"], round_no)
        d = dict(revision=rev, validation_id=x["validation_id"], new_dev=sorted(new_dev), new_train=sorted(new_train),
                 new_dev_families=sorted({families[h] for h in new_dev}), replaced=None)
        if not allow_growth:
            d.update(decision="archived", reason="pool updates are switched off")
        elif gate == "train":
            if new_train and len(members) < cap:
                members.append(fresh)
                d.update(decision="promoted", reason="adds training targets")
            else:
                d.update(decision="archived", reason="pool is full" if new_train else "no new training target")
        elif new_dev:
            if len(members) < cap:
                members.append(fresh)
                d.update(decision="promoted", reason="adds development targets")
            else:
                options = []
                for m in members:
                    rest = [r for r in now if r != m["revision"]] + [rev]
                    lost = (coverage(now, dev) - coverage(rest, dev)) | (coverage(now, train) - coverage(rest, train))
                    if not m["base"] and not lost:
                        gain = {families[h] for h in coverage(rest, dev) - coverage(now, dev)}
                        options.append((-len(gain), specs.scans(m["spec"]), m["revision"]))
                if options:
                    out = min(options)[2]
                    members = [m for m in members if m["revision"] != out] + [fresh]
                    removed.append(out)
                    d.update(decision="promoted", reason="replaces a member without loss", replaced=out)
                else:
                    d.update(decision="archived", reason="pool is full and every replacement loses coverage")
        else:
            twin = next((m for m in members if not m["base"] and train.get(m["revision"], set()) <= train.get(rev, set()) and dev.get(m["revision"], set()) <= dev.get(rev, set())
                         and (train.get(m["revision"]) or dev.get(m["revision"])) and x.get("median_ms") is not None and m["stats"].get("median_ms") is not None
                         and x["median_ms"] < m["stats"]["median_ms"] and specs.scans(x["spec"]) < specs.scans(m["spec"])
                         and alarms.get(rev, 0) <= alarms.get(m["revision"], 0)), None)
            if twin:
                members = [m for m in members if m["revision"] != twin["revision"]] + [fresh]
                removed.append(twin["revision"])
                d.update(decision="promoted", reason="equal coverage at lower measured cost", replaced=twin["revision"])
            else:
                d.update(decision="archived", reason="no new development target")
        decisions.append(d)
    return with_stats(members, train), decisions, removed


# ---------------------------------------------------------------- question bank
def _deviation_job(job) -> tuple[list, dict]:
    setup_hash, setup, inputs, work, registry = job
    runner = execute.shared_runner()
    runner.take_counts()
    out = []
    for handle, qs in sorted(work.items()):
        texts = {q: specs.base_query(inputs[str(q)]) for q in qs}
        ref, tgt = (runner.run(registry[handle][k], setup_hash, setup, texts.values(), "cold_start") for k in ("reference", "target"))
        out += [(handle, setup_hash, q) for q, t in texts.items() if ref[t][0] == tgt[t][0] == "ok" and ref[t][1] != tgt[t][1]]
    return out, runner.take_counts()


def deviations(panel: dict, registry: dict, setups, pool=None) -> tuple[dict, dict]:
    """{handle: [(setup_hash, q_idx)]} where the plain query already returns other rows than the reference. Plus costs."""
    by = defaultdict(dict)
    for h, v in panel["cells"].items():
        for s, qs in v.items():
            by[s][h] = qs
    jobs = [(s, setups(s), panel["inputs"][s], w, {h: registry[h] for h in w}) for s, w in sorted(by.items())]
    out, costs = defaultdict(list), defaultdict(dict)
    for rows, spent in (pool.map(_deviation_job, jobs) if pool else map(_deviation_job, jobs)):
        for h, s, q in rows:
            out[h].append((s, q))
        for p, v in spent.items():
            for k, n in v.items():
                costs[p][k] = round(costs[p].get(k, 0) + n, 6)
    return dict(out), dict(costs)


def proves_error(info: dict, setup: list, slots: dict, runner) -> bool:
    """The plain query gives two different, repeatable answers on the two programs. This is the bank's entry test."""
    runner.counts["bank", "sql"] += 4
    return variants.distinguishes(c.program(info["target"]), c.program(info["reference"]), list(setup), specs.base_query(slots))


def case(handle: str, bug_id: str, family: str, item: dict, split: str, source: str, evidence_ref: str, parent: str | None = None, derivation: str | None = None,
         status: str = "unsolved", round_no: int = 0) -> dict:
    """One input on one build. `bug_id` names the error itself, so ten inputs of one build never count as ten errors."""
    return dict(case_id=c.short("case", handle, item["input_id"], n=16), bug_id=bug_id, family_id=family, target_ref=handle, input_id=item["input_id"], item=item, evidence_ref=evidence_ref,
                source=source, parent_case=parent, derivation=derivation, split=split, status=status, round=round_no)


def derive(parent: dict, info: dict, setup: list, runner, save_setup, known: set, limit: int, round_no: int) -> list[dict]:
    """New training cases near a training parent. Each must prove the error again by itself."""
    if parent["split"] != "train":
        raise ValueError("only training cases may be extended")
    out = []
    for x in workload.children(parent["item"]["slots"], setup):
        if len(out) >= limit:
            break
        ref = parent["item"]["setup_ref"] if x["setup"] == setup else f"derived:{parent['case_id']}:{x['kind']}"
        h = parent["item"]["setup_hash"] if x["setup"] == setup else c.digest("setup", list(x["setup"]))
        item = specs.work_item(parent["target_ref"], ref, h, x["slots"], "derived")
        if item["input_id"] in known or not proves_error(info, x["setup"], x["slots"], runner):
            continue
        save_setup(ref, x["setup"])
        new = case(parent["target_ref"], parent["bug_id"], parent["family_id"], item, "train", "derived", "two repeated runs on both programs", parent["case_id"], x["kind"], round_no=round_no)
        new["item"]["case_id"] = new["case_id"]
        known.add(item["input_id"])
        out.append(new)
    return out


def draw(cases: list, seed: int, round_no: int, want=(10, 5, 5), fill: bool = True) -> dict:
    """The round's questions: open gaps, solved regressions, newest inputs. Missing ones are filled in that fixed order
    from the other groups. Returns the ids and how many each group really gave."""
    def order(x):
        return c.digest("draw", seed, round_no, x["case_id"])
    groups = dict(gap=[x for x in cases if x["status"] == "unsolved" and x["source"] != "derived"], regression=[x for x in cases if x["status"] == "solved"],
                  new=sorted((x for x in cases if x["source"] == "derived" and x["status"] == "unsolved"), key=lambda x: -x["round"]))
    chosen, counts, bugs = [], {}, set()
    for (name, rows), n in zip(groups.items(), want):
        # One input per error first. A second input of the same error is taken only when errors run out.
        rows = sorted(rows, key=lambda x: (-x["round"] if name == "new" else 0, order(x)))
        first = [x for i, x in enumerate(rows) if x["bug_id"] not in {y["bug_id"] for y in rows[:i]}]
        rows = first + [x for x in rows if x not in first]
        counts[name] = min(n, len(rows))
        chosen += rows[:n]
        bugs |= {x["bug_id"] for x in rows[:n]}
    taken = {x["case_id"] for x in chosen}
    for name, rows in groups.items():
        for x in sorted(rows, key=order):
            if len(chosen) >= sum(want) or not fill:
                break
            if x["case_id"] not in taken:
                taken.add(x["case_id"])
                chosen.append(x)
                counts[name + "_filled"] = counts.get(name + "_filled", 0) + 1
    return dict(case_ids=[x["case_id"] for x in chosen], counts=counts, wanted=list(want), distinct_errors=len(bugs | {x["bug_id"] for x in chosen}))
