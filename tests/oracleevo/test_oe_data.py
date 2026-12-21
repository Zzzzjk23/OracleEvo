"""T02, import mode, splits, generated inputs, freezing and the refusal of data that is not independent."""
import copy

import pytest

from oracleevo import common as c
from oracleevo import config, evaluate, prepare, runs, specs
from oracleevo.adapters import archive
from oracleevo.controller import Arm
from oracleevo.fast import workload
from oracleevo.harness import scenario

pytestmark = pytest.mark.skipif(not archive.BASE_BUILD.exists(), reason="archived builds are not on this machine")
FX = scenario.load()


def settings(kind, **over):
    return config.check(config.merge(config.merge(config.merge(config.DEFAULTS, {"mode": "replay"}), scenario.SETTINGS[kind]), over))


# ---------------------------------------------------------------- T02
def test_t02_the_old_regression_gives_the_archived_counts(tmp_path):
    want = FX["B"]["expect"]
    a = Arm(tmp_path / "B", settings("B", provider=dict(kind="none")), "B", "test", scenario.sample_b(FX))
    a.run()
    order = [i["input_id"] for i in c.read_json(a.dir / "batches" / "b00-archive-000.json")["items"]]
    got = {r["input_id"]: r["outcome"] for r in c.read_jsonl(a.dir / "reviews" / "b00-archive-000.jsonl.gz")}
    codes = [got[i] for i in order]
    assert [i for i, x in enumerate(codes) if x == "Hit"] == want["hit_q_idx"]
    for name in ("ref_unknown", "ref_alarm", "target_unknown", "F1", "F2"):
        assert codes.count(name) == want["panel"]["n_" + name], name
    assert len({x["bug_id"] for x in a.st.rows("cases") if x["status"] == "solved"}) == 1


def test_import_mode_exports_stops_and_continues(tmp_path):
    a = Arm(tmp_path / "A", settings("A", provider=dict(kind="import")), "A", "test", scenario.sample_a(FX))
    assert a.run() == "waiting_for_import"
    request = c.read_json(next((a.dir / "requests").glob("*.json")))
    content = scenario.recorded_a(FX)["entries"][0]["content"]
    c.write_json(a.dir / "imports" / f"{request['request_id']}.json", dict(request_id=request["request_id"], prompt_sha256=request["prompt_sha256"], content=content))
    a.st.close()
    again = Arm(tmp_path / "A", settings("A", provider=dict(kind="import")), "A", "test")
    assert again.run() == "finished" and again.version == 1
    assert {q["provider"] for q in again.st.rows("requests")} == {"import"}


# ---------------------------------------------------------------- data
def test_train_and_dev_share_no_function_fix_or_fixed_sample():
    cfg = copy.deepcopy(config.DEFAULTS)
    rows, left = prepare.development_targets(cfg["data"], 1)
    side = {s: {x for t in rows if t["split"] == s for x in (t["bug_id"], t["family"], t["target_id"])} for s in ("train", "dev")}
    assert side["train"] and side["dev"] and not side["train"] & side["dev"]
    assert not {"sqlite-0137", "mech2:sqlite3ExprCollSeq#016", "sqlite3ExprCollSeq"} & (side["train"] | side["dev"])
    assert len(left) == 7


def test_generated_inputs_depend_on_the_seed_only():
    saved = {}

    def save(ref, setup):
        saved[h := archive.setup_hash(setup)] = setup
        return h
    one, two, other = (workload.groups(s, "r0", 60, 10, ["t1", "t2"], {}, 0.0, save) for s in (1, 1, 2))
    assert one == two and one != other and len({i["input_id"] for i in one}) == 60


def test_children_change_one_thing_and_are_not_the_parent():
    setup = ["CREATE TABLE t(a INTEGER, b TEXT);", "INSERT INTO t VALUES (1,'x'),(2,NULL);"]
    slots = {"cols": "a", "from": "t", "p": "a > 1 AND b IS NULL"}
    rows = workload.children(slots, setup)
    assert rows and len({c.canon([x["setup"], x["slots"]]) for x in rows}) == len(rows)
    assert all((x["setup"] == setup) != (x["slots"] == slots) for x in rows)
    assert {x["kind"].split(":")[0] for x in rows[:6]} == {"query", "data"}


# ---------------------------------------------------------------- freeze and evaluate
@pytest.fixture()
def finished_run(tmp_path, monkeypatch):
    monkeypatch.setattr(c, "RUNS", tmp_path / "runs")
    cfg = settings("A", provider=dict(kind="none"))
    root = runs.create("r1", cfg, ["A"], dict(train=[], dev=[]))
    runs.drive(root, "r1", "A", cfg, scenario.sample_a(FX))
    return root


def test_a_used_run_id_is_refused(finished_run):
    with pytest.raises(runs.RunExists):
        runs.create("r1", settings("A", provider=dict(kind="none")), ["A"], {})


def test_frozen_pools_cannot_be_replaced_or_edited(finished_run):
    path = evaluate.freeze("r1")
    with pytest.raises(ValueError, match="exists"):
        evaluate.freeze("r1")
    body = c.read_json(path.parent / "A.json")
    body["pools"]["0"]["members"] = []
    c.write_json(path.parent / "A.json", body)
    with pytest.raises(ValueError, match="changed"):
        evaluate.evaluate(path, "independent", None)


def test_development_data_cannot_pass_as_independent(finished_run, tmp_path):
    path = evaluate.freeze("r1")
    with pytest.raises(evaluate.InsufficientData):
        evaluate.evaluate(path, "independent", None)
    a, target = FX["A"], archive.g122({FX["A"]["target_id"]})[0]
    builds = {k: dict(binary=v["path"], sha256=v["sha256"]) for k, v in a["builds"].items()}
    c.write_json(tmp_path / "d.json", dict(provenance="renamed", targets=[dict(target_id="brand-new", kind="mutant", family="other", setup=archive.setup_of(a["db_id"]),
                                                                              inputs=list(target["inputs"][a["db_id"]].values())[:3], **builds)]))
    with pytest.raises(evaluate.InsufficientData, match="used before"):
        evaluate.evaluate(path, "independent", tmp_path / "d.json")


def test_evaluation_counts_only_what_the_budget_would_have_run(finished_run):
    """The pool has one relation that never hits, so nothing may be credited to it."""
    path = evaluate.freeze("r1")
    with pytest.raises(ValueError, match="training target"):                     # sample A uses one build on both sides
        evaluate.evaluate(path, "dev")
    private = finished_run / "arms/A/private/registry.json"
    c.write_json(private, {h: dict(x, split="dev") for h, x in c.read_json(private).items()})
    before = (finished_run / "arms/A/state.sqlite").read_bytes()
    out = c.read_json(evaluate.evaluate(path, "dev"))
    got = out["arms"]["A"]["final"]
    assert got["strict"] == 0 and got["raw_hits"] == 0 and got["compared"] > 0 and out["targets"] == 1
    assert (finished_run / "arms/A/state.sqlite").read_bytes() == before
    assert specs.handle_of(FX["A"]["target_id"]) in out["kinds"]
