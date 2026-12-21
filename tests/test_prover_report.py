from prover.instantiate import Instance
from prover.report import build_rows, compute, render


def _inst(iid, fam, pol, tier="simple", ds=False):
    return Instance(iid, fam, iid.split("__")[0], "p01", tier, "nullable", pol, ds, "SELECT 1", "SELECT 1", [])


def _rec(v, reason="", note=""):
    return {"verdict": v, "seconds": 1.0, "reason": reason, "note": note}


def _data():
    insts = [_inst("a__p01__nullable", "TLP-WHERE", "positive"),
             _inst("b__p01__nullable", "TLP-WHERE", "positive"),
             _inst("c__p01__nullable", "CONSTPROP", "positive", ds=True),
             _inst("d__p01__nullable", "TRAP", "negative"),
             _inst("e__p01__nullable", "TRAP", "negative")]
    raw = {"sqlsolver": {"a__p01__nullable": _rec("EQ"), "b__p01__nullable": _rec("UNKNOWN", "syntax", "x"),
                         "c__p01__nullable": _rec("EQ"), "d__p01__nullable": _rec("NEQ"),
                         "e__p01__nullable": _rec("EQ")},
           "verieql": {"a__p01__nullable": _rec("EQ", "bounded"), "b__p01__nullable": _rec("EQ", "bounded"),
                       "c__p01__nullable": _rec("NEQ"), "d__p01__nullable": _rec("EQ", "bounded"),
                       "e__p01__nullable": _rec("EQ", "bounded")}}
    check = {("a__p01__nullable", "sqlite"): {"verdict": "agree"},
             ("b__p01__nullable", "sqlite"): {"verdict": "agree"},
             ("c__p01__nullable", "sqlite"): {"verdict": "differs"},
             ("d__p01__nullable", "sqlite"): {"verdict": "differs", "witness": {"inserts": [], "q1_out": "1", "q2_out": "2"}},
             ("e__p01__nullable", "sqlite"): {"verdict": "agree"}}
    return insts, raw, check


def test_rows_fill_sqlite_check_only_for_eq():
    insts, raw, check = _data()
    rows = build_rows(insts, raw, check)
    assert len(rows) == 10
    r = {(x["instance_id"], x["prover"]): x for x in rows}
    assert r[("a__p01__nullable", "sqlsolver")]["sqlite_check"] == "agree"
    assert r[("c__p01__nullable", "sqlsolver")]["sqlite_check"] == "differs"
    assert r[("b__p01__nullable", "sqlsolver")]["sqlite_check"] == ""
    assert r[("b__p01__nullable", "sqlsolver")]["note"] == "[syntax] x"


def test_compute_rates_and_pass():
    insts, raw, check = _data()
    rows = build_rows(insts, raw, check)
    m = compute(insts, rows, check, ["sqlsolver", "verieql"])
    assert m["complete"] == ["sqlsolver"]          # QED 不可用；VeriEQL 是有界的，不算完全证明器
    assert m["pos"]["any_complete"] == 2           # a、c
    assert m["pos"]["any_complete_excl_differs"] == 1  # c 在 SQLite 下 differs
    assert m["pos"]["any_all"] == 3
    assert m["neg"]["any_complete"] == 1           # e
    assert m["neg_witnessed"] == 1                 # d
    assert m["neg_witnessed_block"]["any_complete"] == 0
    assert not m["pass"]["pass_literal"]           # 负对照有 EQ
    assert m["pass"]["pass_witnessed_neg"]         # 2/3 ≥ 60%，有反例的负对照没有被判 EQ
    assert [d["instance_id"] for d in m["pos_neq_list"]] == ["c__p01__nullable"]
    assert m["sqlite_eq_pairs"]["complete_differs"] == ["c__p01__nullable"]
    md = render(m, {}, {"toolchain": {}}, [], [], {})
    assert "不通过" in md and "重算命令" in md
