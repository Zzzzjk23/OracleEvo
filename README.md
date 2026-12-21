# CoEvoDB：在 SQLite 上检验「让模型写测试 oracle」

本仓库在 SQLite 上做一系列判定方法事先定好的实验，回答一个问题：**大模型写的测试 oracle，能不能抓到现有 oracle 抓不到的逻辑 bug？**

这里的 oracle 指「两条必须返回相同结果的 SQL 查询模板」。例如 TLP 把一条查询按谓词的真、假、NULL 拆成三份，再并起来，结果应与原查询相同。两边结果不同，就说明数据库算错了。

> **接手先读 [docs/HANDOFF.md](docs/HANDOFF.md)**：项目框架、全部预实验的结果、哪些结论不能引用、怎么搭环境、下一步做什么。本文件是更细的手册，第 4 节写到实验 2.3 为止，阶段 3 和 OracleEvo 的结果在交接文档第 6、7 节。
>
> **数据不全在 Git 里**：逐条执行记录和模型的原始回答在两个归档包里，要向原作者另外索取（第 8.1 节）。OracleEvo 各次运行的报告也在数据包里。没有归档包时，**不要重跑 `phase3/` 和 `oracleevo/` 的 `report` 命令**，它们会写出残缺的报告。
>
> **版本**：本仓库只有最终版，不含开发历史。脚本生成的报告里出现的提交号和 Git 标签指原作者本地的开发历史，在这里查不到。
>
> **数字出处**：本文件不产生新数字。每个数字都摘自 `reports/` 下由脚本生成的报告或 `logs/`，重算命令见第 8 节和各报告开头。结论有冲突时以报告为准。

## 目录

1. [当前状态](#1-当前状态截至-2026-12-21)
2. [结论一览](#2-结论一览)
3. [时间线](#3-时间线)
4. [各实验做了什么、得到什么](#4-各实验做了什么得到什么)
5. [问题与瓶颈](#5-问题与瓶颈)
6. [数据流：各步怎么接起来](#6-数据流各步怎么接起来)
7. [文件分层](#7-文件分层)
8. [环境与重跑](#8-环境与重跑)
9. [工作约定](#9-工作约定)
10. [术语](#10-术语)

## 1. 当前状态（截至 2026-12-21）

项目分四段：

| 阶段 | 问题 | 计划文档 |
| --- | --- | --- |
| 0 基础设施 | 有没有足够的可复现真实 bug（0.1）；参考语义（0.2）和证明器（0.3）能不能当裁判 | [docs/phase0-plan.md](docs/phase0-plan.md) |
| 1 聚集性 | bug 是否集中在少数引擎函数里 | [方法论框架](<记忆引导的 DBMS Oracle 发现：方法论框架.md>)的「验证计划」一节 |
| 2 模型写 oracle | 给模型看过去的 bug，能否写出补上现有 oracle 漏洞的 oracle | 同上；实验 2.3 见 [docs/exp2.3_gapfill.md](docs/exp2.3_gapfill.md) |
| 3 机制研究 | 什么信息值得记、历史能不能帮模型写得更好、失败停在哪一步 | [docs/OracleEvo_Phase3_Design.md](docs/OracleEvo_Phase3_Design.md)、`docs/OracleEvo_Phase35_*.md` |
| OracleEvo V1 | 把快慢两条回路搭成能自动运行的系统，并做独立评分 | [docs/OracleEvo_V1_E2E_Build_Plan.md](docs/OracleEvo_V1_E2E_Build_Plan.md) |

现状：

- **停在 OracleEvo V1 的独立评分之后**，下一步等用户决定，见 [docs/HANDOFF.md](docs/HANDOFF.md) 第 9 节。
- **没看过的数据都已用掉**：留出集在 0.2 和 2.3 各用过一次，76 个独立旧 bug 在 `v2_compare` 用过一次。之后要确认新结论，需要先收新的 bug。
- **代码与测试**：Python 约 6.2 万行（含测试）。2026-12-21 在全新克隆里解压两个归档包后跑 `make test`：1047 passed。
- **模型调用费用**：阶段 2 累计上界约 21.7 美元（第 4.10 节），之后的 3.5 和 OracleEvo 合计不到 0.4 美元。

## 2. 结论一览

| 实验 | 问的问题 | 通过线或检验 | 结果 | 判定 | 报告 |
| --- | --- | --- | --- | --- | --- |
| 0.1 语料 | 能否攒出足够的可复现逻辑 bug | ≥ 50 个 | 321 个 | 通过 | [0.1_corpus.md](reports/0.1_corpus.md) |
| 0.2 参考语义 | 自写的求值器能否算对最小用例 | 留出集覆盖率 ≥ 50% | R2 53/160（33.1%） | 未通过 | [0.2_refsem.md](reports/0.2_refsem.md) |
| 0.3 证明器 | 现有证明器能否证出 oracle 模板对 | 正例 EQ ≥ 60% 且负对照 EQ = 0 | 正例 65.5%，负对照 EQ 95 对 | 未通过 | [0.3_prover.md](reports/0.3_prover.md) |
| 1.1 聚集性 | bug 是否集中在少数函数 | 前 20 个函数占比超过随机 99 分位 | 35.7%，随机 99 分位 23.8% | 通过 | [1.1_clustering.md](reports/1.1_clustering.md) |
| 2.1 任务卡（开思考） | 任务卡能否帮模型写出抓到留出考题的 oracle | 整卡组多于另两组，p < 0.05 | 15/50 对 3/50、1/50，p = 0.0013、0.0001 | 通过（但留出考题太接近原题） | [2.1_full-think.md](reports/2.1_full-think.md) |
| 2.1 重新打分 | 合起来能抓到几个六个基线都漏掉的 bug | 任务卡组多于「什么都不给」 | 整张任务卡 11（p = 0.016），任务卡 + 要求推广 6（p = 0.006），对 3（/25） | 通过 | [2.1_rescore.md](reports/2.1_rescore.md) |
| 任务卡变异体打分 | 看过 bug 的组是否覆盖更多现有 oracle 抓不到的变异体 | Holm 校正后 p < 0.05 | 三组都多于「什么都不给」，p = 0.003–0.009；任务卡对只给触发查询不显著 | 主要检验通过 | [2.0_card_mutant_score.md](reports/2.0_card_mutant_score.md) |
| 2.2 迭代 | 按变异体反馈迭代能否推广到没见过的变异体 | 留出变异体上更好 | 4.2 → 5.9（p = 0.25），不比按训练适应度挑选更好 | 未通过 | [2.2_iterate.md](reports/2.2_iterate.md) |
| 分歧信号第 0 步 | 两边执行不对称是否是抓到 bug 的前提 | 检验一 ≥ 90%，检验二 ≥ 50% | 83.7%，22.4% | 未通过 | [divergence_step0.md](reports/divergence_step0.md) |
| 2.3 留出集确认 | 用过去的 bug 写的 oracle 能补多少将来的漏洞 | k ≥ 3 且 k/M ≥ 20% | 3/49（6.1%）；事后口径 8/47（17.0%） | 未通过 | [2.3_gapfill.md](reports/2.3_gapfill.md) |
| 3.1 互补性 | 按互补选 5 条是否好过直接取前 5 名 | δ = 0.03 | 58 对 60（/152），差 −0.013（−0.076 ~ 0.057） | 证据不足 | [3.1](reports/phase3/3.1_complementarity.md) |
| 3.2 条件选择 | 按查询场景换 oracle 是否更好 | 每千次检查的命中 | 差 0.000 | 未达实用幅度 | [3.2](reports/phase3/3.2_conditional.md) |
| 3.3 执行分歧 | 两边执行差异能否预测抓到 | 折外 Log Loss | 已知出错位置时降 38.5%；不知道时降 1.7% | 只在已知位置时成立 | [3.3](reports/phase3/3.3_divergence.md) |
| 3.4 失败分布 | 「两边一起错」是否有规律 | δ = 0.02 | −0.0016（−0.0049 ~ 0.0019） | 未达实用幅度 | [3.4](reports/phase3/3.4_failure.md) |
| 3.5A–C 历史生成 | 失败经验、成败配对、历史分歧能否让模型写得更好 | 覆盖率差 | +0.27、−0.55、−1.37 个百分点，区间都含 0 或到 0 | 暂不扩大 | [3.5](reports/phase3/3.5_summary.md) |
| 3.5D–E 失败诊断 | 失败停在哪一步 | — | 78.9% 的执行没经过出错代码 | 描述性 | [3.5DE](reports/phase3/3.5DE_summary.md) |
| 3.5F–H 干预 | 换关系、换输入、看历史再写，哪个有用 | — | 换关系 8/24（去掉会误报的剩 4）；换输入 0.00；看历史比照抄低 1.72 个百分点 | 优先做「按查询选关系」 | [3.5FGH](reports/phase3/3.5FGH_summary.md) |
| OracleEvo V1 | 能否把快慢两条回路搭成能自动运行的系统 | 验收用例 T01–T12 | 全部通过 | 已搭好 | [acceptance.md](reports/oracleevo/acceptance.md) |

**现阶段能说的**：

- 在开发集上，模型写的 oracle 能补上现有 oracle 的一部分缺口：2.1 的全部模型候选（含关闭思考的）合起来抓到开发集漏洞 15/25。
- 看过具体 bug 的触发查询比什么都不给好，在真实 bug 和变异体上都显著。
- 补丁、机制描述、迭代反馈、代码执行分歧信号，都没有在此基础上测出额外的增益。

**不能说的**：

- 「这种方法能补上将来的大部分漏洞」：留出集上只有 3/49（事后口径 8/47）。
- 「看过去的 bug，在将来的 bug 上一定更好」：只在事后口径下显著，而那个口径是看到结果后才定的。

- 「历史让模型写出更能抓 bug 的 oracle」：3.5A–C 和 3.5H 都没有测出来，直接照抄历史模板反而更高。
- 「OracleEvo 能自己找到新 bug」：独立评分的输入由已知触发查询派生，量的是关系能否看出错。

完整的引用注意见 [docs/HANDOFF.md](docs/HANDOFF.md) 第 8 节。

## 3. 时间线

| 日期 | 步骤 | 结果 |
| --- | --- | --- |
| 2026-12-10 | T0 环境、Fossil 索引、构建与运行工具 | 验收通过（冷构建每个版本 25–30 秒） |
| 2026-12-10 | T1 采集候选 → 检查点 C1 | 577 个候选 |
| 2026-12-10 | T2 构建、T3 复现、T4 语料 → 检查点 C2 | 321 个可复现 bug，开发集 161 / 留出集 160 |
| 2026-12-10 | T5–T7 参考语义 | R2 开发集 73.3%，留出集 33.1%，未通过 |
| 2026-12-10 | T8–T9 证明器 → 检查点 C3 | 正例 65.5%，负对照 EQ 95 对，未通过 |
| 2026-12-10 | T10 阶段 0 总结 → 检查点 C4 | 用户确认继续 |
| 2026-12-10 | 1.1 聚集性 | 通过 |
| 2026-12-10 | 2.1 准备：任务卡、证伪器 | 10 张卡、38 道留出考题 |
| 2026-12-10 | 2.1 试跑、关思考全量、开思考全量、推广性检验、修订提示词 | 见 4.4 |
| 2026-12-10 | 2.1 重新打分 | 看过具体 bug 有帮助，整张任务卡不比只给触发查询更好 |
| 2026-12-12 | 变异体探针（机械 + 模型） | 见 4.5 |
| 2026-12-12 | 任务卡变异体考题、交叉对照 | 交叉对照不显著 |
| 2026-12-12 | 实验 2.2 迭代 | 第一次设置错误作废；第二次训练集变好、留出没变好 |
| 2026-12-12 | 变异体扩充（机械第二批 + 模型第三轮） | 可观察变异体增到 378 个 |
| 2026-12-13 | 任务卡变异体打分（扩充后） | 主要检验通过 |
| 2026-12-13 | 分歧信号第 0 步 | 未通过，按规则停下 |
| 2026-12-13 | 变异体 gap 阶段修正 | 现有 oracle 抓不到 177 → 152，结论不变 |
| 2026-12-13 | 实验 2.3 → 检查点 | 预定判定未通过 |
| 2026-12-13 | 工作汇总、分歧信号单例分析 | |
| 2026-12-16 | 阶段 3：3.0 重放、3.1–3.4 | 见第 2 节 |
| 2026-12-17 | 3.5A–C 历史生成、3.5D–E 失败诊断 | 见第 2 节 |
| 2026-12-18 | 3.5F–H 干预 | 瓶颈是对照关系 |
| 2026-12-20 | OracleEvo V1：实现、验收、正式比较、独立评分 | 搭好并通过验收 |
| 2026-12-21 | 交接整理：归档打包、锁定依赖版本、交接文档 | 新克隆里测试全部通过 |

逐日记录见 [logs/progress.md](logs/progress.md)。

## 4. 各实验做了什么、得到什么

### 4.1 阶段 0：基础设施

#### 0.1 真实 bug 语料（T1–T4）

报告：[t1_candidates.md](reports/t1_candidates.md)、[t2_builds.md](reports/t2_builds.md)、[t3_repro.md](reports/t3_repro.md)、[0.1_corpus.md](reports/0.1_corpus.md)。

- **采集（T1）**：三个来源，按修复提交去重后 577 个候选。每个候选都有来源 URL 和修复引用。

  | 来源 | 候选数 |
  | --- | --- |
  | sqlancer/bugs（`bugs.json`） | 82 |
  | 论文（EET、CODDTest、SQLRight、SQLaser） | 21 |
  | SQLite 提交历史（2019 年起，带查询回归测试的修复） | 474 |

- **定位版本与构建（T2）**：靠 Fossil 哈希 → Git 提交索引，把每个修复定位到 Git 提交，出错版取修复提交的父提交。1060 个版本全部构建成功，失败 0，全量用时 4782 秒。71 条候选用了额外编译选项。
- **复现（T3）**：同时满足三条才算复现：两版至少一条查询输出不同；修复版输出符合来源写的预期；两版各连跑 3 次结果稳定。超过 30 条语句的用例做语句级删减。

  | 状态 | 数量 |
  | --- | --- |
  | 复现成功 | 321 |
  | 待人工确认（未逐条确认，不计入） | 11 |
  | 只是报错、崩溃或超时 | 68 |
  | 未复现（两版输出相同等） | 177 |

- **语料（T4）**：按修复时间切成开发集 161 个（2019-01 至 2023-11）和留出集 160 个（2023-11 至 2026-12）。修复只改扩展模块的 bug，开发集 13 个，留出集 34 个。
- **复验**：清空构建缓存后随机抽 10 个，10/10 一致；用现有缓存复验全部，321/321 一致。

#### 0.2 参考语义（T5–T7）

报告：[0.2_refsem.md](reports/0.2_refsem.md)。

覆盖一个 bug = 能执行用例的全部语句，且在出错版与修复版有分歧的那条查询上，结果等于修复版的结果。

| 求值器 | 说明 | 开发集覆盖 | 留出集覆盖 |
| --- | --- | --- | --- |
| R0 | 修复版 SQLite 关闭全部优化、去掉索引（对照组，不计入通过线） | 155/161（96.3%） | 152/160（95.0%） |
| R1 | sqlglot 自带执行器 | 31/161（19.3%） | 15/160（9.4%） |
| R2 | 自写的 SQLite 子集求值器（`refsem/engine/`） | 118/161（73.3%） | **53/160（33.1%）** |
| R3 | 转成 DuckDB 执行（计划里的回退方案） | 35/161（21.7%） | 22/160（13.8%） |

- 附带测量：出错版关闭全部优化后就能算对的 bug，开发集 73/161（45.3%）。
- R2 对 R0 的随机差分自检 6000 例：一致 5992，分歧 4，不支持 4。
- 开发集和留出集差距大。留出集里扩展模块的 bug 更多（34 对 13，R2 一个也覆盖不了），最常见的不支持项是虚拟表、内置函数、行值 IN 和 JSON。
- 留出集只跑了一次，跑之前冻结了代码，之后没改过求值器。

#### 0.3 证明器（T8–T9）

报告：[0.3_prover.md](reports/0.3_prover.md)。

- **证明器**：SQLSolver、QED、VeriEQL，版本固定在 `prover/third_party.lock.json`，装在单独的镜像 `coevodb-prover` 里。
- **实例**：从 TLP、NoREC/EET、常量传播陷阱三类模板实例化，正例 330 对，负对照 212 对。
- **结果**：
  - 正例中被至少一个完全证明器判为等价的有 216 对（65.5%），达到 60% 的线。但这个比例依赖模板配比：TLP-聚合族占 120/330，两个完全证明器在这一族上分别只有 23.3% 和 0%。
  - 负对照中判为等价的有 95 对，要求是 0。其中 25 对在 SQLite 上能找到反例，说明是证明器判错了。
  - 用 SQLite 在随机小库上实测，正例里没有一对两边结果不同。

#### 检查点

C1–C4 都经用户确认后继续。0.2、0.3 的结论仍是「未通过」，所以阶段 2 用自己写的证伪器（在随机小库上找反例），没有依赖证明器。

### 4.2 阶段 1：bug 聚集性（1.1）

报告：[1.1_clustering.md](reports/1.1_clustering.md)。

把每个 bug 的补丁按出错版源码映射到函数，和「按代码行数随机落点」的零假设比较。

- bug 权重最多的 20 个引擎函数占全部 bug 的 35.7%。随机落点平均 20.1%，99 分位 23.8%，p = 0.0001。
- 用开发集挑出的 50 个热点函数（占引擎代码 11.7%）命中留出集 31.4% 的 bug，随机预期 15.7%。

### 4.3 阶段 2 的共同设置

- **oracle 的形式**：若干对查询模板 `(lhs, rhs)`，要求两边结果的多重集相同。模板里的槽位 `{cols}`、`{from}`、`{p}` 从被测查询里切出来（`phase2/query_parts.py`，只切原文，不重新生成 SQL）。
- **六个现有 oracle（基线）**：TLP、NoREC、EET（`phase2/oracles.yaml`），再加三个不需要 WHERE 的手写 oracle：SubqueryBarrier、DistinctUnion、CountWrap（`phase2/oracles_nowhere.yaml`）。
- **抓到**：在某条查询上，修复版两边相同、出错版两边不同，单独重跑两次结果一致，并且套在无关查询上抓不到（否则算「写死」）。
- **证伪器**（`phase2/falsifier.py`）：把模板套在标准表结构和 15 个谓词上，在陷阱库和随机小库上用最新版 SQLite 找反例；反例再交给 R2 复核。会冤枉正确 DBMS 的候选打回。
- **模型**：2.1 用 DeepSeek 官方接口的 deepseek-flash；之后的变异体、2.2、2.3 用 n1n 网关的 deepseek-v4.1-flash。模型只负责写模板，判定全部由脚本完成。
- **判定方法先定后跑**：每个实验跑之前，把主指标、检验和通过线写进 `logs/decisions.md` 并提交；看到结果后加的分析一律标「事后」。

### 4.4 实验 2.1：任务卡有没有用

**准备**（[2.0_cards.md](reports/2.0_cards.md)、[2.0_falsifier.md](reports/2.0_falsifier.md)）：

- 任务卡 10 张，从 22 个合格 bug 里按固定规则挑选。每张写明出错位置、机制、错误形态，以及现有 oracle 为什么漏掉它。另配 38 道留出考题。
- 证伪器自检：有反例的 134 对全部打回，等价的 330 对没有一对被误打回。

**三组提示词**：给整张任务卡（card）、只给触发查询（trigger）、什么都不给（none）；后来加了「任务卡 + 要求推广」（card_general）。

| 轮次 | 请求 | 结果 | 报告 |
| --- | --- | --- | --- |
| 试跑两轮 | 45 + 35 | 流程跑通；思考过程撞到 32000 token 上限，大量截断 | [2.1_trial.md](reports/2.1_trial.md)、[2.1_trial-low.md](reports/2.1_trial-low.md) |
| 关闭思考全量 | 300 | 成功候选 2、1、3 个，分辨不出差别，未通过 | [2.1_full-nothink.md](reports/2.1_full-nothink.md) |
| 开启思考全量 | 150 | 整卡组 15/50，触发查询 3/50，什么都不给 1/50，p = 0.0013、0.0001。但抓到原题和抓到留出考题的候选数完全相同，说明留出考题太接近原题 | [2.1_full-think.md](reports/2.1_full-think.md) |
| 推广性检验 | 0（不调用模型） | 换成任务卡以外的 104 个开发集 bug 当考题：整卡组的候选更专门，多数在别的 bug 上什么也抓不到 | [2.1_generalize.md](reports/2.1_generalize.md) |
| 修订提示词（要求推广） | 50 | 比原任务卡好（p = 0.056），但当时的打分下仍不如什么都不给 | 同上 |
| **重新打分（主结论）** | 0 | 每个 bug 跑约 60 条查询，基线扩成六个；六个基线一共漏掉 25 个 bug | [2.1_rescore.md](reports/2.1_rescore.md) |

重新打分的结果（合起来抓到的、六个基线都漏掉的 bug，/25）：

| 组 | 预定主指标 | 事后：去掉写错的和嵌入原题 SQL 的 |
| --- | --- | --- |
| 任务卡 + 要求推广 | 6（对「什么都不给」p = 0.006） | 5 |
| 给整张任务卡 | 11（p = 0.016） | 6 |
| 只给触发查询 | 8 | 6 |
| 什么都不给 | 3 | 3 |

- 全部模型候选（含关闭思考的）合起来抓到 15/25。
- 整卡组多出来的部分，主要来自把原 bug 的 SQL 直接嵌进模板的候选。
- **注意**：`reports/2.1_generalize.md` 里「任务卡仍不如什么都不给」的结论是每个 bug 只跑一条查询造成的，已被重新打分推翻，不要再引用。

### 4.5 变异体：在 SQLite 最新版上人造 bug

报告：[mutant_probe.md](reports/mutant_probe.md)（机械第一批）、[mutant_probe_mech2.md](reports/mutant_probe_mech2.md)（机械第二批）、[mutant_probe_llm.md](reports/mutant_probe_llm.md)（模型生成）、[2.0_card_mutants.md](reports/2.0_card_mutants.md)。

真实 bug 太少，于是在最新版 SQLite（`693d3460f96a`）的热点函数里改源码造变异体，当补充考题。「可观察」= 至少一条查询在基线和变异体上都不报错、结果多重集不同。

| 来源 | 做法 | 规模 |
| --- | --- | --- |
| 机械第一批 | 4 个热点函数里替换运算符，例如 `==` → `!=`、`&&` → `\|\|` | 186 个，可观察 36 |
| 机械第二批 | 开发集补丁改过最多的 40 个函数，每个最多 50 个位置 | 1388 个，可编译且有变化 1227，可观察 273 |
| 模型生成（三轮） | 「按补丁造同类缺陷」和「只给函数」两种条件 | 不重复的变异体 205 个 |

- 打分用的可观察变异体共 378 个，其中六个现有 oracle 都抓不到的 152 个（gap 阶段修正后的数字，原为 177）。
- 模型按补丁造变异体时，同一函数的请求大量收敛到相同改动；补丁内容对改动位置影响不大。

### 4.6 任务卡变异体打分

报告：[2.0_card_mutant_score.md](reports/2.0_card_mutant_score.md)。把 2.1 开启思考四组过了证伪器的候选（共 187 个）套到变异体上。

| 组 | 合起来抓到的现有 oracle 抓不到的变异体（/152） | 对「什么都不给」 |
| --- | --- | --- |
| 任务卡 + 要求推广 | 63 | +51，p = 0.003 |
| 给整张任务卡 | 64 | +52，p = 0.003 |
| 只给触发查询 | 47 | +35，p = 0.009 |
| 什么都不给 | 12 | — |

- p 值都经过 Holm 校正。任务卡组对「只给触发查询」多 16、17 个，校正后 p = 0.684，不显著。
- 交叉对照（候选在「自己那张卡」生成的变异体上，是否比在别的卡上抓得更多）四组都不显著：任务卡没有带来针对这张卡的信息。
- 整张任务卡的单个候选最弱（平均每个抓到 54.4 个），但合起来覆盖最广：候选更专门、彼此不同。
- 局限：结论主要来自机械变异体；没有去掉写死或嵌入原题 SQL 的候选。

### 4.7 实验 2.2：按反馈迭代

报告：[2.2_iterate.md](reports/2.2_iterate.md)。

- **设置**：每轮把训练变异体上的抓到情况和误报反馈给模型，让它改写当前最好的候选。8 条线，每条 5 轮，关闭思考。训练变异体和留出变异体落在不同函数里，留出变异体在迭代中从不展示。
- **结果**：训练适应度从 33.0 升到 46.6；留出变异体上每个候选平均从 4.2 变成 5.9，p = 0.25，不显著；不比「从 48 个缓存候选里挑训练适应度最好的」更好（−1.0，p = 0.71）；留出变异体中现有 oracle 抓不到的 13 个，一个也没抓到。
- **结论**：迭代会过拟合训练变异体，没有推广。
- 第一次运行开启思考、max_tokens 16000，40 个请求里 39 个没有答案，已作废（原始回复留在 `phase2/results/iterate/raw_failed_run1/`）。

### 4.8 分歧信号第 0 步

报告：[divergence_step0.md](reports/divergence_step0.md)。

想法：oracle 的两边在引擎里走到不同的代码路径，才可能暴露 bug。如果确实如此，就能用代码执行分歧当信号来引导模型写 oracle。第 0 步只验证前提，不调用模型：用 gcc `-fsanitize-coverage=trace-pc` 给 SQLite 插桩，统计改写两边在变异位置上的执行次数。

| 检验 | 通过线 | 结果 |
| --- | --- | --- |
| 一：被抓到的改写对里，两边在变异位置执行不对称的比例 | ≥ 90% | 83.7%，不满足 |
| 二：现有 oracle 抓不到的变异体里，两边从来没有不对称过的比例 | ≥ 50% | 22.4%（34/152），不满足 |

- 不对称会让抓到的机会高得多：抓到率从 0.1% 升到 18.9%。但它不是抓到的前提。
- 现有 oracle 的缺口也不是因为两边路径相同：抓不到的变异体，大多数在两边已经不对称时仍然没被抓到。
- 单例分析（`phase2/divergence_case.py`，事后，只作解释）：一个让表的第一列不再用声明排序规则的变异体，现有 oracle 有 584 对改写在变异位置两边不对称，结果 546 对两边都没变、38 对两边错成同一个答案、0 对抓到。原因有三类：TLP 的分区并集抵消了条件值的变化；NoREC 两边共用被弄坏的条件，一起错；执行到变异位置时处理的是不受影响的列。
- 按预定规则停在这一步，没有进入要调用模型的后续步骤。

### 4.9 实验 2.3：在留出集上确认

判定方法：[docs/exp2.3_gapfill.md](docs/exp2.3_gapfill.md)（用户确认）。报告：[2.3_gapfill.md](reports/2.3_gapfill.md)。

- **设置**：
  - 种子：开发集里现有 oracle 漏掉的 35 个 bug。
  - T 组：每个种子给模型看触发查询（2.1「只给触发查询」的原文），发 2 次，共 70 个请求。
  - N 组：什么都不给，70 个请求。
  - 在留出集上一次性打分，打分前冻结了代码。
- **规模**：留出集考题 93 个（分歧查询能切成模板槽位的），六个现有 oracle 合起来抓到 44 个，漏洞 M = 49。

| | 预定口径 | 事后口径（去掉 2 个建库不确定的考题） |
| --- | --- | --- |
| 有效候选（T / N） | 19 / 10 | 63 / 66 |
| T 组抓到的漏洞 k | 3/49（6.1%） | 8/47（17.0%） |
| 主要结论（通过线 20%） | 未通过 | 仍未通过 |
| T 多于 N | +2，p = 0.50 | +7，p = 0.006 |
| 变异体（现有 oracle 抓不到的 152 个）T / N | 17 / 3 | 32 / 9 |

- **事后口径的由来**：2 个考题（sqlite-0244 用 randomblob，sqlite-0245 是 rtree 随机分配 id）的建库语句带随机成分，而打分器每 400 条查询重建一次库，同一对查询的两边看到的是不同的数据。「最新版零误报」规则因此误伤了 106 个候选，连 TLP、EET 也在这里「误报」。事后口径是看到结果之后才定的，是否采信待定。
- **抓到漏洞的候选很集中**：T 组主要靠一个候选（`RIGHT JOIN … ON true/false` 的改写），它一个就抓到 3 个漏洞。
- **变异体那一行对 T 组有利**：变异体用的库就是开发集 bug 的库，T 组的提示词里有其中一些库的建库语句。

### 4.10 模型调用费用

费用都是上界：DeepSeek 官方接口按高峰价计算；n1n 网关的价格没有核实，按官方高峰价的 2 倍假定。

| 实验 | 模型 | 费用上界（美元） |
| --- | --- | --- |
| 2.1（试跑、两次全量、修订提示词） | deepseek-flash（官方） | 约 9.03 |
| 模型变异体（三轮） | deepseek-v4.1-flash（n1n） | 约 4.14 |
| 2.2（含作废的第一次） | deepseek-v4.1-flash（n1n） | 约 1.64 |
| 2.3 | deepseek-v4.1-flash（n1n） | 6.86 |
| 合计 | | 约 21.7 |

之后的实验费用很小：3.5A–C 约 0.21 美元，OracleEvo 试运行不超过 0.03 美元，正式比较不超过 0.136 美元。

## 5. 问题与瓶颈

本节写于实验 2.3 之后（2026-12-13）。更新的瓶颈分析和待决定的问题见 [docs/HANDOFF.md](docs/HANDOFF.md) 第 8、9 节。

### 5.1 研究上的瓶颈（影响结论的）

1. **在将来的 bug 上补漏很少。** 留出集上只补上 3/49（事后口径 8/47），离 20% 的通过线还远。开发集上的 15/25 是在反复看过的 bug 上得到的，只能算探索性数字。
2. **抓到的集中在极少数候选上。** 2.3 的 T 组主要靠一个 `RIGHT JOIN` 改写；2.1 整卡组多出来的部分主要来自把原 bug 的 SQL 嵌进模板的候选。一批 oracle 的「覆盖」很大程度上取决于有没有碰上一两个好候选。
3. **任务卡的内容没有可测出的额外价值。** 补丁和机制描述没有比只给触发查询带来更多（真实 bug 和变异体上都不显著）；交叉对照显示任务卡没有带来针对这张卡的信息；按变异体反馈迭代会过拟合；代码分歧信号不是抓到的前提。到目前为止，唯一稳定的正面因素是「给模型看过具体 bug 的触发查询」。
4. **裁判不够可靠。** 0.2 的参考求值器在留出集上只覆盖 33.1%，0.3 的证明器会把有反例的负对照判成等价。所以证伪器只能靠「最新版 SQLite + R2 复核」，R2 算不了的反例只能记「疑似」。
5. **样本量小，统计力弱。** 开发集漏洞 25 个、留出集漏洞 49 个。变异体扩充了样本，但结论主要来自机械变异体，它们和真实 bug 是否同分布不知道。
6. **留出集已经用掉。** 之后的确认需要新的、没看过的 bug，例如等 SQLite 新修复的 bug 积累起来。
7. **模型输出截断。** 开启思考时思考过程会占满输出上限（2.1 试跑、2.2 第一次运行）。之后每次调用模型都先冒烟一轮，并在一轮里一半以上回复无效时停止。

### 5.2 发现并修正的测量问题

| 问题 | 影响 | 处理 |
| --- | --- | --- |
| 2.1 每个 bug 只用一条查询打分 | 曾得出「什么都不给最好」 | 改为每个 bug 跑约 60 条查询，结论反转（重新打分） |
| 写死的候选（只对原 bug 那条查询成立）能通过证伪器 | 虚增任务卡组的成绩 | 加入「套在无关查询上也能抓到则不算抓到」 |
| 2.2 第一次运行开启思考、max_tokens 16000 | 40 个请求里 39 个没有答案 | 作废，改为关闭思考重跑 |
| 两批机械变异体的二进制目录同名 | 第二批覆盖了第一批 | 改为按来源分目录，重编后 167/167 一致 |
| 变异体 gap 阶段遇到崩溃就丢掉整个库 | 「现有 oracle 抓不到」多算了 25 个（177 → 152） | 改为分批执行、崩溃时对半拆开，受影响的报告全部重出，结论不变 |
| 2.3 打分器分批重建随机库 | 留出集上 2 个考题误伤 106 个候选 | 预定判定不改，另报事后口径；开发集 104 个考题的建库全部确定，以前的结果不受影响 |
| 变异体 run 阶段同样整库一个进程 | 224 个变异体被记为「只崩溃或挂起」 | **未修**，待决定：修了会改变变异体集合 |

### 5.3 工程问题与耗时

| 问题 | 处理 |
| --- | --- |
| Windows 挂载目录文件 I/O 慢 | git worktree 和 ccache 放在 Docker 命名卷（`coevodb-wt`、`coevodb-ccache`），只把最终二进制写回 `builds/` |
| Ubuntu 22.04 官方源的 `python3.11` 是候选版 3.11.0rc1 | 改用 uv 安装正式版 3.11（`/opt/venv`） |
| 本机访问 PyPI 慢，第一次构建镜像超时 | 加长超时和重试，支持 `make env PIP_INDEX_URL=...` |
| Git Bash 把 `/work` 这类参数改写成 Windows 路径，容器起不来 | Makefile 里 `export MSYS_NO_PATHCONV := 1`；手动 `docker run` 也要加 |
| Docker Desktop 不会自动启动 | 手动启动（程序在 `%LOCALAPPDATA%\Programs\DockerDesktop\`） |
| git worktree 里没有 `third_party/sqlite` | make 命令加 `SQLITE_REPO=<主检出>/third_party/sqlite`；2026-12-16 合并回 `main` 后不再需要 |
| `fossil_index.py` 起初只认 64 位 SHA3 哈希，漏掉 2017 年前 18,394 个提交 | 同时识别 SHA1 和 SHA3，补测试 |
| SQLSolver 在 60 秒边界附近 TIMEOUT/NEQ 来回变化 | 已知，不影响 EQ 数 |

耗时较长的步骤：

| 步骤 | 耗时 |
| --- | --- |
| T2 全量构建（1060 个版本，从空缓存） | 约 80 分钟 |
| 任务卡变异体打分（378 个变异体） | 约 115 分钟 |
| 分歧信号第 0 步 | 约 100 分钟 |
| 构建缓存 `builds/` | 约 8.5 GB，1000 多个目录 |

### 5.4 待决定的问题

完整列表见 [logs/open_questions.md](logs/open_questions.md)。影响下一步的有这些：

1. **2.3 的事后口径是否采信。** 它只影响「T 是否多于 N」这一项，不影响主要结论。
2. **是否修打分器。** 先把建库结果存成文件，各批共用同一份。以后的实验都会用到。
3. **留出集用掉之后靠什么确认。** 例如等 SQLite 新修复的 bug 积累起来。
4. **变异体 run 阶段崩溃丢库的问题修不修。** 修了会改变变异体集合：任务卡变异体打分要重跑（约 2 小时），分歧第 0 步要重跑（约 100 分钟），2.2 不调用模型无法重做。
5. **分歧信号这条路**：停止；或换一种信号重新预先定好检验（例如把变异位置扩到整条语句、记录字节码层面的执行）；或只把分级当作给候选排序的弱信号。
6. **题目要不要改成「模型写一批 oracle，合起来补现有 oracle 的漏洞」**，用现有 oracle 抓不到的变异体和基线漏掉的真实 bug 衡量。2.3 已按这个思路做了一次。
7. **2.1 遗留的任务卡设计问题**（一张卡汇总同一机制的多个 bug、是否禁止把原 bug 的 SQL 嵌进模板）：2.3 已经只用触发查询，这几条可以关闭。
8. **阶段 0 遗留问题**：负对照的口径、SQLSolver 的等价判定能否采信、`[bugs:/info/...]` 引用对应的公开网址、CODDTest 缺的 4 条链接。阶段 2 没有用到证明器，暂时不影响。

## 6. 数据流：各步怎么接起来

```text
                          ┌──────────── 阶段 0 ────────────┐
sqlancer/bugs ─┐
论文原文 ──────┼─ T1 collect_*.py ─→ corpus/candidates.jsonl (577)
SQLite 提交 ───┘          │
                          ▼
              T2 build_candidates.py ─→ corpus/builds.jsonl + builds/<sha>/sqlite3
                          ▼
              T3 reproduce.py ──────→ corpus/repro.jsonl
                          ▼
              T4 build_corpus.py ───→ corpus/bugs/sqlite-NNNN/ (321) + corpus/index.csv
                          │             开发集 161 │ 留出集 160
          ┌───────────────┼──────────────────────┐
          ▼               ▼                      ▼
   0.2 refsem/      0.3 prover/            1.1 phase1/clustering.py
   R0–R3 覆盖率     模板 → 实例 → 证明器      bug → 函数 → 聚集性
                                                 │ 热点函数
          ┌──────────── 阶段 2 ──────────────────┘
          ▼
   phase2/cards.py ─→ 任务卡 + 留出考题        phase2/falsifier.py（证伪器）
          ▼                                          ▲
   experiment21.py（调用模型）─→ 候选 oracle ──────────┘
          ▼
   generalize.py / rescore.py ─→ 在开发集 bug 上打分（六个基线对照）

   mutant_probe.py + mutant_llm.py ─→ 最新版 SQLite 的变异体（378 个可观察）
          ├─→ card_mutants.py → card_mutant_score.py（候选在变异体上打分）
          ├─→ iterate.py（2.2：按变异体反馈迭代，调用模型）
          └─→ divergence.py + divcov_rt.c（分歧信号：插桩版 SQLite）

   gapfill.py（2.3）：开发集种子 → 调用模型 → 证伪器 → 留出集一次性打分
```

## 7. 文件分层

### 7.1 总览

```text
.
├── CLAUDE.md            工作约定（给 Claude Code 的项目说明，优先于效率）
├── README.md            本文件
├── Makefile             全部实验的入口；宿主机用 mingw32-make
├── pytest.ini           测试配置（testpaths = tests）
├── requirements.txt     Python 依赖（sqlglot、duckdb、pyyaml、pandas、pyarrow、pytest）
├── requirements.lock    锁定的版本，构建镜像时当约束用（make lock 生成）
├── docker/              实验镜像 coevodb-phase0 的 Dockerfile
├── docs/                交接文档、各阶段设计和判定方法
├── logs/                三份日志：进度、决定、待确认问题
├── tools/               阶段 0 的 T0–T4、T10 脚本
├── corpus/              bug 语料（候选、构建、复现记录、321 个 bug 目录）
├── refsem/              0.2 参考语义：求值器 R2 和覆盖率评测
├── prover/              0.3 证明器：模板、实例、适配器、结果
├── phase1/              1.1 聚集性
├── phase2/              阶段 2：oracle、证伪器、各实验脚本和结果
├── phase3/              阶段 3：3.0–3.4；exp35/、exp35de/、exp35fgh/ 是 3.5 系列
├── oracleevo/           OracleEvo V1：快慢回路、五层记忆、双种群的端到端系统（见第 8.7 节）
├── configs/oracleevo/   OracleEvo 的运行配置
├── independent/         OracleEvo 的独立目标：2019 年以前的 bug，只用来给冻结的关系池评分
├── reports/             全部由脚本生成的报告
├── tests/               pytest 测试
├── data/                派生数据（Fossil 索引，不进 Git）
├── third_party/         外部仓库（不进 Git）
└── builds/              SQLite 构建缓存（不进 Git）
```

不进 Git 的内容（见 `.gitignore`）：`third_party/`、`builds/`、`.ccache/`、`corpus/raw/`（网页和论文原文缓存）、`data/fossil_index.*`、`prover/work/`、Python 缓存和日志。

### 7.2 根目录与配置

| 文件 | 作用 |
| --- | --- |
| `CLAUDE.md` | 工作约定：不编造、留出处、可重跑、网络只读、时间盒、检查点必停、三份日志、判定程序化、留出集不碰；本机环境 |
| `Makefile` | 每个实验一个目标，命令都在容器里跑（见第 8.3 节） |
| `docker/Dockerfile` | Ubuntu 22.04 + uv 安装的 Python 3.11 + 构建工具（gcc、tcl、ccache）+ OpenJDK 17 |
| `.gitattributes` | 统一 LF 换行；标 `-text` 的文件有冻结指纹，按原字节保存，不要改 |

### 7.3 `docs/` 与 `logs/`

| 文件 | 作用 |
| --- | --- |
| `docs/HANDOFF.md` | 交接文档，接手先读 |
| `docs/experiments_plain.md` | 大白话版：每个实验想知道什么、结果怎么样 |
| `docs/phase0-plan.md` | 阶段 0 的目标、通过线、判定规则、数据格式（精简版） |
| `docs/figures/` | 方法论框架的三张图 |
| `docs/exp2.3_gapfill.md` | 实验 2.3 的判定方法（跑之前经用户确认） |
| `docs/OracleEvo_Phase3_Design.md`、`docs/OracleEvo_Phase35_*.md`、`docs/exp35_impl.md` | 阶段 3 和 3.5 系列的设计 |
| `docs/OracleEvo_V1_E2E_Build_Plan.md`、`docs/oracleevo_contracts.md` | OracleEvo 的设计和数据格式 |
| `logs/oracleevo_progress.md` | OracleEvo 的进度和修过的问题 |
| `logs/progress.md` | 逐日进度：每步的完成项、关键数字、重算命令。**新会话先读它的末尾** |
| `logs/decisions.md` | 每个偏离计划的决定和理由，以及各实验跑之前定下的判定方法 |
| `logs/open_questions.md` | 待人确认的问题及其状态 |

### 7.4 `tools/`：阶段 0 的流水线

| 脚本 | 任务 | 作用 |
| --- | --- | --- |
| `fossil_index.py` | T0 | 扫描 SQLite Git 镜像，按提交信息末尾的 `FossilOrigin-Name` 建索引；`--lookup` 查 Fossil 哈希或 sqlite.org 链接对应的 Git 提交 |
| `build_sqlite.py` | T0 | `git worktree` 检出 → `./configure` → `make sqlite3`，二进制缓存到 `builds/<sha>/`（带编译选项时为 `builds/<sha>-<哈希>/`） |
| `run_sql.py` | T0 | 在全新内存库里执行用例：`.mode quote`、无表头、超时 10 秒，按语句切分输出，报错按行号归属到语句 |
| `canon.py` | T0 | 规范化输出后比较：顶层有 `ORDER BY` 按列表比，否则按多重集比 |
| `t0_check.py` | T0 | T0 验收：Fossil 索引命中检查 + 3 个修复提交冷启动建版和跑用例计时 |
| `collect_sqlancer.py` | T1 | 从 sqlancer/bugs 的 `bugs.json` 采集 |
| `collect_gitlog.py` | T1 | 从 SQLite 提交历史采集（2019 年起，带查询回归测试的结果错误修复） |
| `collect_papers.py` | T1 | 读论文 bug 列表 `corpus/paper_entries.jsonl` |
| `build_paper_entries.py` | T1 | 从 `corpus/raw/papers/` 的缓存原文生成 `paper_entries.jsonl` |
| `tcltest.py` | T1 | 从 `.test` 文件抽取 `do_execsql_test` |
| `collect_candidates.py` | T1 | 合并三个来源、按修复提交去重、验收，写 `corpus/candidates.jsonl` 和 `reports/t1_candidates.*` |
| `build_candidates.py` | T2 | 为每条候选定位出错版、修复版和编译选项并批量构建 |
| `testcases.py` | T3 | 把语句列表和回归测试变成可执行用例 |
| `expect.py` | T3 | 判断修复版输出是否符合来源写的预期 |
| `reproduce.py` | T3 | 按三条规则判定复现；超过 30 条语句的用例做删减 |
| `patches.py` | T4 | 修复补丁与改动的函数 |
| `features.py` | T4 | 用例的 SQL 特征 |
| `build_corpus.py` | T4 | 生成 `corpus/bugs/sqlite-NNNN/`、`corpus/index.csv`、`reports/0.1_corpus.md`、`reports/needs_human.md`，按修复日期划分开发集和留出集 |
| `recheck.py` | T4 | 从语料目录重建并复验（`--sample` 随机抽，`--all` 全部） |
| `summary_report.py` | T10 | 从各实验的结果文件生成 `reports/phase0_summary.md` |

另有两个不属于阶段 0 的脚本：`pack_archive.py` 把不进 Git 的数据打成归档包；`delegate.py` 把任务派给外部命令行 agent（只和原作者的工作方式有关）。

### 7.5 `corpus/`：bug 语料

| 文件 | 作用 |
| --- | --- |
| `candidates.jsonl` | T1 的 577 个候选（来源 URL、修复引用、用例或用例位置） |
| `paper_entries.jsonl` | 论文里列出的 SQLite bug |
| `builds.jsonl` | T2 每条候选的出错版、修复版和构建状态 |
| `repro.jsonl` | T3 每条候选的复现状态和原因 |
| `index.csv` | 321 个 bug 的索引：编号、候选号、开发集或留出集、修复日期、发现它的 oracle、来源、出错版和修复版提交、报告链接、标题 |
| `bugs/sqlite-NNNN/` | 每个 bug 一个目录（321 个），内容见下表 |

| `bugs/sqlite-NNNN/` 里的文件 | 内容 |
| --- | --- |
| `bug.yaml` | 元数据：来源 URL、Fossil 哈希、出错版和修复版的 Git 提交、修复日期、编译选项、复现状态和分歧查询的下标、补丁改动的文件和函数、SQL 特征、划分 |
| `test.sql` | 最小用例（删减后的语句） |
| `expected.txt` | 修复版的输出 |
| `buggy.txt` | 出错版的输出 |
| `fix.patch` | 修复补丁 |
| `build.log` | 构建日志 |

### 7.6 `refsem/`：0.2 参考语义

| 文件 | 作用 |
| --- | --- |
| `engine/` | R2：独立于 SQLite 的参考求值器，按 SQLite 文档实现语义，用 sqlglot 解析，不做优化。`values.py` 值语义（存储类、类型亲和、比较、排序规则）；`expressions.py` 表达式求值；`functions.py` 内置标量和聚合函数；`query.py` 查询求值（连接、分组、排序、复合查询、CTE）；`database.py` 建表、视图、改数据。不认识的语法一律报「不支持」，不猜 |
| `common.py` | 各求值器共用的结果表示和比较 |
| `evaluators.py` | 五个求值器的统一接口（R0、R0-buggy、R1、R2、R3） |
| `run_coverage.py` | 在开发集或留出集上测覆盖率；留出集必须加 `--final`，只跑一次 |
| `difftest.py` | R2 对 R0 的随机差分自检 |
| `report.py` | 从 `results/` 生成 `reports/0.2_refsem.md` |
| `triage.csv` | R2 算错个例的人工分诊（2 条） |
| `results/` | 各求值器在两个集合上的逐 bug 结果（`.csv`）和汇总（`.json`）、R2 覆盖曲线、差分自检结果 |

### 7.7 `prover/`：0.3 证明器

| 文件 | 作用 |
| --- | --- |
| `Dockerfile` | 证明器镜像 `coevodb-prover`（基于实验镜像，约 2.8 GB） |
| `third_party.lock.json` | 三个证明器的固定版本 |
| `fetch_third_party.py` | 按锁定版本拉取证明器源码到 `third_party/`（宿主机运行） |
| `templates/` | 模板目录：`tlp.yaml`、`norec_eet.yaml`、`constprop_traps.yaml`（常量传播陷阱），`predicates.yaml` 谓词池，`schemas.yaml` 两套表结构，`inexpressible.yaml` 证明器表达不了的模板 |
| `instantiate.py` | 模板 × 谓词 × 表结构 → `instances/`（542 对实例 + `instances.jsonl`） |
| `adapters/` | 每个证明器一个适配器（`sqlsolver.py`、`qed.py`、`verieql.py`），统一输出六类判定；`base.py` 公共部分；`cli.py` 命令行；`verieql_driver.py` 在 VeriEQL 自己的虚拟环境里跑；`java/SqlSolverDiag.java` 只用来给 SQLSolver 的 UNKNOWN 归因 |
| `smoke.py`、`smoke/pairs.yaml` | 冒烟测试：5 对等价、5 对不等价的手写对 |
| `run_provers.py` | 全部实例 × 全部证明器，可续跑，单对超时 60 秒 |
| `sqlite_check.py` | 在 200 个随机小库上用 SQLite（和 DuckDB 参照）实测每对实例 |
| `report.py` | 汇总成 `results/results.csv`、`reports/0.3_prover.{md,json}` |
| `results/` | 原始结果 `raw/<证明器>.jsonl`、SQLite 实测、冒烟结果、安装状态、汇总表 |

### 7.8 `phase1/`：1.1 聚集性

| 文件 | 作用 |
| --- | --- |
| `cfunctions.py` | 从 C 源码取出函数定义的行区间 |
| `clustering.py` | 把每个 bug 的补丁映射到函数，和随机落点比较；写 `reports/1.1_clustering.*` |
| `results/bug_functions.csv` | 每个 bug 改动的函数 |

### 7.9 `phase2/`：让模型写 oracle

**公共部分**

| 文件 | 作用 |
| --- | --- |
| `oracle.py` | oracle 模板的格式、实例化，以及在一道考题上的判定：`caught`、`no_divergence`、`false_alarm`、`not_applicable` |
| `query_parts.py` | 把简单的 SELECT 切成槽位 `{cols}`、`{from}`、`{p}`；复合查询、聚合、窗口函数等切不了 |
| `query_pool.py` | 给目标 bug 造一批被测查询：原查询、换投影和谓词的变体、在同一库上随机拼的查询；固定种子 |
| `oracles.yaml` | 现有 oracle：TLP、NoREC、EET |
| `oracles_nowhere.yaml` | 三个不需要 WHERE 的手写 oracle：SubqueryBarrier、DistinctUnion、CountWrap |
| `falsifier.py` | 证伪器：格式检查 → 陷阱库和随机小库上找反例 → R2 复核；可选 `--prove` 送证明器 |
| `candidates/example_double_not.yaml` | 候选 oracle 的格式示例 |

**各实验的脚本**

| 脚本 | 实验 | 作用 | 调用模型 |
| --- | --- | --- | --- |
| `variants.py` | 2.0 | 对真实考题的查询或数据做小改动，派生更多考题 | 否 |
| `cards.py` | 2.0 | 跑现有 oracle、派生考题、按固定规则挑 10 张任务卡 | 否 |
| `falsifier_eval.py` | 2.0 | 用 0.3 的实例给证伪器打分，测现有 oracle 在任务卡上的基线 | 否 |
| `r2_on_cards.py` | 2.0 | R2 能否算对任务卡里的每道考题 | 否 |
| `experiment21.py` | 2.1 | `generate`（调用模型）、`evaluate`、`report` | 是（`DEEPSEEK_API_KEY`） |
| `generalize.py` | 2.1 | 推广性检验：候选能否抓到任务卡以外的开发集 bug | 否 |
| `rescore.py` | 2.1 | 重新打分：每个 bug 跑一批查询，六个基线，按 bug 计数 | 否 |
| `mutant_probe.py` | 变异体 | `prepare`、`generate`、`build`、`run`、`gap`、`report`；`--set mech/mech2/llm` 选一批 | 否 |
| `mutant_llm.py` | 变异体 | 让模型按补丁或只给函数造变异体：`generate`、`extract` | 是（`N1N_API_KEY`） |
| `card_mutants.py` | 变异体 | 把可观察变异体整理成每张卡的考题（`card_mutants/`） | 否 |
| `card_mutant_score.py` | 变异体打分 | `run`、`report`、`compare`（一致性核对）；置换检验加 Holm 校正 | 否 |
| `iterate.py` | 2.2 | `run`（迭代并评测）、`report` | 是（`N1N_API_KEY`） |
| `divergence.py` | 分歧信号 | `build`（插桩版 sqlite3）、`run`、`report`、`check-gap` | 否 |
| `divcov_rt.c` | 分歧信号 | 插桩的计数运行时，只给变异位置所在的基本块计数 | — |
| `divergence_case.py` | 分歧信号 | 单例分析：`pairs`（逐对看两边输出）、`probe`（手动验证一对查询） | 否 |
| `gapfill.py` | 2.3 | `seeds`、`generate`、`falsify`、`score`、`mutants`、`determinism`（事后检查建库是否确定）、`report` | 是（`N1N_API_KEY`） |

**数据和结果**

| 路径 | 内容 |
| --- | --- |
| `cards/sqlite-NNNN.yaml` | 10 张任务卡（可见部分进提示词，留出考题不进） |
| `card_mutants/` | 每张卡对应的变异体考题；`_unassigned.yaml` 是没对应到卡的 |
| `results/pool.json` | 任务卡的候选池 |
| `results/exp21/<运行名>/` | 2.1 各轮的原始回复和评测：`trial`、`trial-low`、`full-nothink`、`full-think`、`card-general` |
| `results/generalize/`、`results/rescore/` | 推广性检验和重新打分的分数 |
| `results/mutant_probe/{mech,mech2,llm}/` | 各批变异体的定义、运行结果和 gap 标签；`llm/` 含模型原始回复 |
| `results/card_mutants/scores.json` | 任务卡变异体打分 |
| `results/iterate/` | 2.2 的原始回复和结果；`*_failed_run1*` 是作废的第一次 |
| `results/divergence/` | 分歧信号第 0 步的汇总和 gap 抽查 |
| `results/gapfill/` | 2.3 的原始回复（`raw/`）、候选、留出集打分、变异体打分、建库确定性检查 |

### 7.10 `reports/`：全部报告

都由脚本生成。重算命令见第 8.3 节和每份报告开头。

| 报告 | 内容 |
| --- | --- |
| `t0_check.json` | T0 验收 |
| `t1_candidates.{md,json}` | T1 候选的来源分布和验收 |
| `t2_builds.{md,json}` | T2 构建状态 |
| `t3_repro.{md,json}` | T3 复现状态和原因 |
| `0.1_corpus.{md,json}` | 语料：按状态、来源、发现 oracle、年份的分布 |
| `needs_human.md` | 11 条待人工确认的用例（未计入语料） |
| `0.2_refsem.md` | 参考语义覆盖率 |
| `0.3_prover.{md,json}` | 证明器覆盖面 |
| `phase0_summary.md` | 阶段 0 总结（T10） |
| `1.1_clustering.{md,json}` | 聚集性 |
| `2.0_cards.md` | 任务卡挑选过程和结果 |
| `2.0_falsifier.{md,json}` | 证伪器自检和现有 oracle 基线 |
| `2.1_trial.md`、`2.1_trial-low.md` | 2.1 两轮试跑 |
| `2.1_full-nothink.md`、`2.1_full-think.md` | 2.1 两次全量 |
| `2.1_generalize.md` | 2.1 推广性检验和修订提示词（**结论已被重新打分推翻**） |
| `2.1_rescore.md` | 2.1 重新打分（2.1 的主结论） |
| `mutant_probe.md`、`mutant_probe_mech2.md`、`mutant_probe_llm.md` | 变异体探针：机械第一批、第二批、模型生成 |
| `2.0_card_mutants.md` | 任务卡的变异体考题 |
| `2.0_card_mutant_score.md` | 任务卡变异体打分 |
| `2.2_iterate.md` | 实验 2.2 |
| `divergence_step0.md` | 分歧信号第 0 步 |
| `2.3_gapfill.md` | 实验 2.3 |
| `preexp_handoff.md` | 预实验交接报告（阶段 0、1.1、2.1，数据截至 2026-12-10） |
| `summary_2026-12-13.md` | 阶段 0 至 2.3 的工作汇总 |
| `phase3/` | 阶段 3 的全部报告，入口是 `summary.md`（3.0–3.4）、`3.5_summary.md`、`3.5DE_summary.md`、`3.5FGH_summary.md` |
| `oracleevo/` | OracleEvo 的验收报告；各次运行的报告不在 Git 里，随数据包转交 |

### 7.11 `tests/`

按被测模块命名。全部在容器里跑：`mingw32-make test`。

| 测试文件 | 被测模块 |
| --- | --- |
| `test_smoke.py` | Python 版本 ≥ 3.11 |
| `test_fossil_index.py`、`test_run_sql.py`、`test_canon.py` | T0 工具 |
| `test_collect.py` | T1 的采集和去重 |
| `test_build_candidates.py`、`test_reproduce.py`、`test_corpus.py` | T2–T4 |
| `test_summary_report.py` | T10 总结 |
| `test_refsem.py` | R2 和覆盖率评测 |
| `test_prover_*.py`（4 个） | 证明器的实例化、适配器、SQLite 实测、报告 |
| `test_clustering.py` | 1.1 |
| `test_phase2_oracle.py` | oracle 判定、槽位切分、派生考题、任务卡 |
| `test_falsifier.py` | 证伪器 |
| `test_experiment21.py`、`test_generalize.py`、`test_rescore.py` | 2.1 |
| `test_mutant_probe.py`、`test_card_mutant_score.py` | 变异体 |
| `test_divergence.py`、`test_divergence_case.py` | 分歧信号 |
| `test_gapfill.py` | 2.3 |
| `test_phase3_*.py`、`test_exp35*.py` | 阶段 3，多数需要归档包 |
| `oracleevo/` | OracleEvo，场景测试需要两个归档包 |
| `test_pack_archive.py` | 归档打包 |

## 8. 环境与重跑

### 8.1 从零搭环境

需要 Docker 和 Git。宿主机是 Windows 时用 `mingw32-make`（Strawberry Perl 自带）代替 `make`。

```sh
# 1. 拉取第三方仓库（不进本仓库的 Git）
git clone --no-checkout https://github.com/sqlite/sqlite.git third_party/sqlite
git clone https://github.com/sqlancer/bugs.git third_party/sqlancer-bugs
git -C third_party/sqlite config core.autocrlf false

# 2. 解压向原作者要来的两个归档包（放在仓库根目录）
tar -xzf coevodb-archive-data.tgz
tar -xzf coevodb-archive-binaries.tgz

# 3. 构建实验镜像（Ubuntu 22.04 + Python 3.11 + 构建工具 + JDK 17）
make env                     # 网络慢时：make env PIP_INDEX_URL=<PyPI 镜像>

# 4. 生成 Fossil 哈希 → Git 提交索引（data/fossil_index.tsv，约 1 秒）
make fossil-index

# 5. 跑全部测试
make test
```

测试结果（2026-12-21，全新克隆）：有两个归档包时 1047 passed；没有时 994 passed、43 skipped、10 个失败或出错，都是缺少归档里的文件。

归档包由原作者用 `python tools/pack_archive.py` 生成，输出在 `builds/_handoff/`，附 `SHA256SUMS`。数据包（446 MB）丢了无法重建；二进制包（422 MB）只是省去重新构建的时间。

所有实验命令都在容器里跑：仓库挂载到 `/work`，ccache 和临时 git worktree 放在 Docker 命名卷 `coevodb-ccache`、`coevodb-wt` 里。`make shell` 进入交互 shell。

### 8.2 在本机（Windows）上的注意事项

- 在主检出（原作者机器上是 `D:\CoEvoDB_new`）里工作，make 命令不用加参数，例如 `mingw32-make test`。只有在另开的 git worktree 里工作时（worktree 里没有 `third_party/sqlite`），才需要加 `SQLITE_REPO=D:/CoEvoDB_new/third_party/sqlite`。
- 从 Git Bash 直接 `docker run` 时加 `MSYS_NO_PATHCONV=1`，否则 `-w /work` 会被改写成 Windows 路径。Makefile 里已经设好。
- Docker Desktop 不会自动启动，先手动打开。

### 8.3 命令一览

**阶段 0**

```sh
make t0-check           # T0 验收，结果 reports/t0_check.json（只测流程、复用缓存：python tools/t0_check.py --warm）
make candidates         # T1
make build-candidates   # T2：1060 个版本，从空缓存约 80 分钟
make reproduce          # T3：约 3 分钟
make corpus             # T4：bug 目录、index.csv、报告
make recheck            # 清空缓存，随机抽 10 个 bug 重建复验（换一批：make recheck SEED=7）
make coverage-dev       # 0.2：开发集上跑 R0、R0-buggy、R1、R2、R3
make difftest           # 0.2：R2 对 R0 的差分自检
make report-refsem      # 0.2 报告（不重跑求值器）
make prover-env         # 0.3：拉取证明器、构建镜像 coevodb-prover（需要 BuildKit 和宿主机 Python）
make prover-instances   # 模板 → prover/instances/
make prover-smoke       # 冒烟测试（含构建对照用的最新版 SQLite）
make prover-run         # 全部实例 × 全部证明器（跳过已有结果）
make prover-sqlite-check
make prover-report      # 0.3 报告
make summary            # 阶段 0 总结
```

注意：重跑 `make candidates` 到 `make corpus` 会按当时的结果重新编号和划分 bug，而已入库的后续结果都按现在的编号记录。

**阶段 1、2（不调用模型的部分）**

```sh
make clustering          # 1.1
make cards               # 任务卡（依赖 clustering）
make falsifier-eval      # 证伪器自检
make r2-on-cards         # R2 能否算对任务卡考题
make exp21-report RUN=full-think   # 2.1 各轮报告（回复已缓存）；RUN 可取 trial、trial-low、full-nothink、full-think
make generalize          # 2.1 推广性检验
make rescore             # 2.1 重新打分，约 3 分钟
make mutant-probe        # 机械变异体第一批，约 5 分钟
make card-mutants        # 任务卡变异体考题
make card-mutant-score   # 任务卡变异体打分，约 2 小时；只重出汇总：python phase2/card_mutant_score.py report
make divergence          # 分歧信号第 0 步，约 100 分钟；只重出：python phase2/divergence.py report
make gapfill-report      # 2.3 报告
```

机械第二批和模型变异体没有单独的 make 目标，命令见 `logs/progress.md` 2026-12-12「变异体扩充」一节。

证伪一个候选 oracle（在 `make shell` 里）：

```sh
python phase2/falsifier.py <候选.yaml> --card phase2/cards/<bug>.yaml
```

**阶段 3（不调用模型的部分，需要数据包）**

```sh
make phase3-replay       # 3.0：重放旧候选，建分析表
make phase3-31 phase3-32 phase3-33 phase3-34
make phase3-report       # 只重出 3.0–3.4 的报告
python -m phase3.exp35de report          # 3.5D、3.5E，在 make shell 里执行，下同
python -B -m phase3.exp35fgh report      # 3.5F–H
python -B -m phase3.exp35fgh verify      # 3.5F–H 的独立核对
```

不要直接跑 `python -m phase3.exp35 report`：它会删掉 `reports/phase3/3.5_summary.md` 里人工写的「综合研究结论」一节。要重出就用 `--reports-dir` 指定别的目录。

### 8.4 调用模型的实验

| 目标 | 需要的环境变量 | 说明 |
| --- | --- | --- |
| `make exp21-generate` | `DEEPSEEK_API_KEY` | 2.1；参数 `RUN`、`CARDS`、`PER_CONDITION`、`MAX_COST`、`EFFORT` 等见 Makefile |
| `python phase2/mutant_llm.py generate` | `N1N_API_KEY` | 模型变异体 |
| `make iterate` | `N1N_API_KEY` | 2.2，上限 2 美元 |
| `make gapfill-generate` | `N1N_API_KEY` | 2.3，上限 12 美元 |
| `python -m phase3.exp35 generate` | `N1N_API_KEY` | 3.5A–C，120 个请求 |
| `make oracleevo-pilot`、`python -m oracleevo compare` | `N1N_API_KEY` | OracleEvo，见第 8.7 节 |

- 密钥只按变量名传进容器，不写进任何文件。
- 原始回复都已缓存在 `phase2/results/` 下，重出报告不需要再调用模型；已有回复的请求不会重发。
- 每次花钱的运行都要用户先同意额度，并先冒烟一轮。

### 8.5 只能跑一次的步骤

- **0.2 留出集**：已在 T7 跑过，结果已入库。要从零复现，需要当时冻结的求值器代码，这个旧版本不在本仓库；当时的做法是在容器里对 R0、R0-buggy、R1、R2、R3 逐个执行 `python refsem/run_coverage.py --evaluator <名称> --split heldout --final`。
- **2.3 留出集打分**：`make gapfill-heldout` 要用当时冻结的代码，这个旧版本不在本仓库；结果文件已存在时脚本也拒绝重跑。
- **OracleEvo 独立评分**：76 个旧 bug 已在 `v2_compare` 用过一次，以后只能当开发数据。
- 开发期间不看留出集的用例和结果（CLAUDE.md 第 10 条）。

### 8.6 Git 标签

原开发历史里有三个标签：`phase0-done`（T10 完成，停在检查点 C4）、`refsem-frozen`（0.2 留出集评测用的求值器代码）、`gapfill-frozen`（2.3 留出集打分用的代码）。代码和报告里还会出现这些名字，但本仓库只有最终版，没有这些标签。

### 8.7 OracleEvo V1（端到端系统）

快回路用现有关系找 bug，慢回路把找不到的错误变成任务卡，复用、组合或请模型写新关系，验证通过后放回快回路。设计见 [docs/OracleEvo_V1_E2E_Build_Plan.md](docs/OracleEvo_V1_E2E_Build_Plan.md)，数据格式见 [docs/oracleevo_contracts.md](docs/oracleevo_contracts.md)，进度见 [logs/oracleevo_progress.md](logs/oracleevo_progress.md)。

```sh
mingw32-make oracleevo-test                      # 测试
mingw32-make oracleevo-replay RUN=my_replay      # 录制验收并核对，不发模型请求
mingw32-make oracleevo-pilot RUN=my_pilot        # 五轮真实试运行并核对；需要 N1N_API_KEY，最多 10 次请求，要付费
mingw32-make oracleevo-resume RUN=my_pilot       # 中断后接着跑，已收到的回答不会重发
mingw32-make oracleevo-report RUN=my_pilot       # 生成报告
```

正式比较 `v2_compare` 在 76 个没用过的旧 bug 上评分。报告随数据包转交，解压后见 `reports/oracleevo/v2_compare/summary.md`。

- 运行编号不能重复，用过的会被拒绝，所以旧结果不会被覆盖。
- 运行数据写在 `builds/_oracleevo/v1/<编号>/`，报告写在 `reports/oracleevo/<编号>/`，都不进 Git。
- 改了 `oracleevo/` 里影响决策的代码后，旧的运行不能再 `resume`，要换新编号重跑。
- 对照组比较：`python -m oracleevo compare --config configs/oracleevo/compare_live.yaml --run-id <编号> --split dev`，最多 60 次付费请求。
- 独立评分，每个比较只做一次：`python -m oracleevo evaluate --frozen builds/_oracleevo/v1/<编号>/frozen/manifest.json --split independent --data independent/manifest.json`。
- 独立目标来自 2019 年以前的修复，收集和复现脚本是 `python -m oracleevo.newbugs`，清单在 `independent/manifest.json`。
- 其他命令（`doctor`、`freeze`、`shelf`、`export-answers`）见 `python -m oracleevo --help`。

## 9. 工作约定

完整内容见 [CLAUDE.md](CLAUDE.md)。要点：

- **宁可少收，不收查不清来源的。** 每条 bug 有来源 URL 和修复提交；查不清的写进 `logs/open_questions.md`。
- **判定程序化。** 复现、覆盖率、证明结果、oracle 是否抓到，一律由脚本比较输出得出。模型只用来写代码和写 oracle 模板，不判定结果。
- **判定方法先定后跑。** 写进 `logs/decisions.md` 并提交后才跑实验；事后分析单独标明。
- **可重跑。** 报告里每个数字都由脚本产生，报告开头写重算命令。
- **检查点必停。** C1–C4 和之后各实验的检查点处，停下汇报，等用户确认。
- **网络只读、克制。** 优先用 Git 镜像；抓网页间隔 ≥ 1 秒，原文缓存到 `corpus/raw/`。不向 SQLite 报告 bug。

## 10. 术语

| 术语 | 含义 |
| --- | --- |
| oracle | 判断数据库结果对不对的规则。本项目里是「两条必须返回相同结果多重集的查询模板」 |
| TLP | Ternary Logic Partitioning：按谓词的真、假、NULL 拆分查询再合并，应与原查询相同 |
| NoREC | 把 WHERE 条件挪到投影里计数，绕开优化器，两边计数应相同 |
| EET | 对表达式做等价变换，结果应不变 |
| 六个现有 oracle / 六个基线 | TLP、NoREC、EET + SubqueryBarrier、DistinctUnion、CountWrap |
| 开发集 / 留出集 | 语料按修复时间切开：2023-11-10 前修复的 161 个、之后的 160 个。留出集只用于一次性确认 |
| 考题 | 一个（建库语句，一条查询），出错版和修复版在这条查询上结果不同 |
| 漏洞（gap） | 六个现有 oracle 都抓不到的考题或变异体 |
| 抓到 | 修复版（或基线）上两边相同、出错版（或变异体）上两边不同，重跑一致，且不是写死的 |
| 写死 | 候选只对原 bug 那条查询成立，套在无关查询上也「抓到」 |
| 任务卡 | 给模型看的一个 bug 的说明：出错位置、机制、错误形态、现有 oracle 为何漏掉、触发查询 |
| 触发查询 | 一个 bug 的建库语句加出错的那条查询 |
| 证伪器 | 在随机小库和陷阱库上找反例，打回会冤枉正确 DBMS 的候选 |
| 变异体 | 在最新版 SQLite 源码上做小改动造出的人造 bug |
| 可观察 | 至少一条查询在基线和变异体上都不报错、结果不同 |
| 机械变异体 / 模型变异体 | 由脚本替换运算符造的 / 由模型按补丁或函数源码造的 |
| R0–R3 | 0.2 的五个求值器（另有 R0-buggy），见第 4.1 节 |
| 预定口径 / 事后口径 | 跑之前定下的判定 / 看到结果后才加的分析，只作参考 |
| C1–C4 | 阶段 0 的四个检查点 |
