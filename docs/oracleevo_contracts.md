# OracleEvo V1 数据契约

实现：`oracleevo/`。设计：`docs/OracleEvo_V1_E2E_Build_Plan.md`。本文只写磁盘上有什么、字段是什么意思，供独立核对和排错。

## 1. 运行目录

`builds/_oracleevo/v1/<run_id>/`（不进 Git）：

| 路径 | 内容 |
|---|---|
| `manifest.json` | 配置全文与摘要、种子、Git 提交与改动摘要、代码文件 SHA-256、依赖版本、模型名、key 的环境变量名（不含密钥） |
| `splits.json` | 训练、开发目标清单（`target_id, handle, kind, family, fold, inputs`）、排除项与理由、共用数据库 |
| `budget.json` | 轮数、输入名额、提案名额、请求上限、token、SQL、墙钟、磁盘上限 |
| `status.json` | 各组的结束状态：`finished`、`finished_within_limits`、`waiting_for_import`、`blocked_provider` |
| `harness/` | 只有回放套件有：录制回答、`<故障组>.json`、`panels_A.json` |
| `arms/<组>/` | 一组一个目录，互不共享缓存、记忆、请求和成本 |
| `frozen/`、`eval/` | 冻结的池与评分结果，不回写训练。组名 `B5-s1`、`B5-s2` 表示 B5 的两次重复；报告按目标取平均后再比较（`metrics.json` 的 `eval.<划分>.merged`） |
| `summary.md`、`metrics.json`、`verify.json`、`trace.jsonl` | 报告、指标、独立核对结果、事件链 |

组目录 `arms/<组>/`：

| 路径 | 内容 | 谁写 |
|---|---|---|
| `state.sqlite` | 事件、五层记忆、台账、成本、记忆读写记录 | 只有控制器 |
| `targets.json` | 不透明句柄 → 被测构建 `{binary, sha256}`。快回路只能看到这个 | 控制器 |
| `private/` | `registry.json`（句柄 → 被测与参考构建、真实编号、家族、划分）、训练与开发面板、历史库、`plan.json` | 控制器；快回路不读 |
| `setups/<hash>.json` | 建库语句列表，文件名是 `digest("setup", 列表)` | 控制器、慢回路 |
| `pools/pool_v<n>.json` | 一个版本的完整快照；`ACTIVE.json` 是活跃版本的镜像，以 `state.sqlite` 的 `meta.active_version` 为准 | 控制器 |
| `batches/<批>.json` | 不可变批次：`batch_id, kind, round, items, pool_version, max_relations, explore_slots, cost_mode, audit, audit_rate, seed` | 控制器 |
| `executions/<批>.jsonl.gz` + `.done` | 执行分片与标记（`sha256, rows, decisions, pool_version, costs, started, ended, stamp`） | 快回路 |
| `reviews/<批>.jsonl.gz` + `.done` | 复核分片与标记（`sha256, rows, outcomes, resolutions, costs, …`） | 审计 |
| `rounds/r<n>_plan.json`、`r<n>_view.json`、`r<n>_result.json` | 本轮批次、冻结视图、慢回路结果 | 控制器、慢回路 |
| `requests/<id>.json`、`.sent`，`responses/<id>.json` | 请求（含提示全文）、已发出标记、回答 | 慢回路 |
| `shadow/r<n>-<revision>.jsonl.gz` | 影子执行与复核，行内 `record` 是 `execution` 或 `review` | 慢回路 |
| `panels/<面板>/<revision>.json` | 一条关系在一个面板上的严格判定 | 慢回路 |
| `witnesses/<id>.json` | 原始与约简后的复现包 | 审计 |

批次种类 `kind`：`recheck`（等待发布或重新调度的缺口输入）、`archive`（场景指定输入）、`bank`（题库抽题）、`new`（新生成输入）。`recheck` 与 `bank` 全部审计，`new` 按 `audit_rate` 抽审，报警一律复核。

## 2. 标识

`digest(*parts)` 是 `json.dumps(list(parts), ensure_ascii=False, sort_keys=True, separators=(",", ":"))` 的 SHA-256。`short(prefix, *parts, n)` 是 `prefix + "_" + digest(prefix, *parts)[:n]`。

| 标识 | 含义 |
|---|---|
| `exact_id` | 模板文本；`struct_id` 归一后的结构；`revision` 再加上 Pre 与比较规则。只收紧 Pre 会换 `revision`，不换 `exact_id` |
| `input_id` | 句柄 + 建库 + 槽位 |
| `case_id` | 题目；`bug_id` 是它背后的错误。真实错误按修复提交，变异体按构建。一个错误的多条输入只算一个错误 |
| `event_id` | `short("ev", type, key)`。同一个 `(type, key)` 只写一次 |

## 3. 执行与复核

执行行 `decision`：

- `equal`、`alarm`：两侧都执行成功，结果多重集相同或不同。
- `unknown`、`execution_error`：至少一侧没有可比结果。
- `missing_slot`、`ineligible`（`pre_reason` 写明哪条 Pre）、`budget_skip`、`invalid_sql`：没有执行。

每个（输入，池成员）恰好一行，所以 `行数 = 输入数 × 池成员数`。

复核行 `outcome`（四侧：参考两侧、被测两侧）：`F1` 全部相同；`F2` 两侧一起错（被测两侧相等但与参考不同）；`Hit` 参考两侧相等而被测两侧不等；`ref_alarm` 参考自身两侧不等；`ref_unknown`、`target_unknown` 不可判定；`null` 没有参考构建。
`resolution`：`true_error, shared_error, clean, undecidable, template_bound, unstable, false_alarm, reference_suspect, unresolved, suspected`。

**严格成功**：`Hit` + `confirmed`（两次重复一致）+ 非 `neutral` + 同一关系在同一目标上没有 `ref_alarm`。计数单位是唯一 `bug_id`。

## 4. 事件

`events(seq, event_id, type, key, round, split, pool_version, parent_ids, payload, at)`，只追加。`parent_ids` 是 JSON 数组。

| type | key | 主要父事件 | payload 要点 |
|---|---|---|---|
| `started` | `run` | 无 | `mode, schedule, switches` |
| `cold_start` | `run` | `started` | 基础池在训练、开发面板上的覆盖 |
| `release` | `v<n>` | 晋升的 `validation`，或触发隔离的 `review` | `version, parent, added, removed, reason, rollback_to` |
| `batch_issued` | 批次号 | 所用版本的 `release` | `pool_version`。版本在发放时绑定，之后不变 |
| `batch_executed` | 批次号 | 所用版本的 `release`，加上复查缺口的最后事件 | `decisions, rows, sha256, pool_version, started, ended` |
| `execution` | `execution_id` | `batch_executed`、`release` | 只记录被复核的行 |
| `review` | `review_id` | `execution` | `outcome, confirmed, neutral, resolution` |
| `batch_reviewed` | 批次号 | `batch_executed` | `outcomes, resolutions, sha256` |
| `case_added`、`case_solved`、`case_regressed` | 题目相关 | `review` | `bug_id, source, parent_case` |
| `gap_open / assigned / verified / regression` | `<gap_id>:…` | 触发它的事件 | `before, after, reason` |
| `gap_evidence` | | `review` | 同一缺口的新证据 |
| `feedback_blocked` | | `review` | 反馈开关关闭时本应入卡的发现 |
| `round_frozen` | 轮次 | 无 | `watermark, view_digest, pool_version` |
| `gap_picked` | `<轮>:<gap_id>` | `round_frozen`、缺口最后事件、证据事件 | 任务卡 |
| `request`、`response` | `request_id` | `gap_picked`；`request` | `status, usage, provider`；可见材料 `visible` |
| `proposal` | `<轮>:<proposal_id>` | `response` 或 `gap_picked` | `route, slot, revision, status, reason, duplicate_of` |
| `validation` | `<轮>:<validation_id>` | `proposal` | `checks, status, new_train, new_dev` |
| `release_consumed` | `v<n>` | `batch_executed`、`release` | 第一次真正执行新成员的批次与执行号 |
| `slow_committed`、`round_done`、`finished` | 轮次；`run` | | 本轮小结 |
| `budget_stop`、`slow_skipped`、`resumed`、`waiting_for_import` | | | 限额、恢复 |

提案 `route`：`portfolio`（全局选取）`, reuse, compose, revise, llm, shadow_continue`。提案 `status`：`empty`（名额没用上，`reason` 写原因）、`rejected, quarantined, archived, shadow, duplicate_active, duplicate_round, duplicate_archived, passed`。验证结束时 `passed` 会改写为 `promoted` 或 `archived`。

## 5. 表

`state.sqlite` 里每张表是 `(id, kind, status, round, created, updated, body)`，`body` 是 JSON。

- 五层记忆：`primitives`（原语）、`candidates`（候选档案）、`evidence`（证据账本）、`counterexamples`（反例库）、`gaps`（缺口图）。
- 记账：`cases`（题库）、`requests`、`proposals`、`validations`、`releases`、`rounds`、`batches`、`reviews`。
- `ledger(key, metric, phase, amount)`：成本，主键 `(key, metric)`，重复提交不重复计费。`metric` 有 `sql, cache_hits, seconds, requests, live_requests, input_tokens, output_tokens, cost_usd_upper`。
- `access(tbl, op, actor, round, purpose, ids)`：谁为哪个决定读写了哪些记忆条目。

缺口状态：`new → open → assigned → verified → regression`，回退时 `regression → open`。

## 6. 请求

- `match`：`{task: gap|explore, failure_mode, q_id: [...]}`，录制回答按它匹配，没有按轮次匹配。
- 状态：`received, failed, unknown, blocked_provider, blocked_budget, no_recording, injected_timeout`。`unknown` 表示可能已经计费，永不自动重发。
- 导入模式：请求导出后运行以退出码 3 停下；把 `{"request_id", "prompt_sha256", "content"}` 写到 `arms/<组>/imports/<request_id>.json`，再执行 `resume`。

## 7. 退出码

`0` 完成；`1` 核对未通过或缺证据；`2` 配置、数据或恢复错误；`3` 等待导入；`4` 模型不可用，其余部分已完成；`5` 没有合格的独立数据。

## 8. 各次运行共用的数据

| 路径 | 内容 |
|---|---|
| `builds/_oracleevo/shelf/<键>/` | 539 条旧模板在全部训练输入上的测量。键由训练面板、参考构建和测量代码的哈希决定，改了其中任何一项就重新测（约 25 分钟）。费用记在 `costs.json`，只有第一次测量的那次运行在 `costs` 里记 `shelf`。单独测量：`python -m oracleevo shelf --config <配置>` |
| `/tmp/oracleevo-bin/<哈希>/sqlite3` | 从挂载目录复制出来的构建，启动前核对 SHA-256。设 `ORACLEEVO_STAGE=off` 可以关掉 |
| `independent/` | 2019 年以前的独立目标：`candidates.jsonl` 候选，`builds.jsonl` 构建，`shells.jsonl` 用哪个命令行，`repro.jsonl` 复现结果，`manifest.json` 冻结清单。由 `python -m oracleevo.newbugs {collect,build,shells,check-shell,reproduce,manifest}` 依次生成 |
| `builds/_oldcli/<键>/sqlite3` | 老版本用的小命令行，源码是 `oracleevo/oldshell.c` |
