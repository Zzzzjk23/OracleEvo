# OracleEvo V1 验收报告

T01 到 T12 共 12 项，12 项通过。测试 137 个通过，0 个失败，0 个跳过。

通过只说明工程流程按设计工作，不说明方法有收益。

真实模型的回答都进入了正式的验证流程，但没有一条晋升。因此不能标记“真实模型全链路通过”。设计允许这种结果。

## 验收用例

| 编号 | 内容 | 结论 | 测试 | 独立核对 |
|---|---|---|---:|---:|
| T01 | 双向因果 | 通过 | 1/1 | 5/5 |
| T02 | 真实回归 | 通过 | 1/1 | 5/5 |
| T03 | 误报与修订 | 通过 | 1/1 | 5/5 |
| T04 | 无报警且无真值 | 通过 | 1/1 | 无 |
| T05 | 选择还是库存 | 通过 | 3/3 | 无 |
| T06 | 停滞与故障 | 通过 | 7/7 | 无 |
| T07 | 并发与回滚 | 通过 | 3/3 | 4/4 |
| T08 | 断点与幂等 | 通过 | 3/3 | 6/6 |
| T09 | 信息隔离 | 通过 | 4/4 | 无 |
| T10 | 真实模型与消费 | 通过 | 2/2 | 6/6 |
| T11 | 双种群更新 | 通过 | 3/3 | 无 |
| T12 | 账目核对，旧档案指纹 | 通过 | 8/8 | 59/59 |

测试列是通过数除以用到的测试数。独立核对列来自 `verify.json`，核对程序从原始分片重新计算四侧结论和两次复跑，不读主流程写的成功标志。只有中性检查的结论取自复核记录。

## 用到的运行

| 用途 | 运行编号 | 提交 | 核对项 | 通过 | 未通过的项 |
|---|---|---|---:|---:|---|
| replay | v1_replay | ff05506 | 72 | 72 | 无 |
| pilot | v1_pilot | 5d124ea | 19 | 18 | live_relation_full_chain（证据不足，只作说明） |
| compare | v1_compare | ff05506 | 50 | 50 | 无 |
| current | v1_current | ff05506 | 8 | 8 | 无 |

下面的运行之后，影响决策的代码又改过。是否影响那次运行的结论，见 `logs/decisions.md`。

- v1_pilot：oracleevo/__main__.py、oracleevo/audit/review.py、oracleevo/common.py、oracleevo/controller.py、oracleevo/fast/execute.py、oracleevo/feedback.py、oracleevo/harness/scenario.py、oracleevo/runs.py、oracleevo/slow/population.py、oracleevo/slow/providers.py、oracleevo/slow/synthesize.py、oracleevo/slow/validate.py

## 旧数据

动工前记录了 12793 个旧文件的 SHA-256。现在 0 个改变或缺失，新增 0 个。

## 重算

在容器里执行：

```sh
python -m pytest -q tests/oracleevo --junitxml builds/_oracleevo/junit.xml
python -m oracleevo doctor --against builds/_oracleevo/old_archive_before.json --result builds/_oracleevo/old_archive_check.json
python -m oracleevo verify --run-id v1_replay --require feedback,replay,negative,recovery
python -m oracleevo verify --run-id v1_pilot --require live,async,consumption
python -m oracleevo verify --run-id v1_compare
python -m oracleevo verify --run-id v1_current
python -m oracleevo acceptance --replay v1_replay --pilot v1_pilot --compare v1_compare --current v1_current --junit builds/_oracleevo/junit.xml --archive-check builds/_oracleevo/old_archive_check.json
```
