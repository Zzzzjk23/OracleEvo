# T2 构建结果

重算命令：`make build-candidates`。本文件由 `tools/build_candidates.py` 生成。

| 项目 | 数量 |
| --- | --- |
| 候选 | 577 |
| 两个版本都构建成功 | 577 |
| build_failed | 0 |
| 候选构建失败率 | 0.0%（风险线 20%，未超过） |
| 需要构建的不同版本（提交 + 编译选项） | 1060 |
| 构建失败的版本 | 0 |
| 重试后才成功的版本 | 0 |
| 用了额外编译选项的候选 | 71 |
| 版本取法有备注的候选（多个修复提交、合并提交） | 13 |

## 按修复年份

| 年份 | 成功 | build_failed |
| --- | --- | --- |
| 2019 | 113 | 0 |
| 2020 | 29 | 0 |
| 2021 | 28 | 0 |
| 2022 | 39 | 0 |
| 2023 | 52 | 0 |
| 2024 | 24 | 0 |
| 2025 | 28 | 0 |
| 2026 | 264 | 0 |

## 额外编译选项

| 选项 | 候选数 |
| --- | --- |
| SQLITE_ENABLE_FTS5 | 44 |
| SQLITE_ENABLE_RTREE | 18 |
| SQLITE_ENABLE_FTS4 | 8 |
| SQLITE_ENABLE_SORTER_REFERENCES | 2 |
| SQLITE_ENABLE_GEOPOLY | 2 |
| SQLITE_ENABLE_HIDDEN_COLUMNS | 1 |
