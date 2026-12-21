from phase2 import gapfill as gf
from phase2 import rescore


SEEDS = [{"id": f"b{i}", "setup": ["CREATE TABLE t0(c0)"], "query": f"SELECT c0 FROM t0 WHERE c0 = {i}"}
         for i in range(3)]


def test_plan_interleaves_groups_and_keeps_heldout_out():
    items = gf.plan(SEEDS)
    assert len(items) == 2 * len(SEEDS) * gf.SAMPLES_T
    assert [it["group"] for it in items[:gf.SMOKE]] == ["T", "N", "T", "N"]
    assert len({it["stem"] for it in items}) == len(items)
    t = [it for it in items if it["group"] == "T"]
    n = [it for it in items if it["group"] == "N"]
    assert len(t) == len(n)
    assert all(it["prompt"] == "Propose one new oracle." for it in n)
    assert "SELECT c0 FROM t0 WHERE c0 = 2;" in t[2]["prompt"]
    assert [it["stem"] for it in n[:4]] == ["N__000", "N__001", "N__002", "N__003"]


def test_perm_p_direction():
    a = [{c} for c in "uvwxyz"] + [set()] * 4      # 6 个非空全在 a：随机落到一组的概率约 0.005
    b = [set()] * 10
    diff, p = gf.perm_p(a, b, rounds=2000)
    assert diff == 6 and p < 0.05
    diff, p = gf.perm_p(b, a, rounds=2000)
    assert diff == -6 and p > 0.9
    _, p = gf.perm_p([{"x"}] * 3 + [set()] * 7, [set()] * 10, rounds=2000)
    assert 0.07 < p < 0.14                            # 3 个非空：≈ (10·9·8)/(20·19·18) = 0.105


def test_verdict_thresholds():
    assert gf.verdict(3, 15) == "通过"
    assert gf.verdict(3, 16) == "未通过"       # 3/16 < 20%
    assert gf.verdict(2, 5) == "未通过"
    assert gf.verdict(4, 4).startswith("只描述")


def test_latest_alarms_ignores_errors():
    on_latest = {"a": (("1",),), "b": (("2",),), "c": None, "d": (("1",),)}
    items = [(0, ("a", "b")), (1, ("a", "c")), (2, ("a", "d"))]
    assert rescore.latest_alarms(items, on_latest) == (1, ["a", "b"])
    assert rescore.latest_alarms(items[1:], on_latest) == (0, None)


def _row(key, group, verdict="passed"):
    return {"key": key, "group": group, "verdict": verdict, "pairs": [["x", "y"]], "truncated": False,
            "completion_tokens": 10, "cost": 0.01}


def test_analyze_gap_validity_and_hardcoded(monkeypatch):
    monkeypatch.setattr(gf, "baseline_keys", lambda: ["baseline/B"])
    caught = {"caught": ["original"], "hardcoded": False, "false_alarms": 0}
    data = {"targets": [
        {"id": "h1", "results": {"baseline/B": caught, "T/t1": caught}},              # 基线抓到，不是漏洞
        {"id": "h2", "results": {"T/t1": caught, "N/n1": {**caught, "hardcoded": True}}},
        {"id": "h3", "results": {"T/t2": {**caught, "latest_alarms": 2, "latest_alarm_example": ["l", "r"]},
                                 "N/n2": caught}},
        {"id": "h4", "error": "build failed"}]}
    rows = [_row("T/t1", "T"), _row("T/t2", "T"), _row("N/n1", "N"), _row("N/n2", "N"),
            _row("N/n3", "N", "invalid")]
    a = gf.analyze(rows, data)
    assert a["gap"] == {"h2", "h3"} and a["M"] == 2
    assert a["valid"] == {"T/t1", "N/n1", "N/n2"}                 # T/t2 在最新版上有误报
    assert a["k"] == 1                                            # 只有 T/t1 抓到 h2
    assert a["sets"]["N/n1"] == set()                             # 写死的不算
    assert a["sets"]["N/n2"] == {"h3"}
    assert len(a["errors"]) == 1
    assert a["example"]["T/t2"] == ("h3", ["l", "r"])


def test_rescore_missed(monkeypatch):
    monkeypatch.setattr(gf, "baseline_keys", lambda: ["baseline/B"])
    hit = {"caught": ["original"], "hardcoded": False, "false_alarms": 0}
    data = {"targets": [{"id": "d1", "results": {"baseline/B": hit}}, {"id": "d2", "results": {"x": hit}},
                        {"id": "d3", "results": {"baseline/B": {**hit, "hardcoded": True}}}]}
    assert gf.rescore_missed(data) == {"d2", "d3"}


def test_heldout_score_guards(tmp_path, monkeypatch):
    monkeypatch.setattr(gf, "HELDOUT", tmp_path / "heldout.json")
    assert gf.score("heldout", 1, frozen=None) == 2
    assert gf.score("heldout", 1, limit=3, frozen="abc") == 2
    (tmp_path / "heldout.json").write_text("{}", encoding="utf-8")
    assert gf.score("heldout", 1, frozen="abc") == 2


def test_without_drops_items_from_every_rule(monkeypatch):
    monkeypatch.setattr(gf, "baseline_keys", lambda: ["baseline/B"])
    hit = {"caught": ["original"], "hardcoded": False, "false_alarms": 0}
    data = {"targets": [
        {"id": "r", "results": {"T/t1": {"false_alarms": 0, "latest_alarms": 5, "latest_alarm_example": ["a", "b"]}}},
        {"id": "g", "results": {"T/t1": hit}}]}
    rows = [_row("T/t1", "T"), _row("N/n1", "N")]
    assert gf.analyze(rows, data)["k"] == 0                     # 随机建库的考题让 t1 作废
    b = gf.analyze(rows, gf.without(data, {"r"}))
    assert b["valid"] == {"T/t1", "N/n1"} and b["k"] == 1 and b["M"] == 1
