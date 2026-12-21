# T1 候选统计（检查点 C1）

重算命令：`make candidates`。本文件由 `tools/collect_candidates.py` 生成。

候选总数（按修复提交去重后）：**577**；C1 门槛 80，达到。非 sqlancer/bugs 来源 495 条。

## source × found_by

多来源的候选按优先级 sqlancer-bugs > paper > git-log 归到一行。

| source | unknown | NoREC | PQS | EET | TLP | CODDTest | 合计 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| sqlancer-bugs | 0 | 37 | 42 | 0 | 3 | 0 | 82 |
| paper | 2 | 8 | 0 | 8 | 1 | 2 | 21 |
| git-log | 474 | 0 | 0 | 0 | 0 | 0 | 474 |
| 合计 | 476 | 45 | 42 | 8 | 4 | 2 | 577 |

## 来源重叠

| 来源组合 | 候选数 |
| --- | --- |
| git-log | 474 |
| sqlancer-bugs+git-log | 37 |
| sqlancer-bugs | 31 |
| paper+git-log | 16 |
| sqlancer-bugs+paper | 10 |
| paper | 5 |
| sqlancer-bugs+paper+git-log | 4 |

## 修复年份

| 年份 | 候选数 |
| --- | --- |
| 2019 | 113 |
| 2020 | 29 |
| 2021 | 28 |
| 2022 | 39 |
| 2023 | 52 |
| 2024 | 24 |
| 2025 | 28 |
| 2026 | 264 |

## 各来源输入

| 来源 | 合并前条目 | 合并前丢弃 |
| --- | --- | --- |
| sqlancer-bugs | 84 | 0 |
| paper | 42 | 1 |
| git-log | 531 | 0 |

## 提交历史筛选漏斗

| 步骤 | 提交数 |
| --- | --- |
| commits | 12600 |
| with_signal | 1844 |
| touches_engine | 1454 |
| candidates | 531 |
| candidates (report-link) | 518 |
| excluded: corrupt-database | 18 |
| excluded: no new execsql query test | 705 |
| excluded: hang/performance | 25 |
| excluded: crash/memory | 175 |
| candidates (explicit) | 13 |

## 质量提示

- 仅来自提交历史的候选中，提交信息明确写了「结果错误」的有 12 条，其余 462 条只是引用了报告并带查询回归测试，其中会混有非逻辑 bug，要靠 T3 的复现规则筛掉。
- 有 26 条候选与别的候选引用了同一份报告（共 12 份报告），可能是同一 bug 的后续修复；按计划「同一修复提交算一个」没有合并。

## 丢弃项

| 来源 | 条目 | 原因 |
| --- | --- | --- |
| paper:EET | Incorrect results caused by nested JOIN table | no fix commit: source gives none and no commit message cites the report |
| paper:SQLRight | WITHOUT ROWID with DESC | no test case or location: 0564cc2601 |
| paper:SQLRight | mixed table name and CTE | no test case or location: 1168f81092 |
