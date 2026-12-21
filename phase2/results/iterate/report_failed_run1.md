# 实验 2.2：在变异体环境里迭代改进

重算：`mingw32-make iterate`（调用模型，需 N1N_API_KEY）；只重做汇总：`python phase2/iterate.py report`。本文件由 `phase2/iterate.py` 生成。

训练变异体 53 个，留出变异体 33 个（留出的从未展示给模型，也没用于选择）；其中现有 oracle 抓不到的：训练 11、留出 14。「无误报」= 在正确版本上对全部开发集库的所有查询对都两边相等。

累计费用上界 $1.578（价格为假定值）。

## 留出变异体上的结果

| 组 | 候选 | 无误报 | 每个候选平均抓到（留出） | 合起来抓到（留出） | 其中现有 oracle 抓不到的 | 每个候选平均抓到（训练） |
| --- | --- | --- | --- | --- | --- | --- |
| 起点（一次性，无反馈） | 8 | 8 | 4.2 | 14/33 | 1/14 | 33.0 |
| 迭代后 | 8 | 8 | 4.2 | 14/33 | 1/14 | 35.2 |
| 从 48 个里按训练适应度选 | 8 | 8 | 6.9 | 14/33 | 1/14 | 47.9 |

检验（每个候选在留出变异体上抓到的个数，单侧，1 万次置换，种子固定）：

| 对比 | 均值之差 | p |
| --- | --- | --- |
| 迭代后 − 起点（同一条线配对，符号翻转） | +0.00 | 1.000 |
| 迭代后 − 按训练适应度选的（不配对） | -2.62 | 0.917 |

## 训练过程

| 轮次 | 线0 | 线1 | 线2 | 线3 | 线4 | 线5 | 线6 | 线7 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 0 | 35 see | 25 see | 40 see | 34 see | 30 see | 30 see | 35 see | 35 see |
| 1 | invalid: n | invalid: n | invalid: n | invalid: n | invalid: n | invalid: n | invalid: n | invalid: n |
| 2 | invalid: n | invalid: n | invalid: n | invalid: n | invalid: n | invalid: n | invalid: n | invalid: n |
| 3 | invalid: n | invalid: n | invalid: n | invalid: n | invalid: n | invalid: n | invalid: n | invalid: n |
| 4 | invalid: n | invalid: n | invalid: n | invalid: n | invalid: n | 48 imp | invalid: n | invalid: n |
| 5 | invalid: n | invalid: n | invalid: n | invalid: n | invalid: n | invalid: n | invalid: n | invalid: n |

格子里：训练变异体抓到的个数（✗ = 有误报）与该轮状态（imp 改进、kep 保持、see 起点、inv 无效）。

## 局限

- 8 条线，样本很小；留出变异体只有几十个，现有 oracle 抓不到的更少，只能看趋势。
- 留出变异体来自不同的函数，但模型改写时仍可能学到变异体的共性（比较符、常量改动等），这是否算「泛化」要谨慎。
- 反馈里展示的是训练变异体的改动和例子，等于给了模型具体 bug；和 2.1「给触发查询」的信息量不同，不可直接比较。
- 起点候选来自 deepseek-flash，迭代用 n1n 网关的 deepseek-v4.1-flash，两者不是同一个模型。
- 查询池没有聚合、窗口函数和复合查询；编译为 -O0。
