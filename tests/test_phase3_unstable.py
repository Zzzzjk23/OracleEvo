from phase3 import unstable


def test_classify_causes():
    diff = [dict(db="d1", mutant_id="m1"), dict(db="d1", mutant_id="m2"), dict(db="d2", mutant_id="m3")]
    retries = {"d1": [dict(mutant_id="m1", oracle="o", pair_key=1, ref=[1], mut=[1]),
                      dict(mutant_id="m1", oracle="o", pair_key=1, ref=[1], mut=[2]),
                      dict(mutant_id="m2", oracle="o", pair_key=1, ref=[1], mut=[1]),
                      dict(mutant_id="m2", oracle="o", pair_key=1, ref=[1], mut=[1])],
               "d2": [dict(mutant_id="m3", oracle="o", pair_key=5, ref=[1], mut=[1]),
                      dict(mutant_id="m3", oracle="o", pair_key=5, ref=[2], mut=[1])]}
    out = unstable.classify(diff, retries)
    assert out["m1"]["cause"] == "nondeterministic"
    assert out["m2"]["cause"] == "unexplained"
    assert out["m3"]["cause"] == "reference_unstable"
    assert out["m1"]["diff_keys"] == 1 and out["m1"]["databases"] == ["d1"]


def test_no_diffs():
    assert unstable.classify([], {}) == {}


def test_compat_totals_sums_base_rows(tmp_path):
    import json
    from phase3 import unstable
    (tmp_path / "old").mkdir(); (tmp_path / "shards" / "d1").mkdir(parents=True)
    (tmp_path / "old" / "d1.json").write_text(json.dumps({"base": [["o", "m", "N", 5, 4, 1], ["o", "m", "S", 2, 2, 0]]}))
    (tmp_path / "shards" / "d1" / "compat.json").write_text(json.dumps({"base": [["o", "m", "N", 5, 3, 2]]}))
    got = unstable.compat_totals(["d1"], tmp_path / "shards", tmp_path / "old")
    assert got == {"databases": 1, "old": {"n": 7, "defined": 6, "killed": 1}, "new": {"n": 5, "defined": 3, "killed": 2}}
