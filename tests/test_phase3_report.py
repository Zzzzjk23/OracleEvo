"""phase3.report 用临时结果文件重建报告，不读真实语料。"""
from __future__ import annotations

import csv
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from phase3 import report


def _json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj), encoding="utf-8")


def _csv(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def test_fmt_div_zero_and_missing():
    assert report.fmt_div(3, 0) == "NA（分母为 0）"
    assert report.fmt_div(3, None) == "缺失：分母"


def test_research_matches_known_position_only():
    facts = {
        "s31": False, "s32": False, "s33": True, "reach_only": False, "blind_stable": False,
        "asymmetry_focus": False, "memory_candidate": False, "scope_flip": False, "few_samples": False,
    }
    assert report.research_matches(facts) == [2]


def test_decision_lines_keep_phase3_on_that_date():
    text = "\n".join([
        "| 2026-12-16 | 3.0 重放 | 原文决定 | 理由 |",
        "| 2026-12-15 | 2.1 旧 | 不要引用 | 理由 |",
        "| 2026-12-16 | 2.9 别的 | 不要 | 理由 |",
    ])
    assert report.decision_lines(text) == ["| 2026-12-16 | 3.0 重放 | 原文决定 | 理由 |"]


def test_help_exits_zero(capsys):
    with pytest.raises(SystemExit) as caught:
        report.main(["--help"])
    assert caught.value.code == 0
    assert "阶段 3" in capsys.readouterr().out


def _fixture(root: Path) -> tuple[Path, Path, Path, Path]:
    results, build = root / "results", root / "build"
    _json(results / "manifest.json", {
        "protocol": "OracleEvo-3-v1", "assignment_hash": "abc", "status": "OK",
        "counts": {"databases": 1, "mutants": 2, "base_n": 10, "base_defined": 9},
        "allocation": {"additional": 1, "random_pairs": 2, "shared": 1, "panel_size": 1, "folds": []},
    })
    _json(results / "config.json", {"delta": {"31_coverage": 0.03, "32_hits_per_1000": 1, "33_relative_ll": 0.02, "34_relative_ll": 0.02}})
    _json(results / "freeze.json", {
        "git_rev": "abc123", "protocol": "OracleEvo-3-v1", "seed": 1,
        "config_sha256": "0" * 64, "manifest_sha256": "1" * 64,
        "mutants_sha256": {"m": "2" * 64}, "binaries_sha256": {}, "sites_sha256": "3" * 64, "versions": {"python": "3.11"},
    })
    _json(results / "replay_plan.json", {"counts": {"H": 4785, "R": 4524, "overlap": 639, "union": 8670}})
    _json(results / "shards_index.json", {"sqlite-0001": {}})
    _json(results / "support.json", {
        "trigger_q": False,
        "checks": {"3.2_databases": {"count": 1, "threshold": 1, "met": True}},
        "diagnostics": {"no_slot": {"count": 0, "total": 4, "rate": 0}},
    })
    _json(results / "31_summary.json", {"primary": {
        "verdict": "证据不足", "layer": "B", "pool": "clean", "k": 5, "delta": 0.123,
        "numerator_greedy": 10, "numerator_top": 8, "denominator": 80,
        "effective_clusters": 12, "positive_folds": 2, "computable_folds": 5,
        "fold_diffs": [{"fold": 0, "diff": 1, "greedy": 2, "top": 1, "n": 3}],
        "marginal_top": [1, 1], "marginal_greedy": [1, 0],
        "four_cell": {"both": 1, "greedy_only": 2, "top_only": 3, "neither": 4},
        "jaccard": 0.5, "empty_set_count": 0,
    }, "contrasts": {}, "issues": [], "command": "python phase3/exp31.py run"})
    _json(results / "32_summary.json", {
        "elapsed_sec": 1.5,
        "primary": {
            "label": "not_practical", "cohort": "H", "split": "function", "comparison": "intersection",
            "delta": 2.5, "lo": 1.0, "hi": 3.0, "numerator": 5, "denominator": 2, "n_clusters": 12,
            "positive_folds": 4, "conditional_per_1000": 3.0, "global_per_1000": 1.0, "fold_diffs": [2.5, -1.0],
            "upper_minus_global": 0.2, "same_rate": 0.5, "switch_rate": 0.1, "switch_win": 0.1,
            "switch_tie": 0.0, "switch_loss": 0.0, "only_conditional_mutants": 1, "only_global_mutants": 2,
            "fallback_rate": 0.0, "n_opportunities": 20,
        },
        "cohorts": {"H": {"function": {
            "intersection": {
                "label": "not_practical", "delta": 2.5, "lo": 1.0, "hi": 3.0, "numerator": 5, "denominator": 2, "n_clusters": 12,
                "sensitivity": {"5": {"delta": 2.25, "lo": 1.0, "hi": 3.0, "label": "not_practical", "numerator": 1, "denominator": 1}},
            },
            "availability": {"label": "insufficient", "delta": 0.5, "lo": 0.0, "hi": 1.0, "numerator": 1, "denominator": 2, "n_clusters": 12},
            "leave_one_function": {
                "label": "not_practical", "delta": 0.1, "lo": 0.0, "hi": 0.2, "numerator": 1, "denominator": 4,
                "n_clusters": 12, "sign_flip": True, "function": "foo", "contribution": 0.5,
            },
            "empty": {"label": "insufficient", "delta": 0.0, "lo": 0.0, "hi": 0.0, "numerator": 0, "denominator": 0},
        }}},
    })
    _json(results / "33_summary.json", {"seconds": 3, "runs": {"H": {"function": {
        "main": {
            "clusters": 12, "rows": 10, "positives": 2, "functions": 4, "pos_clusters": 3, "neg_clusters": 2,
            "models": {"C": {"ll": 0.2, "ap": 0.1}, "D": {"ll": 0.19, "ap": 0.1}},
            "decomposition": {"C->Reach": 0.008, "Reach->Asym": 0.001, "Asym->D": 0.001},
            "comparisons": {
                "C->D": {
                    "relative": 0.05, "absolute": 0.01, "lo": 0.01, "hi": 0.08, "abs_lo": 0.001, "abs_hi": 0.02,
                    "verdict": {"label": "strong_support", "reasons": ["区间下界超过实用差值"]},
                    "folds": {"0": {"relative": 0.05, "absolute": 0.01}},
                },
                "Reach->Asym": {
                    "relative": 0.01, "absolute": 0.001, "lo": -0.01, "hi": 0.02, "abs_lo": -0.001, "abs_hi": 0.002,
                    "verdict": {"label": "insufficient"}, "folds": {"0": {"relative": 0.01, "absolute": 0.001}},
                },
            },
        },
        "conclusions": {
            "verdict": {"label": "strong_support"}, "blind_stable": False, "reach_only": False,
            "d_better_than_c": True, "asymmetry_focus": False, "scope_dependent": False, "reversals": {"R": False},
        },
        "blind": {"comparisons": {"C->Blind": {
            "relative": 0.0, "absolute": 0.0, "lo": -0.1, "hi": 0.1, "verdict": {"label": "not_practical"}, "folds": {},
        }}},
    }}}})
    _json(results / "34_summary.json", {
        "conclusion": "not_practical", "sample_dependent": False, "memory_candidate": False, "seconds": 4,
        "slice1": {"covered_defined": 1, "historical_ids": ["a", "b"]},
        "H": {
            "F1_dominant": True, "F2_mainly_setup": False, "setup_share_of_F2": 0.1,
            "counts": {"all": {"total": {"F1": 8, "F2": 2, "Hit": 0, "defined": 10, "misses": 10, "F2_given_miss": 0.2}}},
            "function": {
                "primary": {
                    "point": -0.01, "absolute": -0.001, "before": 0.2, "after": 0.201,
                    "n_clusters": 12, "positive_folds": 0,
                    "verdict": {"label": "not_practical", "reasons": ["未达到实用幅度"]},
                },
                "oracle_effect": {"point": -0.002, "lo": -0.01, "hi": 0.01, "verdict": {"label": "not_practical"}, "n_clusters": 12},
                "replication": {"agreement": None, "test_folds": 0, "verifiable": 0, "same": 0, "selected": 0},
                "memory_candidate": False,
            },
        },
    })
    _csv(results / "funnel.csv", [{
        "granularity": "opp", "cohort": "H", "setup_flag": "all", "attempts": "10", "no_slot": "0",
        "not_expanded": "0", "ref_unknown": "0", "ref_mismatch": "0", "mut_unknown": "0",
        "F1": "8", "F2": "2", "Hit": "0", "n_defined": "10", "trace_unreliable": "0",
        "unstable_setup_dbs": "0", "unstable_mutant_dbs": "0",
    }])
    _csv(results / "replay_diff.csv", [{
        "db": "sqlite-0001", "oracle": "o", "mutant_id": "m", "tier": "base",
        "old_n": "1", "old_defined": "1", "old_killed": "1", "new_n": "1", "new_defined": "1", "new_killed": "0",
    }])
    _csv(results / "31_coverage.csv", [
        {"pool": "clean", "layer": "B", "universe": "gap", "strategy": name, "k": "1", "numerator": "1",
         "denominator": "2", "coverage": "0.5", "ci_low": "0.1", "ci_high": "0.9"}
        for name in ("random", "top", "greedy")
    ])
    _csv(results / "32_support.csv", [{
        "cohort": "H", "setup": "false", "g": "single|none", "oracle": "baseline/TLP",
        "expandable_rate": "1", "ref_holds_rate": "1", "mut_defined_rate": "1",
        "conditional_hit_rate": "0.1", "hits_per_1000": "100", "n_mutants": "2", "n_databases": "1",
    }])
    _csv(results / "32_rank.csv", [{
        "cohort": "H", "kind": "train_test", "split": "function", "fold": "0", "g": "a", "g2": "",
        "n_common": "3", "spearman": "0.5", "top1_agree": "1",
    }])
    _csv(results / "32_interaction.csv", [{
        "cohort": "H", "split": "function", "setup": "false", "row_type": "oof", "fold": "0",
        "ll_additive": "0.20000", "ll_interaction": "0.19000", "relative_reduction": "0.05",
        "ci_low": "0", "ci_high": "0.1", "same_direction": "1",
    }])
    _csv(results / "33_tier_strata.csv", [{
        "cohort": "H", "tier": "P", "rows": "4", "hits": "1", "hit_given_tier": "0.25", "tier_given_hit": "1",
    }])
    _csv(results / "34_outcome_counts.csv", [{
        "cohort": "R", "layer": "all", "dimension": "R_minus_H", "value": "all",
        "F1": "1", "F2": "0", "Hit": "0", "defined": "1", "misses": "1", "mutants": "1", "F2_given_miss": "0",
    }])
    _csv(results / "34_common_misses.csv", [{
        "oracle_a": "A", "oracle_b": "B", "both_defined": "2", "common": "1", "both_F1": "1",
        "both_F2": "0", "mixed": "0", "F2_diff": "0",
    }])
    _json(build / "tables" / "build_info.json", {"databases": ["sqlite-0001"], "rows": {"mutants": 2}})
    _json(build / "shards" / "sqlite-0001" / "db_meta.json", {
        "seconds": 1.5, "maxrss_self_kib": 10, "shard_bytes": 20, "setup_status": "ok", "setup_errors": [],
    })
    decisions = root / "decisions.md"
    questions = root / "questions.md"
    decisions.write_text("| 2026-12-16 | 3.0 重放 | 原文决定 | 理由 |\n| 2026-12-15 | 2.1 旧 | 不要引用 | 理由 |\n", encoding="utf-8")
    questions.write_text("| 日期 | 任务 | 问题 | 状态 |\n| --- | --- | --- | --- |\n| 2026-12-01 | 2.1 | 旧问题 | 开 |\n", encoding="utf-8")
    return results, build, decisions, questions


def test_generate_writes_reports_and_marks_missing_fields(tmp_path):
    results, build, decisions, questions = _fixture(tmp_path)
    out = tmp_path / "out"
    written = report.generate(results, build, out, decisions, questions)
    names = {path.name for path in written}
    for name in (*report.REPORTS, "31_coverage.svg", "32_heatmap.svg", "33_folds.svg", "34_outcomes.svg"):
        assert name in names
        assert (out / name).is_file() or (out / "fig" / name).is_file()
    data = (out / "3.0_data.md").read_text(encoding="utf-8")
    exp31 = (out / "3.1_complementarity.md").read_text(encoding="utf-8")
    exp32 = (out / "3.2_conditional.md").read_text(encoding="utf-8")
    exp33 = (out / "3.3_divergence.md").read_text(encoding="utf-8")
    exp34 = (out / "3.4_failure.md").read_text(encoding="utf-8")
    summary = (out / "summary.md").read_text(encoding="utf-8")
    assert "0.123" in exp31 and "0.123" in summary
    assert "2.500" in exp32 and "2.500" in summary
    assert "0.050" in exp33 and "0.050" in summary
    assert "-0.010" in exp34 and "-0.010" in summary
    assert "缺失：ci_low" in exp31
    assert "缺失：lo" in exp34
    assert "缺失：unstable_mutants.json" in data
    assert "缺失：singleton_case.json" in data
    assert "缺失：maxrss_children_kib" in data
    assert "缺失：*_stable" in summary or "缺失：*_" in data
    assert "NA（分母为 0）" in exp32
    assert "H/function/intersection/prior5" in exp32
    assert "sign_flip=True" in exp32
    assert "原文决定" in summary
    assert "不要引用" not in summary
    assert "把位置分歧保留为历史分析字段" in summary
    assert "先补独立复核样本" not in summary
    for name in ("31_coverage.svg", "32_heatmap.svg", "33_folds.svg", "34_outcomes.svg"):
        ET.fromstring((out / "fig" / name).read_text(encoding="utf-8"))
    assert "缺失: runs.P" not in exp33
    assert "缺失：runs.P" not in exp33


def test_policy_grid_uses_each_cell_label():
    cohorts = {"H": {"function": {
        "intersection": {"label": "not_practical", "delta": 1},
        "availability": {"label": "insufficient", "delta": 0},
    }}, "R": {"db": {
        "intersection": {"label": "support", "delta": 2},
        "availability": {"label": "reverse", "delta": -1},
    }}}
    rows = {(row["队列"], row["切分"]): row for row in report.policy_grid(cohorts)}
    assert rows[("H", "function")]["intersection"] == "未达到实用幅度"
    assert rows[("H", "function")]["availability"] == "证据不足"
    assert rows[("R", "db")]["intersection"] == "支持继续"
    assert rows[("R", "db")]["availability"] == "反向"
    assert rows[("P", "function")]["intersection"] == "缺失：intersection"
    assert rows[("H", "function")]["intersection"] not in rows[("P", "strict")]["availability"]


def test_choice_rows_keep_only_the_main_comparison():
    rows = [
        {"cohort": "H", "split": "function", "comparison": "intersection", "setup": "false", "fold": "1", "global_oracle": "B"},
        {"cohort": "H", "split": "function", "comparison": "intersection", "setup": "true", "fold": "0", "global_oracle": "Z"},
        {"cohort": "R", "split": "function", "comparison": "intersection", "setup": "false", "fold": "0", "global_oracle": "C"},
        {"cohort": "H", "split": "function", "comparison": "intersection", "setup": "False", "fold": "0", "global_oracle": "A"},
    ]
    chosen = report.choice_main_rows(rows)
    assert [row["global_oracle"] for row in chosen] == ["A", "B"]
    assert report.choice_main_rows(None) is None


def test_reversals_agreement_and_cap_note():
    assert report.true_keys({"P": False, "R": True, "db": False, "without_largest": False}) == ["R"]
    assert report.true_keys(None) is None
    assert report.agreement_text("not_practical", "not_practical", True).endswith("是否一致：是。")
    assert report.agreement_text("not_practical", "insufficient", True).endswith("是否一致：否。")
    assert "是否一致：缺失。" in report.agreement_text("not_practical", None, False)
    assert report.cap_note("32_support.csv", 672) == "完整表见 `phase3/results/v1/32_support.csv`（共 672 行）。"


def test_cohort_verdicts_keep_each_label():
    runs = {
        "H": {"function": {"conclusions": {"verdict": {"label": "strong_support"}}, "main": {"verdict": {"label": "reverse"}}}},
        "R": {"function": {"main": {"verdict": {"label": "insufficient"}}}},
    }
    rows = {(row["队列"], row["切分"]): row["判定"] for row in report.cohort_verdicts(runs)}
    assert rows[("H", "function")] == "实用幅度有较强支持"
    assert rows[("R", "function")] == "证据不足"
    assert rows[("P", "缺失：P")] == "缺失：P"
    assert "runs.P" not in " ".join(rows.values())


def test_budget_rows_and_cause_counts():
    rows = report.budget_rows([
        {"_db": "sqlite-0050", "guard": {"budget_seconds": 600, "budget_statements": {"m-b": 2, "m-a": 12}}},
        {"_db": "sqlite-0001"},
    ])
    assert [row["变异体"] for row in rows] == ["m-a", "m-b"]
    assert rows[0]["budget语句数"] == "12"
    assert rows[0]["预算秒数"] == "600"
    counted = report.cause_table({"causes": {"nondeterministic": 6, "unexplained": 4, "uniq_only": 16}})
    assert [row["计数"] for row in counted] == ["6", "4", "16"]
    assert report.cause_table({}) is None
    assert report.count_block({"H": {"counts": {"query": {"total": {"F1": 11}}}}}, "query")["F1"] == 11
    assert report.count_block({"H": {"counts": {"all": {"total": {"F1": 8}}}}}, "query") is None


def test_added_sections_read_stored_fields(tmp_path):
    results, build, decisions, questions = _fixture(tmp_path)
    summary = json.loads((results / "34_summary.json").read_text(encoding="utf-8"))
    summary["conclusion"] = "依赖样本范围"
    summary["direction_reversals"] = {"P": False, "R": True, "db": False, "without_largest": False}
    summary["H"]["counts"]["query"] = {"total": {"F1": 11, "F2": 4, "Hit": 1, "defined": 16, "misses": 15, "mutants": 5}}
    summary["H"]["counts"]["setup"] = {"total": {"F1": 7, "F2": 9, "Hit": 0, "defined": 16, "misses": 16, "mutants": 6}}
    summary["R"] = {"function": {"primary": {"point": 0.2, "lo": 0.1, "hi": 0.3, "positive_folds": 4, "verdict": {"label": "support"}}}}
    summary["P"] = {"function": {"primary": {"point": -0.2, "lo": -0.3, "hi": -0.1, "positive_folds": 0, "verdict": {"label": "reverse"}}}}
    _json(results / "34_summary.json", summary)
    _json(results / "34_summary_stable.json", {
        "conclusion": "依赖样本范围",
        "H": {"function": {"primary": {
            "point": -0.01, "lo": -0.02, "hi": 0.0, "positive_folds": 1,
            "verdict": {"label": "not_practical"},
        }}, "counts": {"query": {"total": {"mutants": 4}}}},
    })
    _json(results / "32_summary_stable.json", {"primary": {
        "label": "insufficient", "delta": 9, "lo": 0, "hi": 1, "positive_folds": 1, "n_mutants": 3, "fold_diffs": [9],
    }})
    _json(results / "unstable_mutants.json", {
        "diff_rows": 2,
        "causes": {"nondeterministic": 1, "unexplained": 0, "uniq_only": 1},
        "mutants": {"m": {"cause": "uniq_only", "diff_keys": 0, "databases": ["sqlite-0001"], "uniq_diff_keys": 4}},
    })
    _json(results / "exclude_stable.json", ["m", "n"])
    _csv(results / "32_choices.csv", [{
        "cohort": "H", "split": "function", "comparison": "intersection", "setup": "false", "fold": "0",
        "global_oracle": "baseline/TLP", "n_cond_oracles": "2",
        "global_per_1000": "1.5", "conditional_per_1000": "2.5", "uniform_per_1000": "3.5", "upper_per_1000": "4.5",
    }])
    meta = json.loads((build / "shards" / "sqlite-0001" / "db_meta.json").read_text(encoding="utf-8"))
    meta["guard"] = {"budget_seconds": 600, "budget_statements": {"mut-a": 12}, "driver": "phase3/replay_capped.py"}
    _json(build / "shards" / "sqlite-0001" / "db_meta.json", meta)
    out = tmp_path / "out2"
    report.generate(results, build, out, decisions, questions)
    data = (out / "3.0_data.md").read_text(encoding="utf-8")
    exp32 = (out / "3.2_conditional.md").read_text(encoding="utf-8")
    exp33 = (out / "3.3_divergence.md").read_text(encoding="utf-8")
    exp34 = (out / "3.4_failure.md").read_text(encoding="utf-8")
    summary_text = (out / "summary.md").read_text(encoding="utf-8")
    assert "## 兼容核对与不稳定变异体" in data
    assert "| nondeterministic | 1 |" in data
    assert "| uniq_only | 1 |" in data
    assert "| m | uniq_only | 0 | 1 | 4 |" in data
    assert "稳定子集排除个数（`exclude_stable.json` 长度）：2。" in data
    assert "## 执行预算" in data
    assert "| sqlite-0001 | mut-a | 12 | 600 |" in data
    assert "这些语句算作变异侧未定义（MUT_UNKNOWN）。" in data
    assert "trigger_q：False" in data
    assert "| H | function | 未达到实用幅度 | 证据不足 |" in exp32
    assert "baseline/TLP" in exp32
    assert "| 加权差 | 总权重 | 机会数 |" in exp32 or ("加权差" in exp32 and "总权重" in exp32 and "机会数" in exp32)
    assert "完整表见 `phase3/results/v1/32_support.csv`（共 1 行）。" in exp32
    assert "runs.P" not in exp33
    assert "缺失：P" in exp33
    assert "主结果判定：未达到实用幅度。" in exp34
    assert "范围检查：direction_reversals 中为 true 的项：R。最终结论：依赖样本范围。" in exp34
    assert "| R | 0.200 | [0.100, 0.300] | 4 | 支持继续 |" in exp34
    assert "| P | -0.200 | [-0.300, -0.100] | 0 | 反向 |" in exp34
    assert "H.counts.query.total（query-only，setup=false）" in summary_text
    assert "F1 11、F2 4" in summary_text
    assert "H.counts.setup.total" in summary_text
    assert "F1 7、F2 9" in summary_text
    assert "3.2：主判定 未达到实用幅度。稳定子集判定：证据不足。是否一致：否。" in summary_text
    assert "3.4：主判定 未达到实用幅度。稳定子集判定：未达到实用幅度。是否一致：是。" in summary_text
    assert "3.3：主判定 实用幅度有较强支持。稳定子集判定：缺失：稳定子集。是否一致：缺失。" in summary_text
    assert "3.1：不适用（3.1 只用归档命中矩阵，不涉及重放稳定性）。" in summary_text
    assert "缺失" not in summary_text.split("3.1：不适用", 1)[1].split("\n", 1)[0]
    assert "## 综合研究结论" in summary_text
    assert "## 重算命令" in data and "## 重算命令" in exp32 and "## 重算命令" in exp34


def test_scope_line_uses_each_cohort_label():
    loaded = {
        "s32": {"cohorts": {
            "H": {"function": {"intersection": {"label": "not_practical"}}},
            "R": {"function": {"intersection": {"label": "not_practical"}}},
            "P": {"function": {"intersection": {"label": "insufficient"}}},
        }},
        "s33": {"runs": {
            "H": {"function": {"conclusions": {"verdict": {"label": "strong_support"}}}},
            "R": {"function": {"main": {"verdict": {"label": "insufficient"}}}},
        }},
        "s34": {
            "H": {"function": {"primary": {"verdict": {"label": "not_practical"}}}},
            "R": {"function": {"primary": {"verdict": {"label": "support"}}}},
            "P": {"function": {"primary": {"verdict": {"label": "reverse"}}}},
        },
    }
    scopes = report.scope_text(loaded)
    assert scopes["3.1"] == "不适用"
    assert scopes["3.2"] == "H 未达到实用幅度；R 未达到实用幅度；P 证据不足"
    assert scopes["3.3"] == "H 实用幅度有较强支持；R 证据不足；P 缺失：label"
    assert scopes["3.4"] == "H 未达到实用幅度；R 支持继续；P 反向"


def test_stability_line_for_31_does_not_say_missing():
    lines = report.stability_lines({"label31": "证据不足", "label32": "not_practical", "label33": None, "label34": None}, {})
    assert lines[0] == "3.1：不适用（3.1 只用归档命中矩阵，不涉及重放稳定性）。"
    assert "缺失" not in lines[0]


def test_decision_preview_keeps_date_subject_and_60_chars():
    line = "| 2026-12-16 | 3.0 重放 | " + ("甲" * 80) + " | 理由 |"
    rows = report.decision_preview_rows([line])
    assert rows[0]["日期"] == "2026-12-16"
    assert rows[0]["主题"] == "3.0 重放"
    assert rows[0]["前60字符"] == "甲" * 60
    piped = "| 2026-12-16 | 3.0 重放 | 前文 `a=|b` 后文" + ("乙" * 50) + " | 理由 |"
    preview = report.decision_preview_rows([piped])[0]["前60字符"]
    assert preview.startswith("前文 `a=|b` 后文")
    assert len(preview) == 60
    assert "理由" not in preview


def test_choice_brief_counts_single_oracle_folds():
    rows = [
        {"cohort": "H", "split": "function", "comparison": "intersection", "setup": "false", "fold": "1", "global_oracle": "B", "n_cond_oracles": "1"},
        {"cohort": "H", "split": "function", "comparison": "intersection", "setup": "false", "fold": "0", "global_oracle": "A", "n_cond_oracles": "2"},
        {"cohort": "H", "split": "function", "comparison": "intersection", "setup": "false", "fold": "2", "global_oracle": "A", "n_cond_oracles": "1"},
        {"cohort": "R", "split": "function", "comparison": "intersection", "setup": "false", "fold": "0", "global_oracle": "Z", "n_cond_oracles": "1"},
    ]
    text = report.conditional_choice_brief(rows)
    assert "条件策略只用 1 个 oracle 的折数 2" in text
    assert "A 2 折" in text
    assert "B 1 折" in text
    assert "Z" not in text


def test_main_split_rows_precede_capped_others():
    rows = [{"队列": "H", "切分": "db", "子集": "main", "比较": "C->D"}]
    rows += [{"队列": "H", "切分": "function", "子集": f"s{i}", "比较": "C->D"} for i in range(3)]
    rows += [{"队列": "R", "切分": "db", "子集": f"s{i}", "比较": "C->D"} for i in range(40)]
    shown = report.prioritize_main_split(rows, cap=30)
    assert [row["切分"] for row in shown[:3]] == ["function", "function", "function"]
    assert len(shown) == 33
    assert shown[3]["队列"] == "H" and shown[3]["切分"] == "db"
    kept = report.comparison_rows({"H": {"function": {"both_reached": {"comparisons": {"C->D": {
        "relative": 0.2, "absolute": 0.01, "lo": 0.0, "hi": 0.3, "verdict": {"label": "insufficient"},
    }}}}}})
    assert kept[0]["子集"] == "both_reached"
    assert kept[0]["比较"] == "C->D"


def test_synthesis_templates_read_numbers_and_mark_gaps():
    empty = "\n".join(report.research_conclusion_paragraphs({}, {
        "s31": False, "s32": False, "s33": False, "reach_only": False, "blind_stable": None,
        "asymmetry_focus": False, "memory_candidate": False, "scope_flip": False, "few_samples": False,
    }, None))
    assert "缺失：" in empty
    assert "4,785" not in empty
    assert "8,670" not in empty
    assert "历史矩阵内部（Layer A）" in empty
    assert "没有与当前判定 label 匹配的行。" in empty
    assert "缺失：open_questions.md" in empty
    loaded = {
        "index": {"db1": {}, "db2": {}},
        "plan": {"counts": {"H": 3, "R": 4, "union": 6}},
        "diff": [
            {"tier": "S", "old_killed": "2", "new_killed": "5"},
            {"tier": "killed_by", "old_killed": "9", "new_killed": "0"},
        ],
        "compat_totals": {"databases": 2, "old": {"n": 10, "defined": 9, "killed": 2},
                          "new": {"n": 10, "defined": 8, "killed": 5}},
        "unstable": {"causes": {"nondeterministic": 1, "unexplained": 2, "uniq_only": 3}},
        "support": {"trigger_q": False},
        "metas": [{"guard": {"budget_statements": {"m": 4, "n": 6}}}],
        "s31": {"primary": {
            "pool": "clean", "verdict": "证据不足", "delta": 0.1, "ci_low": -0.2, "ci_high": 0.3,
            "numerator_greedy": 3, "numerator_top": 1,
        }, "contrasts": {"clean": {"all": {"A": {"delta": 0.5}}}}},
        "s32": {"primary": {
            "label": "not_practical", "conditional_per_1000": 1.5, "global_per_1000": 1.0,
            "uniform_per_1000": 2.0, "upper_per_1000": 4.0, "switch_rate": 0.0,
        }},
        "choices": [
            {"cohort": "H", "split": "function", "comparison": "intersection", "setup": "false", "fold": "0",
             "global_oracle": "baseline/TLP", "n_cond_oracles": "1"},
        ],
        "s32_stable": {"primary": {"label": "insufficient", "delta": 4.0, "lo": -1.0, "hi": 9.0}},
        "s33": {"runs": {"H": {"function": {
            "main": {"comparisons": {"C->D": {"relative": 0.25, "lo": 0.1, "hi": 0.4}},
                     "decomposition": {"C->Reach": 0.02, "Reach->Asym": 0.003, "Asym->D": 0.001}},
            "conclusions": {"verdict": {"label": "strong_support"}},
            "blind": {"comparisons": {"C->Blind": {"relative": 0.01, "verdict": {"label": "not_practical"}}}},
            "both_reached": {"comparisons": {"C->D": {"relative": -0.02, "verdict": {"label": "insufficient"}}}},
            "interaction": {"comparisons": {"C->D": {"verdict": {"label": "support"}}}},
        }}}},
        "strata": [{"cohort": "H", "tier": "P", "tier_given_hit": "0.844"}],
        "s34": {
            "conclusion": "依赖样本范围",
            "direction_reversals": {"R": True, "P": False},
            "H": {"F1_dominant": True, "F2_mainly_setup": True, "setup_share_of_F2": 0.608,
                  "function": {"primary": {"point": -0.002, "lo": -0.005, "hi": 0.002, "verdict": {"label": "not_practical"}}}},
            "R": {"function": {"primary": {"point": 0.001, "lo": 0.0, "hi": 0.002, "verdict": {"label": "not_practical"}}}},
            "P": {"function": {"primary": {"point": -0.001, "lo": -0.002, "hi": 0.001, "verdict": {"label": "not_practical"}}}},
        },
    }
    facts = {
        "label31": "证据不足", "label32": "not_practical", "label33": "strong_support", "label34": "not_practical",
        "s31": False, "s32": False, "s33": True, "reach_only": False, "blind_stable": False,
        "asymmetry_focus": False, "memory_candidate": False, "scope_flip": False, "few_samples": False,
    }
    text = "\n".join(report.research_conclusion_paragraphs(
        loaded, facts, "| 2026-12-16 | 3.4 范围规则 | 正文 | 待确认 |\n| 2026-12-16 | 3.2 稳定子集 | 正文 | 待确认 |\n",
    ))
    assert "重放库数 2" in text
    assert "H=3，R=4，并集=6" in text
    assert "killed 旧 2 / 新 5" in text
    assert "nondeterministic=1，unexplained=2，uniq_only=3" in text
    assert "执行预算语句总数 10" in text
    assert "不补 Q" in text
    assert "历史矩阵内部（Layer A）Δ=0.500；用其他函数的互补关系选下一组（Layer B）Δ=0.100，判定 证据不足" in text
    assert "Greedy 覆盖 3，Top 覆盖 1" in text
    assert "条件每千次 1.500" in text and "换选率 0.000" in text
    assert "条件策略只用 1 个 oracle 的折数 1" in text
    assert "baseline/TLP 1 折" in text
    assert "稳定子集判定 证据不足，Δ=4.000" in text
    assert "C→D 相对降幅 0.250" in text
    assert "C→Reach 0.02000，Reach→Asym 0.00300，Asym→D 0.00100" in text
    assert "Blind 相对降幅 0.010，判定 未达到实用幅度" in text
    assert "both_reached 子集 C→D 相对降幅 -0.020，判定 证据不足" in text
    assert "强对照 interaction 子集 C→D 的判定 支持继续" in text
    assert "tier_given_hit=0.844" in text
    assert "最终结论：依赖样本范围" in text
    assert "H 点估计 -0.002" in text and "比例 0.608" in text
    assert "F1 为主，最终结果观测不足。" in text
    assert "把位置分歧保留为历史分析字段" in text
    assert "3.4 范围规则；3.2 稳定子集" in text


def test_md_paragraphs_separates_text_but_keeps_blocks():
    from phase3.report import md_paragraphs
    text = "# T\na\nb\n| x |\n| --- |\n| 1 |\n- i\n- j\n```\nq\nr\n```\nc"
    assert md_paragraphs(text) == "# T\n\na\n\nb\n\n| x |\n| --- |\n| 1 |\n\n- i\n- j\n\n```\nq\nr\n```\nc"
