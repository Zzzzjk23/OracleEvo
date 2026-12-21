"""Synthetic history rendering, negative controls, disclosure and freeze checks."""
import copy

import pandas as pd
import pytest

from phase3.exp35 import render


@pytest.fixture
def pack():
    cards, texts, scenes = [], {}, {}
    for i in range(8):
        key = ("mutant", "db", i)
        scenes[key] = "simple"
        texts["ok", i] = ("SELECT 1", f"SELECT {i} /* hidden */")
        texts["fail", i] = (f"SELECT {i}", "SELECT 10")
        cards.append(dict(key=list(key), fn="sourceFunction", hit=["h", "Hit", "SC"[i % 2], "ok", i],
                          miss=["m", "F1" if i < 4 else "F2", "NSCP"[i % 4], "fail", i]))
    batch = dict(cards=cards, fold=1, rep=0, seed=123, hit_display=[2, 0, 1, 4, 5, 6, 7, 3],
                 miss_display=[1, 2, 0, 3, 4, 5, 6, 7], m3s_source=[1, 2, 3, 4, 5, 6, 7, 0],
                 m5s_tiers=dict(hit=list("CS" * 4), miss=list("NCPS" * 2)))
    return batch, texts, scenes


def test_mapping():
    H, L = [2, 0, 1], [1, 2, 0]
    assert render.links(H, L) == [2, 3, 1]
    assert render.links(H, L, [1, 2, 0]) == [3, 1, 2]


def test_normalization():
    sql = """ SELECT\t/* hello */  'don''t --  x', "--", [/*x*/], """ + "\x60--id\x60 -- tail\nFROM {from}"
    assert render.normalize_sql(sql) == """SELECT 'don''t --  x', "--", [/*x*/], """ + "\x60--id\x60 FROM {from}"
    assert render.normalize_sql("A/**/B--\r\n C") == "A B C"


def test_all_arms(pack):
    batch, texts, scenes = pack
    h = {a: render.history_for(batch, a, texts, scenes) for a in render.c.ARMS}
    assert list(h["M0"]) == ["success", "failure", "links", "schema"]
    assert h["M0"]["success"] == h["M0"]["failure"] == [] and h["M0"]["links"] is None
    assert not h["M1"]["failure"] and h["M2"]["links"] is None
    assert render.compact(h["M1"]["success"]).encode() == render.compact(h["M2"]["success"]).encode()
    assert h["M1"]["success"][0] == ["simple", "SELECT 1", "SELECT 2", None, None]
    assert dict(h["M3"], links=h["M3S"]["links"]) == h["M3S"]
    assert all(i != j for i, j in zip(h["M3"]["links"], h["M3S"]["links"]))
    assert h["M5"]["links"] == h["M5S"]["links"] == h["M4"]["links"] == h["M3"]["links"]
    assert render.tier_counts(h["M5"]) == render.tier_counts(h["M5S"])
    assert h["M5"] != h["M5S"]
    for role in render.TABLES:
        for a, b, d in zip(h["M4"][role], h["M5"][role], h["M5S"][role]):
            assert a[:4] == b[:4] == d[:4] and a[4] is None
            assert (b[4] == "N") == (d[4] == "N") == (a[3] == 0)
    assert [x[4] for x in h["M5S"]["failure"]][:3] == ["C", "P", "N"]
    req = render.request_for(batch, "M5", 0, texts, scenes)
    assert req["messages"] == [dict(role="user", content=req["prompt"])]
    assert req["params"]["seed"] == 123 and "key_env" not in req["params"]
    assert render.compact(h["M5"]) in req["prompt"] and "{cols}" in req["prompt"]


def test_visible_collision_and_invalid_control(pack):
    batch, texts, scenes = pack
    for i in range(8):
        texts["fail", i] = ("SELECT 0", "SELECT 1") if i % 2 else ("SELECT 1", "SELECT 0 /*same*/")
    requests = {a: render.request_for(batch, a, i, texts, scenes) for i, a in enumerate(render.c.ARMS)}
    diag = dict(unchanged=0, supported=3, same_function=0, redraws=0, changed_tiers=14, variable_cells=14)
    diffs, shuffle = render.audit_batch(batch, requests, diag)
    assert all(x["ok"] for x in diffs)
    assert shuffle["visible_unchanged"] == 6 and shuffle["visible_changed_fraction"] == .25
    assert not shuffle["mechanism_ok"]
    requests["M5S"]["history"]["failure"][2][4] = "C"
    with pytest.raises(ValueError, match="arm differences"):
        render.audit_batch(batch, requests, diag)


@pytest.mark.parametrize("leak", ["sqlite-0001", "mutant#026", "sourceFunction", "old/key", "M3S",
                                  "0123456789abcdef" * 4, "full-think", "full-nothink", "card-general",
                                  "test_qid", "shuffle", "control", "打乱", "对照", "fold", "rep", "trace"])
def test_leakage(pack, leak):
    batch, texts, scenes = pack
    pattern = render.leak_pattern(["mutant#026"], ["sourceFunction"], ["old/key"], ["test_qid"])
    h = render.history_for(batch, "M5", texts, scenes)
    prompt = render.prompt_for(h)
    render.check_leaks(h, prompt, pattern)
    with pytest.raises(ValueError):
        render.check_leaks(h, prompt + leak, pattern)
    with pytest.raises(ValueError):
        render.check_leaks(dict(h, trace=[]), prompt, pattern)
    h["failure"][0][1] = leak
    with pytest.raises(ValueError):
        render.check_leaks(h, prompt, pattern)


def test_absolute_audit_rejects_swapped_history_and_extra_m0(pack):
    batch, texts, scenes = pack
    requests = {a: render.request_for(batch, a, i, texts, scenes) for i, a in enumerate(render.c.ARMS)}
    histories = {a: req["history"] for a, req in requests.items()}
    changed = sum(a[4] != b[4] for role in render.TABLES
                  for a, b in zip(histories["M5"][role], histories["M5S"][role], strict=True))
    diag = dict(unchanged=0, supported=3, same_function=0, redraws=0,
                changed_tiers=changed, variable_cells=changed)
    diffs, _shuffle = render.audit_batch(batch, requests, diag)
    assert all(row["ok"] for row in diffs)
    assert any(row["arm_b"] == "-" and row["check"].startswith("abs_") for row in diffs)

    swapped = copy.deepcopy(requests)
    swapped["M5"]["history"], swapped["M5S"]["history"] = swapped["M5S"]["history"], swapped["M5"]["history"]
    for arm in ("M5", "M5S"):
        swapped[arm]["prompt"] = render.prompt_for(swapped[arm]["history"])
    with pytest.raises(ValueError, match="arm differences"):
        render.audit_batch(batch, swapped, diag)

    extra = copy.deepcopy(requests)
    extra["M0"]["history"]["success"].append(list(histories["M1"]["success"][0]))
    extra["M0"]["prompt"] = render.prompt_for(extra["M0"]["history"])
    with pytest.raises(ValueError, match="arm differences"):
        render.audit_batch(batch, extra, diag)


def test_freeze0_verify_only(tmp_path):
    plan = tmp_path / "plan.json"
    catalog = tmp_path / "catalog.jsonl"
    for path in (plan, catalog, *(tmp_path / f for f in ("config.json", "manifest.json", "folds.csv",
                                                         "eligibility.csv"))):
        path.write_text("{}\n", encoding="utf-8")
    requests = {"r": {"prompt_sha256": "a", "params_hash": "b"}}
    path = tmp_path / "freeze0.json"
    render.freeze0(tmp_path, plan, catalog, requests, True)
    assert not path.exists()
    render.freeze0(tmp_path, plan, catalog, requests, False)
    before = path.read_bytes()
    render.freeze0(tmp_path, plan, catalog, requests, False)
    changed = copy.deepcopy(requests)
    changed["r"]["params_hash"] = "x"
    with pytest.raises(ValueError, match="freeze0 mismatch"):
        render.freeze0(tmp_path, plan, catalog, changed, False)
    assert before == path.read_bytes()


def test_synthetic_cli_and_audit_isolation(pack, tmp_path, monkeypatch):
    c, prepare = render.c, render.prepare
    batch, texts, scenes = pack
    batch["request_order"] = c.ARMS
    plans = [batch]
    diag = dict(fold=1, rep=0, unchanged=0, supported=3, same_function=0, redraws=0,
                changed_tiers=14, variable_cells=14)
    r, private = tmp_path / "R", tmp_path / "B/private"
    args = ["--results-dir", str(r), "--build-dir", str(private.parent)]
    path, catalog = private / "plan.json", r / "known_pairs.jsonl"
    monkeypatch.setitem(c.FROZEN, "requests", 8)
    monkeypatch.setitem(c.FROZEN, "plan_digest", c.digest(plans))
    monkeypatch.setattr(c, "request_order", lambda plans: [(1, 0, a) for a in c.ARMS])
    monkeypatch.setattr(prepare, "TABLES", tmp_path)
    monkeypatch.setattr(prepare, "CARDS", tmp_path / "scores.json")
    monkeypatch.setattr(prepare, "RESCORE", tmp_path / "rescore.json")
    c.atomic_write_json(prepare.RESCORE, dict(candidates=[dict(key="run/old_key")]))
    monkeypatch.setattr(render, "render_inputs", lambda plans: [
        dict(mutant_id=m, db_id=d, q_idx=i, g=g) for (m, d, i), g in scenes.items()])
    blocked = set()
    monkeypatch.setattr(prepare, "provenance", lambda: (set(), blocked, set(), {}))
    c.atomic_write_json(path, dict(private_training_plan=plans, plan_digest=c.digest(plans), checks=[diag]))
    c.write_jsonl(catalog, [{"source_key": "ok"}, {"source_key": "fail"}])
    c.atomic_write_json(prepare.CARDS, dict(candidates=[
        dict(key=k, pairs=[texts[k, i] for i in range(8)]) for k in ("ok", "fail")]))
    mutants = tmp_path / "mutants.parquet"
    pd.DataFrame([dict(mutant_id="mutant", function="sourceFunction")]).to_parquet(mutants)
    for f in (mutants, prepare.CARDS):
        monkeypatch.setitem(render.LOCK, f.name, c.sha256_file(f))
    pd.DataFrame([{"q_id": "qid"}]).to_parquet(private / "g122_inputs.parquet")
    c.atomic_write_json(private / "d25_targets.json", [])
    c.atomic_write_json(r / "config.json", c.FROZEN)
    c.atomic_write_text(r / "eligibility.csv", "target_id\n")

    def prepare_fold(training, evaluation):
        prepare.write_csv(r / "folds.csv", [dict(fold=1, train_functions=render.compact(training),
                                                eval_functions=render.compact(evaluation))])
        c.atomic_write_json(r / "manifest.json", dict(hashes=prepare.hashes(path, catalog),
                                                     prepared=prepare.prepared_hashes(r, private)))

    prepare_fold(["train"], ["sourceFunction"])
    assert render.main_render(args) == 0
    with pytest.raises(ValueError, match="training fold"):
        render.main_audit(args)
    prepare_fold(["sourceFunction"], ["other"])
    blocked.add("db")
    with pytest.raises(ValueError, match="D25 repair"):
        render.main_audit(args)
    blocked.clear()
    assert render.main_audit(args + ["--no-freeze"]) == 0
    assert not (r / "freeze0.json").exists()
    assert render.main_audit(args) == 0
    assert render.main_audit(args) == 0
    req = private / "requests/f1r0-M3.json"
    data = c.read_json(req)
    data["messages"][0]["content"] += "sqlite-0001"
    c.atomic_write_text(req, render.compact(data))
    with pytest.raises(ValueError, match="request differs"):
        render.main_audit(args)
