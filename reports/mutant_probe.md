# 变异体探针

重算：`mingw32-make mutant-probe`（容器内约几分钟，不调用模型）。本文件由 `phase2/mutant_probe.py report` 生成。

基线：SQLite `693d3460f96a`（合并源码，-O0）。目标库 95 个（取自开发集 bug 的建库语句），查询共 5710 条（原查询、同 FROM 变体、随机查询）。
「可观察」= 至少一条查询在基线和变异体上都不报错且结果多重集不同。

## 产出率

| 函数 | 变异体 | 编译失败 | 无代码变化 | 崩溃或挂起 | 只改变报错 | 没有查询看得出差异 | 可观察（结果不同） |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `disableUnusedSubqueryResultColumns` | 32 | 0 | 0 | 2 | 0 | 27 | 3 |
| `generateSortTail` | 60 | 0 | 13 | 3 | 1 | 28 | 15 |
| `sqlite3ExprCodeTarget` | 60 | 0 | 6 | 7 | 0 | 33 | 14 |
| `whereLoopAddAll` | 34 | 0 | 0 | 3 | 4 | 23 | 4 |
| 合计 | 186 | 0 | 19 | 15 | 5 | 111 | 36 |

- 能编译且代码确实变了的 167 个；其中可观察 36 个（22%），占全部变异体的 19%。
- 可观察变异体里，行为签名（在哪些库的哪些查询上不同）互不相同的有 30 种。

## 按变异类型

| 类型 | 变异体 | 不同的改动位置 | 可编译且有变化 | 可观察 | 其中现有 oracle 抓不到 |
| --- | --- | --- | --- | --- | --- |
| 0->1 | 36 | 36 | 34 | 4 | 1 |
| 1->0 | 23 | 23 | 18 | 4 | 1 |
| and->or | 9 | 9 | 9 | 3 | 2 |
| const+1 | 8 | 8 | 5 | 1 | 1 |
| eq->ne | 20 | 20 | 19 | 8 | 4 |
| ge->gt | 5 | 5 | 5 | 1 | 0 |
| gt->ge | 6 | 6 | 6 | 0 | 0 |
| lt->le | 18 | 18 | 14 | 2 | 0 |
| ne->eq | 12 | 12 | 12 | 5 | 2 |
| negate-if | 36 | 36 | 34 | 5 | 0 |
| or->and | 13 | 13 | 11 | 3 | 0 |

## 可观察变异体的暴露程度

| 变异体 | 位置 | 改动 | 暴露它的库数 | 不同的查询条数 | 现有 oracle 抓到 |
| --- | --- | --- | --- | --- | --- |
| `whereLoopAddAll#008` | 第 178946 行 | `\|\|` → `&&` | 67 | 135 | DistinctUnion, EET, NoREC, TLP |
| `whereLoopAddAll#007` | 第 178945 行 | `( bFirstPastRJ \|\| (pItem->fg.jointype & ` → `(!( bFirstPastRJ \|\| (pItem->fg.jointype ` | 66 | 130 | DistinctUnion, EET, NoREC, TLP |
| `whereLoopAddAll#009` | 第 178946 行 | `!=` → `==` | 66 | 130 | DistinctUnion, EET, NoREC, TLP |
| `disableUnusedSubqueryResultColumns#026` | 第 158607 行 | `( (m & colUsed)!=0 )` → `(!( (m & colUsed)!=0 ))` | 34 | 79 | DistinctUnion, EET, NoREC, SubqueryBarrier, TLP |
| `disableUnusedSubqueryResultColumns#027` | 第 158607 行 | `!=` → `==` | 34 | 79 | DistinctUnion, EET, NoREC, SubqueryBarrier, TLP |
| `disableUnusedSubqueryResultColumns#028` | 第 158607 行 | `0` → `1` | 29 | 71 | DistinctUnion, EET, NoREC, SubqueryBarrier, TLP |
| `generateSortTail#028` | 第 154761 行 | `0` → `1` | 18 | 26 | DistinctUnion, NoREC, SubqueryBarrier |
| `generateSortTail#034` | 第 154771 行 | `1` → `0` | 18 | 26 | DistinctUnion, SubqueryBarrier |
| `generateSortTail#012` | 第 154733 行 | `( eDest==SRT_Output \|\| eDest==SRT_Corout` → `(!( eDest==SRT_Output \|\| eDest==SRT_Coro` | 11 | 54 | DistinctUnion, EET, NoREC, SubqueryBarrier, TLP |
| `generateSortTail#035` | 第 154771 行 | `<` → `<=` | 11 | 13 | DistinctUnion, EET, NoREC, SubqueryBarrier, TLP |
| `generateSortTail#036` | 第 154775 行 | `( aOutEx[i].u.x.iOrderByCol==0 )` → `(!( aOutEx[i].u.x.iOrderByCol==0 ))` | 11 | 14 | DistinctUnion, NoREC, SubqueryBarrier |
| `generateSortTail#037` | 第 154775 行 | `==` → `!=` | 11 | 14 | DistinctUnion, NoREC, SubqueryBarrier |
| `generateSortTail#014` | 第 154733 行 | `\|\|` → `&&` | 10 | 24 | DistinctUnion, EET, NoREC, SubqueryBarrier, TLP |
| `generateSortTail#016` | 第 154733 行 | `\|\|` → `&&` | 9 | 49 | DistinctUnion, EET, NoREC, SubqueryBarrier, TLP |
| `generateSortTail#046` | 第 154808 行 | `>=` → `>` | 9 | 51 | DistinctUnion, EET, NoREC, SubqueryBarrier, TLP |
| `generateSortTail#047` | 第 154808 行 | `0` → `1` | 9 | 51 | DistinctUnion, EET, NoREC, SubqueryBarrier, TLP |
| `generateSortTail#015` | 第 154733 行 | `==` → `!=` | 8 | 19 | DistinctUnion, EET, NoREC, SubqueryBarrier, TLP |
| `sqlite3ExprCodeTarget#022` | 第 120875 行 | `0` → `1` | 7 | 49 | 无 |
| `sqlite3ExprCodeTarget#025` | 第 120876 行 | `&&` → `\|\|` | 6 | 48 | 无 |
| `generateSortTail#049` | 第 154817 行 | `1` → `0` | 5 | 16 | DistinctUnion, SubqueryBarrier, TLP |
| `sqlite3ExprCodeTarget#024` | 第 120876 行 | `!=` → `==` | 4 | 39 | 无 |
| `generateSortTail#057` | 第 154863 行 | `==` → `!=` | 4 | 6 | DistinctUnion, NoREC, SubqueryBarrier |
| `sqlite3ExprCodeTarget#001` | 第 120460 行 | `&&` → `\|\|` | 3 | 18 | CountWrap, DistinctUnion, EET, NoREC, SubqueryBarrier, TLP |
| `sqlite3ExprCodeTarget#016` | 第 120804 行 | `==` → `!=` | 3 | 22 | 无 |
| `sqlite3ExprCodeTarget#039` | 第 120979 行 | `&&` → `\|\|` | 3 | 72 | 无 |
| `sqlite3ExprCodeTarget#040` | 第 120979 行 | `!=` → `==` | 3 | 72 | 无 |
| `generateSortTail#013` | 第 154733 行 | `==` → `!=` | 3 | 5 | DistinctUnion, TLP |
| `sqlite3ExprCodeTarget#009` | 第 120555 行 | `<` → `<=` | 2 | 5 | EET, NoREC, TLP |
| `sqlite3ExprCodeTarget#010` | 第 120576 行 | `( pCol->affinity==SQLITE_AFF_REAL )` → `(!( pCol->affinity==SQLITE_AFF_REAL ))` | 2 | 4 | EET, TLP |
| `sqlite3ExprCodeTarget#012` | 第 120648 行 | `2` → `3` | 1 | 21 | 无 |
| `sqlite3ExprCodeTarget#015` | 第 120768 行 | `==` → `!=` | 1 | 5 | 无 |
| `sqlite3ExprCodeTarget#017` | 第 120827 行 | `==` → `!=` | 1 | 19 | 无 |
| `sqlite3ExprCodeTarget#043` | 第 121007 行 | `1` → `0` | 1 | 1 | EET, TLP |
| `sqlite3ExprCodeTarget#054` | 第 121233 行 | `1` → `0` | 1 | 4 | 无 |
| `generateSortTail#017` | 第 154733 行 | `==` → `!=` | 1 | 30 | 无 |
| `whereLoopAddAll#013` | 第 178968 行 | `!=` → `==` | 1 | 6 | NoREC, TLP |

现有 oracle（TLP、NoREC、EET、SubqueryBarrier、DistinctUnion、CountWrap）在同一批查询上**抓不到**的可观察变异体：11/36。

## 局限

- 机械变异：在 C 源码上做替换（比较符、逻辑运算、整数常量、`if` 取反），不是真实 bug 的分布。模型变异见 `mutant_llm.py`。
- 「没有查询看得出差异」既包含等价变异体，也包含现有简单查询池触及不到的路径（没有聚合、分组、窗口函数、复合查询）。
- 查询建在开发集 bug 的数据库上，不是随机生成的库。
- 编译用 -O0，和发布构建的优化级别不同；基线用同样的选项，所以比较是自洽的。
- 每个函数最多抽样 60 个位置，按变异类型分层，种子固定。
