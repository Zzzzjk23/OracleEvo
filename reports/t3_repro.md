# T3 复现结果

重算命令：`make reproduce`。本文件由 `tools/reproduce.py` 生成。

复现成功 **321** / 577 条候选（通过线 ≥ 50）；其中非 sqlancer/bugs 来源 251 个。
待人工确认 11 条；按「不超过语料 10%」最多可计入 35 条。

## 按来源

| 来源 | reproduced | needs_human | excluded | not_reproduced |
| --- | --- | --- | --- | --- |
| git-log | 234 | 5 | 68 | 167 |
| sqlancer-bugs | 70 | 6 | 0 | 6 |
| paper | 17 | 0 | 0 | 4 |

## 按发现方式

| found_by | reproduced | needs_human | excluded | not_reproduced |
| --- | --- | --- | --- | --- |
| unknown | 236 | 5 | 68 | 167 |
| PQS | 37 | 4 | 0 | 1 |
| NoREC | 35 | 1 | 0 | 9 |
| TLP | 3 | 1 | 0 | 0 |
| EET | 8 | 0 | 0 | 0 |
| CODDTest | 2 | 0 | 0 | 0 |

## 按修复年份

| 年份 | reproduced | needs_human | excluded | not_reproduced |
| --- | --- | --- | --- | --- |
| 2019 | 77 | 5 | 13 | 18 |
| 2020 | 16 | 1 | 4 | 8 |
| 2021 | 19 | 0 | 0 | 9 |
| 2022 | 25 | 0 | 5 | 9 |
| 2023 | 26 | 2 | 12 | 12 |
| 2024 | 19 | 0 | 0 | 5 |
| 2025 | 21 | 1 | 2 | 4 |
| 2026 | 118 | 2 | 32 | 112 |

## 预期结果取自哪里（仅复现成功）

| 依据 | 数量 |
| --- | --- |
| regression-test | 253 |
| source | 63 |
| oracle-recheck | 5 |

## 未计入的原因

| 状态 | 原因 | 数量 |
| --- | --- | --- |
| excluded | only the buggy version raises an error | 46 |
| excluded | buggy version crashes or times out | 19 |
| excluded | only the fixed version raises an error | 3 |
| needs_human | source gives no machine-checkable expected result | 6 |
| needs_human | versions differ only outside the statements the source gives a result for | 4 |
| needs_human | cannot evaluate the regression test's expected result | 1 |
| not_reproduced | both versions give the same output | 117 |
| not_reproduced | query fails in both versions | 51 |
| not_reproduced | no executable test case could be extracted | 4 |
| not_reproduced | output differs between 3 runs of the same version | 3 |
| not_reproduced | fixed version fails on the regression query | 1 |
| not_reproduced | fixed output does not match the regression test's expected result | 1 |
