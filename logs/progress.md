# 进度日志

## 2026-12-10（第 1 天，T0）— 完成

T0 用时不到 1 天预算，验收全部通过。重跑命令：`make t0-check`（Windows：`mingw32-make t0-check`），结果在 `reports/t0_check.json`。

**验收自查**

| 验收项 | 结果 | 数字 |
| --- | --- | --- |
| 3 个不同年份的修复提交，3 分钟内完成「建出错版 → 建修复版 → 两边跑用例」 | 通过 | 冷启动（强制重建、关闭 ccache）：2019 年 25.9 秒，2020 年 29.9 秒，2023 年 30.3 秒 |
| `fossil_index.tsv` 能命中 sqlancer/bugs 里任意 5 个修复链接 | 通过 | 抽样 5/5（种子 0）；全部合格修复链接 88/88 |
| 流程写进 `README.md`，一条命令可重跑 | 通过 | `make t0-check` |
| 进入容器后 `python -m pytest` 能跑通 | 通过 | `make test`：44 passed |

三个样本在两个版本上都出现了与来源预期一致的分歧：2019 年样本出错版少返回一行；2020 年样本出错版返回 0、修复版返回 1；2023 年样本修复版返回回归测试预期的三行 `'1'`。

**关键数字**

- 环境：Ubuntu 22.04，Python 3.11.18（uv），gcc 11.4.0，tclsh 8.6.12，OpenJDK 17.0.21；sqlglot 30.39.0，duckdb 2.0.1，pandas 3.1.2（完整列表见 `requirements.lock`）。
- SQLite Git 镜像：HEAD `693d3460f96a`（2026-12-09），全部分支共 38,007 个提交，全部带 `FossilOrigin-Name`。
- 单个版本冷构建约 25–30 秒（16 核，`make -j8`，两个版本并行）。
- sqlancer/bugs：SQLite 条目 193 条，按 T1 条件合格 84 条（2019 年 76 条，2020 年 8 条），比计划估计的「90 多条」略少。

**问题与处理**

- Ubuntu 22.04 官方源的 `python3.11` 是 3.11.0rc1，已改用 uv 安装正式版（见 `decisions.md`）。
- 本机访问 PyPI 慢，第一次构建镜像读超时；已加长超时和重试，并支持指定镜像源。
- 子 agent 写的 `fossil_index.py` 起初只认 64 位 SHA3 哈希，漏掉 2017 年前的 18,394 个提交；已修复并补测试。
- 待 T3 决定：报错是否按语句归属并参与比较（见 `open_questions.md`）。

**下一步**：T1 采集候选，结束时到检查点 C1。

## 2026-12-10（T1）— 完成，停在检查点 C1

重跑命令：`make candidates`（Windows：`mingw32-make candidates`），结果在 `corpus/candidates.jsonl` 和 `reports/t1_candidates.{md,json}`。

**验收自查**

| 验收项 | 结果 | 数字 |
| --- | --- | --- |
| 每条候选都有至少 1 个来源 URL、一个修复引用、一个用例或用例位置 | 通过 | 577/577（`reports/t1_candidates.json` 的 `acceptance_failures` 为空） |
| C1 门槛：候选 ≥ 80 | 达到 | 577 |

**关键数字**（按修复提交去重后）

| source / found_by | PQS | NoREC | TLP | EET | CODDTest | unknown | 合计 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| sqlancer-bugs | 42 | 37 | 3 | 0 | 0 | 0 | 82 |
| paper | 0 | 8 | 1 | 8 | 2 | 2 | 21 |
| git-log | 0 | 0 | 0 | 0 | 0 | 474 | 474 |
| 合计 | 42 | 45 | 4 | 8 | 2 | 476 | 577 |

- 非 sqlancer/bugs 来源 495 条。
- 提交历史：12,600 个提交 → 531 条（合并前）。其中只有一小部分提交信息明确写了「结果错误」，多数只是引用了报告并带查询回归测试，会混有非逻辑 bug，靠 T3 复现规则筛。
- 有余量可扩：705 个提交因为没有新增 `do_execsql_test` 查询用例被排除。

**问题**：见 `open_questions.md`（CODDTest 缺 4 条链接；两个合并提交的出错版取法）。

**下一步**：等 C1 确认后做 T2（定位版本并构建）。

## 2026-12-10（T2）— 完成

重跑命令：`make build-candidates`（Windows：`mingw32-make build-candidates`），结果在 `corpus/builds.jsonl` 和 `reports/t2_builds.{md,json}`。

**验收自查**

| 验收项 | 结果 | 数字 |
| --- | --- | --- |
| 每条候选都有构建状态 | 通过 | 577/577 |
| 构建失败率写进日报 | 通过 | 0.0%（577 条全部成功；1060 个版本，失败 0） |

- 全量构建用时 4782 秒（10 个并行，每个 `make -j2`）。
- 71 条候选用了额外编译选项；13 条的版本取法有备注（合并提交或多个修复提交），其中 2 条记入 `open_questions.md`。

**下一步**：T3 复现与验收。

## 2026-12-10（T3）— 完成

重跑命令：`make reproduce`（Windows：`mingw32-make reproduce`），结果在 `corpus/repro.jsonl` 和 `reports/t3_repro.{md,json}`。连跑两次逐条记录一致。

| 状态 | 数量 |
| --- | --- |
| reproduced | 321 |
| needs_human（C2 由人确认） | 11 |
| excluded（只是报错、崩溃或超时） | 68 |
| not_reproduced | 177 |

- 复现成功 321 个（通过线 ≥ 50），其中非 sqlancer/bugs 来源 251 个。
- not_reproduced 的主要原因：两版输出相同；用例依赖测试专用扩展或 TCL 变量，在 CLI 里报错。

**下一步**：T4 补丁、特征与划分，结束时到检查点 C2。

## 2026-12-10（T4）— 完成，停在检查点 C2

重跑命令：`make corpus`、`make recheck`。结果：`corpus/bugs/`、`corpus/index.csv`、`reports/0.1_corpus.md`、`reports/needs_human.md`。

**验收自查**

| 验收项 | 结果 | 数字 |
| --- | --- | --- |
| 复现成功的 bug ≥ 50，每个有完整目录 | 通过 | 321 个 |
| 清空构建缓存后随机抽 10 个，一条命令得到相同结论 | 通过 | `make recheck`（种子 1）：10/10 |
| 报告含按状态、来源、发现 oracle、年份的分布表和非 SQLancer 来源数 | 通过 | 非 sqlancer/bugs 来源 251 个 |

另外用现有缓存对全部语料复验（`python tools/recheck.py --all`）：321/321 一致。

**关键数字**

- 开发集 161 个（2019-01-25 至 2023-11-10），留出集 160 个（2023-11-10 至 2026-12-05）。
- 留出集里非 sqlancer/bugs 来源 160 个，开发集 91 个。
- 修复只改扩展模块的 bug 47 个（开发集 13，留出集 34）。
- 需要人工判断且已计入语料的个例：0 个。

**下一步**：等 C2 确认后做 T5、T8。

## 2026-12-10（C2）— 已确认通过

用户确认 C2 通过，继续 T5、T8。11 条 `needs_human` 没有逐条确认，按规则不计入语料；语料固定为 321 个（开发集 161、留出集 160），0.2 开始后不再重新编号和划分。

## 2026-12-10（T5）— 完成

重跑命令：`mingw32-make coverage-dev`，结果在 `refsem/results/`。开发集（161 个）基线：

| 求值器 | 覆盖 | 不支持 | 算错 |
| --- | --- | --- | --- |
| R0（修复版关闭优化，对照组） | 155（96.3%） | 4 | 2 |
| R1（sqlglot 执行器） | 31（19.2%） | 124 | 6 |
| R3（转 DuckDB） | 35（21.7%） | 118 | 8 |

附带测量：出错版关闭全部优化后即可算对的 bug 73/161（45.3%）。

R2 的实现顺序按 `reports/0.1_corpus.md` 里开发集的特征频率。

## 2026-12-10（T6）— 完成

重跑命令：`mingw32-make coverage-dev`、`mingw32-make difftest`。

- R2 开发集覆盖 118/161（73.3%），不支持 41，算错 2。覆盖曲线见 `refsem/results/R2_curve.csv`。
- 单元测试取自 SQLite 文档《Datatypes In SQLite》的类型亲和、比较、排序规则示例，预期值同时用系统 SQLite 核对。
- 差分自检（对 R0，种子 1 起 6000 例）：一致 5992，分歧 4，不支持 4。
- 2 个算错：sqlite-0064（结果取决于常量表达式上的唯一索引，R2 按计划忽略索引）；sqlite-0097（最新版 SQLite 与该修复版结果不同）。

## 2026-12-10（T5–T7 小结）— 0.2 未通过

重算命令：`mingw32-make report-refsem`，报告 `reports/0.2_refsem.md`。

**验收自查**

| 验收项 | 结果 |
| --- | --- |
| 留出集只跑一次 | 是（跑之前冻结了代码，之后未改求值器） |
| 报告数字可用一条命令重算 | `make report-refsem` |
| 通过线：R1 或 R2 留出集覆盖率 ≥ 50% | **未通过**：R2 53/160（33.1%），R1 15/160（9.4%） |

开发集与留出集差距大（R2 73.3% 对 33.1%）。留出集里扩展模块 bug 更多（34 对 13，R2 一个也覆盖不了），不支持最多的是虚拟表、内置函数、行值 IN、JSON。4 个算错个例中 2 个是 R2 自身的 bug（按冻结规则未修）。

## 2026-12-10（T8、T9）— 完成，0.3 未通过；停在检查点 C3

重算命令：`mingw32-make prover-report`（读已有结果）；从头重跑见 `reports/0.3_prover.md` 开头。

**验收自查**

| 项 | 结果 |
| --- | --- |
| 证明器安装与冒烟 | SQLSolver、QED、VeriEQL 都可用 |
| 实例 | 正例 330 对，负对照 212 对 |
| 正例被至少一个完全证明器判 EQ ≥ 60% | 216/330（65.5%），达到 |
| 负对照判 EQ = 0 | **未达到**：95 对；其中 25 对在 SQLite 上有反例，是证明器判错 |
| SQLite 实测：正例里出现 differs | 0 对 |

**C3 待决定**

1. 0.2 未通过（见上节）：按计划的回退是「结论标为疑似，退回多 DBMS 投票」，但投票方案（R3）在留出集上只覆盖 13.8%。
2. 0.3 未通过：负对照口径、SQLSolver 的 EQ 是否可信（见 `open_questions.md`）。
3. 「≥ 60%」阈值：65.5% 依赖模板配比（TLP-聚合占 120/330，两个完全证明器在这一族分别为 23.3% 和 0%）。
4. 方言敏感的常量传播对：SQLite 实测 0 对 differs，建议按普通正例计。

**下一步**：等 C3 确认后做 T10（总结报告）。

## 2026-12-10（C3）— 已确认通过

用户确认 C3 通过，继续 T10。C3 列出的问题没有逐条答复，通过线和口径保持计划原文（见 `decisions.md`）。0.2、0.3 的结论仍是「未通过」。

## 2026-12-10（T10）— 完成，停在检查点 C4

重算命令：`mingw32-make summary`，报告 `reports/phase0_summary.md`。

**交付物自查**

| 交付物 | 结果 |
| --- | --- |
| `corpus/`：候选清单、每个 bug 的目录、`index.csv` | 齐；`python tools/recheck.py --all`：321/321 一致 |
| `tools/`、`refsem/`、`prover/` 的代码和测试全部通过 | `make test`：167 passed |
| 四份报告 | 齐；0.2、0.3 报告重新生成后与入库版本一致 |
| `logs/` 三份日志 | 齐 |
| `README.md`：重建环境、重跑实验的命令 | 补了 T5–T10；没有从全新环境整套重跑验证过 |
| Git 标签 `phase0-done` | 已打（在原开发历史里，本仓库没有） |

**结论**：0.1 通过（321 个）；0.2 未通过（R2 留出集 33.1%）；0.3 未通过（正例 65.5%，负对照判 EQ 95 对）。

**C4 待决定**：是否进入实验 2.1。计划的条件（0.1、0.2 通过）不满足；总结报告建议只用 R2 能算对的 bug 做任务卡，并先补任务卡缺的字段、第二道考题和最小版证伪器。

## 2026-12-10（1.1 聚集性）— 通过

C4 后用户确认按「聚集性 → 实验 2.1 准备 → 按需扩 R2」的顺序继续。重算命令：`mingw32-make clustering`，报告 `reports/1.1_clustering.md`。

- 引擎里 bug 权重最多的 20 个函数占 35.7%，按代码行数随机落点平均 20.1%（99 分位 23.8%）。超过运行前定下的通过线。
- 用开发集挑的 50 个热点函数（引擎代码的 11.7%）命中留出集 31.4% 的 bug，随机预期 15.7%。

## 2026-12-10（2.1 准备）— 三项完成

| 项 | 结果 | 重算命令 |
| --- | --- | --- |
| 任务卡（含出错位置、机制、错误形态、现有 oracle 为何漏掉） | 10 张，从 22 个合格 bug 里按固定规则选 | `mingw32-make cards`，`reports/2.0_cards.md` |
| 第二道考题（留出） | 每张 2–6 道，共 38 道 | 同上 |
| 最小版证伪器 | 有反例的 134 对全部打回，等价的 330 对无一误打回；现有 oracle 在留出考题上抓到 0/38（基线） | `mingw32-make falsifier-eval`，`reports/2.0_falsifier.md` |

R2 按需扩充：任务卡 48 道考题全部算对（`mingw32-make r2-on-cards`），本轮不改 R2。

**还没做**：实验 2.1 本身（要调用 LLM，见 `open_questions.md`）；按三种条件生成提示词的脚本。

## 2026-12-10（2.1 试跑）— 流程跑通，还不能下结论

重算命令：`mingw32-make exp21-report RUN=trial`、`mingw32-make exp21-report RUN=trial-low`（读缓存的回复和评测结果）。模型 deepseek-flash，3 张卡，两轮合计费用上界 1.88 美元。

「过证伪器且抓到留出题 / 请求数」：

| 条件 | 第一轮（默认思考强度） | 第二轮（low） |
| --- | --- | --- |
| 给整张任务卡 | 2/15（截断 9） | 2/12（截断 6） |
| 只给触发查询 | 0/15（截断 5） | 0/12（截断 1） |
| 什么都不给 | 1/15（截断 0） | 0/11（截断 0） |

- 两轮里任务卡组都最高，尽管它被截断得最多。但成功数只有个位数，不能下结论。
- 主要问题：思考过程撞到 32000 token 上限，被截断的请求没有答案；降到 low 仍然截断。
- 第二轮因费用上限停在 35/45。

## 2026-12-10（2.1 全量，关闭思考）— 未通过

重算命令：`mingw32-make exp21-report RUN=full-nothink`。300 个请求，10 张卡，费用上界 0.12 美元，没有截断。

| 条件 | 过证伪器 | 过且抓到留出题 |
| --- | --- | --- |
| 给整张任务卡 | 50/100 | 2/100 |
| 只给触发查询 | 44/100 | 1/100 |
| 什么都不给 | 35/100 | 3/100 |

- 按卡分层单侧置换检验：整卡 > 触发查询 p=0.50，整卡 > 无信息 p=0.81。
- 总共只有 6 个成功候选，这个设置下即使任务卡有中等作用也很难测出来。结论限于「deepseek-flash 关闭思考」。

## 2026-12-10（2.1 第二次全量，开启思考）— 通过

重算命令：`mingw32-make exp21-report RUN=full-think`。150 个请求，10 张卡，费用上界 4.97 美元，没有截断。

| 条件 | 过证伪器 | 过且抓到留出题（预定指标） | 事后：去掉写死的候选 |
| --- | --- | --- | --- |
| 给整张任务卡 | 43/50 | 15/50 | 9/50 |
| 只给触发查询 | 44/50 | 3/50 | 1/50 |
| 什么都不给 | 50/50 | 1/50 | 1/50 |

- 预定检验：整卡 > 触发查询 p=0.0013，整卡 > 无信息 p=0.0001。去掉写死后 p=0.0047、0.0061。
- 第一次全量（关闭思考）未通过，两次都保留。结论限于开启思考的 deepseek-flash。
- 限制：三次运行里「抓到原题」和「抓到留出题」的候选数完全相同，说明留出题太接近原题，还没有检验能否抓到同机制的其他 bug。
- 写死的候选能通过现在的证伪器：它们在最新版上两边确实相等。
- 三轮实验累计费用上界约 6.97 美元。

## 2026-12-10（2.1 推广性检验）— 任务卡没有帮助抓到别的 bug

重算命令：`mingw32-make generalize`（不调用模型）。目标是开发集里任务卡以外、能套模板的 104 个 bug。

| 开启思考的候选 | 至少抓到 1 个别的 bug | 合起来抓到 | 其中 TLP/NoREC/EET 漏掉的 |
| --- | --- | --- | --- |
| 给整张任务卡 | 19/43 | 78 | 9 |
| 只给触发查询 | 36/44 | 77 | 8 |
| 什么都不给 | 40/50 | 72 | 4 |

- TLP、NoREC、EET 合起来抓到 72/104；它们漏掉的 32 个里，两次实验的全部模型候选合起来抓到 15 个。
- 任务卡组的候选更专门：多数在别的 bug 上什么也抓不到。在自己卡上成功的 17 个候选里只有 7 个抓到过别的 bug。
- 相关 bug（改了同一函数）命中率 2/21，不相关 23/1747；相关 bug 太少，不能下结论。

## 2026-12-10（2.1 修订提示词）— 有改善，但任务卡仍不如什么都不给

重算命令：`mingw32-make generalize`。50 个请求，费用上界 2.06 美元。主指标：过证伪器且抓到至少一个 TLP/NoREC/EET 漏掉的别的 bug。

| 条件 | 主指标 | 合起来抓到的、现有方法漏掉的 bug |
| --- | --- | --- |
| 任务卡 + 要求推广 | 22/50 | 7 |
| 给整张任务卡（原提示词） | 14/50 | 9 |
| 只给触发查询 | 24/50 | 8 |
| 什么都不给 | 31/50 | 4 |

- 修订版对原任务卡 p=0.056，没有达到 0.05；对另外两组没有优势。
- 「什么都不给」单个候选命中最多，但合起来覆盖的漏掉 bug 最少（探索性观察，没有检验）。
- 2.1 各轮累计费用上界约 9.03 美元。

## 2026-12-10（2.1 重新打分）— 看过具体 bug 有帮助，整张任务卡不比只给触发查询更好

重算命令：`mingw32-make rescore`（不调用模型，约 3 分钟），报告 `reports/2.1_rescore.md`。每个目标 bug 平均跑 60 条查询，基线加了 3 个不需要 WHERE 的 oracle。

主指标是开启思考的各组（50 个请求）合起来抓到几个六个基线都漏掉的 bug（共 25 个）：

| 条件 | 预定主指标 | 事后：去掉写错的和嵌入原题 SQL 的 |
| --- | --- | --- |
| 任务卡 + 要求推广 | 6 | 5 |
| 给整张任务卡 | 11 | 6 |
| 只给触发查询 | 8 | 6 |
| 什么都不给 | 3 | 3 |

- 预定检验：两个任务卡组都高于「什么都不给」（p=0.006、0.016）。任务卡组之间、「要求推广」对「只给触发查询」没有显著差别；整张任务卡对触发查询没有预定检验。
- 原来「什么都不给最好」的结论是只用一条查询打分造成的。
- 整张任务卡多出的部分主要来自把原 bug 的 SQL 嵌进模板的候选。
- 全部模型候选合起来抓到 15/25 个基线漏掉的 bug。
- 一致性核对：只用原查询时，旧打分的 2947 条抓到记录复现了 2945 条。

## 2026-12-12（变异体探针）— 机械变异和模型变异各跑了一轮

重算：`mingw32-make mutant-probe`（机械，不调用模型）；模型版见 `phase2/mutant_llm.py` 的说明。报告 `reports/mutant_probe.md`、`reports/mutant_probe_llm.md`。基线 SQLite `693d3460f96a`，4 个热点函数，95 个目标库、5710 条查询。

| 来源 | 变异体 | 可编译且有变化 | 可观察 | 其中现有 oracle 抓不到 |
| --- | --- | --- | --- | --- |
| 机械替换 | 186 | 167 | 36（22%） | 19 |
| 模型，按补丁 | 46 | 45 | 15（33%） | 2 |
| 模型，只给函数 | 10 | 10 | 8（80%） | 2 |

- 模型版 96 个请求（patch 72、free 24）只得到 56 个不重复变异体：同一函数的请求大量收敛到相同改动；patch 组 46 个变异体只落在 36 个位置，且多个补丁给出同一个改动，说明补丁内容对生成位置影响不大。
- 费用上界 1.84 美元（价格按 deepseek-flash 高峰价的 2 倍假定，n1n 网关价格未核实）。

## 2026-12-12（任务卡加变异体考题 + 交叉对照）— 没有看到任务卡带来针对这张卡的信息

重算：`mingw32-make card-mutants card-mutant-score`（不调用模型，后者约 16 分钟）。报告 `reports/2.0_card_mutants.md`、`reports/2.0_card_mutant_score.md`。变异体 59 个（对应到卡的 15、没有对应的 44），现有六个 oracle 一个都抓不到的 23 个；2.1 开启思考的四组候选（共 187 个）套上去。

- 交叉对照（自己卡的变异体抓到率 − 别的卡的）：四组平均差 −0.00、+0.07、+0.11、+0.07，p=0.90、0.31、0.18、0.36，都不显著；「什么都不给」（阴性对照）的差和任务卡组相当。
- 合起来抓到的变异体：任务卡+要求推广 53/59，整张任务卡 48/59，只给触发查询 49/59，什么都不给 40/59；其中现有 oracle 抓不到的 23 个：17、12、13、10。这个合并覆盖数没有做显著性检验。
- 每个候选平均抓到：20.9、16.5、24.9、26.0；任务卡组的单个候选并不更强，合起来覆盖更广。

## 2026-12-12（变异体第二轮 + 多样性对照）— 样本变多，结论不变

第二轮：再加 4 个函数、温度 1.0、把已有改动列给模型要求别重复；105 个请求，累计费用上界 3.93 美元（价格为假定，未核实）。变异体 56 → 132 个，可观察 23 → 50 个（38%）。命令：`python phase2/mutant_llm.py generate --round 2 --max-cost 4.5`，再 `mutant_probe.py --set llm build|run|gap|report`、`mingw32-make card-mutants card-mutant-score`。

- 打分用的变异体 86 个（对应到卡 32、没有对应 54），现有六个 oracle 一个都抓不到的 25 个。
- 交叉对照（自己卡 − 别的卡）：四组平均差 +0.019、+0.052、+0.055、+0.009，p=0.65、0.23、0.19、0.15，仍然都不显著。
- 多样性对照（探索性）：合起来抓到的变异体，看过具体 bug 的三组都比「什么都不给」多（+15、+10、+12，p≤0.004）；整张任务卡对只给触发查询 −2（p=0.89）；在现有 oracle 抓不到的 25 个上差异不显著（p=0.06–0.25）。

## 2026-12-12（实验 2.2 第一次运行）— 设置错误，作废

开启思考、max_tokens 16000：40 个迭代请求里 39 个被思考占满、没有输出 YAML（和 2.1 试跑同一个问题），没有产生有效改写，花费上界约 1.58 美元（假定价格）。我没有先冒烟一轮就整批跑，是我的疏忽。原始回复归档在 `phase2/results/iterate/raw_failed_run1/`，结果和报告同目录。第二次改为关闭思考（`thinking: disabled`，已确认有效）、输出上限 4000，并加了「一轮里一半以上回复无效就停止」的保护；总额度仍按 2 美元累计（含失败那次）。

## 2026-12-12（实验 2.2 第二次运行，关闭思考）— 训练集上变好，留出变异体上没有

重算：`mingw32-make iterate`（调用模型；本次累计费用上界 1.64 美元，含作废的第一次；`reports/2.2_iterate.md`）。8 条线，每条 5 轮；训练变异体 53、留出 33（现有 oracle 抓不到的：训练 11、留出 14）。

- 训练适应度：起点平均 33.0 → 迭代后 46.6（按训练适应度从 48 个缓存候选里选的是 47.9）。
- 留出变异体：每个候选平均抓到 4.2 → 5.9（配对 p=0.25）；迭代后对按训练选的对照 −1.0（p=0.71）；三组合起来都只抓到 13–14/33，现有 oracle 抓不到的 14 个里只抓到 1 个。
- 结论：反馈让候选在训练变异体上变好，但没有带来留出变异体上的增益，也不比「抽 48 个挑训练最好的」更好。

## 2026-12-12（变异体扩充）— 机械第二批 + 模型第三轮

重算：`python phase2/mutant_probe.py --set mech2 generate --from-corpus 40 --per-function 50 --exclude-set mech`，再 `build`、`run --prune`、`gap`、`report`；模型版 `python phase2/mutant_llm.py generate --round 3 --max-cost 4.95`、`extract`，再 `--set llm build|run|gap|report`；最后 `python phase2/card_mutants.py`。

- 机械第二批：开发集 bug 补丁改过最多的 40 个函数，每个最多 50 个位置（不重复第一批），共 1388 个变异体，1227 个可编译且有变化，273 个可观察，其中现有 oracle 抓不到的 138 个。
- 模型第三轮：12 个算值相关的函数，只给函数、关闭思考、温度 1.0，96 个请求约 0.21 美元（假定价格上界），变异体 132 → 205 个。
- 事故：机械两批的二进制目录同名，第二批覆盖/删除了第一批的；已改为按来源分目录，重编后第一批 167 个变异体的 run 结果与旧结果逐个一致（167/167），可信。
- 任务卡变异体考题现为：对应到卡的 + 未对应的共 386 个条目（mech2 273、mech 36、llm-patch 40、llm-free 37），其中未对应到卡的 346 个、现有 oracle 抓不到 175 个。

## 2026-12-13（任务卡变异体打分，扩充后）— 看过具体 bug 的组合起来覆盖明显更广；整张任务卡不比只给触发查询更好

重算：`mingw32-make card-mutant-score`（不调用模型，容器内约 115 分钟），报告 `reports/2.0_card_mutant_score.md`。判定方法跑之前定下（`logs/decisions.md` 2026-12-12「任务卡变异体打分（扩充后）」）。变异体 378 个，现有 oracle 抓不到的 177 个（其中机械第二批 138 个）。

| 条件 | 候选 | 每个候选平均抓到 | 合起来抓到（全部 / 现有 oracle 抓不到的） |
| --- | --- | --- | --- |
| 任务卡 + 要求推广 | 50 | 84.6 | 288 / 88 |
| 给整张任务卡 | 43 | 54.4 | 289 / 89 |
| 只给触发查询 | 44 | 92.0 | 272 / 72 |
| 什么都不给 | 50 | 85.8 | 222 / 38 |

- 主要检验（现有 oracle 抓不到的 177 个，五项 Holm 校正）：三个看过 bug 的组都多于「什么都不给」（+50、+51、+34，校正后 p=0.005、0.005、0.018），显著。「要求推广」「整张任务卡」对「只给触发查询」+16、+17，校正后 p=0.68，不显著。
- 交叉对照用的变异体没变（对应到卡的仍是 32 个），数字与 86 个时逐项相同，不是新证据。一致性核对：共有的 86 个变异体上 5976 对抓到记录逐个相同（`python phase2/card_mutant_score.py compare`，见报告局限一节）。
- 整张任务卡的单个候选最弱（平均 54.4），合起来覆盖最广：候选更专门、彼此不同。
- 局限：结论主要来自机械变异体；多样性对照没有去掉写死或嵌入原题 SQL 的候选（2.1 重新打分里整张任务卡多出的部分主要来自这类候选）。
- 没有调用模型。按 86 个估的耗时（约 40 分钟）偏低，实际 115 分钟。

## 2026-12-13（分歧信号第 0 步）— 未通过：两边执行不对称不是抓到的前提，也解释不了现有 oracle 的缺口

重算：`mingw32-make divergence`（不调用模型，容器内约 100 分钟；只重出报告：`python phase2/divergence.py report`）。报告 `reports/divergence_step0.md`，汇总数据 `phase2/results/divergence/summary.json`。判定方法跑之前定下（`logs/decisions.md` 2026-12-13）。基线 `693d3460` 用 gcc trace-pc 插桩，378 个变异体里 377 个对应到基本块；93 个开发集库；六个现有 oracle 加 187 个候选。

| 检验 | 通过线 | 结果 |
| --- | --- | --- |
| 一：被抓到的改写对里，两边在变异位置上执行不对称的比例 | ≥ 90% | 537464/642280 = 83.7%（223 个变异体），不满足 |
| 二：现有 oracle 都抓不到的变异体里，两边在变异位置上从不不对称的比例 | ≥ 50% | 34/177 = 19.2%，不满足 |

- 抓到率随不对称程度上升（建库阶段没执行变异位置的情形）：N 0.1%、S 2.5%、C 7.0%、P 18.9%。不对称让抓到的机会高得多，但不是前提；现有 oracle 抓不到的变异体，八成在两边已经不对称的情况下仍没被抓到。
- 事后分析（看到结果后加，不改判定）：(1) 旧的「现有 oracle 抓不到」标签偏多。旧 gap 阶段遇到变异体崩溃就跳过整个库，177 个里有 26 个其实能被抓到（抽查 8 组用旧方法重跑全部崩溃）；按重算的标签，检验二为 34/152 = 22.4%，仍不满足。(2) N 级的抓到几乎都来自续行上的 `&&`/`||` 变异，属于计量盲区；去掉这一类后检验一为 87.6%，仍不满足。(3) 按函数差别大：`sqlite3ExprImpliesNonNullRow`、`sqlite3ExprCompare` 的不对称比例为 99.9%、99.8%，`computeNumericType`、`sqlite3AtoF` 只有 18.8%、68.4%。
- 有效性核对：打点开销在 5026 批里全部一致，扣除后没有负数；插桩版结果与基线逐条相同；正序、倒序计数不一致而不计的（改写对，变异体）6679 个；候选的抓到集合与任务卡变异体打分相差 40/48 对（约 0.3%）。
- 按预定规则停下，不进入要调用模型的第 2 步。待用户决定的两件事见 `logs/open_questions.md`。

## 2026-12-13（变异体 gap 阶段修正）— 现有 oracle 抓不到的变异体 177 → 152；已有结论不变

重算：`python phase2/mutant_probe.py --set {mech,mech2,llm} gap` 和 `report`（三批合计约 9 分钟），`python phase2/card_mutants.py`，`python phase2/card_mutant_score.py report`，`python phase2/iterate.py report`，`python phase2/divergence.py report`。都不调用模型。

- 原因：gap 阶段以前把一个库的全部改写放进一个进程，变异体在任一查询上崩溃就丢掉整个库，少算了现有 oracle 的抓到。现在分批执行，崩溃时对半拆开。
- 现有 oracle 都抓不到的可观察变异体：mech 19 → 11，mech2 138 → 125，模型 20 → 16，合计 177 → 152；新增抓到的（oracle，变异体）对 112 个，与分歧第 0 步独立重算的结果一致。反方向只有 1 个：`mech2:sqlite3AtoF#031` 的 2 条旧抓到在分批执行下消失，它是否被抓到取决于同一进程里先跑了哪些查询。
- 卡片文件：28 个条目的标签变了；此外只有 2 个 `computeNumericType` 变异体的例子输出不同（它们输出的是每次运行都不同的大数，像未初始化内存）。
- 任务卡变异体打分（`reports/2.0_card_mutant_score.md`）：主要检验仍显著。三个看过 bug 的组对「什么都不给」+51、+52、+35，Holm 校正后 p = 0.003、0.003、0.009（修正前 +50、+51、+34，p = 0.005、0.005、0.018）；任务卡组对「只给触发查询」+16、+17，p = 0.684，仍不显著。各组合起来抓到的现有 oracle 抓不到的变异体：63、64、47、12（/152）。
- 2.2（`reports/2.2_iterate.md`）：训练、留出变异体里现有 oracle 抓不到的从 11、14 变成 1、13；三组在留出的这一列上都是 0/13（修正前 1/14）。结论不变。
- 分歧第 0 步（`reports/divergence_step0.md`）：检验二按修正后的标签为 34/152 = 22.4%，仍不满足；检验一不变（83.7%）。
- 没修：run 阶段有同样的问题（224 个变异体记为「只崩溃或挂起」），修了会改变变异体集合，记进 `logs/open_questions.md` 待定。

## 2026-12-13（实验 2.3：用过去的 bug 补将来的漏洞）— 预定判定未通过；停在检查点

判定方法 `docs/exp2.3_gapfill.md`（用户确认）；报告 `reports/2.3_gapfill.md`。重算：`mingw32-make gapfill-generate`（调用模型，回复已缓存）、`gapfill-falsify`、`gapfill-heldout`（只能跑一次，结果文件已存在时拒绝）、`gapfill-mutants`、`gapfill-report`；事后检查 `python phase2/gapfill.py determinism`。

- 生成：n1n deepseek-v4.1-flash，开启思考，T、N 各 70 个请求，费用上界 6.86 美元（上限 12）；冒烟和 7 批都没有触发停止规则（解析失败 1 个，截断 0 个）。过证伪器 T 66、N 69。
- 冻结前核对：开发集上完整试跑，六个基线抓到的考题集合、漏洞集合（25 个）与 2.1 重新打分逐个相同。
- 留出集（打分前冻结了代码，只跑一次）：考题 93 个，六个基线合起来抓到 44 个，漏洞 M = 49。**预定判定：k = 3/49 = 6.1%，未通过**（通过线 k ≥ 3 且 ≥ 20%）；T − N = +2，p = 0.50，不满足。
- 事后发现：「最新版零误报」作废了 106/135 个候选，几乎都来自 sqlite-0244（randomblob）和 sqlite-0245（rtree 随机分配 id）。打分器每 400 条查询重建一次库，这两个考题上一对查询的两边面对不同的数据，连 TLP、EET 也「误报」。开发集 104 个考题建库全部确定，以前的结果不受影响。去掉这 2 个考题重算：有效候选 T 63、N 66，k = 8/47 = 17.0%（仍未通过），T − N = +7，p = 0.006。这是看到结果后加的口径，交检查点决定。
- 次要结果（变异体，库都在开发集）：现有 oracle 抓不到的 152 个变异体中，T 抓到 17（事后口径 32），N 抓到 3（事后口径 9）。T 组提示词里有开发集 bug 的建库语句，这里对 T 有利。
- 抓到漏洞的主要是 `T__sqlite-0151__1`（RIGHT JOIN ON true/false 的改写，一个候选抓到 3 个）；N 组只抓到 sqlite-0234（MATERIALIZED CTE 改写，事后口径下 13 个 N 候选都抓到它）。
- 留出集已经用掉。待确认的问题写在 `logs/open_questions.md`。

## 2026-12-13（汇报材料与分歧信号单例分析）

- 汇报材料：在线文档「CoEvoDB 工作汇总（阶段 0 至 2.3）」加了每个实验的大白话讲解；另做了 12 页汇报幻灯片（真实 bug、证明器、任务卡、重新打分、人造 bug、分歧信号、留出集）。数字全部摘自 `reports/` 下的报告，出处写在幻灯片备注里；不调用模型，不碰留出集。
- 分歧信号单例分析（不是预定检验，只解释检验二为什么不通过）：`python phase2/divergence_case.py pairs r3__free__sqlite3ExprCollSeq__0`。这个变异体让表的第一列不再用声明的排序规则；在能观察到它的 3 个库上，现有 oracle 有 584 对改写在变异位置两边不对称，结果 546 对两边都没变、38 对两边错成同一个答案、0 对抓到。重算的四级计数与第 0 步存档一致（P 223、C 361、S 409、N 210）。原因有三类：TLP 的分区并集抵消了条件值的变化；NoREC 两边共用被弄坏的条件，一起错；执行变异位置时处理的是不受影响的列。`probe` 子命令验证：`c0 = 'A'` 对 `c0 COLLATE NOCASE = 'A'` 在基线上 1 = 1、变异体上 0 ≠ 1（这对是知道 bug 后构造的，只作说明）。其余 117 个没有逐个分析。

## 2026-12-13（README 重写）

- `README.md` 从「阶段 0 重跑说明」改写为整个项目的说明：当前状态、结论一览、时间线、各实验的做法和结果、问题与瓶颈（研究、测量、工程、待决定）、数据流、逐目录逐文件的作用、环境与重跑命令、术语。只整理已有结果，数字摘自 `reports/` 和本日志；README 里引用的路径用脚本核对过全部存在。
- 顺带核对：容器里 `mingw32-make test`：275 passed。

## 2026-12-16（分支合并回 main）

- `worktree-t1-candidates` 合并回 `main`（变基，线性历史），之后在主检出 `D:\CoEvoDB_new` 工作，make 不再需要 `SQLITE_REPO`。细节见 `logs/decisions.md` 同日条目。
- 新增仓库根目录的方法论文档 `记忆引导的 DBMS Oracle 发现：方法论框架.md`。

## 2026-12-16（派活基础设施）

- 为补实验做预设，目的是省主 agent 的 token：派发脚本 `tools/delegate.py`（codex / agy / grok 无头调用，分 cheap/std/strong 三档，结果写到 `logs/agent_runs/`，只打印摘要和 git 检测到的改动文件；`tests/test_delegate.py` 29 passed，宿主机 `python -m pytest -q tests/test_delegate.py`）、共用简报 `docs/agent_brief.md`、Claude 子 agent `runner`（haiku）/`coder`（sonnet）/`reviewer`（opus）（`.claude/agents/`），以及路由 skill `.claude/skills/delegate/SKILL.md`。
- 冒烟测试（读 Makefile 回答 test 目标的命令）：agy cheap、grok cheap、codex gpt-6.2-sol/low 答对；codex gpt-6-luna/low 编造了不存在的变量，所以 codex 的 cheap 档改用 gpt-6.2-sol/low。agy、grok 的写模式和 git 改动检测、引擎出错时自动换下一个都验证过。累计费用：`python tools/delegate.py stats`（grok 是 0.078 美元，codex 和 agy 走订阅额度，不显示费用）。

## 2026-12-16（实验 3.0–3.4 开始）

- 设计文档副本 `docs/OracleEvo_Phase3_Design.md`，预检副本 `phase3/phase3_preflight.py`（与 `C:\workspace` 原件逐字节相同）。
- 预检（容器，只读）：status OK，assignment_hash `51404eb2…1015` 与文档一致；清单 `phase3/results/v1/manifest.json`，冻结参数 `phase3/results/v1/config.json`。
- 主 agent 写了 `phase3/common.py`；派出 5 张任务卡（codex strong：replay、stats；codex std：audit+Makefile；grok strong：3.1；grok std：场景特征）。
- 任务卡记录（引擎/档位 → 验收）：replay（codex strong → 容器 26 passed；sqlite-0134 兼容 0 差异）；stats（codex strong → 27 passed）；audit+Makefile（codex std → 4 passed，`phase3-audit` 两次 freeze.json 哈希不变）；features（grok std → 通过）；3.1（grok strong → 9 passed）；3.1 去一函数改为重拟合（codex std → 11 passed）；tables（codex strong → 9 passed）；3.2（grok strong → 7 passed）；3.3、3.4（codex strong → 8、17 passed）；复核 3.3（grok strong ro）、3.4（grok strong ro，agy 因无头权限失败自动换 grok）→ 修正（codex strong → 20、26 passed）。容器里 `python -m pytest -q tests/test_phase3_*.py`：144 passed。
- 冒烟（`mingw32-make phase3-smoke`，5 库，约 15 分钟）：单例核对与存档完全一致（N/S/C/P 210/409/361/223；不对称 584 对 = F1 546 + F2 38 + Hit 0）；兼容核对 n 逐键一致（109,595），18 个键的 defined/killed 不同，全部来自两个输出不确定的变异体（单独重跑前后不同）。
- 3.1（`mingw32-make phase3-31`，只用旧打分矩阵）：层 B、K=5，Greedy 58/152、Top 60/152，Δ = −0.013，95% 区间 [−0.076, 0.057]，正向折 2/5，有胜负差异的函数簇 4 个，判定证据不足；六基线真实开发集覆盖 79/104。
- 全量重放 10:44 开始（14 个 worker，按历史耗时从长到短排），预计 14:00–14:30 结束。
- 全量重放完成（93 库，H 4,785 + R 4,524，并集 8,670 个 (变异体, 库)）。中途两次换执行环境并续跑（见 decisions：变异体二进制改从 Docker 卷读取；`--ulimit core=1:1` 跳过 WSL 管道式 core 转储，吞吐约 10 倍），最后 3 个库因只属于 R 的全挂起变异体改用 `phase3/replay_capped.py`（每个 (变异体, 库) 600 秒预算，3 个组合共 45,075 条语句记 budget）。
- 兼容核对（`python phase3/replay.py compat`）：n 1,827,581 逐键一致；defined 1,774,701→1,774,698，killed 32,037→32,056；218 个不一致键在 10 个变异体；uniq 另有 16 个变异体只在未追踪候选的对上不同。`python phase3/unstable.py` → 稳定子集排除 26 个变异体。
- `python phase3/tables.py build`（77 秒，峰值 2.4 GB）与 `support`：Q 不触发（3.2 完整交集 34 个函数 / 92 个库，3.3 正例 28 个函数，3.4 的 F2 31 个函数）。
- 实验 3.2–3.4 全量跑完（主跑 + `--tag stable` 稳定子集，排除 26 个变异体）：
  - 3.2（`make phase3-32`，主跑 26 分钟）：H 主比较 Δ=0.000/千次，区间 [0, 0]，未达到实用幅度；条件与全局选择每折都选同一个 oracle（4 折 DistinctUnion、1 折 TLP），换选率 0；每千次命中 全局 12.2、均匀随机 34.5、上界 153.6。稳定子集 Δ=+4.14，[−8.97, 22.06]，证据不足（与主跑不一致，见 open_questions）。
  - 3.3（`exp33.py run`，12 个 BLAS 线程 43 分钟，峰值 20.7 GB）：H 按函数 1−LL(D)/LL(C)=0.385，[0.299, 0.417]，5/5 折，实用幅度有较强支持；绝对分解 C→Reach 0.0343、Reach→Asym 0.0110、Asym→D 0.0144；Blind 0.017（证据不足）；两边都到达的子集 −0.013（证据不足）；强对照不反转；H/R/P 与按库全部较强支持。稳定子集 0.339，[0.266, 0.380]，一致。
  - 3.4（`exp34.py run`，约 5 分钟）：H 1−LL(交互)/LL(加性)=−0.0016，[−0.0049, 0.0019]，未达到实用幅度；R 方向相反（+0.0013），按设计规则结论降为“依赖样本范围”（读法待确认）；F1 为主，F2 61% 来自 setup。稳定子集一致。
- 报告：`python phase3/report.py` → `reports/phase3/{3.0_data,3.1_complementarity,3.2_conditional,3.3_divergence,3.4_failure,summary}.md`；summary 含模板生成的综合研究结论。
- 任务卡：p3-report2（grok strong full，报告改进 + `exp32_choices.py`，验收 14 passed）；p3-report3（grok strong rw，精简 + 综合结论，验收 17 passed）；主 agent 补 `compat_totals.json` 与段落分隔。全部阶段 3 测试 178 passed。
- 资源问题：3.3 的 P 队列两次 OOM（15 GB 上限），改 `.wslconfig` 为 24 GB + 16 GB swap 后通过；`exp33.py` 线程数可设，见 decisions。
- 报告页面：`python phase3/report_page.py` → `reports/phase3/index.html`（概览 + 六份报告）；另发布过内容相同的网页版

## 2026-12-16（实验 3.5A/B/C 开始）

- 方案副本 `docs/OracleEvo_Phase35_ABC.md`、预检副本 `phase3/phase35_preflight.py`（与 `C:\workspace` 原件逐字节相同）。
- 预检（宿主机，只读，约 6 秒）：`python -B phase3/phase35_preflight.py --repo .` → status OK；history 1,476 输入 / 14 变异体 / 9 函数；R_gap 74,209 / 122 / 21（1,219 个 (变异体, 库)，按折 32/7/48/23/12）；requests 120、slots 600；plan_digest `d54acb0f…cd9d3` 与方案一致；15 批 M3S 检查全部 unchanged=0、supported≤4（折 4 重复 1 重抽 1 次），M5S 每批改变 8–12 个等级。私有计划按方案的 PowerShell 块写入 `builds/_phase35/v1/private/plan.json`（不进 Git）。
- 实现规格 `docs/exp35_impl.md`；主 agent 写了 `phase3/exp35/common.py`（冻结参数）、`__main__.py`、`prompt_template.txt`（从方案 5.2 原样抽取，sha256 bd3519bf…）。
- 派出 5 张任务卡：A prepare+render+audit（codex strong）、B generate（grok strong）、C structid+validate（codex strong，容器）、D score（codex strong，容器）、E analyze+report（grok strong）。
- 任务卡记录（引擎/档位 → 验收）：A prepare+render+audit（codex strong → 28 passed；真实输入上计数与方案一致：G122 122/21/1,219/74,209，按折 32/7/48/23/12，D25 79+25，旧池零覆盖 56，六基线共同定义输入 45,451；最大提示约 2,897 token；arm_diff 285/285 通过；可见签名变化比例最小 1.0）；B generate（grok strong → 20 passed，测试不联网）；C structid+validate（codex strong → 容器 56 passed；`catalog` 旧模板目录 722 个子对、结构解析失败 0、187⊂322 与 32⊂187 成立，两次输出 sha256 相同）；D score（codex strong → 17 passed；基线一致性核对 sqlite-0001/0030 共 49,386 条 outcome，一致 99.86%，69 条不一致全部在 in_r=False 且非 gap 的组合上，不涉及 G122）；E analyze+report（grok strong → 12 passed）。
- 主 agent 修正：泄漏规则的十六进制串改为必须含 a–f 字母（旧模板里有 2251799813685248 这类十进制常量），标签按整词匹配；validate 接受 generate 写的列表形式 freeze1。
- 全流程演练（`builds/_dryrun35/`，手写假回复，不并入实测）：prepare → render → audit → import → validate → freeze → score G122（85 库，全部 8 种口径 × 2 种资格各 2,928 行）→ score D25 → analyze → report 走通。演练用的 4 个手写模板在 G122 上没有命中。容器复算 render 给模型的 g：91 个输入 0 个不一致。
- n1n 连通检查（不属于实验，内容为“Reply with the single word OK.”）：冻结参数被接受，`thinking: disabled` 无推理内容，返回 model 字段 `deepseek-v4.1-flash`。
- 测试：宿主机 `python -m pytest -q tests/test_exp35_*.py` 77 passed（2 个需 sqlglot 的跳过）；容器 structid/validate/score 73 passed。
- 冻结前复核（只读，换引擎）：grok strong 复核前半段（泄漏、八组映射、口径、生成协议均无问题；发现结构 ID 按拼写改名会过度合并、静态检查把表别名当列名），codex strong 复核评分与统计（发现浮点残差可改变等级、缓存与续跑指纹不绑定输入、评分前未核对锁定 0、误报跨折串计、网格未核对、共享墙钟、LOFO 与 D25 分组等）。修正卡 F1（codex strong → 宿主机 51 + 容器 58 passed；旧目录 722 个子对的结构分组修正前后一致：494 个不同结构，无拆分无合并）、F2（codex strong → 31 passed）、F3（grok strong → 22 passed）。主 agent 补 budget 表的前缀内参考有定义数。全部测试：宿主机 104 passed，容器 89 passed。用最终代码在新目录 `builds/_dryrun35b/` 重跑全流程演练：通过。
- 锁定 0（`phase3/results/35v1/freeze0.json`）：`python -m phase3.exp35 catalog`（容器）、`prepare`、`render`、`audit`。arm_diff 480/480 通过（含不依赖渲染函数的绝对检查），15 批 mechanism_ok 全真，可见链接变化比例最小 1.0。
- 生成（`python -m phase3.exp35 generate --resume`，约 10 分钟）：120 个请求全部收到，0 阻断、0 未知、每个请求 1 次尝试；返回模型 `deepseek-v4.1-flash`；输入 173,936、输出 45,287 token，单请求最大输入 2,148、输出 751；按 0.60/2.40 美元上界计约 0.21 美元。600 个槽位全部可解析。锁定 1。
- 验证（容器 `validate --jobs 12` + `freeze`，54 秒）：600 个槽位中合格 457（每组 M0 18、M1 62、M2 65、M3 63、M3S 64、M4 67、M5 62、M5S 56），不合格原因：证伪器打回 87、未声明标识符 22、invalid 17、trivial 8、rejected_suspected 5、同响应重复 4。去重后可评价候选 238 个。锁定 2。
- 评分（锁定 2 之后才打开）：容器 `python -m phase3.exp35 score --cohort G122 --jobs 14 --resume` 4 分 02 秒（85 个库），`score --cohort D25 --jobs 14 --resume` 30 秒。G122 候选×目标 7,223 对，原始命中 31 对（其中 17 对有参考误报，出局），确认 14 对，写死 3 对，覆盖 11 对；D25 5,950 对，原始命中 89，覆盖 82。
- 分析与报告：`python -m phase3.exp35 analyze`（34 秒）、`python -m phase3.exp35 report` → `reports/phase3/3.5A_failure_memory.md`、`3.5B_pairing.md`、`3.5C_trace.md`、`3.5_summary.md`。G122 主口径：A M2−M1 +0.27 pp（−0.78 到 1.27），B M3−M2 −0.55（−1.46 到 0.00），C M5−M4 −1.37（−5.26 到 0.55）；负对照 M3−M3S 0.00、M5−M5S +0.27；D25 分别为 +0.27、−0.27、0.00。三者等级都是 hold + sparse，无工程预警。结果模式命中「M4 有增益，M5 相对 M4 无明显增量」（M4−M3 G122 +1.37，区间 0.00 到 5.08，只来自 2 个函数）。共同预算、六基线、排除卡库三口径下点估计不变。
- 事后诊断（不参与判定）：`python -m phase3.exp35.posthoc` → `posthoc.json`（+ `tests/test_exp35_posthoc.py` 1 passed）。G122 八组合起来只覆盖过 7/122 个目标（5/21 个函数）；有历史各组 56–67 个合格候选全部可实例化，但只有 2–5 个在留出函数上原始命中。主 agent 据此在 `3.5_summary.md` 开头写「综合研究结论」一节。

## 2026-12-17（实验 3.5D1/D2/E，回顾性诊断，完成）

- 方案副本 `docs/OracleEvo_Phase35_D1_D2_E.md`，预检副本 `phase3/exp35de/phase35_d1d2e_preflight.py`（与 `C:\workspace\OracleEvo35DE` 原件逐字节相同）。代码在 `phase3/exp35de/`，公开结果 `phase3/results/35de_v1/`，私有中间文件 `builds/_phase35de/v1/`（不进 Git）。没有模型请求，没有子 agent。
- 完整预检：status OK，digest `7e732d43…` 与方案一致。锁定后才补测和读位置计数；锁定后的代码改动见 decisions。
- 运行：补测 1,870,712 个格（容器 14 进程，2 分 33 秒，缺失 0）；新旧重叠 1,000/1,000 一致；单独重跑 122 个目标 1,622 格全部一致；位置计数用 319,777 条文本，其中旧档 81,365、新测 238,412（30 秒），全量扫描 1,062,115 格（66 秒）；旧档与新测对照 2,630 个等级全部一致。
- **3.5D1**：五个历史组平均命中 48.4/120 张历史卡（严格 38.2），去掉本批成功模板后 15.6；M0 为 1。A → B1 单输入命中率 43.5% → 12.0%（−31.5 pp，−45.0 到 −17.3）。B1 − C 严格 +14.39 pp（0.22 到 34.45），M0 为 0；B2 − C +6.03 pp，但全部来自 `impliesNotNullRow` 的 2 个在别的批次当过历史卡的目标；从没上过卡的 23 个目标净差 −0.04 pp。
- **3.5D2**：每千次替换变成 Hit，换候选 1.21、换输入 0.87，差 +0.34（0.06 到 0.69）；106/122 个目标两个方向都换不出 Hit；没有超出打乱参照的候选 × 输入匹配。旧模板在同一输入上让 87 个目标中的 6 个有输出变化，19 个中的 4 个有原始 Hit。
- **3.5E**：留出函数的 F1 事件里 78.9% 没经过变异位置，7.2% 经过仍无变化，13.9% 未知（可达范围 7.2–21.1%）；经过之后 3.0% 有输出变化，其中 17.6% 是 Hit。87 个只见 F1 的目标：39 个全量扫描从未经过，29 个经过但无变化，19 个位置映射不可靠。9 个未覆盖的原始命中全部是稳定的参考误报；中性样本规则对最终 7 个目标影响为 0。
- **新发现**：G122 里有 18 个目标（`sqlite3DeleteFrom` 10、`sqlite3GenerateConstraintChecks` 4、`convertToWithoutRowidTable` 4）只在写入或建表时执行，只含 SELECT 的 Oracle 不可能命中。
- 报告：`python -m phase3.exp35de report` → `reports/phase3/3.5D1_generalization.md`、`3.5D2_input_oracle.md`、`3.5E_failure_stages.md`、`3.5DE_summary.md`。
- 核对：`python -m phase3.exp35de verify`（约 50 秒）→ OK：1,124 个旧文件哈希不变；d2、outcomes、d1、analyze 二次汇总 35 个文件逐字节一致；主读数用独立代码重算误差 < 1e-8；2,000 个位置等级另写规则重判（容器 `retier`）0 个不同；四份报告与重新生成的文本一致。
- 测试：`tests/test_exp35de_core.py`、`tests/test_exp35de_frozen.py` 宿主机 36 passed；旧测试宿主机 `test_exp35_*` 105 passed，容器其余 71 + 115 + 143 + 157 passed，structid/validate 连同本轮测试 87 passed、7 skipped（需 pyarrow 或本地归档）。

## 2026-12-18（实验 3.5F/G/H，完成）

- 方案副本 `docs/OracleEvo_Phase35_FGH.md`，预检副本 `phase3/exp35fgh/phase35_fgh_preflight.py`（与 `C:\workspace\OracleEvo35FGH` 原件逐字节相同）。代码 `phase3/exp35fgh/`，公开结果 `phase3/results/35fgh_v1/`，私有中间文件 `builds/_phase35fgh/v1/`（不进 Git）。模型请求 0 次，没有新候选，没有碰留出集。
- 锁定顺序：设计锁 `0a684bec…`（在任何新结果之前提交）→ 准入、试运行、F 评分、G 参考测量与选择 → 选择锁 `b88c85f1…`（单独提交，任何变异程序看到新输入之前）→ G 评分 → H 补测与计数 → 分析。锁后代码改动都在 `amendments.json`，理由见 decisions。
- 运行（容器 14 进程）：试运行 999/1,000 格、500/500 个位置等级与旧档一致；正对照 31/31 对判定一致；F59 649,223 格、扩展库 912,011 格、F5B 100,772 格（共 1 分 56 秒）；G 参考 484,224 条文本（53 秒），G 评分 2,514,944 格（128 秒）；H 补测 104,406 格（16 秒），计数 2,900,706 格（27 秒，其中新测 210,816 条文本）。缺测 0，重试 0。
- **3.5F**（主读数 0/24）：558 个旧反例经严格审查剩 0，全部来自 1 条被中性检查排除的关系。锁定前写好的扩展库（223 个关系）救回 8/24 个目标、58 个 K，都能保持出错的一侧，3 个函数、3 条关系；7 个目标靠同一条，它在 `sqlite-0051` 上有 8 处参考误报，去掉后剩 4 个目标、2 个函数。主库里保持一侧的 14,610 次尝试有 94.7% 仍两侧一起偏离。
- **3.5G**（主读数 0.00 pp）：G14 上历史组每百输入经过 4.1 → 19.7、变化 1.9 → 8.5，原始 Hit 和严格覆盖都是 0；M0、Copy5 同样。4 个目标在 1,024 个新输入上从未经过。5 个 `allocateIndexInfo` 目标只有虚拟表能经过，五名额组合 0，旧 32 个 Oracle 里有 4 条关系严格覆盖全部 5 个。G7T 的 7 个目标一经过就报错或崩溃。
- **3.5H**（主读数 −1.72 pp，95% 区间 −5.12 到 −0.15）：严格覆盖 历史 0.98%、Copy5 2.70%、M0 0.82%。历史相对 M0 的收益第一次出现在合格率（1.12 → 4.34 个名额），到原始 Hit 消失；相对 Copy5 各层都更低。去掉照抄后严格覆盖剩 22%；没有新结构独有的成功。B2 多出的变化主要来自 `c93ada823031`（123 对 60 → 68 对 60）；`#046` 的影响无法估计。
- 结论：最可信的瓶颈是对照关系（没选中，或库里没有）。下一轮唯一优先项：只看查询文本选关系。等级“仅限案例”。
- 报告：`python -B -m phase3.exp35fgh report` → `reports/phase3/3.5F_oracle_rescue.md`、`3.5G_reach_intervention.md`、`3.5H_memory_attribution.md`、`3.5FGH_summary.md`。
- 核对：`python -B -m phase3.exp35fgh verify --junit …`（约 100 秒）→ `verify.json`：3,181 个旧文件哈希不变；G 的 4,608 层选择重做 0 行不同；独立模块的 F 24 个集合和 G、H 276 个数字误差 ≤ 1e-8；78 个公开文件和四份报告重新生成逐字节一致。首次核对有 10 项 H 数字超差，原因是拿 10 位有效数字的 CSV 去比 1e-8（最大差 5e-8），改为比未舍入的数值，容差没有放宽。
- 测试：宿主机 `tests/test_exp35fgh_*.py` 172 passed、1 skipped（需 sqlglot，容器里跑），旧测试 141 passed；容器 `gpool`、`rules` 40 passed，`structid`、`validate`、`score` 89 passed。
- 任务卡（引擎/档位 → 验收）：fgh-tests（codex strong → 模拟测试，查出实现 3 处错误）；fgh-recompute（codex strong → 独立复算模块）；fgh-review（grok strong 只读 → 12 条意见，采纳 10 条）。没有开 Claude 子 agent。

## 2026-12-20 OracleEvo V1 搭建与五轮试运行

- 按 `docs/OracleEvo_V1_E2E_Build_Plan.md` 完成 `oracleevo/`（分支 `oracleevo-v1`）：快慢回路、五层记忆、双种群、真实模型接口、断点恢复、独立核对、冻结评分和中文报告。细节与新会话入口见 `logs/oracleevo_progress.md`。
- 验收：T01 到 T12 全部通过（`reports/oracleevo/acceptance.md`）。137 项测试通过。旧文件 12,793 个零改动。
- 五轮真实试运行 `v1_pilot`：10 次请求，费用上界 0.03 美元。
- 七组对照只做了流程演练，没有独立数据，泛化未评价。

## 2026-12-20 OracleEvo 正式比较与独立评分

- 新收 76 个 2019 年以前的独立目标（`independent/manifest.json`），都在两个版本上实际复现过。
- `v2_compare`：8 组各 2 次，60 次请求，费用上界 0.136 美元；之后在 76 个独立目标上评分一次。
- 181 项测试通过，旧文件 12,793 个零改动。细节见 `logs/oracleevo_progress.md`，报告随数据包转交（`reports/oracleevo/v2_compare/`）。

## 2026-12-21 交接整理

- 新增交接文档 `docs/HANDOFF.md`；README 更新到当前状态，补上阶段 3 和 OracleEvo 的结论、目录和命令。没有重跑任何实验，研究结论不变。
- 新增 `tools/pack_archive.py`：`python tools/pack_archive.py` 把不进 Git 的数据打成两个包，放在 `builds/_handoff/`（数据包 446 MB，二进制包 422 MB，附 `SHA256SUMS`）。
- 依赖补上 `pyarrow`，镜像按 `requirements.lock` 固定版本。本机的 `coevodb-phase0` 镜像还是旧的，要重新 `mingw32-make env` 才有 pyarrow。
- 18 个有冻结指纹的文件改为按原字节入库（`.gitattributes` 标 `-text`），克隆后哈希与冻结清单一致。
- 从零验证（全新克隆 + 新镜像）：解压两个包后 1047 passed；`verify` 对 `v1_replay`、`v2_compare` 都通过；重出的 `v2_compare` 报告与已提交的逐字节一致。不解压时 994 passed、43 skipped、5 failed、5 errors，都是缺归档文件。
- 第二轮整理：去掉给 Claude 的授权；在线文档的必要内容并入仓库（精简版框架和阶段 0 计划、三张图、大白话说明、`docs/HANDOFF.md` 第 2 节的“框架设想与实际进展对照”）。没有重跑实验，结论不变。理由见 decisions。
- 对照时发现框架设想的几项检验没有记录：变异体与真实 bug 的排名相关、漏法诊断的人工对照、误报过滤、留一 oracle 重新发现。
- 第三轮：交接文档、README、大白话说明和两份进度日志里删去 OracleEvo 的实验数据，只写框架已经搭好、通过验收，其余内容不动。
- 第四轮：`reports/oracleevo/` 下 5 个运行目录的报告移出 Git，打进数据包（447 MB）。同步了在线交接文档。
- 第五轮：前两轮超出“删实验数据”的改动恢复原样，包括第 2 节对照表、几处措辞、README 的一条注意、验收报告的两句、decisions 和 open_questions 的几处、`report.py` 的结论段；5 份运行报告换回原来的文件，数据包重新打包。理由见 decisions。
- 第六轮：GitHub 上只放最终版。手写文档里的 48 处提交号删掉或改写，脚本生成的报告不动，README 和 HANDOFF 写明报告里的提交号查不到。理由见 decisions。
- 第七轮：两个归档包发到 GitHub Release（`handoff-2026-12-21`），HANDOFF 第 3、4 节写明下载位置和 `sha256sum -c SHA256SUMS` 核对。GitHub 上覆盖原来的单个提交，仍只有一个提交。
