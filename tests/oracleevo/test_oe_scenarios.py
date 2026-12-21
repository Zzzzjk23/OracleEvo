"""Whole arms on small plans: T01 and T03 to T09, T11. Real SQLite builds, recorded answers, no network."""
import copy
import json

import pytest

from oracleevo import common as c
from oracleevo import config, specs, state_digest
from oracleevo.adapters import archive
from oracleevo.controller import Arm
from oracleevo.fast import dispatch, execute
from oracleevo.harness import scenario
from oracleevo.slow import validate

pytestmark = pytest.mark.skipif(not archive.BASE_BUILD.exists(), reason="archived builds are not on this machine")
FX = scenario.load()
A = FX["A"]
NEW = specs.make_spec("recorded", A["recorded_proposal"]["lhs"], A["recorded_proposal"]["rhs"], ["predicate_present"])


def settings(**over):
    return config.check(config.merge(config.merge(config.merge(config.DEFAULTS, {"mode": "replay"}), scenario.SETTINGS["A"]), over))


def recorded(folder, *pairs, content=None, timeout=False, match=None):
    """A provider whose only answer is made of the given template pairs."""
    body = c.canon(dict(candidates=[dict(name=f"n{i}", pairs=[dict(lhs=a, rhs=b)], relation="bag_equal", pre=["predicate_present"]) for i, (a, b) in enumerate(pairs)]))
    path = folder / "answers.json"
    c.write_json(path, dict(entries=[dict(match=match or dict(task="gap"), content=content if content is not None else body, timeout=timeout)]))
    return dict(kind="recorded", recorded=str(path))


def run(folder, plan, arm="x", **over):
    a = Arm(folder / arm, settings(**over), arm, "test", copy.deepcopy(plan))
    assert a.run().startswith("finished")
    return a


@pytest.fixture(scope="module")
def plan_a():
    return scenario.sample_a(FX)


def statuses(a, table, *keys):
    return [tuple(x.get(k) for k in keys) for x in a.st.rows(table)]


# ---------------------------------------------------------------- T01
def test_t01_feedback_causes_the_request_and_the_release_is_used(tmp_path, plan_a):
    a = run(tmp_path, plan_a, provider=recorded(tmp_path, (NEW["lhs"], NEW["rhs"])))
    assert [g["status"] for g in a.st.rows("gaps")] == ["regression"] and a.version == 1
    by_id = {e["event_id"]: e for e in a.st.events()}
    todo, seen = [next(e for e in a.st.events("review") if e["payload"]["outcome"] == "Hit")["event_id"]], set()
    while todo:
        seen.add(x := todo.pop())
        todo += [p for p in by_id[x]["parent_ids"] if p not in seen]
    kinds = {by_id[x]["type"] for x in seen}
    assert {"release", "validation", "proposal", "response", "request", "gap_picked", "gap_open"} <= kinds
    assert any(by_id[x]["type"] == "review" and by_id[x]["payload"]["outcome"] == "F2" for x in seen)
    off = run(tmp_path, plan_a, "off", provider=recorded(tmp_path, (NEW["lhs"], NEW["rhs"])), switches=dict(feedback=False))
    assert not off.st.rows("requests") and not off.st.rows("gaps") and off.version == 0 and off.st.events("feedback_blocked")


# ---------------------------------------------------------------- T04
def test_t04_without_a_reference_equal_stays_equal(tmp_path, plan_a):
    plan = copy.deepcopy(plan_a)
    for x in plan["registry"].values():
        x["reference"] = None
    plan.update(slow=False)
    a = run(tmp_path, plan)
    rows = c.read_jsonl(a.dir / "executions" / "b00-archive-000.jsonl.gz")
    assert [r["decision"] for r in rows] == ["equal"]
    assert not a.st.rows("reviews") and not a.st.rows("cases") and not a.st.rows("gaps") and not a.st.rows("evidence")


# ---------------------------------------------------------------- T05
def test_t05_a_relation_that_was_not_scheduled_is_not_written_again(tmp_path, plan_a):
    plan = copy.deepcopy(plan_a)
    plan["pool0"] = [*specs.base_specs(["NoREC"]), NEW]
    plan["base_revisions"] = [x["revision"] for x in plan["pool0"]]
    pool = dict(version=0, members=[dict(revision=s["revision"], spec=s, stats={}, admitted_version=0) for s in plan["pool0"]])
    item = plan["fixed_batches"]["0"][0][0]
    # a seed under which the working relation is the one left out
    seed = next(n for n in range(99) if any(d["decision"] == "budget_skip" and d["spec"]["revision"] == NEW["revision"] for d in dispatch.plan(item, pool, n, 1, 0)))
    a = run(tmp_path, plan, seed=seed, fast=dict(max_relations=1, explore_slots=0), provider=dict(kind="none"))
    gap = a.st.rows("gaps")[0]
    assert gap["failure_mode"] == "scheduling_miss" and gap["status"] == "regression"
    assert not a.st.rows("requests") and a.version == 0


def test_t05_an_archived_relation_is_reused_before_anything_new(tmp_path, plan_a):
    plan = dict(copy.deepcopy(plan_a), library=[NEW])
    a = run(tmp_path, plan, provider=dict(kind="none"), switches=dict(reuse=True))
    assert ("reuse", "promoted") in statuses(a, "validations", "route", "status") and a.version == 1
    assert {v["novelty"] for v in a.st.rows("validations")} == {"reuse"}


def test_the_portfolio_finds_what_no_card_looked_at(tmp_path, plan_a, monkeypatch):
    """One archived relation works, one is false, one does nothing. Global selection proposes the first and the gate admits it.
    The next round finds nothing left, and a second run reads the measurement instead of paying for it again."""
    from oracleevo import verify
    monkeypatch.setattr(c, "SHELF", tmp_path / "shelf")
    good = specs.make_spec("works", NEW["lhs"], NEW["rhs"], NEW["pre"])
    idle = specs.make_spec("same_query", "SELECT {cols} FROM {from} WHERE {p}", "SELECT {cols} FROM {from} WHERE ({p}) AND 1", ["predicate_present"])
    plan = dict(copy.deepcopy(plan_a), library=[WRONG, idle, good])
    cfg = dict(provider=dict(kind="none"), switches=dict(reuse=True, llm="none"), slow=dict(portfolio=2, slots=dict(reuse=0, compose=0, llm=0)), rounds=2)
    a = run(tmp_path, plan, "first", **cfg)
    rows = sorted((p["round"], p["slot"], p["route"], p["status"], p.get("revision")) for p in a.st.rows("proposals"))
    assert rows[0] == (0, 1, "portfolio", "passed", good["revision"]) and ("portfolio", "promoted") in statuses(a, "validations", "route", "status") and [r[3] for r in rows[1:]] == ["empty"] * 3
    assert good["revision"] in {m["revision"] for m in a.pool()["members"]}
    b = run(tmp_path, plan, "second", **cfg)
    assert "shelf" in a.st.costs() and "shelf" not in b.st.costs() and len(list(tmp_path.glob("shelf/*/costs.json"))) == 1
    assert {m["revision"] for m in b.pool()["members"]} == {m["revision"] for m in a.pool()["members"]}
    c.write_json(a.dir / "config.json", a.cfg)
    t = verify.Check("slots")
    verify.reconcile_slots(verify.Arm(a.dir), t)
    assert not t.diffs


def test_t05_without_any_relation_that_works_a_new_one_is_asked_for(tmp_path, plan_a):
    """The other half: nothing in the pool or the library separates the programs, so the card asks for synthesis."""
    useless = specs.make_spec("same_query", "SELECT {cols} FROM {from} WHERE {p}", "SELECT {cols} FROM {from} WHERE ({p}) AND 1", ["predicate_present"])
    a = run(tmp_path, dict(copy.deepcopy(plan_a), library=[useless]), provider=recorded(tmp_path, (NEW["lhs"], NEW["rhs"])), switches=dict(reuse=True), rounds=1)
    card = c.read_json(a.dir / "rounds" / "r0_result.json")["cards"][0]
    assert (card["action"], card["failure_mode"], card["reuse"], card["library_probed"]) == ("synthesize", "shared_error", [], 1)
    assert len(a.st.rows("requests")) == 1


# ---------------------------------------------------------------- T06
@pytest.mark.parametrize("name, kw, want", [
    ("duplicate", dict(pairs=[(A["seed_template"]["lhs"], A["seed_template"]["rhs"])]), {("llm", "duplicate_active")}),
    ("twice", dict(pairs=[(NEW["lhs"], NEW["rhs"])] * 2), {("llm", "passed"), ("llm", "duplicate_round")}),
    ("write", dict(pairs=[("DELETE FROM t0", "SELECT {cols} FROM {from}")]), {("llm", "rejected")}),
    ("garbage", dict(content="no json here"), {("llm", "empty")}),
    ("timeout", dict(timeout=True), {("llm", "empty")})])
def test_t06_bad_answers_use_their_slots_and_end_normally(tmp_path, plan_a, name, kw, want):
    pairs = kw.pop("pairs", [])
    a = run(tmp_path, plan_a, provider=recorded(tmp_path, *pairs, **kw), rounds=1, slow=dict(slots=dict(reuse=0, compose=0, llm=2)))
    got = a.st.rows("proposals")
    assert len(got) == 2 and want <= {(p["route"], p["status"]) for p in got}
    assert a.version == (1 if name == "twice" else 0)
    if name != "twice":
        assert not a.st.rows("cases", "status='solved'") and a.st.rows("gaps")[0]["status"] == "open" and a.st.rows("gaps")[0]["attempts"] == 1


def test_t06_an_empty_pool_is_a_result_not_a_crash(tmp_path, plan_a):
    a = run(tmp_path, dict(copy.deepcopy(plan_a), pool0=[], base_revisions=[]), provider=dict(kind="none"), rounds=1)
    assert a.version == 0 and not a.st.rows("gaps")


def test_t06_nothing_applicable_and_nothing_decidable(tmp_path, plan_a):
    plan = copy.deepcopy(plan_a)
    batch = plan["fixed_batches"]["0"][0]
    h = batch[0]["setup_hash"]
    batch[:] = [specs.work_item(batch[0]["target_handle"], "r", h, s, "test") for s in ({"cols": "*", "from": "t0"}, {"cols": "*", "from": "no_such_table", "p": "1"})]
    a = run(tmp_path, plan, provider=dict(kind="none"), rounds=1)
    rows = c.read_jsonl(a.dir / "executions" / "b00-archive-000.jsonl.gz")
    assert sorted(r["decision"] for r in rows) == ["execution_error", "missing_slot"]
    assert not a.st.rows("cases") and not a.st.rows("gaps")


# ---------------------------------------------------------------- T03 and T07
WRONG = specs.make_spec("two_way", FX["C"]["invalid_proposal"]["lhs"], FX["C"]["invalid_proposal"]["rhs"])
WRONG_AS_ANSWERED = specs.make_spec("two_way_partition", FX["C"]["invalid_proposal"]["lhs"], FX["C"]["invalid_proposal"]["rhs"], ["predicate_present"])


def test_t03_a_wrong_relation_is_refused_repaired_and_does_not_ban_its_neighbours(tmp_path):
    c.write_json(tmp_path / "answers.json", scenario.recorded_c(FX))
    cfg = config.check(config.merge(config.merge(config.merge(config.DEFAULTS, {"mode": "replay"}), scenario.SETTINGS["C"]),
                                    dict(provider=dict(kind="recorded", recorded=str(tmp_path / "answers.json")))))
    a = Arm(tmp_path / "c", cfg, "c", "test", scenario.sample_c(FX))
    assert a.run().startswith("finished")
    wrong = [x for x in a.st.rows("proposals") if x["revision"] == WRONG_AS_ANSWERED["revision"]]
    assert wrong[0]["status"] == "rejected" and all(x["status"] != "promoted" for x in wrong)
    cx = next(x for x in a.st.rows("counterexamples") if x["revision"] == WRONG_AS_ANSWERED["revision"])
    assert cx["status"] == "confirmed" and cx["n_rows"][0] != cx["n_rows"][1]
    fixed = [x for x in a.st.rows("proposals") if x["route"] == "revise"]
    assert fixed and WRONG_AS_ANSWERED["revision"] in a.st.get("candidates", fixed[0]["revision"])["parents"]
    assert {v["novelty"] for v in a.st.rows("validations") if v["revision"] == fixed[0]["revision"]} == {"reuse"}    # TLP again, not a new structure
    near = specs.make_spec("near", FX["C"]["invalid_proposal"]["lhs"], FX["C"]["invalid_proposal"]["rhs"].replace("NOT ({p})", "({p}) IS NOT TRUE"))
    assert near["exact_id"] != WRONG["exact_id"]
    got, found = validate.small_world(near, [cx], execute.Runner())
    assert got["ok"] and found is None


def test_t07_a_confirmed_counterexample_removes_the_member_at_once(tmp_path):
    plan = scenario.sample_c(FX)
    plan["pool0"].append(WRONG)
    plan["fixed_batches"] = {"0": plan["fixed_batches"]["0"], "1": plan["fixed_batches"]["0"]}
    a = run(tmp_path, plan, provider=dict(kind="none"), fast=dict(max_relations=9))
    assert a.version == 1 and WRONG["revision"] not in {m["revision"] for m in a.pool()["members"]}
    assert a.st.get("candidates", WRONG["revision"])["status"] == "quarantined"
    first, second = (c.read_jsonl(a.dir / "executions" / f"b0{i}-archive-000.jsonl.gz") for i in (0, 1))
    assert {r["pool_version"] for r in first} == {0} and WRONG["revision"] in {r["oracle_revision"] for r in first}
    assert {r["pool_version"] for r in second} == {1} and WRONG["revision"] not in {r["oracle_revision"] for r in second}
    cx = a.st.rows("counterexamples")[0]
    assert cx["setup"] and cx["status"] == "confirmed"
    assert len(a.pool()["members"]) == len(plan["pool0"]) - 1                    # valid relations stay


def test_t07_a_crash_before_the_withdrawal_does_not_bring_the_relation_back(tmp_path, monkeypatch):
    """The counterexample is stored, the process dies, the pool still holds the relation. The restart withdraws it first."""
    from oracleevo import controller
    plan = scenario.sample_c(FX)
    plan["pool0"].append(WRONG)
    plan["fixed_batches"] = {"0": plan["fixed_batches"]["0"], "1": plan["fixed_batches"]["0"]}
    cfg = dict(provider=dict(kind="none"), fast=dict(max_relations=9))
    with monkeypatch.context() as m:
        m.setattr(controller.c, "crash_point", lambda name: (_ for _ in ()).throw(KeyboardInterrupt()) if name == "reviewed" else None)
        a = Arm(tmp_path / "cut", settings(**cfg), "cut", "test", copy.deepcopy(plan))
        with pytest.raises(KeyboardInterrupt):
            a.run()
        assert a.version == 0 and a.st.rows("counterexamples", "status='confirmed'")
        a.st.close()
    again = Arm(tmp_path / "cut", settings(**cfg), "cut", "test")
    assert again.run().startswith("finished") and again.version == 1
    later = c.read_jsonl(again.dir / "executions" / "b01-archive-000.jsonl.gz")
    assert {r["pool_version"] for r in later} == {1} and WRONG["revision"] not in {r["oracle_revision"] for r in later}


def test_t07_the_fast_loop_keeps_running_on_the_old_version(tmp_path, plan_a):
    plan = copy.deepcopy(plan_a)
    one = plan["fixed_batches"]["0"][0]
    plan["fixed_batches"] = {"0": [one] + [[i] for i in plan["shadow_items"][:30]]}
    a = run(tmp_path, plan, provider=recorded(tmp_path, (NEW["lhs"], NEW["rhs"])), schedule="async", slow=dict(delay_seconds=4), fast=dict(slow_starts_after=0.04, workers=2), rounds=1)
    e = a.st.events("slow_committed")[0]["payload"]
    inside = [b for b in a.st.rows("batches") if e["started"] <= b["started"] and b["ended"] <= e["ended"]]
    assert inside and {b["pool_version"] for b in inside} == {0} and a.version == 1
    for b in a.st.rows("batches"):
        rows = c.read_jsonl(a.dir / "executions" / f"{b['batch_id']}.jsonl.gz")
        assert {r["pool_version"] for r in rows} == {b["pool_version"]}
    assert a.st.get("releases", "v1")["status"] == "consumed"                    # by the recheck in the last, slow-free round


# ---------------------------------------------------------------- T08
@pytest.mark.parametrize("point", ["view", "answer"])
def test_t08_a_killed_process_continues_to_the_same_decisions(tmp_path, plan_a, monkeypatch, point):
    """Kills by exception here; the suite kills whole processes at three more points."""
    from oracleevo.slow import providers, worker
    cfg = dict(provider=recorded(tmp_path, (NEW["lhs"], NEW["rhs"])))
    whole = state_digest.decisions(run(tmp_path, plan_a, "whole", **cfg).dir)
    owner, name = (worker, "run_round") if point == "view" else (providers.Provider, "_recorded")
    with monkeypatch.context() as m:
        m.setattr(owner, name, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
        broken = Arm(tmp_path / "cut", settings(**cfg), "cut", "test", plan_a)
        with pytest.raises(KeyboardInterrupt):
            broken.run()
        broken.st.close()
    again = Arm(tmp_path / "cut", settings(**cfg), "cut", "test")
    again.run()
    assert state_digest.decisions(again.dir) == whole


# ---------------------------------------------------------------- T09
def test_t09_hidden_labels_change_neither_dispatch_nor_prompts(tmp_path, plan_a):
    other = copy.deepcopy(plan_a)
    for x in other["registry"].values():
        x.update(target_id="renamed", bug_id="renamed", kind="real", family="renamed")
    assert other["fixed_batches"] == plan_a["fixed_batches"]
    runs = [run(tmp_path, p, name, provider=recorded(tmp_path, (NEW["lhs"], NEW["rhs"]))) for name, p in (("one", plan_a), ("two", other))]

    def seen(a):
        rows = [[r["input_id"], r["oracle_revision"], r["decision"], r["role"]] for b in sorted(p.name for p in (a.dir / "executions").glob("*.gz")) for r in c.read_jsonl(a.dir / "executions" / b)]
        return rows, sorted(c.read_json(p)["prompt_sha256"] for p in (a.dir / "requests").glob("*.json"))
    assert seen(runs[0]) == seen(runs[1])
    prompt = next(c.read_json(p)["prompt"] for p in (runs[0].dir / "requests").glob("*.json"))
    for secret in ("sqlite3ExprCollSeq", "mech2", "sqlite-0061", "sqlite-0037", A["recorded_proposal"]["lhs"]):
        assert secret not in prompt


# ---------------------------------------------------------------- T11
def test_t11_new_questions_have_a_parent_and_a_lost_one_is_reopened(tmp_path, plan_a, monkeypatch):
    cfg = dict(provider=recorded(tmp_path, (NEW["lhs"], NEW["rhs"])), rounds=3, slow=dict(new_cases_per_round=2), switches=dict(expand_cases=True), bank=dict(gap=2, regression=5, new=2, fill=True))
    old = Arm.plan_round

    def drop_after_two(self, r, final):
        """Withdraws the new relation before round 2, so the solved question must be missed again."""
        if r == 2 and not self.st.has("round_planned", "2"):
            self.quarantine(NEW["revision"], "cx_by_hand", self.st.events()[-1]["event_id"], r)
        return old(self, r, final)
    monkeypatch.setattr(Arm, "plan_round", drop_after_two)
    a = run(tmp_path, plan_a, **cfg)
    derived = [x for x in a.st.rows("cases") if x["source"] == "derived"]
    assert derived and all(x["parent_case"] and x["evidence_ref"] for x in derived)
    assert len({x["bug_id"] for x in a.st.rows("cases")}) == 1                   # many inputs, one error
    gap = a.st.rows("gaps")[0]
    assert gap["reopened"] == 1 and a.st.events("case_regressed")
    assert [h["after"] for h in gap["history"]].count("open") >= 2 and len(a.st.rows("gaps")) == 1


def test_t11_a_fixed_bank_takes_no_new_question(tmp_path, plan_a):
    """The input of sample A is not in the bank. With the switch off it must leave no question and no gap, with it on both."""
    for on in (True, False):
        a = run(tmp_path, plan_a, f"bank{on}", provider=dict(kind="none"), switches=dict(expand_cases=on), rounds=1)
        assert (bool(a.st.rows("cases")), bool(a.st.rows("gaps"))) == (on, on)
        assert a.st.rows("reviews")                                                # the review itself is always kept


def test_t11_a_reference_failure_takes_a_solution_back(tmp_path, plan_a):
    """A relation that later fails on the same target's reference loses the question it had solved."""
    from oracleevo.feedback import Absorber
    a = run(tmp_path, plan_a, provider=recorded(tmp_path, (NEW["lhs"], NEW["rhs"])))
    case = next(x for x in a.st.rows("cases") if x["status"] == "solved")
    event = a.st.events()[-1]["event_id"]
    counts = dict(reopened=0)
    with a.st.tx():
        Absorber(a.st, a.registry, a.sw, 3).revoke(dict(round=2, batch_id="late", pool_version=a.version), dict(oracle_revision=case["solved_by"], target_handle=case["target_ref"], execution_id="x_late"), event, counts)
    assert counts["reopened"] == 1 and a.st.get("cases", case["case_id"])["status"] == "unsolved"
    assert a.st.rows("gaps")[0]["status"] == "open"


def test_every_memory_table_is_written_and_read(tmp_path, plan_a):
    a = run(tmp_path, plan_a, provider=recorded(tmp_path, (WRONG["lhs"], WRONG["rhs"])), rounds=2, slow=dict(slots=dict(reuse=0, compose=1, llm=1)))
    ops = {(x["tbl"], x["op"]) for x in a.st.accesses()}
    assert {(t, o) for t in ("primitives", "candidates", "evidence", "counterexamples", "gaps") for o in ("read", "write")} <= ops
    assert json.loads(json.dumps(a.st.costs()))
