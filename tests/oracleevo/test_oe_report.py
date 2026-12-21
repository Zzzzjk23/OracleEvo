"""Report metrics and the Chinese summary, built from a hand-written state."""
import sqlite3

import pytest

from oracleevo import common as c
from oracleevo import report
from oracleevo import memory

RATIOS = (
    "comparable_per_second_fast", "comparable_per_second_wall", "strict_bugs_per_hour", "cache_save_ratio",
    "false_alarm_share", "false_alarms_per_10k", "unresolved_alarm_share",
)


@pytest.fixture
def reports(tmp_path, monkeypatch):
    """Point the report copy at a temporary directory."""
    dest = tmp_path / "reports"
    monkeypatch.setattr(c, "REPORTS", dest)
    return dest


def set_at(path, kind, key, at):
    """Overwrite one event timestamp. State.event stamps time.time and tests must not sleep."""
    con = sqlite3.connect(path)
    cur = con.execute("UPDATE events SET at=? WHERE type=? AND key=?", (at, kind, key))
    assert cur.rowcount == 1
    con.commit()
    con.close()


def assert_clean(text):
    """Tables share a pipe count, and the prose does not print the words None or null."""
    assert "None" not in text
    assert "null" not in text
    block = []
    blocks = []
    for line in text.splitlines():
        if line.startswith("|"):
            block.append(line)
        elif block:
            blocks.append(block)
            block = []
    if block:
        blocks.append(block)
    for rows in blocks:
        counts = [row.count("|") for row in rows]
        assert len(set(counts)) == 1, rows[0]


def make_run(tmp_path, name="t_run", provider=None):
    """A run directory with a manifest and an empty independent split."""
    root = tmp_path / name
    (root / "arms").mkdir(parents=True)
    item = {"kind": "none", "model": "m"}
    item.update(provider or {})
    c.write_json(root / "manifest.json", {
        "run_id": name, "mode": "pilot", "seed": 1, "protocol": "p",
        "config": {"mode": "pilot", "seed": 1, "schedule": "async", "rounds": 1, "provider": item, "switches": {}, "budget": {}},
    })
    c.write_json(root / "splits.json", {"train": ["bug1"], "dev": [], "independent": []})
    return root


def make_arm(root, name="B5", elapsed=10):
    """One arm with a base pool, a finished run and no model request."""
    arm = root / "arms" / name
    arm.mkdir(parents=True)
    c.write_json(arm / "private" / "registry.json", {
        "h1": {"bug_id": "bug1", "family": "fam", "kind": "mutant", "split": "train", "target_id": "t1"},
    })
    (arm / "pools").mkdir()
    member = {"revision": "rv_base", "base": True, "spec": {"name": "TLP", "struct_id": "s1", "pre": ["deterministic"]}, "stats": {}}
    c.write_json(arm / "pools" / "pool_v0.json", {"members": [member]})
    identity = {"run_id": root.name, "arm": name, "seed": 1, "config_digest": "d", "build_digest": "b"}
    st = memory.State(arm / "state.sqlite", identity)
    st.event("started", "started", {})
    st.event("release", "v0", {"version": 0, "added": ["rv_base"], "removed": [], "reason": "initial pool"})
    st.event("round_done", "0", {"version": 0, "stopped": None}, round=0)
    st.event("finished", "finished", {"status": "finished", "limits": [], "unanswered": {}})
    st.set_meta("active_version", 0)
    st.set_meta("elapsed", elapsed)
    st.put("candidates", "rv_base", {"revision": "rv_base", "route": "base", "name": "TLP"}, kind="base", status="active")
    return arm, st


def add_hit(st, review_id, batch_id, witness):
    """One confirmed hit of bug1 on the base relation."""
    st.put("reviews", review_id, {
        "review_id": review_id, "batch_id": batch_id, "outcome": "Hit", "confirmed": True, "neutral": False,
        "oracle_revision": "rv_base", "target_handle": "h1", "witness_id": witness, "fast_decision": "alarm", "resolution": "true_error",
    }, round=0)
    st.put("evidence", "e-" + review_id, {"review_id": review_id, "bug_id": "bug1", "batch_kind": "new"})
    st.event("review", review_id, {"review_id": review_id}, round=0)


def add_promotion(st, live):
    """A version-1 release of one llm relation, backed by a live or recorded answer."""
    provider = "live" if live else "recorded"
    model = "deepseek-v4" if live else "recorded"
    recording = None if live else "sample A"
    st.put("candidates", "rv_new", {"revision": "rv_new", "route": "llm", "name": "新关系"}, kind="llm", status="active", round=0)
    st.put("requests", "rq1", {
        "request_id": "rq1", "provider": provider, "status": "received", "recording": recording, "model": model,
    }, kind=provider, status="received", round=0)
    st.put("proposals", "pp1", {
        "proposal_id": "pp1", "request_id": "rq1", "revision": "rv_new", "route": "llm", "status": "passed", "round": 0,
    }, kind="llm", status="passed", round=0)
    st.put("validations", "val1", {
        "validation_id": "val1", "proposal_id": "pp1", "revision": "rv_new", "status": "promoted", "novelty": "new", "round": 0,
        "checks": [{"step": "small_world", "ok": True}, {"step": "finite", "ok": True}],
    }, kind="llm", status="promoted", round=0)
    st.event("release", "v1", {"version": 1, "added": ["rv_new"], "removed": [], "reason": "promotion"}, round=0)


def build_of(root):
    """Close is the caller's job. Return metrics and the summary text."""
    path = report.build(root)
    text = path.read_text(encoding="utf-8")
    metrics = c.read_json(root / "metrics.json")
    return metrics, text, path


def test_same_bug_twice_counts_once(tmp_path, reports):
    """Two confirmed hits of one bug id count as one strict success."""
    root = make_run(tmp_path, "same_bug")
    arm, st = make_arm(root)
    st.put("batches", "b1", {
        "batch_id": "b1", "round": 0, "kind": "new", "inputs": 2,
        "decisions": {"equal": 1, "alarm": 2}, "outcomes": {"Hit": 2},
    }, round=0)
    add_hit(st, "rw1", "b1", "w1")
    add_hit(st, "rw2", "b1", "w2")
    st.close()
    set_at(arm / "state.sqlite", "review", "rw1", 10)
    set_at(arm / "state.sqlite", "review", "rw2", 20)
    metrics, text, _path = build_of(root)
    arm_metrics = metrics["arms"]["B5"]
    assert arm_metrics["coverage"]["strict_bugs"] == 1
    assert arm_metrics["rounds"][0]["strict_bugs"] == 1
    assert len(arm_metrics["evidence"]) == 1
    assert arm_metrics["evidence"][0]["bug_id"] == "bug1"
    command = f"python -m oracleevo replay --run-id {root.name} --witness w1"
    assert arm_metrics["evidence"][0]["command"] == command
    assert command in (root / "evidence_index.md").read_text(encoding="utf-8")
    assert_clean(text)


def test_zero_denominator_is_null_and_na(tmp_path, reports):
    """A zero denominator is JSON null and the prose says NA."""
    root = make_run(tmp_path, "zeros")
    _arm, st = make_arm(root, elapsed=0)
    st.close()
    metrics, text, _path = build_of(root)
    cost = metrics["arms"]["B5"]["cost"]
    for key in RATIOS:
        assert cost[key] is None
    assert "NA" in text
    assert_clean(text)


def test_conclusion_no_promotion(tmp_path, reports):
    """A run that never releases past v0 says there was no promotion."""
    root = make_run(tmp_path, "no_promo")
    _arm, st = make_arm(root)
    st.close()
    _metrics, text, _path = build_of(root)
    assert "没有任何晋升。" in text
    assert "没有一条来自本次真实模型" not in text
    assert "本次运行没有对照组。" in text
    assert "工程已验证，泛化未评价。" in text
    assert not (root / "coverage.svg").exists()
    assert_clean(text)


def test_conclusion_real_model_promotion(tmp_path, reports):
    """A promoted relation from a live answer is counted as a real model call."""
    root = make_run(tmp_path, "live_promo")
    _arm, st = make_arm(root)
    add_promotion(st, live=True)
    st.close()
    metrics, text, _path = build_of(root)
    assert metrics["flags"]["promotions"] == 1
    assert metrics["flags"]["real_model_promotions"] == 1
    assert "其中 1 条晋升来自本次真实模型调用。" in text
    assert "没有任何晋升。" not in text
    assert "没有一条来自本次真实模型" not in text
    assert_clean(text)


def test_conclusion_recorded(tmp_path, reports):
    """A recorded answer is named as not a real call, without the by_order warning."""
    root = make_run(tmp_path, "recorded")
    _arm, st = make_arm(root)
    st.put("requests", "rq1", {
        "request_id": "rq1", "provider": "recorded", "status": "received", "recording": "sample A", "model": "recorded",
    }, kind="recorded", status="received", round=0)
    st.close()
    _metrics, text, _path = build_of(root)
    assert "这些回答不是真实调用。" in text
    assert "各组回答与题目不对应" not in text
    assert "不能比较组间好坏" not in text
    assert_clean(text)


def test_conclusion_by_order(tmp_path, reports):
    """by_order says the answers do not match the questions and arms cannot be ranked."""
    root = make_run(tmp_path, "by_order", provider={"kind": "recorded", "by_order": True, "model": "recorded"})
    _arm, st = make_arm(root)
    st.close()
    metrics, text, _path = build_of(root)
    assert metrics["flags"]["by_order"] is True
    assert "对照演练中 provider.by_order 为真" in text
    assert "各组回答与题目不对应，不能比较组间好坏。" in text
    assert "这些回答不是真实调用。" in text
    assert_clean(text)


def test_first_consumption_differs_from_effective(tmp_path, reports):
    """First execution and the first strict success are different batches and delays."""
    root = make_run(tmp_path, "consume")
    arm, st = make_arm(root)
    add_promotion(st, live=False)
    st.event("release_consumed", "v1", {"batch_id": "b_run", "version": 1})
    st.put("reviews", "rw_hit", {
        "review_id": "rw_hit", "batch_id": "b_hit", "outcome": "Hit", "confirmed": True, "neutral": False,
        "oracle_revision": "rv_new", "target_handle": "h1", "witness_id": "w_hit",
    }, round=0)
    st.put("evidence", "e-hit", {"review_id": "rw_hit", "bug_id": "bug1"})
    st.event("review", "rw_hit", {"review_id": "rw_hit"}, round=0)
    st.close()
    path = arm / "state.sqlite"
    set_at(path, "release", "v1", 100)
    set_at(path, "release_consumed", "v1", 110)
    set_at(path, "review", "rw_hit", 150)
    metrics, text, _out = build_of(root)
    releases = metrics["arms"]["B5"]["releases"]
    v0 = next(row for row in releases if row["version"] == 0)
    v1 = next(row for row in releases if row["version"] == 1)
    assert v0["promotion"] is False
    assert v1["seconds_to_first_consumption"] == 10
    assert v1["first_consumption_batch"] == "b_run"
    assert v1["first_effective"]["batch_id"] == "b_hit"
    assert v1["first_effective"]["seconds_after_release"] == 50
    assert v1["unconsumed_reason"] is None
    assert v0["unconsumed_reason"] == "运行结束前没有安排到"
    assert "有晋升，但没有一条来自本次真实模型。" in text
    assert_clean(text)


def _eval_file(root):
    """A small dev score file with B5 ahead of B1."""
    covered_b5 = {"h1": 1, "h2": 1, "h3": 1}
    body = {
        "split": "dev", "targets": 4, "families": 2, "inputs": 3,
        "arms": {
            "B5": {"final": {"strict": 3, "covered": covered_b5}, "members": 2, "kinds": {},
                   "by_round": [{"round": 0, "version": 0, "strict": 1}, {"round": 1, "version": 1, "strict": 3}],
                   "without_new_structures": {"strict": 1}, "train_seconds": 100},
            "B1": {"final": {"strict": 1, "covered": {"h9": 1}}, "members": 1, "kinds": {},
                   "by_round": [{"round": 0, "version": 0, "strict": 1}],
                   "without_new_structures": None, "train_seconds": 100},
        },
        "pairs": [{
            "a": "B1", "b": "B5", "only_a": [], "only_b": ["h2", "h3"], "net": 2, "interval": [0.1, 0.5], "targets": 4,
            "net_without_family": {"famA": 1, "famB": 2},
        }],
    }
    c.write_json(root / "eval" / "dev.json", body)


def test_eval_pair_table(tmp_path, reports):
    """A score file fills the B5-versus-B1 table and the coverage chart."""
    root = make_run(tmp_path, "scored")
    _arm, st = make_arm(root)
    st.close()
    _eval_file(root)
    metrics, text, _path = build_of(root)
    pair = metrics["eval"]["dev"]["baselines"]["B1"]
    assert pair["net"] == 2 and pair["gained"] == 2 and pair["lost"] == 0
    assert "本次运行没有对照组。" not in text
    assert "本次运行没有 B2" in text
    assert "净差是 2，新增 2，丢失 0。" in text
    assert "区间低是 0.1，区间高是 0.5。" in text
    assert "B5 去掉新结构后的严格覆盖是 1。" in text
    assert "famA" in text and "famB" in text
    svg = (root / "coverage.svg").read_text(encoding="utf-8")
    assert "B5" in svg and "B1" in svg
    assert "prefers-color-scheme" in svg
    assert_clean(text)


def _repeated(full, copied):
    """Four targets in three families. Each argument lists what one repeat covers."""
    kinds = {f"h{i}": dict(target_id=f"t{i}", bug_id=f"b{i}", family=f, kind="real") for i, f in enumerate("AABC", 1)}
    arm = lambda hs: dict(final=dict(strict=len(hs), covered={h: 1 for h in hs}), members=3, kinds={}, by_round=[], without_new_structures=None, train_seconds=10,  # noqa: E731
                          copied_only=dict(strict=len(hs[:1]), covered={h: 1 for h in hs[:1]}))
    arms = {f"B5-s{i}": arm(x) for i, x in enumerate(full, 1)} | {f"B1-s{i}": arm(x) for i, x in enumerate(copied, 1)}
    return dict(split="independent", targets=4, families=3, inputs=9, kinds=kinds, settings=dict(seed=1), arms=arms, pairs=[])


def test_repeats_are_averaged_before_arms_are_compared():
    """A target covered in one of two repeats counts one half. The interval comes from whole families."""
    body = report.merge_repeats(_repeated([["h1", "h2"], ["h1"]], [["h1"], ["h1"]]))
    assert body["arms"]["B5"]["strict"] == [2, 1] and body["arms"]["B5"]["mean"] == 1.5 and body["arms"]["B5"]["rate"] == 0.375
    (one,) = [x for x in body["pairs"] if x["other"] == "B1"]
    assert one["net"] == 0.5 and one["gained"] == ["t2"] and one["lost"] == []
    assert one["interval"][0] == 0 and one["interval"][1] > 0
    assert "没有证据" in report._verdict("独立", one)
    assert report.merge_repeats(_repeated([["h1"]], [["h1"]])) is None


def test_the_headline_names_arms_with_the_same_pool():
    """Equal pools must be said out loud, because equal scores would otherwise look like a finding."""
    body = _repeated([["h1", "h2"]] * 2, [["h1"]] * 2)
    body["merged"] = report.merge_repeats(body)
    body["unlimited"] = {"arms": {f"{g}-s{i}": dict(members=m, scored=2, unlimited=2) for g, m in (("B5", ["r1"]), ("B1", ["r1", "r2"])) for i in (1, 2)}, "relations": {}}
    assert "完全相同" not in report._headline(body)
    body["unlimited"]["arms"] |= {f"B1-s{i}": dict(members=["r1"], scored=1, unlimited=2) for i in (1, 2)}
    assert "B1 的最终关系池与 B5 完全相同" in report._headline(body)


def test_the_verdict_follows_the_registered_rule():
    """Only an interval above zero is a gain, and one below zero is a loss."""
    every = ["h1", "h2", "h3", "h4"]
    up, down = (report.merge_repeats(_repeated(a, b))["pairs"] for a, b in (([every] * 2, [[]] * 2), ([[]] * 2, [every] * 2)))
    assert "结论是有提升" in report._verdict("独立", up[0]) and "结论是更差" in report._verdict("独立", down[0])


def test_build_twice_is_identical(tmp_path, reports):
    """A second build overwrites the same bytes, including both figures."""
    root = make_run(tmp_path, "twice")
    arm, st = make_arm(root)
    add_hit(st, "rw1", "b1", "w1")
    st.close()
    set_at(arm / "state.sqlite", "review", "rw1", 10)
    _eval_file(root)
    report.build(root)
    names = ("summary.md", "metrics.json", "trace.jsonl", "evidence_index.md", "curve.svg", "coverage.svg")
    before = {name: (root / name).read_bytes() for name in names}
    copied = {name: (reports / root.name / name).read_bytes() for name in names if name != "trace.jsonl"}
    untouched = reports / root.name / "notes.txt"
    untouched.write_text("keep", encoding="utf8")
    arm_before = {name: (arm / name).read_bytes() for name in ("trace.jsonl", "metrics.json", "state.sqlite")}
    report.build(root)
    for name, data in before.items():
        assert (root / name).read_bytes() == data
    for name, data in copied.items():
        assert (reports / root.name / name).read_bytes() == data == before[name]
    for name, data in arm_before.items():
        assert (arm / name).read_bytes() == data
    assert untouched.read_text(encoding="utf8") == "keep"
    assert_clean((root / "summary.md").read_text(encoding="utf-8"))


def test_decisions_and_alarm_denominators(tmp_path, reports):
    """Equal audits and failed executions do not count as alarms."""
    root = make_run(tmp_path)
    arm, st = make_arm(root, elapsed=20)
    decisions = dict(equal=7, alarm=3, missing_slot=2, ineligible=2, execution_error=1, unknown=1, invalid_sql=1, budget_skip=1)
    st.put("batches", "b", dict(batch_id="b", kind="bank", inputs=18, decisions=decisions, outcomes={"F2": 1, "ref_unknown": 2, "Hit": 1, "ref_alarm": 1}), round=0)
    st.event("batch_executed", "b", {"decisions": decisions}, round=0)
    add_hit(st, "hit", "b", "w")
    for decision, outcome, resolution in [
        ("equal", "F2", "shared_error"), ("execution_error", "ref_unknown", "undecidable"),
        ("alarm", "ref_alarm", "false_alarm"), ("alarm", "ref_unknown", "undecidable"),
    ]:
        st.put("reviews", decision + outcome, dict(fast_decision=decision, outcome=outcome, resolution=resolution), round=0)
    st.charge("b", "fast", sql=3, cache_hits=1, seconds=2)
    st.close()
    report.arm_outputs(arm)
    result = c.read_json(arm / "metrics.json")
    row = result["rounds"][0]
    assert [row[k] for k in ("rows", "applicable", "executed", "comparable", "raw_alarms", "reviewed")] == [18, 14, 12, 10, 3, 5]
    cost = result["cost"]
    assert cost["comparable_per_second_fast"] == 5
    assert cost["comparable_per_second_wall"] == 0.5
    assert cost["cache_save_ratio"] == 0.25
    assert cost["false_alarm_share"] == 0.5
    assert cost["unresolved_alarm_share"] == pytest.approx(1 / 3, abs=1e-6)
    assert cost["false_alarms_per_10k"] == 1000


def test_late_veto_and_repeated_bug_across_arms(tmp_path, reports):
    """A later reference contradiction vetoes only its own target and relation in its arm."""
    root = make_run(tmp_path)
    for arm_name in ("B1", "B2", "B5"):
        arm, st = make_arm(root, arm_name)
        add_hit(st, "early", "a", "first")
        if arm_name == "B1":
            st.put("reviews", "late", dict(review_id="late", batch_id="b", target_handle="h1", oracle_revision="rv_base", outcome="ref_alarm"), round=1)
            st.event("review", "late", {"review_id": "late"}, round=1)
        st.close()
    metrics, text, _ = build_of(root)
    assert metrics["arms"]["B1"]["coverage"]["strict_bugs"] == 0
    assert metrics["totals"]["strict_bugs_sum"] == 2
    assert len(metrics["evidence"]) == metrics["totals"]["strict_bugs"] == 1
    for name in metrics["arms"]:
        events = c.read_jsonl(root / "arms" / name / "trace.jsonl")
        assert [x["seq"] for x in events] == sorted(x["seq"] for x in events)
    assert {x["arm"] for x in c.read_jsonl(root / "trace.jsonl")} == set(metrics["arms"])
    assert_clean(text)


def test_existing_structure_and_stop_conditions(tmp_path, reports):
    """Split model reuse from other reuse while retaining the evaluator origin."""
    root = make_run(tmp_path)
    arm, st = make_arm(root)
    add_promotion(st, live=False)
    val = st.get("validations", "val1")
    st.put("validations", "val1", dict(val, novelty="reuse"), round=0)
    st.put("batches", "b", dict(batch_id="b", kind="new", inputs=1, decisions={"alarm": 1}, outcomes={"Hit": 1}), round=0)
    add_hit(st, "hit", "b", "w")
    st.put("reviews", "hit", dict(st.get("reviews", "hit"), oracle_revision="rv_new"), round=0)
    st.event("budget_stop", "stop", {"limit": "sql"})
    st.put("requests", "rq2", dict(request_id="rq2", status="blocked_provider"))
    st.close()
    metrics, text, _ = build_of(root)
    result = metrics["arms"]["B5"]
    assert result["coverage"]["by_origin_and_source"]["llm_existing"]["new"] == 1
    assert sum(result["coverage"]["by_origin"].values()) == 1
    assert result["releases"][1]["sources"][0]["origin"] == "reuse"
    assert "运行因限额停下。" in text and "模型不可用。" in text
    assert result["rounds"][0]["statuses"] == {"promoted": 1}
    assert result["rounds"][0]["falsification_passed"] == 1


def test_selection_and_memory(tmp_path, reports):
    """Count unique reads and distinguish selections with equal sizes but different ids."""
    root = make_run(tmp_path)
    arm, st = make_arm(root)
    for _ in range(2):
        st.touch("gaps", "read", "slow", "choose tasks", ["g1", "g2"], round=0)
    st.event("gap_open", "g1", {"gap_id": "g1", "before": "regression"}, round=0)
    st.put("gaps", "g1", {"status": "open"})
    st.close()
    c.write_json(arm / "rounds/r0_result.json", {
        "round": 0, "selection": {"chosen": ["g1"], "skipped": [{"reason": "round_limit"}]},
        "selection_without_fast_feedback": {"chosen": ["g2"]}, "cards": [{"gap_id": "g1", "failure_mode": "shared_error"}],
    })
    result = build_of(root)[0]["arms"]["B5"]
    assert result["memory"]["access"]["gaps"]["read"] == result["memory"]["tables"]["gaps"] == 1
    assert result["memory"]["access"]["evidence"]["write"] == 0
    assert result["gaps"]["fast_feedback_changes_selection"]
    assert result["gaps"]["skipped_reasons"] == {"round_limit": 1}
    assert result["rounds"][0]["gaps_reopened"] == 1
    assert result["rounds"][0]["cards"][0]["failure_mode"] == "shared_error"


def test_cold_start_panel_and_regressions(tmp_path, reports):
    """Deduplicate handles and regressions, and recover missing training increments from the panel."""
    root = make_run(tmp_path)
    arm, st = make_arm(root)
    registry = c.read_json(arm / "private/registry.json")
    registry["h2"] = dict(registry["h1"], target_id="t2")
    c.write_json(arm / "private/registry.json", registry)
    c.write_json(arm / "private/panel_train.json", {"id": "p", "split": "train"})
    c.write_json(arm / "panels/p/rv_base.json", {
        "panel": "p", "revision": "rv_base", "split": "train", "verdicts": {"h1": {"covers": True}, "h2": {"covers": True}},
    })
    st.event("cold_start", "run", {"base_covered": ["h1", "h2"], "base_covered_dev": []})
    st.put("cases", "c1", {"case_id": "c1", "bug_id": "bug1"})
    add_hit(st, "hit", "b", "w")
    for rnd in (0, 1):
        st.event("case_regressed", str(rnd), {"case_id": "c1"}, round=rnd)
    st.close()
    result = build_of(root)[0]["arms"]["B5"]
    assert result["coverage"]["train_bugs"] == result["coverage"]["cold_train_bugs"] == result["coverage"]["regressed_bugs"] == 1
    assert result["coverage"]["solved_during_run"] == 0
    assert result["pool"]["members"][0]["train_cover"] == 1
    assert result["curve"]["points"][-1]["solved"] == 1
    assert [row["cumulative_regressed_bugs"] for row in result["rounds"]] == [1, 1]


def test_reversed_baseline_and_exclusive_coverage(tmp_path, reports):
    """Orient the interval and exclude targets still covered by the strong reuse baseline."""
    root = make_run(tmp_path)
    _, st = make_arm(root)
    st.close()
    _eval_file(root)
    path = root / "eval/dev.json"
    score = c.read_json(path)
    score["kinds"] = {f"h{i}": {"bug_id": f"b{i}", "kind": "real", "family": "f"} for i in range(1, 5)}
    score["arms"]["B1"]["final"]["covered"] = {"h1": ["old"]}
    score["arms"]["B5"]["without_new_structures"]["covered"] = {"h2": ["old"]}
    score["pairs"][0].update(a="B5", b="B1", net=-2, only_a=["h2", "h3"], only_b=[], interval=[-0.5, -0.1])
    c.write_json(path, score)
    metrics, text, _ = build_of(root)
    result = metrics["eval"]["dev"]
    assert result["baselines"]["B1"] == {"net": 2, "gained": 2, "lost": 0, "interval": [0.1, 0.5]}
    assert result["arms"]["B5"]["exclusive"] == ["b3"]
    assert result["arms"]["B5"]["strict_rate"] == 0.75
    assert result["arms"]["B5"]["per_hour"] == 108
    assert "未覆盖的错误为b3" in text
