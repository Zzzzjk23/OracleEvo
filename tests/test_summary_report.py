from tools import summary_report as s


def bug(functions, kind="git-log"):
    return {"patch": {"functions": functions}, "source": [{"kind": kind}]}


def test_card_readiness_requires_location_output_and_r2():
    bugs = {
        "a": bug(["src/x.c:f"]),
        "b": bug(["src/x.c:g"], kind="sqlancer-bugs"),
        "c": bug([]),                 # 没有定位到函数
        "d": bug(["src/y.c:h"]),      # R2 算不对
    }
    k = s.card_readiness(bugs, r2_covered={"a", "b", "c"}, has_output={"a", "b", "c", "d"})
    assert k["bugs"] == 4
    assert k["located"] == 3
    assert k["r2_covered"] == 3
    assert k["usable"] == 2
    assert k["usable_non_sqlancer"] == 1


def test_pending_questions_keeps_only_open_rows():
    text = "\n".join([
        "| 日期 | 任务 | 问题 | 状态 |",
        "| --- | --- | --- | --- |",
        "| 2026-12-10 | T1 | 甲 | 待确认 |",
        "| 2026-12-10 | T3 | 乙 | 已解决：见 decisions.md |",
        "| 2026-12-10 | T9 | 丙 | 未决定 |",
    ])
    assert s.pending_questions(text) == [("T1", "甲", "待确认"), ("T9", "丙", "未决定")]


def test_pct_handles_empty():
    assert s.pct(1, 4) == "1/4（25.0%）"
    assert s.pct(0, 0) == "—"


def test_report_matches_experiment_verdicts():
    d = s.load(s.REPO_ROOT)
    text = s.render(d)
    assert s.verdicts(d) == {"0.1": True, "0.2": False, "0.3": False}
    for heading in ("## 结论一览", "## 0.1 语料", "## 0.2 参考语义", "## 0.3 证明器",
                    "## 对后续阶段的影响", "## 未解决的问题"):
        assert heading in text
