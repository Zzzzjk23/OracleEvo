# 阶段 0 计划：目标、判定规则和数据格式

2026-12-10 · Junke Zhang

> 阶段 0 已经做完，结果见 [`HANDOFF.md`](HANDOFF.md) 第 5 节。
> 这里是精简版，只留读懂结果要用的定义。任务分解、日程和风险表已删，全文不在本仓库。

## 目标与通过标准

三个实验都只在 SQLite 上做，通过线沿用框架文档「验证计划」中的阶段 0，并补上程序可判的定义。

| 实验 | 要回答的问题 | 通过线 | 未通过时 |
| --- | --- | --- | --- |
| 0.1 真实 bug 语料 | 能否得到足够多带出错版、修复版、最小用例、修复补丁的逻辑 bug | ≥ 50 个 bug 通过复现验收（T3） | 扩大来源；仍不足则在检查点讨论是否换 bug 更多的 DBMS |
| 0.2 参考语义覆盖面 | 独立于 SQLite 的参考求值器，能否算出最小用例的正确答案 | 在留出集上覆盖率 ≥ 50%（定义见 0.2 一节） | 证伪器的结论只能标为「疑似」，退回多 DBMS 投票 |
| 0.3 证明器覆盖面 | 现有 oracle 写成模板对后，证明器能否证出等价 | 正例中 ≥ 60% 被至少一个证明器判为等价，且负对照无一被判为等价 | 候选 oracle 主要靠推断 Pre 和影子运行，慢回路变贵 |

0.3 的「≥ 60%」是对原文「大部分能证出」的操作化，可在检查点 C3 调整。

**范围内**

- 只收逻辑 bug，即查询返回了错误结果。崩溃、报错、挂起、性能问题都不收。
- 顺手记录阶段 1 要用的字段：修复补丁改动的文件和函数、发现 bug 的 oracle、来源类型。这些现在采集几乎零成本，事后补很贵。
- 记录每个 bug 的来源类型，因为 SQLancer 收录的 bug 天然能被现有 oracle 抓到，阶段 1 的「缺口非空」实验需要另外两类：用户报告的结果错误、只被新一代 oracle 抓到的 bug。

## 任务编号

日志和脚本里用到的编号：T0 环境；T1 采集候选；T2 构建版本；T3 复现与验收；T4 补丁、特征与划分；T5 评测框架；T6 自写求值器 R2；T7 留出集评测；T8 证明器准备；T9 证明器运行；T10 汇总。C1–C4 是四个停下来等人确认的检查点。

## 0.1 真实 bug 语料

### 来源（T1）

按下面的顺序采集，每条候选都记下来源类型 `source` 和发现它的 oracle `found_by`。

1. **sqlancer/bugs。** 读取仓库里的 [bugs.json](https://github.com/sqlancer/bugs)。每条记录有 `dbms`、`oracle`、`status`、`test`（SQL 语句列表）、`links`（其中 `fix`、`fix1`… 是修复提交链接，`bugtracker` 是工单链接）等字段。筛选条件：`dbms` 为 SQLite；`oracle` 为 PQS、NoREC 或 TLP 及其子类（如 `TLP (aggregate)`）；`status` 以 fixed 开头，但排除 `fixed (in documentation)` 和 `closed (not a bug)`；`links` 里有修复链接。我粗略数过，SQLite 下这三类 oracle 的条目约 90 多条，以 PQS 和 NoREC 为主，精确数字以脚本统计为准。
2. **SQLite 提交历史。** 在 Git 镜像里按提交信息搜索修复结果错误的提交，关键词如 `forum post`、`incorrect result`、`wrong answer`、`ticket`。这类修复通常会在 `test/*.test` 里新增 `do_execsql_test` 回归测试，里面同时有 SQL 和预期结果，直接抽出来当用例和预期。只看 2019 年及以后的提交；如果 C1 时候选不够，再往前扩。
3. **论文公开的 bug 列表。** 检查 [EET](https://github.com/JZuming/EET)（OSDI 2024）、[CODDTest](https://arxiv.org/abs/2501.11252)（SIGMOD 2025）、SQLRight、SQLaser 等论文的仓库或正文，只收 SQLite 下有论坛帖或修复提交链接的条目。
4. **去重。** 同一个修复提交只算一个 bug，多个用例都保留为该 bug 的变体。

### 出错版和修复版怎么定（T2）

用 `fossil_index.tsv` 把修复链接映射到 Git 提交。修复版 = 该提交；出错版 = 它的第一父提交。修复分散在多个提交（`fix1`、`fix2`…）时，修复版取最后一个，出错版取第一个的第一父提交，并在记录里注明。

### 怎样算复现成功（T3）

在出错版和修复版上分别运行用例，规范化后比较输出。**同时满足以下三条才算复现成功：**

1. 出错版和修复版至少在一条查询上的输出不同。
2. 修复版的输出与来源记录的预期一致。预期取自用例注释或回归测试的预期结果；来源没写预期时，对 oracle 类 bug 重算一遍 oracle 关系，要求它在修复版上成立、在出错版上不成立。
3. 两个版本各连跑 3 次，结果稳定。

第 2 条无法自动判定的，进入「待人工确认」清单，在 C2 由人确认后才计入，总数不超过语料的 10%。

### 划分（T4）

按修复日期排序，较早的一半为开发集，较晚的一半为留出集。

## 0.2 参考语义覆盖面

参考语义是证伪器的裁判：在约简后的小数据库上，独立于 SQLite 算出查询的正确答案。0.2 测它能覆盖多大比例的真实 bug 用例，只有独立于被测系统的求值器才计入通过线。

**覆盖率的定义**

对集合 S 中每个复现成功的 bug，如果求值器 E 同时满足下面两条，就算 E「覆盖」了它：

1. 能执行用例中的全部语句（建表、插数、建视图、查询），不报「不支持」。建索引语句不影响语义，求值器可以直接忽略。
2. 对出错版与修复版有分歧的那条查询，E 的规范化结果等于修复版的结果。

覆盖率 = 被覆盖的 bug 数 ÷ |S|。不覆盖的再分两类：**不支持**（功能缺口）和**算错**（与修复版不一致）。算错的逐条分诊为：求值器自身的错、SQLite 的特殊语义没实现、修复版本身仍不对（用更新的版本核对）。

**候选求值器**

| 编号 | 求值器 | 是否独立于 SQLite | 用途 |
| --- | --- | --- | --- |
| R0 | 降优化的 SQLite：修复版 CLI 执行 `.testctrl optimizations 0xffffffff` 关闭全部可关的优化，并去掉建索引语句 | 否 | 对照组，估计覆盖率上限；不计入通过线 |
| R1 | sqlglot 自带的 Python 执行器，按标准 SQL 在内存表上执行 | 是 | 现成工具的基线，预期覆盖率低 |
| R2 | 自研 `refsem`：用 sqlglot 解析 SQLite 方言，自写求值器，按 SQLite 文档实现类型亲和、比较规则、NULL 三值逻辑、BINARY/NOCASE/RTRIM 排序规则等 | 是 | 主候选，计入通过线 |
| R3 | 多 DBMS 投票：用 sqlglot 把用例转成 DuckDB 方言执行 | 是 | 回退方案的现状估计，只测不改进 |

R0 的注意事项：新版 CLI 若提示 `.testctrl` 需要 `--unsafe-testing`，就在启动时加上这个参数；各版本可关闭的优化位不同，掩码以该版本 `sqliteInt.h` 为准。

R0 顺带测一项：**出错版在关闭全部优化后能否算对**。这个数字回答「优化开/关对比」这个廉价基线能覆盖多少真实 bug，阶段 1 和后续比较都要用到。

留出集只跑一次：先冻结代码并打标签，再运行。

## 0.3 证明器覆盖面

把现有 oracle 写成「模板对」（两条应当等价的查询），用谓词池实例化后送证明器，统计能证出等价的比例。现有证明器大多不支持抽象谓词，所以模板里的谓词位 `{P}` 用一组具体谓词替换，而不是直接送抽象形式。

**模板目录**（`prover/templates/*.yaml`）

| 家族 | 正例：应当等价 | 负对照：不应等价 |
| --- | --- | --- |
| TLP-WHERE | `SELECT * FROM t0` 与三个分区 `WHERE {P}`、`WHERE NOT ({P})`、`WHERE ({P}) IS NULL` 的 `UNION ALL` | 去掉 `IS NULL` 分区 |
| TLP-DISTINCT | `SELECT DISTINCT c0 FROM t0` 与三分区 `UNION ALL` 后再 `DISTINCT` | 三分区改用 `UNION ALL` 但外层不去重 |
| TLP-聚合 | `MAX`、`MIN`、`SUM`、`COUNT(*)` 分别对全表计算，与先对三分区各算一次再合并 | `AVG` 对三分区的 `AVG` 再取 `AVG` |
| NoREC | `SELECT COUNT(*) FROM t0 WHERE {P}` 与 `SELECT COALESCE(SUM(CASE WHEN {P} THEN 1 ELSE 0 END), 0) FROM t0` | 去掉 `COALESCE`：空表时一边是 0、一边是 NULL |
| EET 类表达式变换 | 表达式 `e` 与 `CASE WHEN TRUE THEN e END`；`e` 与 `CASE WHEN {P} THEN e ELSE e END`；`WHERE {P}` 与 `WHERE NOT (NOT ({P}))` | `WHERE c0 = c0` 与不带 `WHERE`：c0 为 NULL 的行被过滤 |
| 常量传播（CODDTest 类） | `WHERE c0 = 5 AND {P(c0)}` 与 `WHERE c0 = 5 AND {P(5)}` | — |
| 通用陷阱 | — | `ORDER BY c0 LIMIT 1` 与 `MIN(c0)`；`NOT IN` 子查询与 `NOT EXISTS`；`COUNT(c0)` 与 `COUNT(*)` |

CODDTest 的常量折叠依赖某个具体的数据库状态，不是对所有数据库都成立的等价。写不成全称等价的 oracle，记为「不可表达」，单独报告，不进分母。常量传播模板在 SQLite 下可能受类型亲和影响，标为「方言敏感」。

测了三个证明器：[SQLSolver](https://github.com/SJTU-IPADS/SQLSolver) 和 [QED](https://github.com/qed-solver) 是完全证明器，VeriEQL（[artifact](https://zenodo.org/records/10795614)）做有界验证、可给反例。每个被判为 EQ 的对，还要在 200 个随机小数据库上用 SQLite 实际执行，结果不同的单独列出。

## 数据格式

每个复现成功的 bug 占一个目录 `corpus/bugs/<bug-id>/`，bug-id 形如 `sqlite-0001`，按修复日期编号。

```
corpus/bugs/sqlite-0001/
├── bug.yaml        # 元数据，见下
├── test.sql        # 最小用例（含建表、插数、查询）
├── expected.txt    # 修复版的规范化输出
├── buggy.txt       # 出错版的规范化输出
├── fix.patch       # src/ 与 ext/ 下的修复改动
└── build.log       # 两个版本的构建日志摘要
```

`bug.yaml` 的字段：

```yaml
id: sqlite-0001
title: "COLLATE NOCASE index on a WITHOUT ROWID table malfunctions"
source:                      # 来源类型与链接，可多条
  - kind: sqlancer-bugs      # sqlancer-bugs | git-log | paper | forum
    url: https://github.com/sqlancer/bugs
found_by: PQS                # PQS | NoREC | TLP | EET | CODDTest | user | unknown
report_url: <工单或论坛帖 URL>
fix:
  fossil: [1b1dd4d48cd79a58] # 来源给出的 Fossil 哈希（前缀）
  git_fixed: <sha>
  git_buggy: <sha>           # git_fixed 的第一父提交
  date: <修复提交日期>
build:
  flags: []                  # 额外编译选项
repro:
  status: reproduced         # reproduced | not_reproduced | build_failed | excluded | needs_human
  diverging_query: 5         # 第几条语句出现分歧
  expected_from: source      # source | regression-test | oracle-recheck | human
  stable_runs: 3
patch:
  files: [<改动的文件>]
  functions: [<改动的函数>]
features: [without_rowid, collate_nocase, index]
split: dev                   # dev | heldout
notes: ""
```

`corpus/candidates.jsonl` 每行一条候选，字段是 `bug.yaml` 的子集：`title`、`source`、`found_by`、`report_url`、`fix.fossil`、`test`（语句列表或用例位置）、`expected_hint`（来源里写的预期，可空）。

`refsem/results/<evaluator>_<split>.csv` 的列：`bug_id, evaluator, split, status, evaluator_output, fixed_output, diagnosis`。其中 `status` 取 covered、unsupported、wrong 三者之一，`diagnosis` 只对 wrong 填写。

`prover/results/results.csv` 的列：`instance_id, family, template_id, predicate_id, schema_variant, polarity, prover, verdict, seconds, sqlite_check, note`。其中 `polarity` 取 positive 或 negative；`sqlite_check` 只对判为 EQ 的对填写，取 agree 或 differs。
