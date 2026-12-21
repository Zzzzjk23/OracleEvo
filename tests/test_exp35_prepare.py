"""Synthetic cohort and isolation checks. No archived tables or SQLite builds."""
import json

import pandas as pd
import pytest

from phase3.exp35 import prepare


def test_eligibility_and_old_pool():
    stable = pd.DataFrame({"mutant_id": ["a", "b", "c"], "function": ["F", "G", "H"],
                           "fn_fold": [0, 1, 2]})
    inputs = pd.DataFrame({"mutant_id": ["a", "a", "b"], "db_id": ["d", "d", "e"],
                           "q_idx": [0, 1, 0], "six_defined": [True, False, False]})
    cards = dict(candidates=[dict(key="x", hardcoded_own=True), dict(key="y", hardcoded_own=False)],
                 caught=[["x", "a"], ["y", "b"]])
    zero = prepare.old_zero(cards, stable.mutant_id)
    assert zero == {"a", "c"}
    rows = prepare.eligibility_rows(stable, inputs, {"b"}, zero, {("bug", "fix")}, {"bug": 8})
    assert [x["status"] for x in rows] == ["D25", "G122", "R_baseline_hit", "no_R_db"]
    assert rows[0]["cluster_id"] == "fix" and rows[0]["fold"] == ""
    assert rows[1]["n_inputs"] == 2 and rows[1]["n_jobs"] == rows[1]["n_inputs_six_defined"] == 1
    assert rows[1]["old_zero56"] and rows[3]["n_inputs"] == 0


def test_folds_and_card_isolation():
    cols = ["mutant_id", "function", "fn_fold", "db_id", "q_idx"]
    train = pd.DataFrame([("a", "A", 1, "db", 1), ("b", "B", 0, "db", 2)], columns=cols)
    test = pd.DataFrame([("other", "B", 0, "db", 3)], columns=cols)
    card = dict(key=["a", "db", 1], fn="A")
    batch = dict(fold=0, cards=[card])
    fold, = prepare.fold_rows(train, test, [batch], set())
    assert fold["n_train_inputs"] == fold["n_eval_inputs"] == 1
    assert json.loads(fold["train_functions"]) == ["A"]
    with pytest.raises(ValueError, match="D25 repair"):
        prepare.fold_rows(train, test, [batch], {"db"})
    with pytest.raises(ValueError, match="overlap"):
        prepare.fold_rows(train, test.assign(function="A"), [batch], set())
    card.update(key=["b", "db", 2], fn="B")
    with pytest.raises(ValueError, match="training fold"):
        prepare.fold_rows(train, test, [batch], set())


def test_same_repair_different_database(tmp_path, monkeypatch):
    c = prepare.c
    v = tmp_path / "v"
    monkeypatch.setattr(c, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(c, "PHASE3_RESULTS", v)
    monkeypatch.setattr(prepare, "CARDS", tmp_path / "cards.json")
    c.atomic_write_json(prepare.CARDS, {"candidates": []})
    c.atomic_write_json(v / "manifest.json", {"assignments": {"panel": {}}})
    c.atomic_write_json(v / "shards_index.json", {"sqlite-0099": {}})
    c.atomic_write_text(v / "31_real.csv", "record,target_id,fix_commit\n" +
                        "".join(f"target,sqlite-{i:04d},{i:040x}\n" for i in range(25)))
    c.atomic_write_text(tmp_path / "corpus/bugs/sqlite-0099/bug.yaml", f"git_fixed: {5:040x}\n")
    _, blocked, _, _ = prepare.provenance()
    with pytest.raises(ValueError, match="D25 repair"):
        prepare.check_cards({"cards": [dict(fn="A", key=["m", "sqlite-0099", 0])]}, ["A"], [], blocked)


def test_catalog_and_bom_plan(tmp_path, monkeypatch):
    args = ["--results-dir", str(tmp_path / "R"), "--build-dir", str(tmp_path / "B")]
    with pytest.raises(ValueError, match="missing catalog"):
        prepare.main(args)
    catalog = tmp_path / "fake_known_pairs.jsonl"
    prepare.c.write_jsonl(catalog, [{"source_key": "x"}, {"source_key": "y"}])
    plan = tmp_path / "plan.json"
    digest = prepare.c.digest([])
    monkeypatch.setitem(prepare.c.FROZEN, "plan_digest", digest)
    plan.write_text(json.dumps({"plan_digest": digest, "private_training_plan": []}), encoding="utf-8-sig")
    parsed = prepare.parser("test").parse_args(args + ["--catalog", str(catalog), "--plan", str(plan)])
    assert prepare.paths(parsed)[2:] == (plan, catalog)
    assert prepare.checked_plan(plan)["private_training_plan"] == []
    plan.write_text(json.dumps({"plan_digest": digest, "private_training_plan": [{}]}))
    with pytest.raises(ValueError, match="drift"):
        prepare.checked_plan(plan)


def test_query_join_and_types(tmp_path, monkeypatch):
    c = prepare.c
    monkeypatch.setattr(c, "PHASE3_BUILD", tmp_path)
    monkeypatch.setattr(c, "PHASE3_RESULTS", tmp_path)
    path = tmp_path / "shards/db/queries.parquet"
    path.parent.mkdir(parents=True)
    qid = prepare.p3.q_id("db", "a", "b", None)
    queries = pd.DataFrame([dict(db_id="db", q_idx=3, q_id=qid, cols="a", from_="b", p=None, source="s")])
    keys = pd.DataFrame([dict(mutant_id=m, function="F", fn_fold=1, db_id="db", q_idx=3,
                              complete=5, six_defined=False) for m in ("z", "a")])
    out = tmp_path / "inputs.parquet"
    for valid in (True, False):
        queries.assign(q_id=qid if valid else "bad").to_parquet(path)
        c.atomic_write_json(tmp_path / "shards_index.json", {"db": {"sha256": {path.name: c.sha256_file(path)}}})
        if valid:
            prepare.write_inputs(out, keys)
            data = pd.read_parquet(out)
            assert list(data.mutant_id) == ["a", "z"]
            assert data.q_idx.dtype == "int32" and data.n_base_defined.dtype == "int8"
            assert data.six_defined.dtype == "bool"
        else:
            with pytest.raises(ValueError, match="q_id"):
                prepare.write_inputs(out, keys)
