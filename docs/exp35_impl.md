# 3.5A/B/C 实现规格（OracleEvo-3.5-v1）

设计原文：`docs/OracleEvo_Phase35_ABC.md`（下称「方案」，与 `C:\workspace` 原件逐字节相同）。本文件把方案落成模块接口和文件格式，所有任务卡以本文件为准；本文件与方案冲突时以方案为准，并在 `logs/decisions.md` 记录。

包：`phase3/exp35/`，入口 `python -m phase3.exp35 <cmd>`（`__main__.py` 只做分发）。共享常量与路径：`phase3/exp35/common.py`（`FROZEN`、`BUILD`、`PRIVATE`、`RESULTS`、`digest`、`atomic_write_*`、`read_json`（utf-8-sig）、`request_id`、`request_order`、`api_seed`、`budget_cap`）。**不要在别处重复定义这些常量。**

目录：`P = builds/_phase35/v1/private`（私有：计划、提示、原始回复，绝不进 Git），`B = builds/_phase35/v1`（缓存、逐输入事件），`R = phase3/results/35v1`（脱敏配置、哈希、聚合，进 Git）。所有输出先写临时文件再原子替换。所有表的行按主键排序后写出，保证重跑字节相同。

## 0. 运行环境

| 阶段 | 在哪跑 | 原因 |
|---|---|---|
| prepare、render、audit、generate、analyze、report | 宿主机 Python 3.13（pandas 2.3.3、pyarrow 21、numpy） | 方案规定数据核对在主机；generate 要联网 |
| catalog/structid、validate、score | 容器 `coevodb-phase0`（sqlglot 30.39.0、SQLite 二进制、R2） | 结构 ID 用锁定版 sqlglot；执行 SQLite |

宿主机没有 sqlglot：prepare 需要的旧模板目录 `known_pairs.jsonl` 由容器里的 `catalog` 子命令生成，prepare 只读取它。容器命令模板（变异体二进制从卷读，跳过 core 管道转储）：

```
MSYS_NO_PATHCONV=1 docker run --rm --ulimit core=1:1 -v "D:/CoEvoDB_new:/work" -v "D:/CoEvoDB_new/third_party/sqlite:/work/third_party/sqlite" -v coevodb-ccache:/ccache -v coevodb-wt:/wt -v coevodb-p3bin:/work/builds/_mutprobe -w /work coevodb-phase0 python -m phase3.exp35 <cmd>
```

## 1. 数据口径（全部来自预检脚本 `phase3/phase35_preflight.py`，不得另写一套筛选）

- 训练历史与 15 批计划：`P/plan.json` 的 `private_training_plan`（预检 `--plan` 输出，PowerShell 写入，带 BOM）。每批 `cards[i] = {key:[mutant_id,db_id,q_idx], fn, hit:[tpl,"Hit",tier,oracle,sub_idx], miss:[tpl,"F1"|"F2",tier,oracle,sub_idx]}`，另有 `hit_display`、`miss_display`、`m3s_source`、`m5s_tiers{hit,miss}`（按卡原始下标存）、`request_order`、`seed`。
- 模板文本：`phase2/results/card_mutants/scores.json` 的 `candidates[oracle]["pairs"][sub_idx]`，原样 `(lhs, rhs)`。
- G122：复用预检 `audit()` 里 `test` 的同一逻辑（`b` = 基线组 + 稳定 gap + 建库一致的 R 库；去掉 R 上已有基线 `y_any` 的 4 个变异体）。结果必须是 122 个变异体、21 个函数、1,219 个 (变异体, 库)、74,209 个输入，按折 `[32,7,48,23,12]` 个变异体。另列：稳定 gap 148 个中 22 个无合格 R 库、4 个 R 上已有基线命中。
- 输入槽位：分片 `builds/_phase3/v1/shards/<db>/queries.parquet` 按 `(db_id,q_idx)` 取 `cols, from_, p`，用 `phase3.common.q_id(db, cols, from_, p)` 校验 `q_id`；`slots = {"cols":cols,"from":from_}`，`p` 非空时加 `"p":p`（与 `QueryParts.slots()` 相同）。
- 建库语句：`phase2.divergence._targets()[db]["setup"]`。参考二进制 `builds/_mutprobe/base_sqlite3`，变异体二进制 `phase2.divergence.load_mutant_records()` 的 `binary`（按 `id` 对应）。
- D25：`phase3/results/v1/31_real.csv` 中 `record == "target"` 去重得到 25 个 `(target_id, fix_commit)`；簇 = 修复提交（25 个各不相同 → 25 簇，没有额外合并）。复算核对：`phase2.rescore.catches(scores)` 取六个 `baseline/*` 的并集，在 `phase2/results/rescore/scores.json` 的 104 个目标上应覆盖 79 个，其余 25 个与上面的 ID 完全相同。
- 旧池零覆盖切片：`phase2/results/card_mutants/scores.json` 的 `caught`（候选 → 变异体），只用非 `hardcoded_own` 候选，在 152 个旧 gap 上没有任何候选抓到的变异体集合；预期 56 个，不等则写进 manifest 的 `issues`，不阻断。

## 2. prepare（宿主机）→ `R/config.json, R/manifest.json, R/eligibility.csv, R/folds.csv`；`P/g122_inputs.parquet, P/d25_targets.json`

1. 先调用 `phase3.phase35_preflight.audit(REPO_ROOT, True)`，要求 `plan_digest == FROZEN["plan_digest"]`，`P/plan.json`（utf-8-sig）的 `plan_digest` 与 `private_training_plan` 和本次输出相同。预检文件 sha256 等于 `FROZEN["preflight_sha256"]`。
2. `config.json` = `FROZEN`（原样）。
3. `g122_inputs.parquet` 列：`mutant_id, function, fold, db_id, q_idx(int32), q_id, cols, from_, p, n_base_defined(int8), six_defined(bool)`；74,209 行，主键 `(mutant_id,db_id,q_idx)` 唯一。`n_base_defined` = 该输入上六个基线预选对 `status=="defined"` 的个数。
4. `eligibility.csv`：一行一个目标。列 `cohort,target_id,function,fold,cluster_id,status,n_jobs,n_inputs,n_inputs_six_defined,old_zero56`。G122 行 `status ∈ {G122, no_R_db, R_baseline_hit}`（148 行），`cluster_id = function`；D25 行 25 个，`cluster_id = fix_commit`，`fold` 空。
5. `folds.csv`：`fold, train_functions, n_train_inputs, n_train_functions, eval_functions, n_eval_targets, n_eval_functions, n_eval_inputs`；断言训练函数与评价函数无交集、计划里每批卡的 `fn` 都属于该折训练函数、训练卡的 `db_id` 不在 D25 同修复提交库集合里（预检的 `blocked`）。
6. `manifest.json`：输入文件哈希（预检 `LOCK` 七个文件、`plan.json`、`card_mutants/scores.json`、`rescore/scores.json`、`known_pairs.jsonl`）、各项计数、两类被排除目标的 ID 列表、`issues`。
7. 需要 `R/known_pairs.jsonl` 已存在（容器 `catalog` 生成）；缺失则报错退出。

## 3. catalog 与结构 ID（容器）

`phase3/exp35/structid.py`：
- `exact_id(lhs, rhs) = phase3.common.template([(lhs, rhs)])`（原样字符串，消除方向）。
- `normalize_side(sql) -> str | None`：把 `{cols}`、`{from}`、`{p}` 替换为不会冲突的标识符 `__slot_cols__`、`__slot_from__`、`__slot_p__`，`sqlglot.parse_one(sql, read="sqlite")`；失败返回 None。规范化：生成 `sql(dialect="sqlite")`（统一空白与关键字大小写）；局部别名（表别名、列别名、CTE 名、子查询别名）按先序遍历首次出现的顺序双射改名为 `_a1,_a2,…`（大小写不敏感地合并同名），所有引用同名的标识符一起改。保留槽位占位符、字面常量、类型、COLLATE、限定名、DISTINCT/ALL、UNION/UNION ALL 等集合语义和算子顺序。不得把不同常量、NULL 处理或集合重复策略合并。
- `struct_id(lhs, rhs) -> str | None`：两侧都规范化成功时 `sha256(json.dumps(sorted([nl, nr])))`，否则 None（`unknown_structure`）。
- `is_trivial(lhs, rhs)`：两侧规范串相同（或解析失败时原样串相同）。
- 版本：`sqlglot.__version__` 必须是 `30.39.0`，否则报错。

`catalog` 子命令 → `R/known_pairs.jsonl`：从 `phase2/results/rescore/scores.json` 的 322 个条目（含 6 个 `baseline/*`）拆出全部单子对，每行 `{source_key, sub_idx, lhs, rhs, exact_id, struct_id, struct_status, in_card187, in_panel32}`；核对 `card_mutants/scores.json` 的 187 个候选的每个子对都在 322 的子对里（按 exact_id），32 个 panel（`phase3/results/v1/manifest.json` 的 `assignments.panel`）都在 187 里；不满足写进输出摘要 `R/known_pairs_summary.json` 的 `issues`。

## 4. render 与 audit（宿主机）

### 4.1 每批每组的历史 JSON

对批 `(fold, rep)`：`H = hit_display`，`L = miss_display`，`invL[L[j]] = j`。

- 成功行 j（j=0..7）对应卡 `c = cards[H[j]]`：`[g, lhs, rhs, reach, tier]`。`g` = `phase3.features.query_features(source, cols, from_, p)["g"]`，输入取 `c.key` 的 `(db_id, q_idx)` 在分片 `queries.parquet` 的那一行；同时核对与 `opp.parquet` 的 `g` 列一致（不一致报错）。
- 失败行 j 对应卡 `cards[L[j]]` 的 miss：`[outcome, lhs, rhs, reach, tier]`，outcome 为 `F1`/`F2`。
- `lhs, rhs` = 模板原文去掉 SQL 注释（引号外的 `/*…*/` 与 `--…`），把连续空白压成一个空格并去掉首尾空白。各组同一函数。
- 真实 links 第 j 项 = `1 + invL[H[j]]`；M3S 的 links 第 j 项 = `1 + invL[m3s_source[H[j]]]`。
- reach = `int(tier != "N")`。M5/M4 的 tier 取卡自身 `hit[2]`/`miss[2]`；M5S 成功行 j 取 `m5s_tiers["hit"][H[j]]`，失败行 j 取 `m5s_tiers["miss"][L[j]]`，reach 仍按**真实** tier 计算（预检保证置换不改 N）。

| 组 | success | failure | links | reach | tier |
|---|---|---|---|---|---|
| M0 | `[]` | `[]` | null | — | — |
| M1 | 8 行，reach=tier=null | `[]` | null | null | null |
| M2 | 同 M1 | 8 行，reach=tier=null | null | null | null |
| M3 | 同 M1 | 同 M2 | 真实 | null | null |
| M3S | 同 M1 | 同 M2 | 错配 | null | null |
| M4 | 同 M3，reach 填值 | 同 M3，reach 填值 | 真实 | 真实 | null |
| M5 | reach 同 M4 | reach 同 M4 | 真实 | 真实 | 真实 |
| M5S | reach 同 M4 | reach 同 M4 | 真实 | 真实 | 条件置换 |

历史 JSON 对象固定四个键，顺序 `success, failure, links, schema`。`schema` 是所有组相同的常量对象：

```json
{"success":"每行 [g, lhs, rhs, reach, tier]，第 i 行即 S{i}","failure":"每行 [F1或F2, lhs, rhs, reach, tier]，第 i 行即 L{i}","links":"长度 8 的数组，第 i 项为与 S{i} 关联的 L 序号；null 表示未提供"}
```

序列化：`json.dumps(obj, ensure_ascii=False, separators=(",", ":"))`。提示 = 模板文件 `phase3/exp35/prompt_template.txt`（sha256 必须等于 `FROZEN["prompt_template_sha256"]`）中唯一的 `HISTORY_JSON` 替换为该 JSON 串；其余字符（含 `{cols}` 等字面量和换行）原样保留。消息 = `[{"role":"user","content":prompt}]`，没有 system 消息。

### 4.2 render 产物

- `P/requests/<request_id>.json`：`{protocol, request_id, fold, rep, arm, order_index, plan_seed, api_seed, history, prompt, prompt_sha256, messages, params, params_hash}`；`params` = `FROZEN["model"]` 去掉 `key_env`、`price_usd_per_mtok`、`max_cost_usd`，再加 `seed: api_seed`（`send_seed` 为真时）。`params_hash = digest(params)`。
- `P/request_index.json`：按 `common.request_order(plans)` 排好的 120 个 request_id。
- `R/todo.csv`：`order_index, request_id, fold, rep, arm, prompt_sha256, prompt_bytes, est_tokens, status`（status 初值 `planned`）。`est_tokens` = CJK 字符数 + 其他字符数/2（保守上界），超过 8,192 则 render 失败。

### 4.3 audit 产物与必须通过的检查

- `R/arm_diff.csv`：`fold, rep, check, arm_a, arm_b, expected, observed, ok`。必须逐批检查：M1 与 M2 的 success 序列化字节相同；M2、M3、M3S 的 success、failure 字节相同；M3 与 M3S 只有 links 不同且 8 个值都不同（逐位比较）；M3、M4 的 lhs/rhs/g/outcome 相同；M4、M5、M5S 的 reach 相同；M5 与 M5S 只有 tier 值不同，且按 `(角色, outcome)` 分层的 tier 计数完全相同、N 的位置相同；全部 8 组的提示去掉 HISTORY_JSON 部分后字节相同。
- `R/shuffle_checks.csv`：每批一行，`fold, rep, unchanged, supported, same_function, redraws, visible_unchanged, visible_changed_fraction, tier_changed, tier_variable_cells, margins_equal, mechanism_ok`。`visible_unchanged` 在**模型可见的规范化内容**上重算：签名 = `(sorted([lhs_norm, rhs_norm]), outcome)`，若 M3S 某链接指向的失败行签名与真实链接指向的相同记为未变化；`mechanism_ok = visible_changed_fraction >= 0.5`。`supported` 直接用预检数字。
- 泄漏检查（任何一条失败 → audit 非零退出）：提示与 history 中不得出现任何 `sqlite-\d+`、任何变异体 ID、任何函数名（`builds/_phase3/v1/tables/mutants.parquet` 的 `function` 全集）、任何旧候选 key 及其 run 名（`full-think`、`full-nothink`、`card-general`）、组名（`M0`…`M5S`）、`fold`、`rep`、`打乱`、`对照`、`shuffle`、`control`、长度 ≥16 的十六进制串、测试输入 (`g122_inputs`) 的 `q_id`。历史 JSON 只能含 4.1 表允许的字段。
- `R/freeze0.json`（锁定 0）：`protocol, created_utc, plan_digest, plan_json_sha256, prompt_template_sha256, config_sha256, known_pairs_sha256, manifest_sha256, eligibility_sha256, folds_sha256, prompts:{request_id:prompt_sha256}, params_hash, model, budget, code:{path:sha256}`；`code` 覆盖 `phase3/exp35/*.py`、`phase3/exp35/prompt_template.txt`、`phase3/phase35_preflight.py`、`phase3/common.py`、`phase3/replay.py`、`phase3/replay_capped.py`、`phase2/oracle.py`、`phase2/falsifier.py`、`phase2/rescore.py`、`phase2/query_pool.py`、`phase2/query_parts.py`、`tools/run_sql.py`、`tools/canon.py`。freeze0 已存在时只核对、不覆盖；不一致则报错。

## 5. generate / import（宿主机）

- 只按 `P/request_index.json` 顺序发送。发送前核对 freeze0 存在且当前代码、提示哈希与之相同。
- 账本 `R/requests.jsonl`（每次状态变化原子重写整份）：`protocol, fold, rep, arm, request_id, prompt_hash, model_snapshot, seed_sent, params_hash, input_tokens, output_tokens, latency_ms, status, response_hash, attempts, transport_errors, cost_usd`。状态：`planned → submitted → received`；`transport_failed`（明确未产生内容：连接被拒、DNS、HTTP 429/5xx 且无 choices）按同一 request_id 重试**一次**，仍失败记 `blocked`；读超时或连接中断后状态不明记 `unknown`，续跑时不重发（需人工加 `--retry-unknown` 并写 decisions）。`model_snapshot` 取回复的 `model` 字段。
- 原始回复 `P/responses/<request_id>.json`：`{request_id, http_status, received_utc, latency_ms, body}`（body 为原始 JSON；不得写入密钥）。已存在 received 的不重发（`--resume` 默认）。
- 费用：按 `usage` 和 `price_usd_per_mtok` 计；累计超过 `max_cost_usd` 前停止。超过 `token_budget` 总量也停止。
- `import <dir>`：从文件夹导入离线回复（同格式），用于测试与离线续跑。
- 槽位解析 → `R/slots.jsonl`，每个请求恰好 5 行（slot 1..5）：`request_id, slot, parse_status, name, lhs, rhs, flags`。`content = choices[0].message.content`；去掉首尾空白，若整体被一对 ``` 围栏包住（可带 `json` 标记）则去掉围栏并在 flags 记 `fenced`；`json.loads` 失败 → 5 个 `unparseable`；不是对象或无 `candidates` 数组 → 5 个 `bad_schema`；第 k 项（k≤5）：须为对象，`pairs` 为长度恰为 1 的数组，其元素含字符串 `lhs`、`rhs` → `ok`，否则 `bad_item`（`pairs` 长度不为 1 记 `bad_item` 且 flags 记 `pairs_len=n`）；缺 `name` 或多余键只记 flags。少于 5 项的空位记 `missing`；多于 5 项只取前 5，flags 记 `extra=n`。拒答、空内容按上述规则自然落为无效。未收到回复（blocked/unknown）的请求写 5 行 `not_received`。
- `R/freeze1.json`（锁定 1）：每个请求的 `response_hash`、实际 `model_snapshot`、每槽位原始顺序与解析状态，`requests.jsonl`、`slots.jsonl` 的 sha256。只有 120 个请求都处于终态（received/blocked/unknown）才写。

## 6. validate 与 freeze（容器）

对 `parse_status == ok` 的槽位，按顺序判定（第一个失败的原因写进 `reason`）：

1. `phase2.oracle.parse_oracle({"name": name, "pairs": [{"lhs": lhs, "rhs": rhs}]})`（未知槽位 → `invalid_slot`）。
2. 两侧 `phase2.oracle.check_query`（非单条只读 SELECT/WITH/VALUES、行注释、禁止函数 → `invalid_sql_form`）。
3. 两侧都含 `{from}`，否则 `missing_from`。
4. 非确定性：引号外出现（不区分大小写）`random(`、`randomblob(`、`changes(`、`total_changes(`、`last_insert_rowid(`、`sqlite_source_id(`、`sqlite_version(`、`current_date`、`current_time`、`current_timestamp`、`'now'`、`"now"`，或 `date/time/datetime/julianday/strftime/unixepoch` 以零参数调用 → `nondeterministic`。
5. 固定标识符（仅在 `normalize_side` 两侧都能解析时检查）：FROM/JOIN 中出现的表名必须是 `__slot_from__`、本模板定义的 CTE 名或子查询别名；出现 `sqlite_master`、`sqlite_schema`、`sqlite_temp_master`、`pragma_*` 表值函数或其他表名 → `fixed_identifier`。列引用（`exp.Column`）的名字必须是槽位占位符或本模板内定义的别名（列别名、CTE 列名、表别名限定），否则 → `undeclared_identifier`（含 `rowid`/`oid`/`_rowid_`）。引号外出现 `sqlite-\d+` 也记 `fixed_identifier`。
6. 计算 `exact_id`、`struct_id`（None → `struct_status = unknown_structure`）、`trivial`（真 → `reason = trivial`，不进组合）。
7. 新颖性（相对 `known_pairs.jsonl`）：`novelty_exact = reuse` 若 exact_id 在目录中，否则 `new`；`novelty = reuse` 若 exact_id 或 struct_id 在目录中，`unknown` 若 struct_id 为 None 且 exact_id 不在目录，否则 `new`。主口径用 `novelty`，`novelty_exact` 作敏感性。
8. 同一响应内按原序，结构相同（struct_id 相同；struct_id 为 None 时比 exact_id）的后出现者记 `duplicate`，`duplicate_of` = 首个槽位号，不进组合但占名额。
9. 有限验证：`phase2.falsifier.falsify(Oracle(name, ((lhs, rhs),)), binary_for(LATEST, []))`，按 exact_id 缓存到 `B/validation/<exact_id>.json`（跨组、跨重复共享）。记 `verdict, cases, cases_run, counterexamples`。不传任何历史目标卡。并行用 `ProcessPoolExecutor`（`--jobs`），`--resume` 跳过已有缓存。

`eligible = ok 且 1–5 通过 且 not trivial 且 not duplicate 且 verdict == "passed" 且 cases_run > 0`；`eligible_half = eligible 且 cases_run >= 0.5 * cases`。

产物：`R/validation.parquet`（一行一槽位，600 行，列：`request_id, fold, rep, arm, slot, parse_status, name, lhs, rhs, exact_id, struct_id, struct_status, novelty, novelty_exact, duplicate_of, trivial, static_reason, verdict, cases, cases_run, counterexamples, eligible, eligible_half, reason`）；`R/portfolios.jsonl`（一行一请求：`request_id, fold, rep, arm, slots:[{slot, exact_id, eligible, eligible_half, novelty, novelty_exact}]`）；`R/candidates.jsonl`（去重后的可评价候选：`exact_id, lhs, rhs, name, folds:[...]`，只含 eligible 或 eligible_half 的）。`freeze` 子命令写 `R/freeze2.json`（锁定 2）：上述文件、验证缓存目录、代码的 sha256，`sqlglot` 版本，LATEST 二进制 sha256；只有 120 个请求都在 freeze1 中且 600 个槽位都有终态才写。

## 7. score（容器；只有 freeze2 存在且哈希全部一致才允许运行）

### 7.1 G122 逐输入执行

- 候选集：折 f 的候选 = 该折 24 个请求中 `eligible` 为真的槽位的去重 exact_id（`eligible_half` 是它的子集，执行一次，两种口径都从这批事件计算）。
- 每个库 db：参考侧文本 = 该库上所有折的 (候选 × 该折变异体在此库的输入) 实例化文本，`phase3.replay.run_queries_ex(base, setup, texts)` 跑一次（按文本去重）。变异体侧每个 (变异体, 库)：只跑该变异体所在折候选在该 (变异体, 库) 输入上的文本，用 `phase3.replay_capped.run_queries_budget(binary, setup, texts, budget=FROZEN["scoring"]["mutant_budget_seconds"])`，文本顺序按 `digest("text", text)` 升序（与组无关）。
- 实例化：`phase2.oracle.fill`；任一侧缺槽 → `missing_slot`；`check_query` 失败 → `invalid_sql`。
- 每个 (候选, 输入) 的 outcome（`a,b` 为参考两侧，`c,d` 为变异侧，None 为无定义）：`missing_slot` / `invalid_sql` / `ref_unknown`（a 或 b 无定义）/ `ref_alarm`（a≠b）/ `target_unknown`（a=b 且 c 或 d 无定义，含 budget）/ `F1`（c=d=a）/ `F2`（c=d≠a）/ `Hit`（c≠d）。
- 事件：`B/score/G122/events/fold=<f>/<db>.parquet`，列 `cand(int32, 折内候选下标), mutant_id, db_id, q_idx, outcome(category), ref_status_l, ref_status_r, mut_status_l, mut_status_r`；`B/score/G122/candidates_fold<f>.json` 给出下标 ↔ exact_id。分片完成后写 `.done` 标记（含输入哈希），`--resume` 只跳过标记与哈希都一致的分片。

### 7.2 复核与写死检查

- 复核 `confirm(cand, mutant, db, q_idx)`：`phase2.rescore.confirm(buggy=mutant_binary, fixed=base, setup, pair)` 的同一规则（两次独立执行，参考侧成立且变异侧不成立）。结果缓存 `B/score/confirm_cache.jsonl`（键 `cohort, exact_id, target_id, db_id, q_idx`，值 `ok`）。
- 写死检查 `hardcoded(cand, target)`：`phase2.falsifier.catches_neutral(oracle, buggy, fixed)`，只对有原始命中的 (候选, 目标) 跑，缓存 `B/score/hardcoded_cache.jsonl`。
- **覆盖判定 `covers(cand, target, inputs)`**：在给定输入子集上，若有任一 `ref_alarm` → False（误报使该候选在该目标失去资格）；否则把 `Hit` 输入按 `(db_id, q_idx)` 升序，取前 `confirm_tries=5` 个不同输入依次复核，至少一个 `ok` 且 `hardcoded` 为假 → True。不稳定标记：这 5 个里有复核失败的 → `unstable_seen = True`。
- 需要复核的实例由下面四种口径共同决定，score 先枚举全部需要的 (候选, 目标, 输入) 再执行复核，保证分析阶段不需要再跑 SQLite：
  1. `main`：目标的全部输入。
  2. `six_def`：只用 `six_defined` 的输入。
  3. `excl_card_db`：对批 (fold, rep)，去掉该批 8 张卡出现的 db_id 的输入（每批不同，按批计算）。
  4. `budget`：组合 (fold, rep, arm) 在目标上按 `digest(SEED, fold, rep, mutant_id, db_id, q_idx)` 升序遍历输入，每个输入按槽位 1..5 访问，槽位候选可评价（对应口径的 eligible）且在该输入可实例化（非 missing_slot / invalid_sql）时扣 4 额度；扣之前若累计 + 4 > `budget_cap(n_inputs)` 就停止，之后的 (候选, 输入) 都不进前缀。前缀内按同一 `covers` 规则（只看前缀内的误报和命中）。
- 输出 `R/candidate_target.parquet`：`cohort, variant, batch(fold-rep 或空), exact_id, target_id, n_inputs, n_instantiable, n_ref_defined, n_ref_alarm, n_ref_holds, n_target_unknown, n_F1, n_F2, n_hit, n_confirm_tried, confirmed, hardcoded, unstable_seen, covers`（`budget` 口径按组合另存 `R/budget_target.parquet`：`fold, rep, arm, eligibility, target_id, units_used, cap, covered, n_ref_alarm_prefix`）。

### 7.3 D25

- 25 个目标：`phase2.generalize.targets()` 中 id 对应的目标；`buggy/fixed = refsem.run_coverage.binary_for(git_buggy/git_fixed, flags)`；输入池 `build_pool(split_query(query), setup, rescore.relations_of(fixed, setup), f"{20261210}/{id}")`；核对 `Counter(q.source for q in pool)` 等于 `rescore/scores.json` 中该目标的 `pool`，不等则该目标记 `pool_mismatch` 并报错停止。
- 候选 = 全部请求中可评价的去重 exact_id。参考 = fixed，带错 = buggy，逐输入 outcome 与 7.1 相同（参考侧用 `run_queries_ex` 的状态，带错侧也用 `run_queries_ex`）。只算 `main` 口径。
- 事件 `B/score/D25/events/<target_id>.parquet`（`cand` 为全局候选下标，`q_idx` 为池下标，`db_id` 列填 target_id）。

### 7.4 汇总 `R/target_scores.parquet`

一行一 `(cohort, variant, eligibility, fold, rep, arm, target_id)`，`eligibility ∈ {main, half}`（main 用 `eligible`，half 用 `eligible_half`）。列：`cluster_id, n_inputs, n_applicable(该组合至少一个候选可实例化的输入数), n_ref_defined, n_ref_alarm, n_unknown, any_strict, new_only, reuse_only, old_or_unknown_only, new_increment, new_only_exact, old_or_unknown_only_exact, new_increment_exact, unstable_only, cost_units`。
- `any_strict` = 组合中任一可评价槽位候选 `covers`；`new_only` 只看 `novelty == new` 的槽位；`reuse_only` 只看 `reuse`；`old_or_unknown_only` 只看 `reuse` 或 `unknown`；`new_increment = any_strict − old_or_unknown_only`（0/1）；`_exact` 列用 `novelty_exact`。`unstable_only` = any_strict 且所有覆盖它的候选都 `unstable_seen`。
- G122：fold 为目标所在折，只用该折的 24 个组合；`main` 口径应有 `122 × 8 × 3 = 2,928` 行（每个 eligibility）。`excl_card_db` 口径每个组合用自己批的排除。`six_def` 口径中没有合格输入的目标保留并记 `any_strict=0`、`n_inputs=0`。
- D25：每个目标对每个 (fold, rep, arm) 组合一行，`25 × 8 × 15 = 3,000` 行。
- `R/costs.csv`：每组一行：请求数、实际输入/输出 token、生成耗时、验证 case 数、逻辑检查位（候选×输入）、实际执行的不同查询文本数、缓存命中、超时/崩溃/budget 状态计数、峰值内存、墙钟。

## 8. analyze（宿主机，纯计算）

记号见方案 7.1。对 contrast `(X, Y)` 和每个 `(cohort, variant, eligibility, metric)`：

- G122：`d_i = mean_r (Y[X,r,i] − Y[Y,r,i])`；`delta = sum_i d_i / 122`；百分点 `delta_pp = 100·delta`；每重复四格 `n11,n10,n01,n00`（每重复和为 122，合计 366）；断言 `sum_r (n10−n01)/(3·122) == delta`。
- 自助法：`numpy.random.Generator(PCG64(20261216))`，10,000 次，每次有放回抽 21 个函数簇，保留簇内全部目标，`delta* = Σ d_i(抽中) / 抽中目标数`；所有比较、所有口径共用同一组抽样下标（先生成 10,000 × 21 的下标矩阵再复用）。区间取 2.5%、97.5% 分位。
- `by_fold.csv`（5 折原始差 = 折内 Σd_i，及折内目标数）、`by_repeat.csv`（每重复 Σ(n10−n01)）、`by_function.csv`（Σd_i、目标数、函数等权均值）、`leave_one_out.csv`（逐一去掉函数后的 delta，最小、最大，去掉正贡献最大函数后的 delta 和是否反转）。
- 指标：`any_strict`（主）、`new_only`、`reuse_only`、`new_increment`（新结构独立贡献，比较其组间差）、`*_exact` 敏感性、`budget` 口径、`six_def`、`excl_card_db`（另报剩余有输入目标数）、函数等权（先函数内平均再等权）、`half` 口径、`unstable_only` 剔除后的稳定性敏感性、旧池零覆盖 56 的交集切片（`old_zero56` 列）。
- D25：每个修复簇先对 15 个组合平均 Y，再对簇等权；簇自助法同上（25 簇）。
- 产出统计 `R/production.csv`（每组每 100 名额：新结构、有效新结构、复用、重复、无效（按 reason 拆分）、未通过验证（按 verdict 拆分）；参考误报率 = Σ n_ref_alarm / Σ n_ref_defined（候选×目标层，先逐名额记录后汇总），至少一次误报的有效候选比例，每五槽误报次数；每五槽 token 与执行成本）。
- `R/comparisons.csv` 列：`cohort, variant, eligibility, contrast, metric, n_targets, n_clusters, n11, n10, n01, n00, delta_pp, ci_low_pp, ci_high_pp, mean_targets_per_round, positive_folds, positive_reps, n_functions_net, func_equal_pp, lofo_min_pp, lofo_max_pp, drop_top_pp, drop_top_flips, coverage_x, coverage_y, verdict`。
- `R/decisions.json`：对 A（M2−M1）、B（M3−M2，负对照 M3−M3S）、C（M5−M4，负对照 M5−M5S）按方案 7.3 的规则给等级，规则如下（G122、variant=main、eligibility=main、metric=any_strict）：
  - `expand`（值得扩大复验）：`delta_pp ≥ 3` 且 `positive_folds ≥ 3` 且 `positive_reps ≥ 2` 且 `drop_top_pp > 0` 且 new_increment 的 delta > 0；B/C 另要求负对照 delta > 0。
  - `strong`（较强的回顾性支持）：满足 expand，且 `ci_low_pp > 0`、`n_functions_net ≥ 5`、`positive_folds ≥ 4`；B/C 另要求负对照 `ci_low_pp > 0`。
  - `hold`（暂不扩大）：不满足 expand，且 `ci_high_pp < 3`；或 delta > 0 但 new_increment 的 delta ≤ 0（标 `reuse_only`）；或 budget 口径 delta ≤ 0 而主口径 > 0（标 `budget_vanishes`）。
  - `insufficient`（证据不足）：其余情况；另外全部 d_i 为 0 或 `n_functions_net < 5` 时加标 `sparse`；负对照未有效改变内容（`shuffle_checks.mechanism_ok` 有假）时加标 `weak_control`。
  - 工程预警（单列，不改等级）：参考误报率比对照高 > 0.5 个百分点；或每五槽实测成本 > 对照 1.25 倍且 budget 口径增益消失。
  - 同时输出方案 7.3 第二张表的「结果模式 → 建议动作」匹配结果（按表中条件逐条判定，记录命中的行）。

## 9. report（宿主机）

`reports/phase3/3.5A_failure_memory.md`、`3.5B_pairing.md`、`3.5C_trace.md`、`3.5_summary.md`。每份第一屏回答方案 8.3 的相应问题；每个数字来自 `R/` 下的结果文件，报告末尾列出用到的文件及 sha256 和重算命令（`python -m phase3.exp35 analyze && python -m phase3.exp35 report`）。报告不自行计算统计量，只读结果文件。必须包含：分折结果、四格、区间、负对照、误报、成本、适用率、限制（回顾性、开发集、交叉折共享历史、单模型、有限验证、结构新颖只相对冻结目录）和下一步结论。

## 10. 测试（`tests/test_exp35_*.py`，宿主机能跑的不依赖 SQLite；依赖 sqlglot 的用 `pytest.importorskip("sqlglot")`）

覆盖方案 8.2 的 8 类验收：泄漏审计拒绝（同函数不同 ID、同修复不同库、错折历史、混入原始键或 trace）、口径、映射手算例（H=[2,0,1]，L=[1,2,0]，m3s_source=[1,2,0] → 真实 [2,3,1]、错配 [3,1,2]）、生成（少三项、超五项、不可解析、传输失败；续跑不重复消费）、新颖性（交换两侧、只改别名、旧候选单子对不算新；改常量/排序规则不合并；结构未知不计新）、计分（先命中后误报撤销；另一候选仍可贡献；多模板命中只算一次；三次重复一次命中 = 1/3；新旧都命中时新独立贡献为 0）、统计（相同两组差 0；交换变号；四格差 = 逐目标差；17/6 → 11/366 ≈ 3.01pp、每轮 3.67 个目标；复制输入不增加目标；自助法不拆簇）、可重跑（合成小表走通、断点续跑）。
