import pytest

from phase2.card_mutant_score import holm


def test_holm_keeps_input_order_and_is_monotone():
    # 排序后：0.005×5=0.025, 0.01×4=0.04, 0.03×3=0.09, 0.04×2=0.08→累计最大 0.09, 0.2×1=0.2
    assert holm([0.01, 0.04, 0.03, 0.2, 0.005]) == pytest.approx([0.04, 0.09, 0.09, 0.2, 0.025])


def test_holm_caps_at_one():
    assert holm([0.5, 0.6]) == pytest.approx([1.0, 1.0])


def test_holm_single_is_unchanged():
    assert holm([0.03]) == pytest.approx([0.03])


def _write(path, mutants, cands, caught):
    import json
    path.write_text(json.dumps({"mutants": [{"id": m} for m in mutants], "candidates": [{"key": k} for k in cands],
                                "caught": [list(x) for x in caught]}), encoding="utf-8")


def test_compare_only_looks_at_common_part(tmp_path, monkeypatch):
    import phase2.card_mutant_score as cms
    old, new = tmp_path / "old.json", tmp_path / "new.json"
    _write(old, ["m1", "m2"], ["a", "b"], [("a", "m1")])
    _write(new, ["m1", "m2", "m3"], ["a", "b"], [("a", "m1"), ("b", "m3")])   # 新增变异体上的命中不影响核对
    monkeypatch.setattr(cms, "RESULT", new)
    assert cms.compare(old) == 0
    _write(new, ["m1", "m2", "m3"], ["a", "b"], [("a", "m1"), ("b", "m2")])   # 共有部分多了一对
    assert cms.compare(old) == 1
