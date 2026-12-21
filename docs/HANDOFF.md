# CoEvoDB 项目交接文档

2026-12-21 · Junke Zhang

## 1. 一页概览

CoEvoDB 研究一个问题：**能不能借助历史 bug，让大模型写出新的测试 oracle，抓到现有 oracle 抓不到的 SQLite 逻辑 bug？** 到 2026-12-20 为止，答案是：从已有的关系里挑对几条，能多抓到 bug；让模型看着历史现写新关系，还没有测出收益。

这里的 oracle（也叫“关系”或“模板”）指一对必须返回相同结果的 SQL 查询模板。两边结果不同，就说明数据库算错了。逻辑 bug 指不崩溃、不报错、只是结果错的 bug。

### 已经站得住的结论

1. **看过具体 bug 的模型，写出的 oracle 覆盖更广，但只在开发集上明显。** 开发集里现有 oracle 漏掉 25 个 bug，全部模型候选合起来抓到 15 个。换到没用过的留出集，49 个漏网 bug 只抓到 3 个，没有达到事先定的 20% 通过线。
2. **历史让模型写得更“合格”，没有让它写得更能抓 bug。** 按函数留出的实验里，有历史的组合格率是 75%–89%，没有历史的组是 24%。但严格覆盖率是 0.98% 对 0.82%，而直接照抄历史里成功的模板有 2.70%。
3. **端到端系统 OracleEvo 已经搭好并通过验收。** 快回路、慢回路、五层记忆和控制器都已实现，见第 7 节。
4. **目前最可信的瓶颈是“给一条查询选哪条关系”。** 两条独立的证据（实验 3.5F/G/H 和 OracleEvo）都指向这里。

### 接手后的阅读顺序

1. 本文第 2 节（框架）和第 8 节（哪些结论不能引用）。不熟悉这个领域的话，先看 [`docs/experiments_plain.md`](experiments_plain.md)，它用大白话讲每个实验在做什么。
2. 按第 4 节搭环境，跑通测试。
3. [`logs/oracleevo_progress.md`](../logs/oracleevo_progress.md)：最近一段工作的细节和踩过的坑。
4. [`logs/open_questions.md`](../logs/open_questions.md)：所有待决定的问题。本文第 9 节挑出了影响下一步的几条。

本文的数字都摘自 `reports/` 下由脚本生成的报告或结果文件，没有新算。若有冲突，以报告为准。

## 2. 项目框架

项目按“先查前提、再搭系统”的顺序推进：先攒真实 bug 语料，再让模型写 oracle 并打分，然后解释为什么效果有限，最后搭端到端系统。

```mermaid
flowchart TB
  src["三个公开来源：sqlancer/bugs、论文、SQLite 提交历史<br/>去重后 577 个候选，每个都在出错版和修复版上实际跑过"]
  corpus["corpus/ · 真实 bug 语料（阶段 0）<br/>321 个可复现 bug：开发集 161，留出集 160<br/>留出集已经用完，不能再当独立证据"]
  judge["refsem/ 和 prover/<br/>参考求值器和证明器<br/>覆盖面未达标，改用证伪器"]
  p1["phase1/ · 聚集性<br/>20 个函数占 35.7% 的 bug<br/>决定在哪里造变异体"]
  subgraph p2["phase2/ · 让模型写 oracle"]
    mut["变异体<br/>378 个人造 bug<br/>152 个现有 oracle 抓不到"]
    cand["模型写的候选<br/>任务卡 → 模型 → 证伪器<br/>用真实 bug 和变异体打分"]
    mut --> cand
  end
  p3["phase3/ · 机制研究（3.0–3.5H）<br/>互补性、条件选择、执行分歧、失败历史、输入可达性<br/>多数输入没经过出错代码；经过之后缺的是对照关系"]
  ind["independent/ · 独立评分<br/>76 个 2019 年以前的 bug<br/>已经用过一次"]
  oe["<b>oracleevo/ · 端到端系统（最新工作）</b><br/>快回路用关系找 bug，慢回路补关系<br/>历史库是阶段 2 留下的 539 条模板"]
  src --> corpus
  corpus --> judge
  corpus --> p1
  corpus --> p2
  p1 --> mut
  p2 --> p3
  p3 --> oe
  ind --> oe
```

### 方法论

设计的出发点写在根目录的 [`记忆引导的 DBMS Oracle 发现：方法论框架.md`](<../记忆引导的 DBMS Oracle 发现：方法论框架.md>)。一个逻辑 bug 要被抓到，需要三个条件同时成立：

1. **到达**：输入走进了有缺陷的代码。
2. **分歧**：对照的两边没有一起走错。两边错得一样，就比不出差别。
3. **可靠**：这条关系在 SQL 语义下确实成立，不会冤枉没有 bug 的数据库。

框架设想两个回路。**慢回路**造 oracle，可以调用模型；**快回路**用 oracle 大量跑查询，不调用模型。中间用五层记忆连接：原语库、候选档案、证据账本、反例库、缺口图。bug 和 oracle 各是一个“种群”，互相追赶。`oracleevo/` 是这个设想的第一版实现。

![框架总览：慢回路造 oracle，快回路用 oracle，五层记忆连接两边](figures/framework_overview.svg)

上图是最初的设想，不等于现状。另外两张图（共同进化、一个候选要过的 8 步）在框架文件里。

### 框架设想与实际进展对照

框架文件的“验证计划”一节列了 17 项检验。下表是它们现在的状态，最后一行合并了三项。“没有记录”指仓库里找不到做过的证据。

| 设想的检验 | 状态 | 实际情况 |
| --- | --- | --- |
| 真实 bug 语料 ≥ 50 个 | 通过 | 321 个 |
| 参考语义覆盖 ≥ 50% | 未通过 | 留出集 33.1%，改用证伪器 |
| 证明器能证出大部分 | 未通过 | 正例 65.5%，但把 95 对负对照也判成等价 |
| bug 聚集 | 通过 | 前 20 个函数占 35.7% |
| 变异体产出率 ≥ 10% | 通过，造法不同 | 能编译且有变化的变异体里，可观察的占 22%（机械两批）和 34%（模型）。没有按设想反向应用补丁再移植到兄弟规则 |
| 变异体像真实 bug（两种排名相关） | **没有记录** | 变异体上的分数能不能代表真实 bug，还不知道 |
| 缺口非空 | 通过 | 六个基线都抓不到的：开发集 25 个，留出集 49 个，变异体 152/378 |
| 漏法诊断（人工标 30 题对比） | **没有记录** | 3.5E 由程序给失败归类，没有人工标注作对照 |
| 任务卡有没有用 | 部分成立 | 看具体 bug 有用；整张卡比只给触发查询没有可测的好处 |
| 用原语拼出 oracle | 做了 | OracleEvo 有 16 个种子原语 |
| 自动推断适用条件（Pre） | **没有做** | 只有一份固定的规则清单。遇到已确认的反例时，从清单里加一条来收紧 |
| 误报过滤 | **没有记录** | 报警一律在参考版上复核，没有测过过滤会不会压掉真 bug |
| 出题人 | 只做了简化版 | 题库扩充从已有的题改数据或条件派生新题，没有单独测过产出率 |
| 留一 oracle 重新发现 | **没有记录** | 框架把它当作“这条路走不走得通”的关键检验 |
| 共同进化对比固定题库、消融、吞吐 | 做了一部分 | 做了固定题库，以及去掉模型、反馈或跨轮历史的对比。没有分别去掉任务卡、反例库、原语组合、影子运行或留出考题；吞吐没有和 SQLancer 比 |

来源：第 5 到 7 节；变异体产出率见 [`mutant_probe.md`](../reports/mutant_probe.md)、[`mutant_probe_mech2.md`](../reports/mutant_probe_mech2.md)、[`mutant_probe_llm.md`](../reports/mutant_probe_llm.md)。

### 贯穿全项目的规则

- **判定由程序做。** 是否复现、是否抓到、是否显著，全部由脚本比较输出得出。模型只写代码和模板，不判对错。
- **先定规则再跑。** 主指标、检验方法和通过线先写进 [`logs/decisions.md`](../logs/decisions.md) 并提交。看到结果后才加的分析一律标“事后”。
- **独立数据只用一次。** 用过之后只能当开发数据。
- **出处可查。** 每个真实 bug 都有来源 URL 和修复提交；每份报告都写明重算命令。

### 读报告前要知道的词

| 词 | 意思 |
| --- | --- |
| 基线 | 六个现有 oracle：TLP、NoREC、EET，加三个手写的 SubqueryBarrier、DistinctUnion、CountWrap |
| 漏洞（gap） | 六个基线都抓不到的 bug 或变异体 |
| 变异体 | 把最新版 SQLite 源码改坏一处得到的人造 bug |
| 证伪器 | 在小数据库上找反例，打回会误报的候选（[`phase2/falsifier.py`](../phase2/falsifier.py)） |
| 开发集 / 留出集 | 语料按修复时间切开，2023-11-10 之前的 161 个 / 之后的 160 个 |
| 严格覆盖 | 一条关系在某个目标上命中，重跑一致，在参考版上不误报，也不是写死的。阶段 3 之后的主指标 |
| F1 / F2 | 两种漏检。F1：两边都没出错。F2：两边一起错，结果仍相等 |
| G122 | 152 个漏洞变异体里筛出的 122 个评分目标，分属 21 个函数 |
| D25 | 开发集里六个基线都漏掉的 25 个真实 bug |
| Copy5 | 不调用模型，直接照抄 5 条旧模板的对照组 |

## 3. 仓库结构

代码、语料、结果表和报告都在 Git 里，约 4,300 个文件，`.git` 约 35 MB。构建产物、逐条执行记录和第三方仓库不在 Git 里，要重新构建或另外转交。本仓库只有最终版，不含开发历史；脚本生成的报告里还有二十多处提交号和 Git 标签名（如 `reports/2.3_gapfill.md` 里冻结代码的提交），指原作者本地的开发历史，在这里查不到。

### 目录

| 目录 | 内容 | 先看哪个文件 |
| --- | --- | --- |
| `docs/` | 各阶段的设计方案和判定方法；大白话说明；框架图 | `experiments_plain.md`、`OracleEvo_V1_E2E_Build_Plan.md` |
| `logs/` | 三份日志：进度、决定、待确认问题；OracleEvo 另有一份进度 | `oracleevo_progress.md` |
| `reports/` | 全部实验报告，由脚本生成 | 见本文附录 |
| `tools/` | 阶段 0 流水线：采集、构建、复现、建语料 | `run_sql.py`、`build_sqlite.py` |
| `corpus/` | 321 个真实 bug，每个一个目录 | `index.csv`、`bugs/sqlite-0001/bug.yaml` |
| `refsem/` | 自写的 SQLite 子集求值器（R2）和覆盖率评测 | `engine/` |
| `prover/` | 三个证明器的模板、实例和适配器 | `instantiate.py` |
| `phase1/` | bug 聚集性分析 | `clustering.py` |
| `phase2/` | oracle 格式、证伪器、变异体、实验 2.0–2.3；模型的原始回复也在这里 | `oracle.py`、`falsifier.py` |
| `phase3/` | 实验 3.0–3.4；`exp35/`、`exp35de/`、`exp35fgh/` 是 3.5 系列 | `common.py`、各包的 `__main__.py` |
| `oracleevo/` | 端到端系统 | `controller.py`、`__main__.py` |
| `configs/oracleevo/` | OracleEvo 的运行配置和录制的模型回答 | `compare_live.yaml` |
| `independent/` | 76 个 2019 年以前的 bug，独立评分用 | `manifest.json` |
| `tests/` | pytest 测试 | — |

[`README.md`](../README.md) 第 7 节逐个文件说明了 `tools/`、`corpus/`、`refsem/`、`prover/`、`phase1/`、`phase2/` 的内容。

### 不在 Git 里的东西

| 路径 | 大小 | 怎么得到 |
| --- | --- | --- |
| `third_party/sqlite` | 605 MB | 重新克隆，命令见第 4 节 |
| `third_party/` 其余部分 | 约 130 MB | `sqlancer-bugs` 重新克隆；证明器用 [`prover/fetch_third_party.py`](../prover/fetch_third_party.py) 拉取 |
| `builds/<提交号>/` | 1,682 个目录 | `make build-candidates` 和 `python -m oracleevo.newbugs build` 重新构建 |
| `builds/_mutprobe/` | 1.4 GB | 变异体的二进制，[`phase2/mutant_probe.py`](../phase2/mutant_probe.py) 重新构建 |
| `phase3/results/v1/*oof*.parquet` | 1.6 GB | `make phase3-33`、`make phase3-34` 重新生成，任何报告都不读它 |
| `builds/_phase3`、`_phase35*`、`_divcov`、`_oracleevo` 等 | 解压后约 860 MB | **只有原作者手里有，要另外转交**，见下 |
| `corpus/raw/` | 51 MB | 网页和论文原文的缓存，随归档包一起转交 |
| `reports/oracleevo/<运行编号>/` | 1.3 MB | OracleEvo 各次运行的报告，随数据包一起转交 |

### 归档包：一定要向原作者要

原作者在自己的机器上运行 `python tools/pack_archive.py`，会在 `builds/_handoff/` 下得到两个包和一份校验和：

| 包 | 大小 | 内容 | 没有它会怎样 |
| --- | --- | --- | --- |
| `coevodb-archive-data.tgz` | 447 MB | 逐条执行记录、模型的原始回答、OracleEvo 各次运行的报告、网页和论文原文 | **无法重建**，只能付费重跑，而且结果会不同 |
| `coevodb-archive-binaries.tgz` | 422 MB | OracleEvo 用到的 SQLite 和变异体二进制 | 可以自己重新构建，只是费时间 |

实验 3.5 的 120 份模型回答、OracleEvo 正式比较的 60 份回答都只存在数据包里。

接手人从本仓库的 [Release 页面](https://github.com/Zzzzjk23/OracleEvo/releases/tag/handoff-2026-12-21) 下载两个包和 `SHA256SUMS`，放到仓库根目录，先核对校验值，再逐个解压：

```sh
sha256sum -c SHA256SUMS
tar -xzf coevodb-archive-data.tgz
tar -xzf coevodb-archive-binaries.tgz
```

两个包都超过 GitHub 单个文件 100 MB 的限制，不能提交进仓库，要用网盘或私有仓库的 Release 转交。数据包里有论文原文，不要公开发布。

**没有数据包时，不要重跑 `phase3/` 和 `oracleevo/` 的 `report` 命令。** 它们不会报错，而会写出残缺的报告。例如 `python -m oracleevo report --run-id v2_compare` 会把结论写成“共有 0 个错误达到严格成功”。`phase3/` 的报告误跑了就用 `git checkout -- reports phase3/results` 恢复；`oracleevo/` 的报告不在 Git 里，要从数据包重新解压。

## 4. 环境搭建与复跑

按下面六步，能从一个全新的克隆跑到全部测试通过。2026-12-21 用新克隆加两个归档包实测：1,047 项测试全部通过，约 3 分钟。

### 需要准备

- Docker 和 Git。
- `make`。Windows 上没有时用 `mingw32-make`（Strawberry Perl 自带），参数相同。
- 原作者给的两个归档包，见第 3 节。
- 只有要重新调用模型时才需要密钥：`N1N_API_KEY`（n1n 网关）或 `DEEPSEEK_API_KEY`（DeepSeek 官方，只有实验 2.1 用）。设成环境变量，不要写进文件。

### 步骤

```sh
# 1. 第三方仓库，在本仓库根目录执行
git clone --no-checkout https://github.com/sqlite/sqlite.git third_party/sqlite
git clone https://github.com/sqlancer/bugs.git third_party/sqlancer-bugs
git -C third_party/sqlite config core.autocrlf false

# 2. 归档包
sha256sum -c SHA256SUMS
tar -xzf coevodb-archive-data.tgz
tar -xzf coevodb-archive-binaries.tgz

# 3. 实验镜像
make env

# 4. SQLite 版本索引
make fossil-index

# 5. 全部测试
make test

# 6. 核对一次已完成的正式运行，在 make shell 里执行
python -m oracleevo verify --run-id v2_compare
```

第 3 步下载慢时，可以换 Python 包的镜像源：`make env PIP_INDEX_URL=<镜像地址>`。

### 没有归档包时

测试仍能跑，结果是 994 项通过、43 项跳过、10 项失败或出错。这 10 项都是缺少数据包里的文件，不是代码问题。

### 怎么跑 OracleEvo

```sh
make oracleevo-replay RUN=my_replay   # 用录制的回答跑一遍，不花钱
make oracleevo-pilot RUN=my_pilot     # 五轮真实运行，最多 10 次付费请求
make oracleevo-resume RUN=my_pilot    # 中断后接着跑，已收到的回答不会重发
make oracleevo-report RUN=my_pilot    # 生成报告
```

运行编号不能重复，所以新运行不会覆盖旧结果。改了 `oracleevo/` 里影响决策的代码后，旧运行不能再 `resume`，要换新编号。

### 容易踩的坑

- **不要重跑 `make candidates` 到 `make corpus`。** 它们会给 bug 重新编号，而后面所有结果都按现在的编号记录。
- **不要改 `phase3/` 和 `corpus/` 里已锁定的文件。** 它们的哈希记录在冻结清单里，改了核对就会失败。`.gitattributes` 里标着 `-text` 的 18 行也不要删。
- **每次花钱的运行先定额度。** 命令里都有上限：2.3 是 12 美元，OracleEvo 试运行是 10 次请求，正式比较是 60 次。
- **在 Git Bash 里直接敲 `docker run` 时**，先设 `MSYS_NO_PATHCONV=1`，否则容器里的路径会被改写。用 `make` 不需要。

## 5. 阶段 0 和阶段 1：语料、裁判、聚集性

语料够用，bug 也确实扎堆；但两个“裁判”（参考求值器和证明器）都没达标。所以后面的实验改用自己写的证伪器。

| 实验 | 问的问题 | 通过线 | 结果 | 判定 |
| --- | --- | --- | --- | --- |
| 0.1 语料 | 能不能攒出足够的可复现逻辑 bug | ≥ 50 个 | 321 个 | 通过 |
| 0.2 参考语义 | 自写求值器能不能算对最小用例 | 留出集覆盖 ≥ 50% | 53/160（33.1%） | 未通过 |
| 0.3 证明器 | 现有证明器能不能证出 oracle 模板成立 | 正例 ≥ 60%，且负对照判等价 = 0 | 正例 216/330（65.5%），负对照判错 95 对 | 未通过 |
| 1.1 聚集性 | bug 是否集中在少数函数 | 超过随机的 99 分位，且 ≥ 均值 1.5 倍 | 35.7%，随机均值 20.1%，99 分位 23.8% | 通过 |

### 0.1 真实 bug 语料

- **来源**：sqlancer/bugs、四篇论文的 bug 列表（EET、CODDTest、SQLRight、SQLaser）、SQLite 2019 年以来的提交历史。去重后 577 个候选。
- **收录条件**：出错版和修复版至少一条查询输出不同；修复版的输出符合来源写的预期；两版各跑 3 次都稳定。
- **结果**：321 个复现成功，68 个只是报错、崩溃或超时，177 个没复现，11 个待人工确认（没有计入）。
- **注意**：47 个 bug 只改了扩展模块（全文检索、R-Tree 等），其中 34 个落在留出集。留出集因此比开发集难。
- 报告：[`reports/0.1_corpus.md`](../reports/0.1_corpus.md)、[`reports/t3_repro.md`](../reports/t3_repro.md)。

### 0.2 参考语义

自写的求值器 R2 在开发集上覆盖 118/161（73.3%），留出集只有 53/160（33.1%）。留出集里最常见的不支持项是虚拟表、内置函数、行值 IN 和 JSON。

顺带测到一个便宜的对照：把出错版的优化全部关掉，就能算对全部 321 个 bug 中的 121 个（37.7%）。报告：[`reports/0.2_refsem.md`](../reports/0.2_refsem.md)。

### 0.3 证明器

测了 SQLSolver、QED、VeriEQL 三个。两个完全证明器（SQLSolver、QED）把 95 对负对照判成了等价，其中 25 对在 SQLite 上能找到反例，说明是证明器判错。其余 70 对没找到反例，可能本来就等价，是负对照设计得不够好。所以**证明器的“等价”结论目前不能直接采信**。报告：[`reports/0.3_prover.md`](../reports/0.3_prover.md)。

### 1.1 聚集性

用较早的 bug 挑出 50 个热点函数（占引擎代码 11.7%），能命中后来 31.4% 的 bug，随机预期是 15.7%。这支持“优先在热点函数里造变异体”。报告：[`reports/1.1_clustering.md`](../reports/1.1_clustering.md)。

## 6. 阶段 2 和阶段 3：预实验

阶段 2 的结论是“给模型看具体 bug 有用，但补不上将来的漏洞”。阶段 3 用不花钱的回顾性分析追问原因，得到的答案是“多数输入没经过出错的代码；经过之后，缺的是能分出对错的关系”。

### 6.1 阶段 2：让模型写 oracle

流程是：把一个 bug 的信息交给模型，模型写出若干对查询模板，证伪器打回会误报的，剩下的拿去抓别的 bug。对照是什么信息都不给。

| 实验 | 问的问题 | 主要数字 | 判定 |
| --- | --- | --- | --- |
| 2.0 准备 | 证伪器可不可靠 | 有反例的 134 对全部打回，等价的 330 对没有误伤 | 可用 |
| 2.1 全量（开思考） | 整张任务卡能否帮模型抓到留出考题 | 成功的候选：任务卡 15/50，只给触发查询 3/50，什么都不给 1/50 | 通过，但考题太接近原题 |
| **2.1 重新打分（主结论）** | 换成别的 25 个漏网 bug，能抓到几个 | 任务卡 11，任务卡加“要求推广” 6，只给触发查询 8，什么都不给 3 | 通过（p = 0.016、0.006） |
| 变异体打分 | 在 152 个漏网变异体上是否仍成立 | 64、63、47、12（顺序同上） | 三组都多于什么都不给（p ≤ 0.009） |
| 2.2 迭代 | 按反馈反复改写能否推广 | 留出变异体上平均抓到 4.2 → 5.9，p = 0.25 | 未通过 |
| 分歧信号第 0 步 | 两边执行路径不对称是不是抓到的前提 | 83.7%（要求 ≥ 90%）；22.4%（要求 ≥ 50%） | 未通过 |
| **2.3 留出集确认** | 用过去的 bug 写的 oracle，能补多少将来的漏洞 | 3/49（6.1%） | 未通过（要求 ≥ 20%） |

怎么读这张表：

- **有用的是具体的触发查询。** 补丁和出错机制的描述没有带来可测出的额外收益（任务卡对只给触发查询，p = 0.684）。
- **覆盖集中在极少数候选上。** 2.3 里模型看过 bug 的那组抓到 3 个漏洞，全靠同一个 `RIGHT JOIN` 改写。
- **2.3 有一个事后口径。** 两个考题的建库语句带随机成分，误伤了 106 个候选。去掉它们后是 8/47（17.0%），仍未到 20%。这个口径是看到结果后才定的，引用时必须注明。
- 阶段 2 的模型费用累计上界约 21.7 美元。

报告：[`reports/2.1_rescore.md`](../reports/2.1_rescore.md)、[`reports/2.0_card_mutant_score.md`](../reports/2.0_card_mutant_score.md)、[`reports/2.2_iterate.md`](../reports/2.2_iterate.md)、[`reports/divergence_step0.md`](../reports/divergence_step0.md)、[`reports/2.3_gapfill.md`](../reports/2.3_gapfill.md)。

### 6.2 阶段 3 前半：什么信息值得记（3.1–3.4）

这一段只重放旧数据，不调用模型。重放覆盖 93 个库。

| 实验 | 问的问题 | 主要数字（95% 区间） | 判定 |
| --- | --- | --- | --- |
| 3.1 互补性 | 同样选 5 条，考虑互补是否比直接取前 5 名好 | 58 对 60，共 152 个；差 −0.013（−0.076 到 0.057） | 证据不足 |
| 3.2 条件选择 | 知道查询场景后，换一条 oracle 是否更好 | 每千次检查多命中 0.000 次 | 未达到实用幅度 |
| 3.3 执行分歧 | 两边的执行差异能否预测抓到 | 已知出错位置时，预测损失降 38.5%（29.9% 到 41.7%）；不知道位置时只降 1.7% | 只在已知位置时成立 |
| 3.4 失败分布 | 哪些 oracle 容易“两边一起错”，是否有规律 | −0.0016（−0.0049 到 0.0019） | 未达到实用幅度 |

3.3 看起来最强，但真实测试时不知道 bug 在哪里，所以它只能用来解释历史，不能直接用来选 oracle。

### 6.3 阶段 3 后半：历史能不能帮模型写得更好（3.5A–C）

同一个模型（deepseek-v4.1-flash，关闭思考）在八种提示下各写 75 条，按函数留出评分，主评价集是 G122。M0 不给历史；M1 给成功案例；M2 再加失败案例；M3 再标明成败的对应关系；M4 再加“有没有经过出错位置”；M5 再加执行分歧等级。M3S、M5S 是打乱后的负对照。

| 实验 | 比较 | 覆盖率差，百分点（95% 区间） | 判定 |
| --- | --- | --- | --- |
| 3.5A 失败经验 | M2 − M1 | +0.27（−0.78 到 1.27） | 暂不扩大 |
| 3.5B 成败配对 | M3 − M2 | −0.55（−1.46 到 0.00） | 暂不扩大 |
| 3.5C 历史分歧 | M5 − M4 | −1.37（−5.26 到 0.55） | 暂不扩大 |

八组合起来只覆盖过 122 个目标中的 7 个。覆盖率贴着地板，3 个百分点以下的差别都分辨不出来。

### 6.4 阶段 3 后半：为什么覆盖这么低（3.5D–H）

| 实验 | 问的问题 | 主要数字 | 判定 |
| --- | --- | --- | --- |
| 3.5D1 | 离开历史样本后掉多少 | 同一变异体换输入，命中率 43.5% → 12.0%；从没上过卡的变异体上优势消失 | 主要在复现历史 |
| 3.5D2 | 换候选和换输入，哪个更有用 | 每千次替换变成命中：1.21 对 0.87 | 都太少，分不开 |
| 3.5E | 失败停在哪一步 | 78.9% 的执行没经过出错代码；经过的只有 3.0% 改变输出；其中 17.6% 能被区分 | 首要损失是没经过 |
| 3.5F | 两边一起错时，换一条关系能否分出来 | 原有 59 条关系 0/24；事先锁定的扩展库 8/24 | 仅限案例 |
| 3.5G | 专挑能经过出错代码的输入，覆盖会不会升 | 每百个输入经过数 4.1 → 19.7，严格覆盖差 0.00 | 暂缓投入 |
| 3.5H | 看历史再写，是否好过照抄历史 | 0.98% 对 2.70%，差 −1.72 个百分点（−5.12 到 −0.15） | 暂缓投入 |

这一组实验定下了后来的方向：

- **照抄（Copy5）必须当基线。** 任何“用历史生成”的方法，先要赢过直接照抄历史里成功的模板。
- **唯一带来新严格覆盖的干预是换关系。** 但 3.5F 的 8 个成功里有 7 个靠同一条关系，而那条关系在 `sqlite-0051` 上会误报；去掉它只剩 4 个。
- **G122 有 18 个目标不可能被命中。** 它们的变异在删除、写入、建表代码里，而现在的关系只允许 SELECT。

报告：[`reports/phase3/summary.md`](../reports/phase3/summary.md)（3.0–3.4）、`3.5_summary.md`、`3.5DE_summary.md`、`3.5FGH_summary.md`。[`reports/phase3/index.html`](../reports/phase3/index.html) 是 3.0–3.4 的网页版。

## 7. OracleEvo：端到端系统

OracleEvo V1 已经完整跑通，并在 76 个独立旧 bug 上做了一次性评分。系统工程是可用的。

### 怎么工作

```mermaid
flowchart TB
  subgraph fast["快回路（不调用模型）"]
    direction TB
    f1["生成查询，每条最多配 5 条关系"] --> f2["执行两边查询，比较结果"] --> f3["独立复核：真命中、误报、漏报"]
  end
  mem[("五层记忆（state.sqlite，只有控制器能写）<br/>原语库 · 候选档案 · 证据账本 · 反例库 · 缺口图")]
  subgraph slow["慢回路（可以调用模型）"]
    direction TB
    s1["挑一个漏洞，做成任务卡"] --> s2["提案：选旧模板、组合、问模型"] --> s3["验证：证伪、开发集、影子执行"]
  end
  f3 -- 复核结果 --> mem
  mem -- 漏洞和证据 --> s1
  s3 -- 发布新池 --> f1
```

- **快回路**：`oracleevo/fast/` 生成小数据库和查询，按预算配关系，执行并比较。它看不到参考答案和标签。
- **复核**：`oracleevo/audit/` 是唯一能运行参考版的地方。它重跑报警，判断是真命中、误报还是“两边一起错”。
- **慢回路**：`oracleevo/slow/` 把漏洞做成任务卡，再提出候选关系。所有候选走同一条验证路线。
- **控制器**：[`oracleevo/controller.py`](../oracleevo/controller.py) 独占记忆的写入权和关系池的发布权。中断后能从文件恢复。
- **独立核对**：[`oracleevo/verify.py`](../oracleevo/verify.py) 不读系统自己写的成功标志，从原始分片重新计算。

初始的关系池有 5 条基础关系：TLP、NoREC 和三条 EET。历史库是阶段 2 留下的 539 条模板。数据格式见 [`docs/oracleevo_contracts.md`](../docs/oracleevo_contracts.md)。

### 跑过的正式运行

| 编号 | 内容 |
| --- | --- |
| `v1_replay` | 用录制的回答做验收，不发请求，72 项核对全部通过 |
| `v1_pilot` | 五轮真实试运行，10 次请求 |
| `v1_compare` | 各对照组的流程演练，只验证流程，不能比较好坏 |
| `v1_current` | 在当前版 SQLite 3.56.0 上跑 4,000 个新输入 |
| `v2_compare` | 正式比较：8 组，各重复 2 次，60 次请求 |

验收用例 T01–T12 全部通过（[`reports/oracleevo/acceptance.md`](../reports/oracleevo/acceptance.md)）。各次运行的报告不在 Git 里，随数据包转交，解压后在 `reports/oracleevo/<编号>/`。

### 独立评分

76 个独立目标是专门新收的：从 2004–2018 年的 SQLite 修复里得到 323 个候选，290 个构建成功，124 个复现，76 个能切成模板并且没用过。判据在运行前写进 [`logs/decisions.md`](../logs/decisions.md)，评分只做了一次。

**评分量的是“查询已经到手时，关系能不能看出错”。** 输入由每个 bug 的已知触发查询派生，所以它不代表系统自己找到新 bug 的能力。

## 8. 作废的结论与引用注意

写论文或汇报前先看这一节。有些旧报告没有删，但里面的结论或数字已经被后来的报告替换。

### 已作废或被替换

| 位置 | 旧说法 | 现在以什么为准 |
| --- | --- | --- |
| [`reports/2.1_generalize.md`](../reports/2.1_generalize.md) | 任务卡仍不如什么都不给 | 作废。当时每个 bug 只跑一条查询，以 [`reports/2.1_rescore.md`](../reports/2.1_rescore.md) 为准 |
| 2.0 变异体的早期报告和日志 | 现有 oracle 抓不到的变异体有 177 个 | 152 个。旧算法遇到崩溃会跳过整个库，漏算了现有 oracle 抓到的 |
| 实验 2.2 的第一次运行 | — | 设置有误，作废；报告里是第二次的结果 |
| [`reports/preexp_handoff.md`](../reports/preexp_handoff.md)、[`reports/summary_2026-12-13.md`](../reports/summary_2026-12-13.md) | 当时的总结 | 数字没错，但不含之后的实验；总览以本文为准 |

### 只在特定条件下成立

- **2.1 全量的 15/50**：留出考题是原题的小改动，只能说明模型会修原题，不能说明它能抓新 bug。
- **2.3 的 8/47**：看到结果后才定的口径。正式结果是 3/49。
- **3.3 的 38.5%**：要事先知道出错的代码在哪里。不知道时只有 1.7%，证据不足。
- **3.5F 的 8/24**：其中 7 个靠同一条关系，而它在另一个库上会误报。只算不误报的是 4/24。

### 已经用掉的数据

| 数据 | 用在哪里 | 以后能怎么用 |
| --- | --- | --- |
| 160 个留出集 bug | 0.2 和 2.3 各一次 | 不能再当“没见过的数据” |
| 76 个独立旧 bug | `v2_compare` 的独立评分，以及之后的不限条数诊断 | 只能当开发数据 |

**以后任何新方法要做最终确认，都得先收一批新的 bug。** 收集脚本可以复用：`python -m oracleevo.newbugs`。

### 已知的测量缺陷

- **224 个变异体可能被错分**：它们被记成“只会崩溃或挂起”，因为探针在一个库上崩溃就放弃整个库。这一步没有修，修了会改变变异体集合，所有打分都要重跑。
- **阶段 3 重放可能少算了覆盖**：一部分变异体“卡住”，其实是崩溃后 WSL 在写内存转储。结果只会少算，不会多算；没有重跑核对。
- **两个变异体的结果依赖前面跑过的查询**：`sqlite3ExprCodeTarget#046` 和 `sqlite3Select#036`（都在 `mech2`）。前者占了 3.5 历史卡 120 个位置中的 15 个。
- **证明器的“等价”不可信**：SQLSolver 和 QED 合计把 25 对有反例的查询判成了等价。

## 9. 未决问题与下一步

项目停在 OracleEvo V1 独立评分完成之后。下一步做什么还没有定，下面三个问题影响最大。

### 先要决定的三件事

1. **还要不要让模型写新关系？** 可选的做法是继续写、改成让模型只挑旧关系，或者先停掉模型。
2. **要不要做“按查询内容选关系”？** 现在每个输入随机排 5 条关系，池子一大，有用的就被挤掉。3.5F/G/H 和 OracleEvo 两边的证据都指向这个方向，它也是唯一的优先项。
3. **阶段 3 的重放要不要在新环境里重跑核对？** 理由见第 8 节的测量缺陷。

### 建议的最小实验

只看查询文本选关系，第一步不调用模型，也不花钱：

1. 先写好选关系的规则并锁定。例如按查询涉及的数值转换、排序规则、连接、聚合来匹配关系。
2. 把规则选出的 5 条关系放到 3.5G 的新输入上，对照组是 Copy5 和从同一个库里随机取的 5 条。
3. 通过后，再换到从没用过的函数上做一次。

**出现下面任一情况，这个方向就该放弃：**

- 3.5F 成功的那三条关系，在 3.5G 的新输入上一个都抓不到。
- 按规则选的 5 条，不比随机 5 条或 Copy5 多覆盖目标。
- 在新函数上，换遍整个关系库都分不出对错。这说明缺的是关系，不是选择。

方案和理由见 [`reports/phase3/3.5FGH_summary.md`](../reports/phase3/3.5FGH_summary.md) 第 4 节。

### 其他待确认的问题

| 问题 | 影响 |
| --- | --- |
| G122 里 18 个只在写入或建表时执行的目标，是否移出分母 | 分母从 122 变成 104，组间差的方向不变 |
| 关系入库前，是否要求在全部已有库上都不误报 | 3.5F 的成功数从 8 变成 4 |
| 一经过就报错或崩溃的 7 个目标，是否改用“参考版正常而被测版报错”的检查 | 现在的关系打不中它们 |
| 历史案例是否只收单独执行也能复现的 | 影响以后的历史卡 |
| 2.3 的事后口径是否采信 | 只影响第二个检验 |
| 224 个可能错分的变异体是否重测 | 变异体集合会变，打分要重跑 |

完整清单在 [`logs/open_questions.md`](../logs/open_questions.md)，状态写着“待确认”或“未决定”的都还开着。

## 10. 附录：报告索引与重算命令

`python …` 命令在容器里运行，先用 `make shell` 进去；`make …` 在宿主机运行。“重出报告”只从已有结果重新生成文字和表格，不重跑实验。

### 阶段 0–2

| 报告（`reports/`） | 内容 | 重出报告 |
| --- | --- | --- |
| [`t1_candidates.md`](../reports/t1_candidates.md)、[`t2_builds.md`](../reports/t2_builds.md)、[`t3_repro.md`](../reports/t3_repro.md) | 采集、构建、复现 | 会重新编号语料，**不要重跑** |
| [`0.1_corpus.md`](../reports/0.1_corpus.md) | 语料总览 | 同上 |
| [`0.2_refsem.md`](../reports/0.2_refsem.md) | 参考语义 | `make report-refsem` |
| [`0.3_prover.md`](../reports/0.3_prover.md) | 证明器 | `make prover-report` |
| [`phase0_summary.md`](../reports/phase0_summary.md) | 阶段 0 总结 | `make summary` |
| [`1.1_clustering.md`](../reports/1.1_clustering.md) | 聚集性 | `make clustering` |
| [`2.0_falsifier.md`](../reports/2.0_falsifier.md)、[`2.0_cards.md`](../reports/2.0_cards.md) | 证伪器自检、任务卡 | `make falsifier-eval`、`make cards` |
| [`2.0_card_mutants.md`](../reports/2.0_card_mutants.md)、`mutant_probe*.md` | 变异体 | 命令见报告开头 |
| [`2.0_card_mutant_score.md`](../reports/2.0_card_mutant_score.md) | 变异体打分 | `python phase2/card_mutant_score.py report` |
| [`2.1_trial.md`](../reports/2.1_trial.md)、[`2.1_full-think.md`](../reports/2.1_full-think.md) 等四份 | 2.1 各轮 | `make exp21-report RUN=full-think` |
| [`2.1_rescore.md`](../reports/2.1_rescore.md) | 2.1 主结论 | `make rescore` |
| [`2.2_iterate.md`](../reports/2.2_iterate.md) | 迭代 | `python phase2/iterate.py report` |
| [`divergence_step0.md`](../reports/divergence_step0.md) | 分歧信号 | `python phase2/divergence.py report`，需要两个归档包 |
| [`2.3_gapfill.md`](../reports/2.3_gapfill.md) | 留出集确认 | `make gapfill-report` |

### 阶段 3（需要数据包）

| 报告（`reports/phase3/`） | 内容 | 重出报告 |
| --- | --- | --- |
| [`summary.md`](../reports/phase3/summary.md)、[`index.html`](../reports/phase3/index.html)、`3.0`–`3.4` 各篇 | 互补、条件选择、分歧、失败分布 | `make phase3-report` |
| [`3.5_summary.md`](../reports/phase3/3.5_summary.md)、`3.5A`–`3.5C` | 历史生成 | 见下面的提醒 |
| [`3.5DE_summary.md`](../reports/phase3/3.5DE_summary.md)、`3.5D1`、`3.5D2`、`3.5E` | 失败停在哪一步 | `python -m phase3.exp35de report` |
| [`3.5FGH_summary.md`](../reports/phase3/3.5FGH_summary.md)、`3.5F`–`3.5H` | 换关系、换输入、历史归因 | `python -B -m phase3.exp35fgh report` |

**3.5A–C 不要直接重出。** `python -m phase3.exp35 report` 会删掉 [`3.5_summary.md`](../reports/phase3/3.5_summary.md) 里人工写的“综合研究结论”一节。要重出，就用 `--reports-dir` 指定别的目录。

### OracleEvo（需要数据包）

| 报告（`reports/oracleevo/`） | 内容 | 命令 |
| --- | --- | --- |
| [`acceptance.md`](../reports/oracleevo/acceptance.md) | T01–T12 验收 | `python -m oracleevo acceptance` |
| `<运行编号>/summary.md`（在数据包里） | 各次运行的报告 | `python -m oracleevo report --run-id <运行编号>` |
| `<运行编号>/evidence_index.md`（在数据包里） | 每个结论对应的原始文件 | 同上 |
| — | 从原始文件重新核对一次运行 | `python -m oracleevo verify --run-id <运行编号>` |
| [`newbugs_sample.md`](../reports/oracleevo/newbugs_sample.md) | 独立 bug 的抽样检查 | `python -m oracleevo.newbugs --help` |

### 设计文档和日志

| 文件 | 用途 |
| --- | --- |
| [`记忆引导的 DBMS Oracle 发现：方法论框架.md`](<../记忆引导的 DBMS Oracle 发现：方法论框架.md>) | 最初的设想和验证计划，阶段 1、2 的实验定义也在里面 |
| [`docs/experiments_plain.md`](experiments_plain.md) | 大白话版：每个实验想知道什么、结果怎么样 |
| [`docs/phase0-plan.md`](../docs/phase0-plan.md) | 阶段 0 的通过线、判定规则和数据格式 |
| [`docs/exp2.3_gapfill.md`](../docs/exp2.3_gapfill.md) | 2.3 的判定方法 |
| [`docs/OracleEvo_Phase3_Design.md`](../docs/OracleEvo_Phase3_Design.md) | 3.0–3.4 的设计 |
| [`docs/OracleEvo_Phase35_ABC.md`](../docs/OracleEvo_Phase35_ABC.md)、`…_D1_D2_E.md`、`…_FGH.md` | 3.5 系列的设计 |
| [`docs/OracleEvo_V1_E2E_Build_Plan.md`](../docs/OracleEvo_V1_E2E_Build_Plan.md)、[`docs/oracleevo_contracts.md`](../docs/oracleevo_contracts.md) | 端到端系统的设计和数据格式 |
| [`logs/progress.md`](../logs/progress.md) | 每天做了什么、关键数字 |
| [`logs/decisions.md`](../logs/decisions.md) | 每个偏离计划的决定和理由 |
| [`logs/open_questions.md`](../logs/open_questions.md) | 待确认的问题 |
| [`logs/oracleevo_progress.md`](../logs/oracleevo_progress.md) | OracleEvo 的进度和已修的问题 |
| [`CLAUDE.md`](../CLAUDE.md) | 工作约定；也是 Claude Code 的项目指令 |
