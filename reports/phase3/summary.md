# 阶段 3 总表

| 实验 | 主效应 | 区间 | 分子/分母 | 方向为正的折数 | 主要反例 | H/R/P | 判定 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 3.1 | -0.013 | [-0.076, 0.057] | 58-60/152 | 2 | 差最小的折 2 为 -4；仅 Top 5，仅 Greedy 3 | 不适用 | 证据不足 |
| 3.2 | 0.000 | [0.000, 0.000] | 加权差 0；总权重 237；机会数 117,781 | 0 | 最小折差 0.000；仅全局命中变异体 0 | H 未达到实用幅度；R 未达到实用幅度；P 证据不足 | 未达到实用幅度 |
| 3.3 | 0.385 | [0.299, 0.417] | 0.05966/0.15501 | 5 | C→D 相对降幅最小的折 4 为 0.114 | H 实用幅度有较强支持；R 实用幅度有较强支持；P 实用幅度有较强支持 | 实用幅度有较强支持 |
| 3.4 | -0.002 | [-0.005, 0.002] | -0.00032/0.20798 | 1 | 最大贡献函数 generateSortTail；可验证格 0 | H 未达到实用幅度；R 未达到实用幅度；P 未达到实用幅度 | 未达到实用幅度；依赖样本范围 |

## 四句话

1. 相同的五个名额下，Greedy 覆盖 58 个缺口，Top 覆盖 60 个，净差 -2，分母 152，Coverage 差 -0.013，95% 区间 [-0.076, 0.057]。去掉训练排名第一后的差 0.013，去掉前三后的差 0.013。lofo_sign_flip=False。四格仅 Greedy 3，仅 Top 5。exclusive_greedy 7 个键，exclusive_top 6 个键。
2. 给定相同输入和一次检查机会，完整交集上知道场景每千次多 0.000 次命中（条件 12.239，全局 12.239，区间 [0.000, 0.000]，分子 0，分母 237）。实际可用性的差 2.931，判定 证据不足。完整交集与实际可用性都未达到支持条件。只有可靠的折外换选收益才支持记录场景偏好。
3. C 到 D 的相对降幅 0.385，区间 [0.299, 0.417]，绝对差 0.05966。三步绝对 Log Loss：可达性 0.03430，不对称 0.01099，单侧与双侧 0.01437。不提供目标位置时，Blind 相对降幅 0.017，绝对差 0.00266，判定 证据不足。只有已知位置分歧有效而 Blind 无增益，可作为历史诊断依据，尚不能作为未知任务的在线选择依据。不对称增量满足设计里列为后续研究重点的附加条件。记录的结论标志：d_better_than_c=True，reach_only=False，asymmetry_focus=True，blind_stable=False，single_side_only=False。
4. 漏检里 F1 1,158,580、F2 43,265（来源 H.counts.query.total（query-only，setup=false），有定义配对 1,221,919）。样本不足：交互判定为 未达到实用幅度，未达到支持。测试折 0，设计要求至少 3。可验证格 0，设计要求至少 5。一致率缺失。测试没有共同机会时不把缺失当一致。配置中的最小训练函数数：3。F1 为主，最终结果观测不足。F2 主要来自 setup=true，标为建库相关。

setup=true 的计数：F1 720,632、F2 67,139（来源 H.counts.setup.total，有定义配对 803,234）。

## 综合研究结论

3.0：重放库数 93。重放计划组合数 H=4,785，R=4,524，并集=8,670（来源 replay_plan.json 的 counts）。兼容核对（基线 oracle 汇总）全库：n 旧 1,827,581 / 新 1,827,581；defined 旧 1,774,701 / 新 1,774,698；killed 旧 32,037 / 新 32,056。不稳定变异体按 cause 计数：nondeterministic=6，unexplained=4，uniq_only=16。执行预算语句总数 45,075。是否补 Q：不补 Q。

3.1：Layer B 主判定 证据不足。Greedy 覆盖 58，Top 覆盖 60，Δ=-0.013，区间 [-0.076, 0.057]。历史矩阵内部（Layer A）Δ=0.164；用其他函数的互补关系选下一组（Layer B）Δ=-0.013，判定 证据不足。

3.2：主判定 未达到实用幅度。条件每千次 12.239，全局每千次 12.239，均匀每千次 34.463，上界每千次 153.619，换选率 0.000。H 主比较（function、intersection、setup=false）共 5 折，条件策略只用 1 个 oracle 的折数 5。全局选中的 oracle 及折数：baseline/DistinctUnion 4 折，baseline/TLP 1 折。稳定子集判定 证据不足，Δ=4.143，区间 [-8.967, 22.058]。

3.3：主判定 实用幅度有较强支持。C→D 相对降幅 0.385，区间 [0.299, 0.417]。三步绝对分解：C→Reach 0.03430，Reach→Asym 0.01099，Asym→D 0.01437。Blind 相对降幅 0.017，判定 证据不足。both_reached 子集 C→D 相对降幅 -0.013，判定 证据不足。强对照 interaction 子集 C→D 的判定 实用幅度有较强支持。各队列判定：H 实用幅度有较强支持；R 实用幅度有较强支持；P 实用幅度有较强支持。H 的 P 级占命中比例 tier_given_hit=0.844。

3.4：主判定 未达到实用幅度。范围检查：direction_reversals 中为 true 的项：R。最终结论：依赖样本范围。H 点估计 -0.002，区间 [-0.005, 0.002]；R 点估计 0.001，区间 [0.00010, 0.002]；P 点估计 -0.00046，区间 [-0.002, 0.001]。F1 为主：True。F2 主要来自 setup：True，比例 0.608。F1 为主，最终结果观测不足。F2 主要来自 setup=true，标为建库相关。

对后续的含义：观察到的结果：3.3 在已知位置有效，Blind 无增益。下一步值得保留的内容：把位置分歧保留为历史分析字段。当前证据仍未回答的部分：未来场景中如何获得有效的事前信号。观察到的结果：各结果随函数或库反转，或独立样本极少。下一步值得保留的内容：记录证据范围和反例，保留简单基线。当前证据仍未回答的部分：先补独立复核样本，暂不扩建记忆结构。2026-12-16 待确认问题标题：3.4 范围规则；3.2 稳定子集。

## 主判定与稳定子集

3.1：不适用（3.1 只用归档命中矩阵，不涉及重放稳定性）。

3.2：主判定 未达到实用幅度。稳定子集判定：证据不足。是否一致：否。

3.3：主判定 实用幅度有较强支持。稳定子集判定：实用幅度有较强支持。是否一致：是。

3.4：主判定 未达到实用幅度。稳定子集判定：未达到实用幅度。是否一致：是。

## 结果如何影响后续研究

匹配用的记录：3.1 支持=False，3.2 支持=False，3.3 支持=True，reach_only=False，blind_stable=False，asymmetry_focus=True，memory_candidate=False，scope_flip=True，few_samples=False。

观察到的结果：3.3 在已知位置有效，Blind 无增益。下一步值得保留的内容：把位置分歧保留为历史分析字段。当前证据仍未回答的部分：未来场景中如何获得有效的事前信号。

观察到的结果：各结果随函数或库反转，或独立样本极少。下一步值得保留的内容：记录证据范围和反例，保留简单基线。当前证据仍未回答的部分：先补独立复核样本，暂不扩建记忆结构。

## 不足与偏离

3.2–3.4 读到的分析表库数 93。清单库数 93。

是否补 Q：False。结果目录的漏斗队列没有名为 Q 的行。

决定原文：

| 日期 | 主题 | 前60字符 |
| --- | --- | --- |
| 2026-12-16 | 3.x 执行方案 | 按 `docs/OracleEvo_Phase3_Design.md`（协议 OracleEvo-3-v1，原件 `C: |
| 2026-12-16 | 3.x 基准提交 | 文档写基准提交 cbcbcd0，实际从 cf7df94 开始；两者之间只加了派活工具（`git diff --stat  |
| 2026-12-16 | 3.0 重放 | 每个库按 `divergence.process_db` 的原顺序用**全部 193 个 oracle** 展开文本、算 |
| 2026-12-16 | 3.x 模型调用 | 不调用任何模型。用户说「需要调用 API 时用 n1n」，但设计文档规定本轮禁止调用外部模型，所有步骤都不需要 |
| 2026-12-16 | 3.0 兼容核对 | 5 库冒烟：n 与旧汇总逐键一致（109,595），18 个键的 defined/killed 不同，全部集中在 `me |
| 2026-12-16 | 3.0 补数 Q | 是否补 Q 只看 `tables.py support` 按设计阈值（3.2 完整交集 ≥10 个函数且 ≥20 个库； |
| 2026-12-16 | 3.0 重放 | 分片指纹包含 `phase3/replay.py` 工作区文件的字节哈希（当前为 CRLF 行尾）；重新检出导致行尾变化 |
| 2026-12-16 | 3.0 重放 | 全量重放跑到 33/93 库时发现瓶颈在 Windows 绑定挂载（9p）：14 个 worker 每秒启动约 90 个 |
| 2026-12-16 | 3.0 重放 | 换卷后仍慢。定位：WSL 内核 `core_pattern=\|/wsl-capture-crash …`，容器里 `ul |
| 2026-12-16 | 3.0 重放 | 最后 3 个库（sqlite-0050/0077/0143）各卡在一个**只属于 R** 的 (变异体, 库) 上：抽  |
| 2026-12-16 | 3.0 补数 Q | 全量分析表上 `tables.py support`：3.2 完整交集覆盖 34 个函数、92 个库；3.3 正例 28 |
| 2026-12-16 | 3.0 兼容核对 | 全量：旧/新 n 1,827,581 / 1,827,581（逐键一致），defined 1,774,701 / 1,7 |
| 2026-12-16 | 3.3 资源 | 3.3 的 P 队列（885.8 万行，Blind 代表行 131 万 × 数百列 float64 稠密设计矩阵，拟合时 |
| 2026-12-16 | 3.3 线程 | `exp33.py` 原先强制 `OPENBLAS_NUM_THREADS=1`（作者按“小矩阵”假设），全量数据上 9 |

全文见 `logs/decisions.md`。

待核对问题：

```
| 2026-12-16 | 3.4 范围规则 | 设计写“若 R、按库检验或剔除影响最大的单一函数后方向反转，保留主结果，结论降为‘依赖样本范围’”。全量数据上 H 主结果 −0.0016（区间 [−0.0049, 0.0019]，未达到实用幅度），R 为 +0.0013（[0.0001, 0.0025]），符号相反但都远低于 δ=0.02。`exp34.py` 按字面执行，结论写“依赖样本范围”，报告同时给主结果判定。若本意是只在主结果为支持时降级，3.4 应读作“未达到实用幅度”。哪种读法？ | 待确认 |
```

```
| 2026-12-16 | 3.2 稳定子集 | 主跑 H Δ=0（全局与条件选择每折选同一个 oracle，换选率 0）；排除 26 个不稳定变异体后 Δ=+4.14/千次，区间 [−8.97, 22.06]（证据不足）。按设计以完整重放为主结果、敏感性单列。是否需要对 3.2 做按变异体的影响分析？ | 待确认 |
```

stable 文件：32_choices_stable.csv，32_interaction_stable.csv，32_policy_oof_stable.parquet，32_rank_stable.csv，32_summary_stable.json，32_support_stable.csv，33_ablation_stable.csv，33_folds_stable.svg，33_negative_control_stable.csv，33_oof_stable.parquet，33_summary_stable.json，33_tier_strata_stable.csv，34_common_misses_stable.csv，34_f2_oof_stable.parquet，34_outcome_counts_stable.csv，34_replication_stable.csv，34_summary_stable.json，exclude_stable.json。

## 重算命令

重算命令：`python phase3/report.py`。该命令只读结果文件，不执行 SQL，不训练模型。

## 本报告用到的结果文件及其 sha256

- `phase3/results/v1/manifest.json` `73173273b65b3860b24bc2289c58a021fc790700094dbea2bce0504504f558f6`
- `phase3/results/v1/config.json` `8599a2b9a1c7ee85c291d787dc9a4cd8b33d77d4495fe23d2f073e6dab057494`
- `phase3/results/v1/freeze.json` `d833c57adf780ee5761f11a880ae7246dc2c5286312f2790761d2a4cd4298225`
- `phase3/results/v1/replay_plan.json` `9fe66d309187ecd7b64434a51bfaf07c02c1d6acbb5618254d694f8b43c603e1`
- `phase3/results/v1/shards_index.json` `6b3b11833d7cfc637ab8b16902915423ce14cc293c5607e330448d6162120aaa`
- `phase3/results/v1/replay_diff.csv` `0328d7fa36986b4b9e23451f264a39194da1b9bb32bacb00394b1a25a1fb10d3`
- `phase3/results/v1/compat_totals.json` `4c1ca7cb8f6423df94b1e54ca1f3d50435453fdaccb922fd11530bd9616ad4fb`
- `phase3/results/v1/unstable_mutants.json` `bfe789598a42a93bd82971666a9b9a3d5cf73e95d5a0912528bf42a03c340690`
- `phase3/results/v1/funnel.csv` `41f77c2ec0009ac645ed71f75af1da6740353b20bffbf307227f9ca3c4491876`
- `phase3/results/v1/support.json` `00674a07e98f2663fd75aef901f9811819d1944611674c1738849579b1162f9d`
- `phase3/results/v1/exclude_stable.json` `0c1297805425ace2a1883579919af49f88b7a023621d1fe51c2dd1bf018b7c8a`
- `phase3/results/v1/31_summary.json` `b5619363f32c284786dacbe382fbd7563e409d9368bec90f9838102f3826369f`
- `phase3/results/v1/32_summary.json` `e59ad1d5d789aae9285ad7b98a02fd9540a031f0e80ef5f5aae263efaee41751`
- `phase3/results/v1/33_summary.json` `20cc04f1fc9c529c6349a3a741364d02525843381e07b463d7024de607115f6b`
- `phase3/results/v1/34_summary.json` `119c4985d9388ddf4f2a3952975e62db2066e32b26367dbb578bf0d7f7b0353f`
- `phase3/results/v1/32_summary_stable.json` `3b320dcff672a630f72ac7a9240ac9c562cfac5484ab5a0989139707057ea687`
- `phase3/results/v1/33_summary_stable.json` `b30832784984adab0b4ddec192e610548a160bda536a4365b822d452df943bf6`
- `phase3/results/v1/34_summary_stable.json` `3e170904d2e1046b9ec01c286f6b4d91c7535bd241363d7ed092a5bda93a4acd`
- `phase3/results/v1/32_choices.csv` `3c841dc50985fcf6ef05c6c595ffee849840bfd619de6659cae5d6cf63fd2e90`
- `phase3/results/v1/31_coverage.csv` `4a4cdc48ac16a8b8d60cf5c878f39b48772363a28a46a6791352762284f7eb0d`
- `phase3/results/v1/32_support.csv` `11739b97c2cf9960b0a6003d28e03a816d8b9d24ebb0fb14dd2c3b36f5203cf7`
- `phase3/results/v1/32_rank.csv` `ab9b55f4c51c1186416e62af8926119a0705d3fae06ac219fda7bdbe24b580df`
- `phase3/results/v1/32_interaction.csv` `633449419e89cdcaebe2134805d08b3e5bb8f066d86c067c519d13f53e53801a`
- `phase3/results/v1/33_tier_strata.csv` `3b9ad0859cb7d9dc9a00ddeb958ef7d5cae0321d4e5bd0e26d9e12159006cc83`
- `phase3/results/v1/34_outcome_counts.csv` `589d8fa62a29bcff2462c3b54f127ad1ab6b2cf82822220c8cf62f4950883592`
- `phase3/results/v1/34_common_misses.csv` `4b6897e2dfd430b779300d1bda30f09b0cdcf25578d684e34ca1d48dae40f552`
- `phase3/results/v1/34_replication.csv` `c35748e4874b104da0906c96b714e5f6c9d8e0c2c09a155f79037835388c56e3`
- `builds/_phase3/v1/tables/build_info.json` `10cdb368aafbb28230b909a8249da9499328665d9d7394a447f4d156bea8f903`
- `builds/_phase3/v1/singleton_case.json` `f49c9e47ccbbfcfa5d0446bdc657180078be57f5dbf355848be98c21874736d3`
- `logs/decisions.md` `c1f142b574d0a5bcd29471298b26662d158e70c78e6f1b7ebab4d6dd92e0d2da`
- `logs/open_questions.md` `387ebf0e6a2137925b6db0e79c4009ecf16f31f21094f4fb80b0e6fe3a14fa1e`
- `phase3/results/v1/32_choices_stable.csv` `462f00cb9ad04237032d1ccddb310f3b62213fcc1744173d6a511d0e50382de3`
- `phase3/results/v1/32_interaction_stable.csv` `3ddde3bc3fc62737ac6933f318b72e90b5d0aa93e88fa9981c67c7ff54a87b8d`
- `phase3/results/v1/32_rank_stable.csv` `641fdf6eb4f9008655e28066b1be80718ed7cddd1513ee74a5d1c081211c8d74`
- `phase3/results/v1/32_support_stable.csv` `f672bbb710726796ef040d0acde4d02a55208fda53b6c40ab14fd71f51ad2346`
- `phase3/results/v1/33_ablation_stable.csv` `823aadbfde6e1ac156730329d978d44463580ace366f4febdcaf3181c8398e2a`
- `phase3/results/v1/33_negative_control_stable.csv` `20a6901a80ec1702e141a8c8c3f41ad1b54d8b86a4fcb36a6dc2f30e1b2d7577`
- `phase3/results/v1/33_tier_strata_stable.csv` `21021a0a091540e067e5465e8a4969b69b2f5907730b7cbac3229ed6da48ecd1`
- `phase3/results/v1/34_common_misses_stable.csv` `00f0416ad27c3b220db4545d2e7a1becc8cf4c0760b5912e8cec077d605d5110`
- `phase3/results/v1/34_outcome_counts_stable.csv` `a7facbeea6b346eb3022cd5542a03badf42839275a42fb5832f620e8efddd5e5`
- `phase3/results/v1/34_replication_stable.csv` `c35748e4874b104da0906c96b714e5f6c9d8e0c2c09a155f79037835388c56e3`
- 分片 `db_meta.json` 共 93 个。完整清单见各库分片目录中的 `db_meta.json`（索引 `shards_index.json`）。

未读取 parquet 明细。报告不从明细重新计算指标。
