"""Hand-sized witnesses for the independent F/G/H enumerator."""
import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from phase3.exp35fgh import cohorts, common as c, recompute as rc


@pytest.fixture
def build(tmp_path, monkeypatch):
    monkeypatch.setattr(c, "BUILD", tmp_path)

    def write(name, columns, rows):
        path = tmp_path / (name + ".parquet")
        path.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(rows, columns=columns.split()).to_parquet(path, index=False)

    return write


def evidence(section, confirmations, neutral):
    folder = c.BUILD / section
    folder.mkdir(exist_ok=True)
    for name, fields, rows in [("confirm", c.CELL, confirmations), ("neutral", c.X, neutral)]:
        (folder / f"{name}.jsonl").write_text(
            "".join(json.dumps(dict(zip(fields + ["ok"], row, strict=True))) + "\n"
                    for row in rows), encoding="utf-8")


def test_archive_and_frozen_batches():
    result = rc.archive()
    assert result["strict_targets"] == 7
    assert result["strict_pairs"] == 11
    assert result["veto_pairs"] == 17
    assert result["neutral_pairs"] == 3
    assert result["arm_passes"] == {
        "M0": 3, "M1": 3, "M2": 4, "M3": 2, "M3S": 2, "M4": 7, "M5": 2, "M5S": 1}
    totals = cohorts.pair_table()[c.COUNT_NAMES].sum()
    assert result["outcomes"] == dict(zip(c.LABELS, totals))
    ids = cohorts.copy_templates().exact_id
    subsets = rc._copies(dict.fromkeys(ids, True))
    assert sum(map(len, subsets.values())) == 195


def test_f_sets(build, monkeypatch):
    dbs = ["a", "b", "card"]
    monkeypatch.setattr(cohorts, "card_dbs", lambda: {"card"})
    mat = SimpleNamespace(db=np.array(dbs), q=np.zeros(3, int), cands=["reuse"],
                          code=np.array([[c.HIT, c.HIT, c.ALARM]]))
    monkeypatch.setattr(rc, "_original", lambda: {"t": mat, "u": mat})
    build("catalog", "exact_id in_f59 in_expand in_copy",
          [(e, e != "exp", e == "exp", False) for e in ["win", "rev", "reuse", "exp"]])
    build("admission", "exact_id eligible", [(e, True) for e in ["win", "rev", "reuse", "exp"]])
    build("expand_tasks", "target_id exact_id", [("t", "exp")])
    build("anchors", "exact_id target_id db_id q_idx scope gclean in_f4",
          [("old", t, db, 0, group, True, False)
           for group, t in [("F24", "t"), ("F5B", "u")] for db in dbs[:2]])
    texts = {"old": "ab", "win": "ca", "rev": "ba", "reuse": "de", "exp": "ae"}
    build("anchor_texts", "exact_id db_id q_idx text_l text_r reason",
          [(e, db, 0, *s, "") for e, s in texts.items() for db in dbs[:2]])
    (c.BUILD / "setup_hashes.json").write_text(json.dumps(dict(zip(dbs, dbs))))
    confirm, neutral = [], []
    for folder, t, ids, scope in [("f59", "t", ["win", "rev"], dbs),
                                  ("expand", "t", ["exp"], dbs),
                                  ("f5b", "u", ["win", "rev", "reuse"], dbs[:2])]:
        cells = []
        for e in ids:
            neutral.append((t, e, False))
            for db in scope:
                hit = db != "card" and (t == "t" or e == "win")
                cells.append((e, t, db, 0, "Hit" if hit else "F1"))
                if hit:
                    confirm.append((e, t, db, 0, t == "t" or db == "a"))
        build(f"f/cells/{folder}/part", "exact_id target_id db_id q_idx outcome", cells)
    evidence("f", confirm + [("reuse", "t", db, 0, True) for db in dbs[:2]],
             neutral + [("t", "reuse", False)])
    columns = "exact_id target_id db_id q_idx run order outcome hash_ref_l hash_ref_r hash_mut_l hash_mut_r"
    orders = ["forward", "forward", "backward"]
    build("f/details_start", columns,
          [("old", t, db, 0, j, order, "F2", 1, 1, 2, 2)
           for t in "tu" for db in dbs[:2] for j, order in enumerate(orders)])
    build("f/details_other", columns,
          [(e, t, db, 0, j, order, "Hit", 1, 1, 3, 2)
           for e in ("win", "exp") for t in "tu" for db in dbs[:2] for j, order in enumerate(orders)])
    result = rc.f_sets()
    assert result["F59"] == dict(targets=["t"], n_k=2, pairs=[["t", "win"]],
                                 shared_targets=["t"], shared_n_k=2, cross_db_targets=["t"])
    assert result["F59_Gclean"]["pairs"] == [["t", "reuse"], ["t", "win"]]
    assert result["F_expand"]["n_k"] == 2
    assert result["F_expand"]["shared_targets"] == []  # shared left changed output
    assert result["F5B"]["n_k"] == 1
    assert result["F5B"]["cross_db_targets"] == []
    (c.BUILD / "setup_hashes.json").write_text(json.dumps({"a": "X", "b": "X"}))
    assert not rc.f_sets()["F59"]["cross_db_targets"]
    # A partially written scope must not be scored as if its other inputs
    # never existed, even when the absent K is not an anchor.
    build("f/cells/expand/part", "exact_id target_id db_id q_idx outcome",
          [("exp", "t", db, 0, "Hit") for db in dbs[:2]])
    with pytest.raises(FileNotFoundError, match="card"):
        rc.f_sets()


def test_extra_confirmation_cannot_change_first_five():
    hits = [("d", i) for i in reversed(range(6))]
    evidence = {("e", "t", db, q): q == 5 for db, q in hits}, {("t", "e"): False}
    assert rc._decision("t", "e", hits, False, evidence) == "unconfirmed"


SELECTION = "env target_id db_id family strategy draw q_idx rank selected"


def test_g_selection(build):
    build("population", "target_id g_group fold", [("t", "G14", 0)])
    build("catalog", "exact_id struct_id", [("a", "h"), ("b", None)])
    build("g/pool", "env db_id family q_idx q_id",
          [("ordinary", "d", 1, q, str(q)) for q in range(5)] +
          [("ordinary", "d", 1, None, "skip"), ("twin", "other", 1, 1, "twin")])
    # h is even, b odd. Frozen ties are 4,3,2,0,1. Only 0 has two valid
    # templates without a reach. Only 4 has just one valid template.
    build("g/ref/part", "target_id db_id q_idx exact_id in_e_fold ref_state tier",
          [("t", "d", q, e, e != "ignored", "ref_alarm" if e == "b" and q == 4 else "holds",
            "C" if (e == "a" and q in (1, 2)) or (e == "b" and q in (3, 4))
            or (e == "ignored" and q == 0) else "U")
           for q in range(5) for e in ("a", "b", "ignored")])
    # L and H0 exclude 0. H1 excludes 1. V excludes 4.
    omitted = [4, 3, 4, 1, 3, 4, 3, 2, 3, 3, 0, 4, 3, 0, 4, 2, 0, 0, 3, 4]
    strategies = [("R", j, q) for j, q in enumerate(omitted)]
    strategies += [("L", 0, 0), ("V", 0, 4), ("H0", 0, 0), ("H1", 0, 1)]
    rows = [("ordinary", "*" if a == "R" else "t", "d", 1, a, j, q, 0, q != skip)
            for a, j, skip in strategies for q in range(5)]
    build("g/selections", SELECTION, rows)
    result = rc.g_selection()
    assert result["mismatched_rows"] == 0 and result["quotas_equal"]
    rows[0] = (*rows[0][:-1], False)
    build("g/selections", SELECTION, rows)
    result = rc.g_selection()
    assert result["mismatched_rows"] == 1 and not result["quotas_equal"]

def portfolios(build, monkeypatch):
    ports = {(0, 0, a): (["a"] if a in c.HIST else []) for a in c.ARMS}
    monkeypatch.setattr(cohorts, "portfolios", lambda: ports)
    copy = pd.DataFrame([(0, 0, i, e) for i, e in enumerate("abcdef")],
                        columns=["fold", "rep", "place", "exact_id"])
    monkeypatch.setattr(cohorts, "copy_templates", lambda: copy)
    build("admission", "exact_id eligible", [(e, e in "ab") for e in "abcdef"])


def test_g_effects(build, monkeypatch):
    portfolios(build, monkeypatch)
    build("population", "target_id g_group fold", [("t", "G5V", 0)])
    build("g/setup_state", "target_id db_id setup_state",
          [("t", "x", "equal"), ("t", "y", "equal"), ("t", "bad", "unequal")])
    # x has two inputs, y one. Half the draws incur a veto on y.
    strategies = [("L", 0), ("V", 0)] + [("R", j) for j in range(20)]
    build("g/selections", SELECTION,
          [("virtual", "*" if a == "R" else "t", db, 1, a, j, q, 1, True)
           for a, j in strategies for db, q in
           [("x", 0), ("x", 1), ("bad", 0), ("y", int(a == "V" or j >= 10))]])
    keys = [("x", 0), ("x", 1), ("y", 0), ("y", 1)]
    build("g/cells/part", "target_id exact_id db_id q_idx outcome",
          [("t", e, *k, outcome) for e, outcomes in
           [("a", ["Hit", "F1", "F2", "ref_alarm"]), ("b", ["F1"] * 4)]
           for k, outcome in zip(keys, outcomes)])
    build("g/ref/part", "target_id exact_id db_id q_idx tier",
          [("t", e, db, q, "P" if db == "y" else "U") for e in "ab" for db, q in keys])
    evidence("g", [("a", "t", "x", 0, True)], [("t", "a", False)])
    result = rc.g_effects()["G5V"]
    assert result["Hist"]["L"] == dict(S=100, D=100, R=50, O=75, Y=25)
    assert result["Hist"]["L-V"]["S"] == 100
    assert result["Hist"]["R"]["S"] == result["Hist"]["L-R"]["S"] == 50
    assert result["Hist"]["R"]["O"] == 50
    assert result["M0"]["L"]["S"] == 0
    assert result["Copy5"]["L"]["S"] == pytest.approx(100 * 5 / 6)
    json.dumps(result, allow_nan=False)


def test_h_effects(build, monkeypatch):
    portfolios(build, monkeypatch)
    targets = pd.DataFrame({"fold": [0], "function": ["fn"]}, index=["t"])
    monkeypatch.setattr(cohorts, "targets", lambda: targets)
    mat = SimpleNamespace(db=np.array(["x", "x"]), q=np.array([0, 1]), cands=["a"],
                          code=np.array([[c.HIT, c.F1]]))
    monkeypatch.setattr(rc, "_original", lambda: {"t": mat})
    build("h/cells/part", "target_id exact_id db_id q_idx outcome",
          [("t", "b", "x", 0, "missing_slot"), ("t", "b", "x", 1, "F2")])
    evidence("h", [("a", "t", "x", 0, True)], [("t", "a", False)])
    trace = c.BUILD / "h/trace"
    trace.mkdir()
    (trace / "x.done").write_text(json.dumps({"index": [["t", ["b", "a"], [1, 0]]]}))
    np.savez(trace / "x.npz", m0=np.array([[c.TIER_CODE["U"], 255],
                                          [c.TIER_CODE["N"], c.TIER_CODE["S"]]]))
    result = rc.h_effects()
    assert result["arms"]["Hist"] == dict(S=100, D=1000, R=500, O=500, Y=500)
    assert result["arms"]["Copy5"]["O"] == pytest.approx(1000 * 5 / 6)
    contrast = result["contrasts"]["Hist-Copy5"]
    assert contrast["by_target"]["t"]["S"] == pytest.approx(100 / 6)
    assert contrast["S_ci95"] is None
    json.dumps(result, allow_nan=False)

    # The second batch has more subsets but the same weight. The seventh
    # slot fails admission and still consumes its place whenever sampled.
    ports = cohorts.portfolios()
    ports.update({(0, 1, a): list(ports[0, 0, a]) for a in c.ARMS})
    second = pd.DataFrame([(0, 1, i, e) for i, e in enumerate("abcdefg")],
                          columns=["fold", "rep", "place", "exact_id"])
    both = pd.concat([cohorts.copy_templates(), second])
    monkeypatch.setattr(cohorts, "copy_templates", lambda: both)
    build("admission", "exact_id eligible", [(e, e in "ab") for e in "abcdefg"])
    result = rc.h_effects()
    assert result["arms"]["Copy5"]["S"] == pytest.approx(100 * (5 / 6 + 5 / 7) / 2)


def test_bootstrap_resamples_whole_functions_by_target():
    functions = dict(enumerate("aaaaabcdef"))
    delta = {i: {"S": 100.0 if f == "a" else 0.0} for i, f in functions.items()}
    ci = rc._bootstrap(delta, functions, "Hist", "Copy5")
    # With 6 functions, the 97.5th percentile has 3 copies of the big one.
    assert ci == pytest.approx([0, 100 * 15 / 18])


def test_missing_inputs(build, monkeypatch):
    monkeypatch.setattr(rc.data, "G122_MATS", c.BUILD / "missing.npz")
    path = c.BUILD / "out.json"
    rc.main(["--out", str(path)])
    result = json.loads(path.read_text(encoding="utf-8"))
    assert set(result) == {"archive", "f_sets", "g_selection", "g_effects", "h_effects"}
    assert all(x["status"] == "not_available" and x["missing"] for x in result.values())
