# 宿主机为 Windows 时用 mingw32-make 执行，例如：mingw32-make env
# 所有实验命令都在容器里跑；仓库挂载到 /work，ccache 和 git worktree 用命名卷（比 Windows 挂载快）。

# Git Bash 会把 /work 这类参数改写成 Windows 路径；关掉它（Linux 上无影响）。
export MSYS_NO_PATHCONV := 1

IMAGE  := coevodb-phase0
# SQLite Git 镜像的宿主机路径；默认是本检出的 third_party/sqlite。在另开的 git worktree 里工作时指到主检出：make ... SQLITE_REPO=<路径>
SQLITE_REPO ?= $(CURDIR)/third_party/sqlite
DOCKER := docker run --rm -v "$(CURDIR):/work" -v "$(SQLITE_REPO):/work/third_party/sqlite" -v coevodb-ccache:/ccache -v coevodb-wt:/wt -w /work $(IMAGE)

.PHONY: env shell test lock fossil-index t0-check candidates build-candidates reproduce corpus recheck coverage-dev difftest report-refsem prover-env prover-instances prover-smoke prover-run prover-sqlite-check prover-report summary clustering cards falsifier-eval r2-on-cards exp21-generate exp21-evaluate exp21-report generalize rescore mutant-probe card-mutants card-mutant-score iterate divergence gapfill-generate gapfill-falsify gapfill-heldout gapfill-mutants gapfill-report phase3-audit phase3-test phase3-31 phase3-smoke phase3-replay phase3-32 phase3-33 phase3-34 phase3-report

## 构建实验镜像（网络慢时：make env PIP_INDEX_URL=<PyPI 镜像地址>）
PIP_INDEX_URL ?= https://pypi.org/simple
env:
	docker build --build-arg PIP_INDEX_URL=$(PIP_INDEX_URL) -t $(IMAGE) -f docker/Dockerfile .

## 进入容器的交互 shell
shell:
	docker run --rm -it -v "$(CURDIR):/work" -v coevodb-ccache:/ccache -v coevodb-wt:/wt -w /work $(IMAGE) bash

## 在容器里跑全部 pytest
test:
	$(DOCKER) python -m pytest -q

## 把容器里实际安装的 Python 包版本写进 requirements.lock
lock:
	$(DOCKER) sh -c "uv pip freeze --python /opt/venv/bin/python > requirements.lock"

## 生成 data/fossil_index.tsv（Fossil 哈希 → Git 提交）
fossil-index:
	$(DOCKER) python tools/fossil_index.py --repo third_party/sqlite --out data/fossil_index.tsv

## T0 验收：fossil 索引命中检查 + 3 个修复提交的建版与跑用例（计时）
t0-check:
	$(DOCKER) python tools/t0_check.py

## T1：采集三个来源、去重，生成 corpus/candidates.jsonl 和 reports/t1_candidates.{json,md}
candidates:
	$(DOCKER) python tools/collect_candidates.py

## T2：为每条候选构建出错版和修复版，写 corpus/builds.jsonl 和 reports/t2_builds.{json,md}
build-candidates:
	$(DOCKER) python tools/build_candidates.py

## T3：在两个版本上复现，写 corpus/repro.jsonl 和 reports/t3_repro.{json,md}
reproduce:
	$(DOCKER) python tools/reproduce.py

## T4：建 bug 目录、划分开发/留出集，写 corpus/index.csv 和 reports/0.1_corpus.md
corpus:
	$(DOCKER) python tools/build_corpus.py

## 从空构建缓存重建并复验随机 10 个 bug（换一批：make recheck SEED=7）
SEED ?= 1
recheck:
	$(DOCKER) python tools/recheck.py --sample 10 --seed $(SEED) --fresh

## T5/T6：在开发集上跑全部求值器，结果写 refsem/results/
coverage-dev:
	$(DOCKER) sh -c "for e in R0 R0-buggy R1 R2 R3; do python refsem/run_coverage.py --evaluator \$$e --split dev || exit 1; done"

## T6：R2 与关闭优化的最新版 SQLite 做随机差分自检
difftest:
	$(DOCKER) python refsem/difftest.py --cases 6000 --seed 1

## 实验 1.1：bug 修复是否集中在少数函数上，写 reports/1.1_clustering.{md,json}
clustering:
	$(DOCKER) python phase1/clustering.py

## 实验 2.1 任务卡：跑现有 oracle、派生考题、挑 10 张，写 phase2/cards/ 和 reports/2.0_cards.md
cards:
	$(DOCKER) python phase2/cards.py

## 给最小版证伪器打分，测现有 oracle 在任务卡上的基线，写 reports/2.0_falsifier.{md,json}
falsifier-eval:
	$(DOCKER) python phase2/falsifier_eval.py

## R2 能否算对任务卡里的全部考题
r2-on-cards:
	$(DOCKER) python phase2/r2_on_cards.py

## 实验 2.1。generate 需要环境变量 DEEPSEEK_API_KEY（只按变量名传进容器，不写进任何文件）
RUN ?= trial
CARDS ?= sqlite-0031 sqlite-0036 sqlite-0108
PER_CONDITION ?= 5
MAX_COST ?= 2
MAX_TOKENS ?= 32000
JOBS ?= 8
# 只跑某些条件时给出，例如 CONDITIONS=card_general
CONDITIONS ?=
# 思考强度 off/low/high/max；off 关闭思考，留空用接口默认值
EFFORT ?=
exp21-generate:
	docker run --rm -e DEEPSEEK_API_KEY -v "$(CURDIR):/work" -w /work $(IMAGE) python phase2/experiment21.py generate --run $(RUN) --cards $(CARDS) --per-condition $(PER_CONDITION) --max-cost $(MAX_COST) --max-tokens $(MAX_TOKENS) --jobs $(JOBS) $(if $(CONDITIONS),--conditions $(CONDITIONS)) $(if $(EFFORT),--reasoning-effort $(EFFORT))

exp21-evaluate:
	$(DOCKER) python phase2/experiment21.py evaluate --run $(RUN)

exp21-report:
	$(DOCKER) python phase2/experiment21.py report --run $(RUN)

## 实验 2.1 的推广性检验：现有候选能抓到几个别的 bug（不调用模型）
generalize:
	$(DOCKER) python phase2/generalize.py

## 实验 2.1 重新打分：每个 bug 跑一批查询、按 bug 计数、加不需要 WHERE 的基线（不调用模型）
rescore:
	$(DOCKER) python phase2/rescore.py

## T10：从各实验的结果文件生成 reports/phase0_summary.md（不重跑实验）
summary:
	$(DOCKER) python tools/summary_report.py

## T7：从 refsem/results/ 生成 reports/0.2_refsem.md（不重跑求值器）
report-refsem:
	$(DOCKER) python refsem/report.py

# ---- 0.3 证明器（单独的镜像，FROM 实验镜像）
PROVER_IMAGE := coevodb-prover
SQLITE_HEAD  := 693d3460f96ac790bca11e4923a52f4835d342c3
PDOCKER := docker run --rm -v "$(CURDIR):/work" -v "$(SQLITE_REPO):/work/third_party/sqlite" -v coevodb-ccache:/ccache -v coevodb-wt:/wt -w /work $(PROVER_IMAGE)

## 拉取证明器源码（固定版本）并构建证明器镜像（需要 BuildKit）
prover-env:
	python prover/fetch_third_party.py
	docker build -t $(PROVER_IMAGE) -f prover/Dockerfile .

## 模板 → prover/instances/
prover-instances:
	$(PDOCKER) python prover/instantiate.py

## T8.3 冒烟测试（含构建对照用的 SQLite）
prover-smoke:
	$(PDOCKER) python tools/build_sqlite.py $(SQLITE_HEAD)
	$(PDOCKER) python prover/smoke.py --binary builds/$(SQLITE_HEAD)/sqlite3

## T9.1 全部实例 × 全部证明器（可续跑；完全重跑给 run_provers.py 加 --rerun）
prover-run:
	$(PDOCKER) sh -c "for p in sqlsolver qed verieql; do python prover/run_provers.py --provers \$$p --jobs 6 || exit 1; done"

## T9.2 SQLite 实测
prover-sqlite-check:
	$(PDOCKER) python prover/sqlite_check.py --binary builds/$(SQLITE_HEAD)/sqlite3

## T9.3 results.csv 与 reports/0.3_prover.md
prover-report:
	$(PDOCKER) python prover/report.py

## 变异体探针：在最新版几个热点函数里造源码变异体，看产出率和可观察性（不调用模型，约 5 分钟）
mutant-probe:
	$(DOCKER) sh -c "python phase2/mutant_probe.py prepare && python phase2/mutant_probe.py generate && python phase2/mutant_probe.py build && python phase2/mutant_probe.py run && python phase2/mutant_probe.py gap && python phase2/mutant_probe.py report"

## 用变异体扩充任务卡：写 phase2/card_mutants/ 和 reports/2.0_card_mutants.md（需要先跑过 mutant-probe 和模型版探针）
card-mutants:
	$(DOCKER) python phase2/card_mutants.py

## 变异体考题给 2.1 候选打分 + 自己卡/别的卡交叉对照（不调用模型）
card-mutant-score:
	$(DOCKER) sh -c "python phase2/card_mutant_score.py run && python phase2/card_mutant_score.py report"

## 分歧信号第 0 步（不调用模型）：插桩版 sqlite3、逐库算两边在变异位置的执行次数和抓到，写 reports/divergence_step0.md
divergence:
	$(DOCKER) sh -c "python phase2/divergence.py build && python phase2/divergence.py run && python phase2/divergence.py report"

## 实验 2.2：候选在「随机查询 + 变异体」环境里迭代改进（调用模型，需 N1N_API_KEY；上限 2 美元）
iterate:
	$(DOCKER) python phase2/iterate.py run --max-cost 2
	$(DOCKER) python phase2/iterate.py report

## 实验 2.3（docs/exp2.3_gapfill.md）。gapfill-generate 调用模型，需 N1N_API_KEY（只按变量名传进容器），上限 12 美元。
## 留出集打分只能跑一次：先打标签 gapfill-frozen、保持工作区干净；结果文件已存在时脚本拒绝重跑。
gapfill-generate:
	docker run --rm -e N1N_API_KEY -v "$(CURDIR):/work" -w /work $(IMAGE) python phase2/gapfill.py generate

gapfill-falsify:
	$(DOCKER) python phase2/gapfill.py falsify

gapfill-heldout:
	$(DOCKER) python phase2/gapfill.py score --split heldout --frozen-commit $(shell git rev-parse gapfill-frozen)

gapfill-mutants:
	$(DOCKER) python phase2/gapfill.py mutants

gapfill-report:
	$(DOCKER) python phase2/gapfill.py report

P3_JOBS ?= 4
## 3.3 的 Newton 步在全量数据上是大矩阵乘法；线程数只改浮点求和顺序（见 decisions 2026-12-16）
P3_BLAS ?= 12
# 3.0 兼容核对中结果有差异的变异体（phase3/unstable.py 生成）；3.2–3.4 另跑一遍排除它们的敏感性
P3_STABLE := phase3/results/v1/exclude_stable.json

## 核对阶段 3 预检清单并冻结输入指纹
phase3-audit:
	$(DOCKER) sh -c "PHASE3_GIT_REV=$(shell git rev-parse HEAD) python -B phase3/audit.py"

## 在容器里运行阶段 3 测试
phase3-test:
	$(DOCKER) sh -c "python -m pytest -q tests/test_phase3_*.py"

## 运行实验 3.1
phase3-31:
	$(DOCKER) python phase3/exp31.py run

## 试跑指定数据库并核对单例和兼容性
phase3-smoke:
	$(DOCKER) sh -c "python phase3/replay.py run --only-db sqlite-0134 sqlite-0001 sqlite-0061 sqlite-0030 sqlite-0076 --jobs 4 --resume && python phase3/replay.py singleton && python phase3/replay.py compat"

## 重放阶段 3 数据并构建分析表
phase3-replay:
	$(DOCKER) sh -c "python phase3/replay.py run --jobs $(P3_JOBS) --resume && python phase3/replay.py compat && python phase3/unstable.py && python phase3/tables.py build && python phase3/tables.py support"

## 运行实验 3.2
phase3-32:
	$(DOCKER) sh -c "python phase3/exp32.py run && python phase3/exp32.py run --exclude-mutants $(P3_STABLE) --tag stable && python phase3/exp32_choices.py && python phase3/exp32_choices.py --tag stable"

## 运行实验 3.3
phase3-33:
	$(DOCKER) sh -c "export OPENBLAS_NUM_THREADS=$(P3_BLAS); python phase3/exp33.py run && python phase3/exp33.py run --exclude-mutants $(P3_STABLE) --tag stable"

## 运行实验 3.4
phase3-34:
	$(DOCKER) sh -c "python phase3/exp34.py run && python phase3/exp34.py run --exclude-mutants $(P3_STABLE) --tag stable"

## 从已有结果重建阶段 3 报告
phase3-report:
	$(DOCKER) python phase3/report.py

## OracleEvo V1。RUN 是新的运行编号，用过的编号会被拒绝
.PHONY: oracleevo-test oracleevo-replay oracleevo-pilot oracleevo-resume oracleevo-report
RUN ?= v1_replay
# 只传变量名，密钥的值不出现在命令行里
OE := docker run --rm --init --tmpfs /tmp:exec,size=6g -e N1N_API_KEY -v "$(CURDIR):/work" -v "$(SQLITE_REPO):/work/third_party/sqlite" -v coevodb-ccache:/ccache -v coevodb-wt:/wt -w /work $(IMAGE) python -m oracleevo

oracleevo-test:
	$(DOCKER) python -m pytest -q tests/oracleevo

## 录制验收并核对，不发模型请求：mingw32-make oracleevo-replay RUN=my_replay
oracleevo-replay:
	$(OE) doctor --config configs/oracleevo/replay.yaml
	$(OE) run --config configs/oracleevo/replay.yaml --run-id $(RUN)
	$(OE) verify --run-id $(RUN) --require feedback,replay,negative,recovery

## 五轮真实试运行并核对，最多 10 次模型请求（要付费）：mingw32-make oracleevo-pilot RUN=my_pilot
oracleevo-pilot:
	$(OE) doctor --config configs/oracleevo/pilot.yaml
	$(OE) run --config configs/oracleevo/pilot.yaml --run-id $(RUN) --provider live --rounds 5
	$(OE) verify --run-id $(RUN) --require live,async,consumption

oracleevo-resume:
	$(OE) resume --run-id $(RUN)

oracleevo-report:
	$(OE) report --run-id $(RUN)
