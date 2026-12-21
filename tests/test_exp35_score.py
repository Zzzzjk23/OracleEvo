"""Pure scoring checks and offline shard/aggregation integration tests."""
import ast
import sys
import types
from collections import Counter
from statistics import mean

import pandas as pd
import pytest

from phase3 import common as archive
from phase3.exp35 import common as c
from phase3.exp35 import score


@pytest.mark.parametrize("expected,sides", [
    ("missing_slot", ["missing_slot"] * 4), ("invalid_sql", ["invalid_sql"] * 4),
    ("ref_unknown", [0, "sql_error", 1, 2]), ("ref_alarm", [0, 1, 2, "crash"]),
    ("target_unknown", [0, 0, "budget", 1]), ("F1", [0, 0, 0, 0]),
    ("F2", [0, 0, 1, 1]), ("Hit", [0, 0, 1, 2]),
])
def test_outcome(expected, sides):
    assert score.outcome(*[(v, None) if isinstance(v, str) else ("ok", (v,)) for v in sides]) == expected


def slot(cid, number=1, kind="new"):
    return dict(slot=number, exact_id=cid, eligible=bool(cid), eligible_half=cid == "a",
                novelty=kind, novelty_exact="reuse" if kind == "reuse" else "new")


def test_revoke_independent_duplicate_and_novelty():
    def aggregate(a, b, kind="reuse"):
        rows = {"a": {("d", 0): "Hit", ("d", 1): a}, "b": {("d", 0): b, ("d", 1): "F1"}}
        stats = {k: score.covers(v, lambda *_: True, lambda: False) for k, v in rows.items()}
        return score.aggregate_portfolio([slot("a"), slot("b", 2, kind)], rows, stats, n_inputs=2)
    assert not aggregate("ref_alarm", "F1")["any_strict"]
    other = aggregate("ref_alarm", "Hit")
    assert other["any_strict"] == other["reuse_only"] == other["n_ref_alarm"] == 1
    assert other["new_only"] == 0
    both = aggregate("Hit", "Hit")
    assert both["any_strict"] == both["new_only"] == both["reuse_only"] == 1
    assert both["new_increment"] == both["new_increment_exact"] == 0
    unknown = aggregate("Hit", "Hit", "unknown")
    assert unknown["new_increment"] == 0 and unknown["new_increment_exact"] == 1
    assert mean(aggregate("ref_alarm", x)["any_strict"] for x in ["Hit", "F1", "F1"]) == 1 / 3


def test_confirm_sorted_distinct_first_five():
    seen = []
    rows = [dict(db_id=db, q_idx=q, outcome="Hit") for db, q in
            [("z", 0), ("a", 4), ("a", 1), ("a", 1), ("a", 2), ("b", 0), ("a", 3)]]
    def confirm(db, q):
        seen.append((db, q))
        return q == 1
    stats = score.covers(rows, confirm, lambda: False)
    assert seen == [("a", 1), ("a", 2), ("a", 3), ("a", 4), ("b", 0)]
    assert stats["n_confirm_tried"] == 5 and stats["unstable_seen"] and stats["covers"]
    assert not score.covers(rows, lambda *_: True, lambda: True)["covers"]
    assert not score.covers(rows, lambda db, q: db == "z", lambda: False)["covers"]


def test_budget():
    prefix = score.budget_prefix([4, 3, 2], [None, "a", "b"], lambda cid, q: (cid, q) != ("a", 4), 9)
    assert prefix == {("b", 4), ("a", 3)}
    keys = [("d", 0), ("d", 1)]
    ids = list("abcde")
    ordered = sorted(keys, key=lambda k: c.digest(c.SEED, 0, 0, "t", *k))
    events = {cid: dict.fromkeys(keys, "F1") for cid in ids}
    events["a"].update(zip(ordered, ("Hit", "ref_alarm")))
    events["b"][ordered[1]] = "Hit"
    p = dict(fold=0, rep=0, arm="M0", slots=[slot(cid, i) for i, cid in enumerate(ids, 1)])
    views = score._views("G122", "t", events, keys, set(), {(0, 0): set()}, [p])
    rows = next(v[3] for v in views if v[0] == "budget")
    assert score.covers(rows["a"], lambda *_: True, lambda: False)["covers"]
    assert not score.covers(rows["b"], lambda *_: True, lambda: False)["covers"]


class Fake:
    def __init__(self):
        self.calls = Counter()

    def instantiate(self, template, slots):
        return template

    def ref(self, db, texts):
        self.calls["ref"] += 1
        assert texts == score._by_digest(set(texts))
        return {t: ("ok", (0,)) for t in texts}

    def mut(self, mutant, db, texts):
        self.calls["mut"] += 1
        assert texts == score._by_digest(set(texts))
        return {t: ("ok", (int(t.startswith("rhs")),)) for t in texts}

    def confirm(self, target, db, pair):
        self.calls["confirm"] += 1
        return True

    def hardcoded(self, template, target):
        self.calls["hardcoded"] += 1
        return False


@pytest.fixture
def small(tmp_path, monkeypatch):
    r, b = tmp_path / "R", tmp_path / "B"
    portfolios, plans, validation, inputs, targets = [], [], [], [], []
    for f in range(2):
        target = f"m{f}"
        targets.append(dict(cohort="G122", target_id=target, cluster_id=target, fold=f,
                            status="G122", n_inputs=2))
        for db in ["d0", "d1"]:
            inputs.append(dict(mutant_id=target, db_id=db, fold=f, function=target, q_idx=0,
                               q_id=archive.q_id(db, "x", "t", None), cols="x", from_="t", p=None,
                               n_base_defined=6 * f, six_defined=bool(f)))
        for rep in range(3):
            plans.append(dict(fold=f, rep=rep, cards=[{"key": ["m", f"d{j}", 0]} for j in range(rep)]))
            for arm in c.ARMS:
                rid = c.request_id(f, rep, arm)
                slots = [slot("ab"[f])] + [slot(None, i) for i in range(2, 6)]
                portfolios.append(dict(request_id=rid, arm=arm, fold=f, rep=rep, slots=slots))
                validation.append(dict(request_id=rid, arm=arm, cases_run=3))
    targets.append(dict(cohort="D25", target_id="dev", cluster_id="fix", status="D25", n_inputs=1))
    c.write_jsonl(r / "portfolios.jsonl", portfolios)
    c.write_jsonl(r / "candidates.jsonl", [dict(exact_id=i, lhs="lhs", rhs="rhs" + i) for i in "ab"])
    c.write_jsonl(r / "requests.jsonl", [dict(arm=p["arm"], input_tokens=2, output_tokens=1, latency_ms=10)
                                         for p in portfolios])
    score._write(r / "validation.parquet", pd.DataFrame(validation), ["request_id"])
    pd.DataFrame(targets).fillna({"fold": -1}).astype({"fold": int}).to_csv(r / "eligibility.csv", index=False)
    c.atomic_write_json(b / "private/plan.json", dict(private_training_plan=plans))
    score._write(b / "private/g122_inputs.parquet", pd.DataFrame(inputs), score.KEY)
    bin_dir = tmp_path / "bins"
    bin_dir.mkdir()
    (bin_dir / "base_sqlite3").write_bytes(b"base-v1")
    for mid in ("m0", "m1"):
        (bin_dir / mid).write_bytes(b"bin-" + mid.encode())
    c.atomic_write_json(bin_dir / "setups.json", {"d0": ["create d0"], "d1": ["create d1"]})
    c.atomic_write_json(bin_dir / "mutants.json", {"m0": "m0", "m1": "m1"})

    def targets():
        data = c.read_json(bin_dir / "setups.json")
        return {db: {"setup": sql} for db, sql in data.items()}

    def records():
        names = c.read_json(bin_dir / "mutants.json")
        return [{"id": mid, "binary": str(bin_dir / name)} for mid, name in sorted(names.items())]

    monkeypatch.setattr("phase2.divergence._targets", targets)
    monkeypatch.setattr("phase2.divergence.load_mutant_records", records)
    monkeypatch.setattr("phase2.mutant_probe.WORK", bin_dir)
    monkeypatch.setattr(score, "_d25_pool", lambda *args: [{"cols": "x", "from": "t"}])
    monkeypatch.setattr(score, "_d25_binding", lambda executor, target_id, pool: {
        "spec": c.digest(["d25", target_id]), "buggy_sha256": "buggy-" + target_id,
        "fixed_sha256": "fixed-" + target_id, "slots": c.digest(pool)})
    return r, b, ["--results-dir", str(r), "--build-dir", str(b), "--skip-freeze-check", "--cohort"]


def test_pipeline_and_resume(small):
    r, b, argv = small
    engine = Fake()
    args = [*argv, "G122"]
    assert score.main(args, executor=engine) == 0
    assert engine.calls == Counter(ref=2, mut=4, confirm=4, hardcoded=2)
    frame = score._read(r / "target_scores.parquet")
    assert len(frame) == 2 * 8 * 3 * 2 * 4
    assert not frame.duplicated(score.TARGET_KEY).any()
    main = frame[frame.eligibility == "main"]
    empty = main[(main.variant == "six_def") & (main.fold == 0)]
    assert len(empty) == 24 and not empty.any_strict.any() and not empty.n_inputs.any()
    excl = main[main.variant == "excl_card_db"]
    assert (excl.n_inputs == 2 - excl.rep).all()
    assert (excl.any_strict == (excl.rep != 2)).all()
    assert not frame[(frame.eligibility == "half") & (frame.fold == 1)].any_strict.any()
    assert len(score._read(r / "budget_target.parquet")) == 96
    assert len(score._read(r / "candidate_target.parquet")) == 10
    costs = pd.read_csv(r / "costs.csv")
    assert (costs.ref_texts == 6).all() and (costs.mut_texts == 8).all()
    assert (costs.attributed_ref_texts == 6).all() and (costs.attributed_mut_texts == 8).all()
    assert "wall_seconds" not in costs.columns and (costs.wall_seconds_shared >= 0).all()
    assert (costs.input_tokens == 12).all() and (costs.validation_cases == 18).all()
    before = {p: p.read_bytes() for p in r.iterdir()}
    calls = engine.calls.copy()
    score.main([*args, "--resume"], executor=engine)
    assert engine.calls == calls
    assert before == {p: p.read_bytes() for p in r.iterdir()}
    score.main([*argv, "D25"], executor=engine)
    both = score._read(r / "target_scores.parquet")
    assert both.cohort.value_counts().to_dict() == {"G122": len(frame), "D25": 96}
    assert set(both[both.cohort == "D25"].variant) == {"main"}
    score.main([*args, "--stage", "summarize"], executor=engine)
    assert len(score._read(r / "target_scores.parquet")) == len(both)


def test_stage_and_hash(small):
    r, b, argv = small
    engine = Fake()
    args = [*argv, "G122", "--resume"]
    score.main([*args, "--stage", "execute", "--only-db", "d0"], executor=engine)
    with pytest.raises(ValueError, match="missing or stale"):
        score.main([*args, "--stage", "confirm"], executor=engine)
    score.main([*args, "--stage", "execute"], executor=engine)
    assert engine.calls == Counter(ref=2, mut=4)
    path = b / "score/G122/events/fold=0/d0.done"
    c.atomic_write_json(path, dict(input_hash="bad"))
    score.main([*args, "--stage", "execute"], executor=engine)
    assert engine.calls == Counter(ref=3, mut=5)
    with pytest.raises(ValueError, match="missing confirm"):
        score.main([*args, "--stage", "summarize"])
    score.main([*args, "--stage", "confirm"], executor=engine)
    score.main([*args, "--stage", "summarize"], executor=engine)
    assert engine.calls["confirm"] == 4


def test_parallel(small):
    r, b, argv = small
    score.main([*argv, "G122", "--jobs", "2"], executor=Fake())
    assert len(list((b / "score/G122/events").glob("*/*.done"))) == 4
    assert len(score._read(r / "target_scores.parquet")) == 384


def test_freeze_guards(tmp_path):
    with pytest.raises(SystemExit):
        score.main(["--cohort", "D25", "--skip-freeze-check"])
    with pytest.raises(SystemExit):
        score.main(["--compat-baselines", "--only-db", "d"])
    with pytest.raises(ValueError, match="missing"):
        score._verify_freeze(tmp_path, tmp_path)
    c.atomic_write_json(tmp_path / "freeze2.json", dict(files={"x": "wrong"}))
    c.atomic_write_text(tmp_path / "x", "changed")
    with pytest.raises(ValueError, match="hash mismatch"):
        score._verify_freeze(tmp_path, tmp_path)


def test_empty_candidates_keep_all_targets(small):
    r, _, argv = small
    portfolios = c.read_jsonl(r / "portfolios.jsonl")
    for p in portfolios:
        p["slots"][0] = slot(None)
    c.write_jsonl(r / "portfolios.jsonl", portfolios)
    c.write_jsonl(r / "candidates.jsonl", [])
    score.main([*argv, "G122"], executor=Fake())
    scores = score._read(r / "target_scores.parquet")
    assert len(scores) == 384
    assert not scores.any_strict.any() and not scores.cost_units.any()
    assert score._read(r / "candidate_target.parquet").empty


def test_subset_confirmation_is_independent():
    keys = [("d", i) for i in range(7)]
    events = {"a": {k: "Hit" for k in keys}}
    events["a"][keys[0]] = "ref_alarm"
    p = dict(fold=0, rep=0, arm="M0", slots=[slot("a")])
    views = score._views("G122", "m", events, keys, {keys[-1]}, {(0, 0): set()}, [p])
    output = ([], [], [])
    caches = ({("G122", "a", "m", "d", 6): True}, {("G122", "a", "m"): False})
    score._evaluate("G122", "m", "f", views, caches, output)
    main = {row["variant"]: row["any_strict"] for row in output[1] if row["eligibility"] == "main"}
    assert main == dict(main=0, excl_card_db=0, six_def=1, budget=0)


def _resume_refuses(argv, engine, calls):
    with pytest.raises(ValueError, match="fingerprint mismatch"):
        score.main([*argv, "--resume"], executor=engine)
    assert engine.calls == calls


def test_resume_rejects_setup_binary_and_candidate_changes(small, tmp_path):
    r, b, argv = small
    engine = Fake()
    args = [*argv, "G122"]
    score.main(args, executor=engine)
    calls = engine.calls.copy()
    done = next((b / "score/G122/events").glob("*/*.done"))
    done_bytes = done.read_bytes()
    fingerprint = c.read_json(b / "score/fingerprint.json")["G122"]
    assert c.read_json(done)["input_hash"] == fingerprint["sha256"]
    bin_dir = tmp_path / "bins"
    setups = bin_dir / "setups.json"
    saved_setup = setups.read_bytes()
    c.atomic_write_json(setups, {"d0": ["create d0 changed"], "d1": ["create d1"]})
    assert score._g122_facts(["d0", "d1"], ["m0", "m1"])[0]["d0"] != fingerprint["setups"]["d0"]
    _resume_refuses(args, engine, calls)
    assert done.read_bytes() == done_bytes
    setups.write_bytes(saved_setup)

    mutants = bin_dir / "mutants.json"
    (bin_dir / "m0-v2").write_bytes(b"bin-m0-changed")
    c.atomic_write_json(mutants, {"m0": "m0-v2", "m1": "m1"})
    assert score._g122_facts(["d0", "d1"], ["m0", "m1"])[1]["m0"] != fingerprint["binaries"]["m0"]
    _resume_refuses(args, engine, calls)
    c.atomic_write_json(mutants, {"m0": "m0", "m1": "m1"})

    rows = c.read_jsonl(r / "candidates.jsonl")
    rows[0]["lhs"] += " "
    c.write_jsonl(r / "candidates.jsonl", rows)
    assert c.sha256_file(r / "candidates.jsonl") != fingerprint["candidates_sha256"]
    _resume_refuses(args, engine, calls)
    assert c.read_json(b / "score/fingerprint.json")["G122"] == fingerprint


def test_binary_sha256_is_cached_per_process(tmp_path, monkeypatch):
    path = tmp_path / "sqlite"
    path.write_bytes(b"one")
    other = tmp_path / "other"
    other.write_bytes(b"two")
    score._binary_sha256.cache_clear()
    calls = []
    real = c.sha256_file

    def counting(target):
        calls.append(str(target))
        return real(target)

    monkeypatch.setattr(c, "sha256_file", counting)
    try:
        assert score._binary_sha256(str(path)) == score._binary_sha256(str(path))
        assert calls == [str(path)]
        assert score._binary_sha256(str(other)) != score._binary_sha256(str(path))
    finally:
        score._binary_sha256.cache_clear()


def test_d25_binding_covers_spec_binaries_and_slots(tmp_path):
    buggy, fixed = tmp_path / "buggy", tmp_path / "fixed"
    buggy.write_bytes(b"buggy")
    fixed.write_bytes(b"fixed")

    class Runtime:
        targets = {"t": {"setup": ["create"], "query": "select 1", "git_buggy": "aaa",
                         "git_fixed": "bbb", "flags": ["-DSQLITE"]}}

        def binaries_for(self, target):
            return str(buggy), str(fixed)

    pool = [{"cols": "a", "from": "t"}]
    score._binary_sha256.cache_clear()
    try:
        bound = score._d25_binding(Runtime(), "t", pool)
        Runtime.targets = {"t": {"setup": ["create 2"], "query": "select 1", "git_buggy": "aaa",
                                  "git_fixed": "bbb", "flags": ["-DSQLITE"]}}
        changed = score._d25_binding(Runtime(), "t", pool)
        assert bound["spec"] != changed["spec"]
        assert bound["slots"] == c.digest(pool) == changed["slots"]
        assert bound["buggy_sha256"] == c.sha256_file(buggy)
        buggy.write_bytes(b"buggy-2")
        score._binary_sha256.cache_clear()
        assert score._d25_binding(Runtime(), "t", pool)["buggy_sha256"] != bound["buggy_sha256"]
    finally:
        score._binary_sha256.cache_clear()


def test_cache_pair_sha256_mismatch_raises(small):
    r, b, argv = small
    engine = Fake()
    args = [*argv, "G122"]
    score.main(args, executor=engine)
    path = b / "score/confirm_cache.jsonl"
    rows = c.read_jsonl(path)
    assert rows and all(row["pair_sha256"] for row in rows)
    rows[0]["pair_sha256"] = "0" * 64
    c.write_jsonl(path, rows)
    with pytest.raises(ValueError, match="pair_sha256"):
        score.main([*args, "--resume"], executor=engine)


def test_neutral_queries_match_falsifier_source():
    tree = ast.parse((c.REPO_ROOT / "phase2/falsifier.py").read_text(encoding="utf-8"))
    found = [ast.literal_eval(node.value) for node in tree.body
             if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "NEUTRAL_QUERIES" for t in node.targets)]
    assert found == [list(score.NEUTRAL_QUERIES)]


def test_covers_counts_invalid_sql_missing_slot_and_ref_unknown():
    def run(events):
        return score.covers(events, lambda *_: False, lambda: False)

    once = run({("d", 0): "invalid_sql", ("d", 1): "F1"})
    twice = run({("d", 0): "invalid_sql", ("d", 1): "invalid_sql"})
    assert once["n_invalid_sql"] == 1 and twice["n_invalid_sql"] == 2
    assert once["n_instantiable"] != twice["n_instantiable"]
    mixed = run({("d", 0): "missing_slot", ("d", 1): "ref_unknown", ("d", 2): "invalid_sql"})
    assert (mixed["n_missing_slot"], mixed["n_ref_unknown"], mixed["n_invalid_sql"]) == (1, 1, 1)
    portfolio = score.aggregate_portfolio(
        [slot("a")], {"a": {("d", 0): "invalid_sql"}}, {"a": twice}, n_inputs=1)
    assert "n_invalid_sql" not in portfolio and "n_missing_slot" not in portfolio


def _matching_freeze(tmp_path, monkeypatch):
    r, b = tmp_path / "R", tmp_path / "B"
    private = b / "private"
    private.mkdir(parents=True)
    r.mkdir()
    c.atomic_write_text(r / "config.json", "{}\n")
    c.atomic_write_text(r / "eligibility.csv", "cohort\n")
    c.atomic_write_text(r / "folds.csv", "fold\n")
    c.atomic_write_text(private / "g122_inputs.parquet", "inputs")
    c.atomic_write_text(private / "d25_targets.json", "{}\n")
    c.atomic_write_text(private / "plan.json", "{\"plan\":1}\n")
    prepared = {path.name: c.sha256_file(path) for path in (
        r / "folds.csv", r / "eligibility.csv", private / "g122_inputs.parquet", private / "d25_targets.json")}
    c.atomic_write_json(r / "manifest.json", {"prepared": prepared})
    c.atomic_write_json(r / "freeze0.json", {
        "config_sha256": c.sha256_file(r / "config.json"),
        "manifest_sha256": c.sha256_file(r / "manifest.json"),
        "eligibility_sha256": c.sha256_file(r / "eligibility.csv"),
        "folds_sha256": c.sha256_file(r / "folds.csv"),
        "plan_json_sha256": c.sha256_file(private / "plan.json"),
    })
    c.atomic_write_text(r / "marker.txt", "ok")
    lock2 = {"files": {"marker.txt": c.sha256_file(r / "marker.txt")}}
    c.atomic_write_json(r / "freeze2.json", lock2)
    # validate.py imports sqlglot, which the host interpreter does not have.
    import phase3.exp35 as exp35
    fake = types.ModuleType("phase3.exp35.validate")
    fake.freeze2_hashes = lambda *_a, **_k: lock2
    monkeypatch.setitem(sys.modules, "phase3.exp35.validate", fake)
    monkeypatch.setattr(exp35, "validate", fake, raising=False)
    return r, b


def test_verify_freeze_accepts_matching_lock(tmp_path, monkeypatch):
    r, b = _matching_freeze(tmp_path, monkeypatch)
    assert score._verify_freeze(r, b) is None


@pytest.mark.parametrize("kind", ["config", "manifest", "eligibility", "folds", "plan", "g122_inputs", "d25_targets"])
def test_verify_freeze_rejects_prepared_hash_mismatch(tmp_path, monkeypatch, kind):
    r, b = _matching_freeze(tmp_path, monkeypatch)
    private = b / "private"
    if kind == "config":
        c.atomic_write_text(r / "config.json", "{\"changed\":1}\n")
    elif kind == "manifest":
        manifest = c.read_json(r / "manifest.json")
        manifest["extra"] = 1
        c.atomic_write_json(r / "manifest.json", manifest)
    elif kind == "eligibility":
        c.atomic_write_text(r / "eligibility.csv", "changed\n")
    elif kind == "folds":
        c.atomic_write_text(r / "folds.csv", "changed\n")
    elif kind == "plan":
        c.atomic_write_text(private / "plan.json", "{\"plan\":2}\n")
    elif kind == "g122_inputs":
        c.atomic_write_text(private / "g122_inputs.parquet", "changed")
    else:
        c.atomic_write_text(private / "d25_targets.json", "{\"changed\":1}\n")
    with pytest.raises(ValueError, match="mismatch"):
        score._verify_freeze(r, b)

