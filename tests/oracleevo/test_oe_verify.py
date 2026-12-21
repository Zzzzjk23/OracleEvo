"""Offline verifier tests using a hand-built event log and one pair of shards."""
import json
import sqlite3
from contextlib import closing

import pytest

from oracleevo import common, verify

OK = ["ok", "ok"]
ERROR = ["ok", "sql_error"]


@pytest.mark.parametrize("target,hashes,reference,ref_hashes,expected", [
    (OK, ["a", "a"], OK, ["a", "a"], "F1"),
    (OK, ["b", "b"], OK, ["a", "a"], "F2"),
    (OK, ["a", "b"], OK, ["a", "a"], "Hit"),
    (ERROR, ["b", None], OK, ["a", "b"], "ref_alarm"),
    (ERROR, ["a", None], ERROR, ["a", None], "ref_unknown"),
    (ERROR, ["a", None], OK, ["a", "a"], "target_unknown"),
    (OK, ["a", "b"], None, None, None),
])
def test_classify(target, hashes, reference, ref_hashes, expected):
    """Include reference precedence and the no-reference case."""
    assert verify.classify(target, hashes, reference, ref_hashes) == expected


@pytest.fixture
def arm(tmp_path, monkeypatch):
    """Create a pilot with one real-looking offline exchange and a consumed promotion."""
    monkeypatch.setattr(common, "RUNS", tmp_path)
    root = tmp_path / "sample"
    path = root / "arms/B5"
    path.mkdir(parents=True)
    config = dict(schedule="async", rounds=1, slow=dict(slots=dict(llm=1), cards_per_round=1),
                  switches=dict(reuse=False), provider=dict(kind="live", max_requests=1))
    common.write_json(root / "manifest.json", dict(mode="pilot", arms=["B5"], config=config))
    common.write_json(root / "status.json", dict(arms=dict(B5="finished")))
    common.write_json(path / "config.json", config)
    common.write_json(path / "private/registry.json", {"h": dict(bug_id="bug", reference={"binary": "unused"})})
    events = []

    def event(kind, key, data, *parents):
        """Assign a unique id and monotonically increasing timestamp."""
        seq = len(events) + 1
        eid = f"e{seq}"
        events.append((seq, eid, kind, key, json.dumps(data), json.dumps(parents), 0, seq))
        return eid

    def release(version, revisions, parent):
        """Write the snapshot and its matching log entry."""
        pool = dict(version=version, members=[dict(revision=r) for r in revisions])
        pool["digest"] = common.digest("pool", pool)
        common.write_json(path / f"pools/pool_v{version}.json", pool)
        payload = dict(version=version, digest=pool["digest"], added=revisions, removed=["base"] if version else [])
        return event("release", f"v{version}", payload, parent)

    start = event("started", "run", dict(schedule="async"))
    release(0, ["base"], start)
    picked = event("gap_picked", "0:g", dict(gap_id="g"))
    request = dict(request_id="q", provider="live", prompt_sha256=common.digest("prompt", "test"), prompt="test")
    response = dict(request_id="q", provider="live", model="offline-test", status="received", content="{}", prompt_sha256=request["prompt_sha256"],
                    usage=dict(input_tokens=3, output_tokens=5))
    common.write_json(path / "requests/q.json", request)
    common.write_json(path / "requests/q.sent", dict(request_id="q"))
    common.write_json(path / "responses/q.json", response)
    req = event("request", "q", request, picked)
    resp = event("response", "q", response, req)
    prop = dict(request_id="q", proposal_id="p", route="llm", revision="rev", round=0, status="passed", gap_id="g")
    proposed = event("proposal", "0:p", prop, resp)
    validated = event("validation", "0:v", dict(proposal_id="p", revision="rev", status="promoted"), proposed)
    published = release(1, ["rev"], validated)
    batch = dict(batch_id="b", pool_version=1, items=[dict(input_id="i")], kind="new")
    common.write_json(path / "batches/b.json", batch)
    pair = dict(batch_id="b", pool_version=1, input_id="i", execution_id="x", target_handle="h", oracle_revision="rev")
    run = dict(pair, decision="alarm", result_hashes=["a", "b"], side_status=OK)
    again = dict(reference=[["ok", "u"], ["ok", "u"]], target=[["ok", "u"], ["ok", "w"]])
    review = dict(pair, review_id="r", repeat_results=[again, again], fast_decision="alarm", reference_status=OK, reference_hashes=["a", "a"], outcome="Hit",
                  resolution="true_error", confirmed=True, neutral=False)

    def shard(kind, row, **counts):
        """Write one raw row, a done marker and matching accounting payload."""
        file = path / kind / "b.jsonl.gz"
        common.write_jsonl(file, [row])
        marker = dict(rows=1, batch_id="b", pool_version=1, sha256=common.sha256_file(file), started=10, ended=11, **counts)
        common.write_json(path / kind / "b.done", marker)
        return marker

    event("batch_issued", "b", dict(batch_id="b", pool_version=1), published)
    executed = event("batch_executed", "b", shard("executions", run, decisions=dict(alarm=1)), published)
    event("release_consumed", "v1", dict(version=1, batch_id="b", execution_id="x", revisions=["rev"]), executed, published)
    execution = event("execution", "x", run, executed, published)
    result = event("review", "r", review, execution)
    event("case_solved", "c", dict(case_id="c", bug_id="bug", revision="rev"), result)
    summary = shard("reviews", review, outcomes=dict(Hit=1), resolutions=dict(true_error=1))
    event("batch_reviewed", "b", dict(summary, reviews=1), executed)
    slow = dict(started=9, ended=12, base_version=1)
    event("slow_committed", "0", slow)
    common.write_json(path / "rounds/r0_result.json", dict(slow, cards=[dict(gap_id="g")]))
    case = dict(input_id="i", bug_id="bug", solved_by="rev", status="solved", source="fast_audit")
    with closing(sqlite3.connect(path / "state.sqlite")) as db:
        db.executescript("""
            CREATE TABLE events(seq, event_id, type, key, payload, parent_ids, round, at);
            CREATE TABLE meta(key, value);
            INSERT INTO meta VALUES ('active_version','1');
            CREATE TABLE ledger(metric, amount);
            INSERT INTO ledger VALUES ('requests',1),('live_requests',1),('input_tokens',3),('output_tokens',5);
        """)
        db.executemany("INSERT INTO events VALUES (?,?,?,?,?,?,?,?)", events)
        for name, key, body in (("cases", "c", case), ("proposals", "p", prop), ("requests", "q", response)):
            db.execute(f"CREATE TABLE {name}(id,status,round,body)")
            db.execute(f"INSERT INTO {name} VALUES (?,?,0,?)", (key, body["status"], json.dumps(body)))
        db.commit()
    return path


def checks(arm):
    """Index checks by their stable public names."""
    return {row["name"]: row for row in common.read_json(arm.parents[1] / "verify.json")["checks"]}


def change(path, **fields):
    """Alter selected fields of a single JSON record."""
    common.write_json(path, dict(common.read_json(path), **fields))


def sql(arm, command):
    """Mutate the temporary log before opening it in the verifier."""
    with closing(sqlite3.connect(arm / "state.sqlite")) as db:
        db.execute(command)
        db.commit()


def test_pilot_default(arm):
    """All default pilot checks should have positive evidence."""
    assert verify.main("sample", None) == 0
    report = checks(arm)
    assert report["live_relation_full_chain"]["status"] == "pass"
    assert report["accounts.B5.reviews"]["evidence"]["strict_bugs"] == ["bug"]
    assert report["async.B5.overlap"]["status"] == "pass"


def test_shard_byte(arm):
    """Change only the gzip timestamp, leaving the decompressed JSON intact."""
    file = arm / "executions/b.jsonl.gz"
    data = bytearray(file.read_bytes())
    data[4] ^= 1
    file.write_bytes(data)
    assert verify.main("sample", ["accounts"]) == 1
    assert checks(arm)["accounts.B5.shards"]["status"] == "fail"


def test_missing_review(arm):
    """Missing audit data must prevent success."""
    (arm / "reviews/b.jsonl.gz").unlink()
    assert verify.main("sample", ["accounts"]) == 1
    assert checks(arm)["accounts.B5.reviews"]["status"] == "insufficient_evidence"


def test_broken_parent(arm):
    """The target parent id is absent."""
    sql(arm, """UPDATE events SET parent_ids='["missing"]' WHERE type='started'""")
    assert verify.main("sample", ["accounts"]) == 1
    assert checks(arm)["accounts.B5.parents"]["status"] == "fail"


def test_recording(arm):
    """A live provider label cannot hide a recording."""
    change(arm / "responses/q.json", model="recorded", recording="fixture")
    assert verify.main("sample", ["live"]) == 1
    assert checks(arm)["live.B5.provenance"]["status"] == "fail"


def test_limit(arm):
    """The manifest cap applies independently of arm-local configuration."""
    path = arm.parents[1] / "manifest.json"
    cfg = common.read_json(path)["config"]
    cfg["provider"]["max_requests"] = 0
    change(path, config=cfg)
    assert verify.main("sample", ["live"]) == 1
    assert checks(arm)["live.B5.limits"]["status"] == "fail"


@pytest.mark.parametrize("state,expected", [("finished", "insufficient_evidence"), ("blocked_provider", "blocked")])
def test_no_live(arm, state, expected):
    """Distinguish provider failure from an empty response set."""
    change(arm.parents[1] / "status.json", arms=dict(B5=state))
    (arm / "responses/q.json").unlink()
    assert verify.main("sample", ["live"]) == 1
    assert checks(arm)["live.B5.received"]["status"] == expected


def test_unknown(arm):
    """Reject unknown requirements before opening any records."""
    assert verify.main("sample", ["unknown"]) == 2


def test_forged_outcome(arm):
    """Recompute from hashes even if the saved Hit and review event agree."""
    path = arm / "reviews/b.jsonl.gz"
    row, = common.read_jsonl(path)
    common.write_jsonl(path, [dict(row, reference_hashes=["a", "b"])])
    assert verify.main("sample", ["accounts"]) == 1
    differences = checks(arm)["accounts.B5.reviews"]["differences"]
    assert any(d["expected"] == "ref_alarm" and d["actual"] == "Hit" for d in differences)


def test_informational(arm):
    """A consumed non-model promotion can pass without a live chain."""
    sql(arm, """UPDATE events SET payload=replace(payload,'"llm"','"compose"') WHERE type='proposal'""")
    assert verify.main("sample", ["consumption"]) == 0
    item = checks(arm)["live_relation_full_chain"]
    assert item["informational"] and item["status"] == "insufficient_evidence"


def test_missing_overlap(arm):
    """Only fully contained batches establish overlap."""
    sql(arm, """UPDATE events SET payload=replace(payload,'"ended": 12','"ended": 10') WHERE type='slow_committed'""")
    change(arm / "rounds/r0_result.json", ended=10)
    assert verify.main("sample", ["async"]) == 1
    assert checks(arm)["async.B5.overlap"]["status"] == "insufficient_evidence"


def test_missing_field(arm):
    """Missing counts identify the absent field without aborting other checks."""
    marker = arm / "executions/b.done"
    data = common.read_json(marker)
    del data["decisions"]
    common.write_json(marker, data)
    assert verify.main("sample", ["accounts"]) == 1
    report = checks(arm)
    assert report["accounts.B5.shards"]["status"] == "insufficient_evidence"
    assert "decisions" in report["accounts.B5.shards"]["message"]
    assert report["accounts.B5.reviews"]["status"] == "pass"


def test_withdrawn_revision(arm):
    """A withdrawn member cannot appear in a later execution shard."""
    sql(arm, """UPDATE events SET payload=replace(payload,'"base"','"rev"') WHERE type='release' AND key='v1'""")
    assert verify.main("sample", ["async"]) == 1
    assert checks(arm)["async.B5.withdrawals"]["status"] == "fail"


def test_consumption_witness(arm):
    """The claimed execution must belong to the first consuming batch."""
    sql(arm, """UPDATE events SET payload=replace(payload,'"x"','"other"') WHERE type='release_consumed'""")
    assert verify.main("sample", ["consumption"]) == 1
    assert checks(arm)["consumption.B5.releases"]["status"] == "fail"


def test_no_promotion(arm):
    """Initial publication alone needs no consumption evidence."""
    sql(arm, "DELETE FROM events WHERE type='release_consumed' OR (type='release' AND key='v1')")
    report = verify.Report()
    verify.consumption({"B5": verify.Arm(arm)}, report)
    assert report[0]["status"] == "pass" and report[0]["message"] == "没有晋升"
    assert report[1]["informational"] and report[1]["status"] == "insufficient_evidence"


@pytest.mark.parametrize("runs, want", [
    (None, "insufficient_evidence"), ("one", "fail"), ("equal", "fail"), ("recheck", "pass"), ("recheck neutral", "fail")])
def test_repeats(arm, runs, want):
    """A stored `confirmed` flag is not enough: the two raw repeats must show the hit again."""
    path = arm / "reviews/b.jsonl.gz"
    row = common.read_jsonl(path)[0]
    good = row["repeat_results"]
    same = dict(good[0], target=good[0]["reference"])
    row["repeat_results"] = {"one": good[:1], "equal": [good[0], same]}.get(runs)
    common.write_jsonl(path, [row])
    change(arm / "reviews/b.done", sha256=common.sha256_file(path))
    if runs and runs.startswith("recheck"):
        common.write_json(arm.parents[1] / "recheck.json", dict(rows=[dict(arm=arm.name, review_id="r", repeat_results=good, neutral=runs.endswith("neutral"))]))
    verify.main("sample", ["accounts"])
    assert checks(arm)["accounts.B5.repeats"]["status"] == want
