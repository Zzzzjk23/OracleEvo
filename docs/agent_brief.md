# 子 agent 简报（CoEvoDB）

所有被派出去干活的 agent（Claude 子 agent、codex、grok、agy）都先读这一页。需要更多背景时按指针去读，不要通读整个仓库。

## 项目一句话
在 SQLite 上检验「让模型写测试 oracle」：真实 bug 语料（阶段 0）→ 聚集性（阶段 1）→ 让模型写 oracle 并用真实 bug、人造变异体、留出集打分（阶段 2）。

## 环境
- 宿主机 Windows 11，仓库在 `D:\CoEvoDB_new`。实验和 pytest 在 Docker 容器（镜像 `coevodb-phase0`，Ubuntu 22.04、Python 3.11）里跑，仓库挂载到 `/work`。
- 宿主机没有 GNU make，用 `mingw32-make <目标>`，例如 `mingw32-make test`（容器里跑全部 pytest）。目标列表：`grep -nE '^[a-z0-9-]+:' Makefile`。
- 单独跑某个测试：`MSYS_NO_PATHCONV=1 docker run --rm -v "D:/CoEvoDB_new:/work" -v "D:/CoEvoDB_new/third_party/sqlite:/work/third_party/sqlite" -v coevodb-ccache:/ccache -v coevodb-wt:/wt -w /work coevodb-phase0 python -m pytest -q tests/test_x.py`。纯 Python、不依赖 SQLite 构建的测试也可以在宿主机上跑 `python -m pytest -q tests/test_x.py`（宿主机 Python 3.13）。
- Docker Desktop 要先开着；连不上就报 blocked，别自己想办法绕。

## 去哪找
- 每个目录、每个文件是干什么的：`README.md` 第 7 节（`grep -n '^### 7' README.md` 找到小节再读）。
- 各实验的做法和结论：`README.md` 第 4 节；命令一览：第 8.3 节。
- 最近做到哪：`logs/progress.md` 末尾；偏离计划的决定：`logs/decisions.md`。
- 报告在 `reports/`，原始结果在 `*/results/`。

## 规则（违反任何一条，任务算失败）
1. **不编造。** 报告的每个数字都要来自脚本或命令的实际输出，写明来源文件或命令。没跑过就说没跑过。
2. **判定交给程序。** 复现成功与否、覆盖率、打分，都由脚本比较输出得出；你只写代码、跑代码，不自己判定结果，不给「正确答案」。
3. **留出集不碰。** 不看、不跑名字含 heldout / holdout 的用例和结果，不动 0.2 和 2.3 留出集的打分流程。
4. **不花钱、不上网。** 不运行要 `N1N_API_KEY`、`DEEPSEEK_API_KEY` 的命令（generate、iterate 一类），除非任务明确要求并给了额度。不向外部服务发帖、报告 bug。
5. **只改任务范围内的文件。** 不 `git commit`，不 `git push`，不改 `CLAUDE.md`、`logs/`（任务明确要求的除外）、`third_party/`。
6. **代码规范。** Python 3.11+；脚本有 `--help`；核心函数配 pytest 测试（放在 `tests/`，用 `from <包> import <模块>`）；构建产物和缓存不进 Git。
7. **说不清就停。** 遇到计划没写清、要人拍板的事，写进最终回复的 ISSUES，不要猜。
