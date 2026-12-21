# 分歧信号第 0 步：抓到变异体是否要求两边执行不对称

重算：`mingw32-make divergence`（不调用模型）。本文件由 `phase2/divergence.py report` 生成。判定方法跑之前定在 `logs/decisions.md`（2026-12-13「分歧信号第 0 步」）。

基线 SQLite `693d3460f96a`，合并源码用 gcc `-O0 -g -fsanitize-coverage=trace-pc` 插桩。变异体 378 个（任务卡变异体考题），对应到基本块的 377 个；开发集库 93 个；oracle 为六个现有 oracle 加 2.1 开启思考四组的 187 个候选，查询池与任务卡变异体打分相同。

分级（每个在基线上成立的、去重后的改写对 × 变异体）：**N** 两边都没执行变异位置；**S** 两边都执行，各基本块计数完全相同；**C** 两边都执行、计数不同；**P** 只有一边执行。不对称 = P 或 C。

## 结论

**第 0 步未通过。**

| 检验 | 通过线 | 结果 | 判定 |
| --- | --- | --- | --- |
| 一：被抓到的改写对里不对称的比例（建库阶段没有执行变异位置的情形） | ≥ 90%，且 ≥ 30 对、≥ 10 个变异体 | 537464/642280 = 83.7%，223 个变异体 | 不满足 |
| 二：现有 oracle 都抓不到的变异体里，两边在变异位置上从不不对称的比例 | ≥ 50% | 34/152 = 22.4% | 不满足 |

检验二去掉了现有 oracle 一个成立改写对都没有的变异体 0 个。

## 各级的抓到率

「有定义」= 变异体上两边都不报错；抓到率 = 抓到 / 有定义。

| 级 | 建库阶段没执行：改写对 | 有定义 | 抓到 | 抓到率 | 建库阶段执行过：改写对 | 有定义 | 抓到 | 抓到率 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| N | 25809751 | 25728978 | 32200 | 0.1% | 7955690 | 7461571 | 10896 | 0.1% |
| S | 2951434 | 2929031 | 72616 | 2.5% | 6892240 | 6414069 | 55130 | 0.9% |
| C | 1842672 | 1803136 | 126204 | 7.0% | 6065828 | 5686969 | 208237 | 3.7% |
| P | 2215036 | 2176198 | 411260 | 18.9% | 1878543 | 1711648 | 419856 | 24.5% |

## 次要结果（只描述，不判定）

- 检验一只把 P 算作不对称：411260/642280 = 64.0%。
- 检验一把建库阶段执行过变异位置的情形也算进来：1165557/1336399 = 87.2%。
- 检验二只把 P 算作不对称：65/152 = 42.8%。
- 对照：现有 oracle 抓到的变异体在现有 oracle 改写对上的状态：asym 201，sym_only 24。

### 现有 oracle 都抓不到的变异体：按函数

「两边从不不对称」= 在现有 oracle 的全部成立改写对上只有 N 或 S；「有不对称但没抓到」= 至少一对是 P 或 C。

| 函数 | 变异体 | 两边从不不对称 | 有不对称但没抓到 | 没有成立的改写对 |
| --- | --- | --- | --- | --- |
| `sqlite3AtoF` | 27 | 5 | 22 | 0 |
| `sqlite3ExprCodeTarget` | 24 | 6 | 18 | 0 |
| `sqlite3ExprCollSeq` | 17 | 0 | 17 | 0 |
| `computeNumericType` | 14 | 0 | 14 | 0 |
| `resolveExprStep` | 12 | 2 | 10 | 0 |
| `sqlite3DeleteFrom` | 10 | 10 | 0 | 0 |
| `substExpr` | 5 | 0 | 5 | 0 |
| `allocateIndexInfo` | 5 | 0 | 5 | 0 |
| `sqlite3GenerateConstraintChecks` | 5 | 5 | 0 | 0 |
| `sqlite3Select` | 4 | 1 | 3 | 0 |
| `convertToWithoutRowidTable` | 4 | 4 | 0 | 0 |
| `exprAnalyze` | 3 | 0 | 3 | 0 |
| `constructAutomaticIndex` | 3 | 0 | 3 | 0 |
| `sqlite3ExprAnd` | 3 | 1 | 2 | 0 |
| `sqlite3ExprAffinity` | 2 | 0 | 2 | 0 |
| `impliesNotNullRow` | 2 | 0 | 2 | 0 |
| `sqlite3GenerateIndexKey` | 2 | 0 | 2 | 0 |
| `selectInnerLoop` | 1 | 0 | 1 | 0 |
| `sqlite3CodeSubselect` | 1 | 0 | 1 | 0 |
| `sqlite3ExprCodeIN` | 1 | 0 | 1 | 0 |
| `generateSortTail` | 1 | 0 | 1 | 0 |
| `whereLoopAddBtreeIndex` | 1 | 0 | 1 | 0 |
| `whereUsablePartialIndex` | 1 | 0 | 1 | 0 |
| `flattenSubquery` | 1 | 0 | 1 | 0 |
| `pushDownWhereTerms` | 1 | 0 | 1 | 0 |
| `optimizeAggregateUseOfIndexedExpr` | 1 | 0 | 1 | 0 |
| `sqlite3ExprImpliesNonNullRow` | 1 | 0 | 1 | 0 |

### 现有六个 oracle 各自的分级抓到率（全部库，含建库阶段执行过的）

| oracle | N：抓到/有定义 | S：抓到/有定义 | C：抓到/有定义 | P：抓到/有定义 |
| --- | --- | --- | --- | --- |
| CountWrap | 46/150825 | 35/37272 | 13/1623 | 262/9629 |
| DistinctUnion | 60/136744 | 36/452 | 664/49368 | 5048/12971 |
| EET | 423/360812 | 1268/171605 | 1324/35693 | 3982/24771 |
| NoREC | 302/120060 | 845/44114 | 827/11833 | 2626/14110 |
| SubqueryBarrier | 36/260843 | 736/113983 | 261/6420 | 883/14607 |
| TLP | 710/118207 | 188/1210 | 3248/44996 | 8214/32553 |

### 两边执行相同（N 或 S）却被抓到的例子（建库阶段没执行变异位置的，最多 10 个）

- `r3__free__generateSortTail__4`（`generateSortTail` 第 154819 行，S，库 sqlite-0001，计数 [[2], [2]]）
  - `SELECT CAST(qa."c" AS TEXT), (qa."c" IS NOT NULL) AND (qa."c" BETWEEN 3 AND 3) FROM (SELECT * FROM "t1" ORDER BY 1) AS qa`
  - `SELECT CAST(qa."c" AS TEXT), likely((qa."c" IS NOT NULL) AND (qa."c" BETWEEN 3 AND 3)) FROM (SELECT * FROM "t1" ORDER BY 1) AS qa`
- `r3__free__generateSortTail__4`（`generateSortTail` 第 154819 行，S，库 sqlite-0001，计数 [[2], [2]]）
  - `SELECT CAST(qa."c" AS TEXT), (SELECT __oracle_right_7f3a.__oracle_b FROM (SELECT 1 AS __oracle_a) AS __oracle_left_7f3a LEFT JOIN (SELECT 1 AS __oracle_b) AS __oracle_right_7f3a ON (qa."c" IS NOT NULL`
  - `SELECT CAST(qa."c" AS TEXT), CASE WHEN (qa."c" IS NOT NULL) AND (qa."c" BETWEEN 3 AND 3) THEN 1 ELSE NULL END AS __oracle_probe_7f3a FROM (SELECT * FROM "t1" ORDER BY 1) AS qa`
- `r3__free__generateSortTail__4`（`generateSortTail` 第 154819 行，S，库 sqlite-0001，计数 [[2], [2]]）
  - `SELECT CAST(qa."c" AS TEXT), (SELECT 1 FROM (SELECT * FROM "t1" ORDER BY 1) AS qa ORDER BY 1 LIMIT 1 OFFSET 9223372036854775807) AS extra FROM (SELECT * FROM "t1" ORDER BY 1) AS qa`
  - `SELECT CAST(qa."c" AS TEXT), NULL AS extra FROM (SELECT * FROM "t1" ORDER BY 1) AS qa`
- `r3__free__sqlite3ExprCodeIN__2`（`sqlite3ExprCodeIN` 第 119551 行，S，库 sqlite-0001，计数 [[1, 1, 0, 1], [1, 1, 0, 1]]）
  - `SELECT COALESCE(SUM(CASE WHEN qb."b" IN (8, 'a') THEN 1 ELSE 0 END), 0) FROM "t1" AS qa FULL JOIN "t1" AS qb ON 0`
  - `SELECT count(*) FROM "t1" AS qa FULL JOIN "t1" AS qb ON 0 WHERE qb."b" IN (8, 'a')`
- `r3__free__sqlite3ExprCodeIN__2`（`sqlite3ExprCodeIN` 第 119551 行，S，库 sqlite-0001，计数 [[1, 1, 0, 1], [1, 1, 0, 1]]）
  - `SELECT qb."c" FROM "t1" AS qa FULL JOIN "t1" AS qb ON 0 WHERE (SELECT COUNT(*) WHERE qb."b" IN (8, 'a')) > 0`
  - `SELECT qb."c" FROM "t1" AS qa FULL JOIN "t1" AS qb ON 0 WHERE qb."b" IN (8, 'a')`
- `r3__free__sqlite3ExprCodeIN__2`（`sqlite3ExprCodeIN` 第 119551 行，S，库 sqlite-0001，计数 [[1, 1, 0, 1], [1, 1, 0, 1]]）
  - `SELECT qb."c" FROM "t1" AS qa FULL JOIN "t1" AS qb ON 0 WHERE EXISTS (SELECT 1 WHERE qb."b" IN (8, 'a'))`
  - `SELECT qb."c" FROM "t1" AS qa FULL JOIN "t1" AS qb ON 0 WHERE qb."b" IN (8, 'a')`
- `sqlite3ExprCodeTarget#001`（`sqlite3ExprCodeTarget` 第 120460 行，S，库 sqlite-0001，计数 [[1], [1]]）
  - `SELECT qa."b" + 0 FROM "t1" AS qa LEFT JOIN "t1" AS qb ON 1 WHERE (qa."b" <> '') AND 1`
  - `SELECT qa."b" + 0 FROM "t1" AS qa LEFT JOIN "t1" AS qb ON 1 WHERE qa."b" <> ''`
- `sqlite3ExprCodeTarget#001`（`sqlite3ExprCodeTarget` 第 120460 行，S，库 sqlite-0001，计数 [[1], [1]]）
  - `SELECT count(*) FROM "t1" AS qa LEFT JOIN "t1" AS qb ON 0`
  - `SELECT count(*) FROM (SELECT typeof(qb."b"), qb."b" FROM "t1" AS qa LEFT JOIN "t1" AS qb ON 0)`
- `sqlite3ExprCodeTarget#001`（`sqlite3ExprCodeTarget` 第 120460 行，S，库 sqlite-0001，计数 [[1], [1]]）
  - `SELECT count(*) FROM "t1" AS qa, "t1" AS qb`
  - `SELECT count(*) FROM (SELECT typeof(qa."a"), qa."a" FROM "t1" AS qa, "t1" AS qb)`
- `generateSortTail#028`（`generateSortTail` 第 154761 行，S，库 sqlite-0001，计数 [[1], [1]]）
  - `SELECT *, 'integer', 'integer' FROM (SELECT * FROM "t1" ORDER BY 1) AS qa`
  - `SELECT *, typeof(CAST('1.0' AS NUMERIC)), typeof(CAST('2.0' AS NUMERIC)) FROM (SELECT * FROM "t1" ORDER BY 1) AS qa`

## 事后分析（看到结果后加，不改判定）

**1. 现有 oracle 的标签已修正。** 第一次汇总（提交 526b111）用的旧标签少算了现有 oracle 的抓到：旧的 gap 阶段（`mutant_probe.py gap`）把一个库的全部改写放进一个进程，变异体只要在其中一条查询上崩溃或挂起，整个库就被跳过。当时抽查只在本次重算里出现的 112 个（现有 oracle，变异体）抓到对中的 8 个，在同一个库上用旧方法重跑，进程状态：crash 8（`phase2/results/divergence/gap_check.json`，由 `check-gap` 用修正前的标签生成）。gap 阶段改用 `rescore.run_queries`（崩溃时对半拆开）并重新生成卡片后，本报告的检验二和有效性核对都用修正后的标签。修正前检验二为 34/177 = 19.2%（重算：检出提交 526b111 后 `python phase2/divergence.py report`）。

**2. N 级的抓到来自续行上的 `&&`/`||` 变异。** 变异指令一次都没执行就不可能改变结果，所以 N 级的抓到说明变异位置漏掉了真正变了的指令。它们几乎都在下表的「续行上的 `&&`/`||`」一类：多行条件的续行上，短路跳转的指令记在上一行，不在变异位置里。其余各类的 N 级合计 32 对，说明那里的位置对应基本没有漏。去掉这一类后，检验一为 490774/559949 = 87.6%，仍低于 90%。

被抓到的改写对（建库阶段没执行变异位置的情形）按变异类别分级：

| 变异类别 | 被抓到的改写对 | N | S | C | P | 不对称（P 或 C） |
| --- | --- | --- | --- | --- | --- | --- |
| 机械：其他（比较符、常量、单行内的逻辑运算） | 236347 | 0.0% | 14.4% | 22.8% | 62.8% | 85.6% |
| 机械：整个 if 条件取反 | 157341 | 0.0% | 10.4% | 16.8% | 72.8% | 89.6% |
| 机械：续行上的 &&/|| | 82331 | 39.1% | 4.2% | 16.3% | 40.4% | 56.7% |
| 模型改写 | 166261 | 0.0% | 11.3% | 19.5% | 69.2% | 88.7% |

**3. 按函数差别很大。** 去掉 N 级（第 2 条的计量盲区）后，被抓到的改写对里不对称的比例，最高的 `sqlite3ExprImpliesNonNullRow`、`sqlite3ExprCompare` 为 99.9%、99.8%，最低的 `computeNumericType`、`sqlite3AtoF` 只有 18.8%、68.4%。下表只列被抓到的改写对 ≥ 3000 的函数。

| 函数 | 被抓到的改写对 | N | S | C | P | 不对称（P 或 C） |
| --- | --- | --- | --- | --- | --- | --- |
| `disableUnusedSubqueryResultColumns` | 155449 | 0.0% | 14.6% | 21.8% | 63.5% | 85.4% |
| `sqlite3ExprImpliesNonNullRow` | 135720 | 0.0% | 0.1% | 23.1% | 76.8% | 99.9% |
| `whereUsablePartialIndex` | 77301 | 38.9% | 0.6% | 18.5% | 42.0% | 60.5% |
| `generateSortTail` | 74791 | 0.0% | 11.6% | 11.9% | 76.5% | 88.4% |
| `substExpr` | 42153 | 3.7% | 9.7% | 20.1% | 66.6% | 86.6% |
| `resolveExprStep` | 33540 | 0.0% | 6.9% | 15.0% | 78.1% | 93.1% |
| `computeNumericType` | 22015 | 0.0% | 81.2% | 8.8% | 10.0% | 18.8% |
| `sqlite3AtoF` | 21597 | 0.0% | 31.6% | 10.0% | 58.3% | 68.4% |
| `sqlite3ExprCodeIN` | 15885 | 0.0% | 12.4% | 18.9% | 68.8% | 87.6% |
| `sqlite3ExprCodeTarget` | 15186 | 0.2% | 17.1% | 25.2% | 57.5% | 82.7% |
| `whereLoopAddAll` | 10794 | 0.0% | 9.6% | 52.1% | 38.3% | 90.4% |
| `sqlite3ExprCompare` | 8369 | 0.0% | 0.2% | 30.9% | 68.9% | 99.8% |
| `impliesNotNullRow` | 5796 | 0.0% | 5.2% | 7.4% | 87.5% | 94.8% |
| `constructAutomaticIndex` | 5393 | 0.0% | 6.2% | 16.4% | 77.4% | 93.8% |
| `sqlite3WhereCodeOneLoopStart` | 5225 | 0.0% | 17.9% | 27.2% | 54.9% | 82.1% |
| `isLikeOrGlob` | 4849 | 0.0% | 21.9% | 15.6% | 62.5% | 78.1% |
| `exprCommute` | 3056 | 0.0% | 19.0% | 11.7% | 69.3% | 81.0% |

解读（未经检验）：对算值的代码（如 `computeNumericType`、`sqlite3AtoF`），两边常常以同样的次数执行出错的那一行，差别出在算出来的值随后被怎样使用（比较、取布尔值、输出）。分歧在下游，不在出错的位置。SQLite 又是编译器：代码生成函数在两边执行次数相同，但调用参数（跳转目标、遇到 NULL 时去哪）不同，生成的字节码在两边的执行就不同。这两种情况基本块计数都看不出来。

## 有效性核对

- 变异位置没有对应到任何基本块的变异体：1 个，不参与分析（mech2:sqlite3ExprAffinity#000）。
- 打点开销不一致的批次：正序 0/5026，倒序 0/5026；扣除开销后出现负数的槽位：0 次。
- 插桩版查询结果与基线不同：0 条次；插桩版上单条也跑不完的查询：0 条次。
- 正序、倒序在变异位置上计数不一致（或缺失）而不计的（改写对，变异体）：6679 个。
- 抓到集合与任务卡变异体打分比对（候选）：旧 14855，新 14863，只在旧里 40，只在新里 48。与 `caught_by_existing_oracles` 比对（现有 oracle）：旧 706，新 705，只在旧里 1，只在新里 0。

## 局限

- 「执行了几次」只到基本块，看不到数据：两边执行同一基本块同样多次，但处理的值不同，也会记为 S。
- 变异位置按源码行对应基本块；一行跨几个基本块时都算进去，一个基本块跨几行时也算进去。
- 建库阶段执行过变异位置的情形，变异体可能先改坏了库里的数据，再由查询暴露出来；这类情形不进检验一，单独列出。
- 变异体主要是机械替换，不代表真实 bug 的分布；结论只适用于这 378 个变异体和这批查询池。
