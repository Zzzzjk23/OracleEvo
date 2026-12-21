# 变异体探针

重算：`mingw32-make mutant-probe`（容器内约几分钟，不调用模型）。本文件由 `phase2/mutant_probe.py report` 生成。

基线：SQLite `693d3460f96a`（合并源码，-O0）。目标库 95 个（取自开发集 bug 的建库语句），查询共 5710 条（原查询、同 FROM 变体、随机查询）。
「可观察」= 至少一条查询在基线和变异体上都不报错且结果多重集不同。

## 产出率

| 函数 | 变异体 | 编译失败 | 无代码变化 | 崩溃或挂起 | 只改变报错 | 没有查询看得出差异 | 可观察（结果不同） |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `allocateIndexInfo` | 50 | 0 | 5 | 6 | 1 | 33 | 5 |
| `computeNumericType` | 19 | 0 | 0 | 0 | 0 | 2 | 17 |
| `constructAutomaticIndex` | 50 | 0 | 2 | 5 | 2 | 30 | 11 |
| `convertToWithoutRowidTable` | 50 | 0 | 0 | 8 | 3 | 20 | 19 |
| `exprAnalyze` | 50 | 0 | 1 | 19 | 0 | 27 | 3 |
| `exprCommute` | 10 | 0 | 0 | 1 | 0 | 4 | 5 |
| `exprImpliesNotNull` | 29 | 0 | 0 | 0 | 0 | 23 | 6 |
| `findConstInWhere` | 11 | 0 | 0 | 2 | 0 | 5 | 4 |
| `flattenSubquery` | 50 | 0 | 0 | 12 | 0 | 32 | 6 |
| `generateSortTail` | 22 | 0 | 6 | 3 | 0 | 8 | 5 |
| `impliesNotNullRow` | 14 | 0 | 0 | 2 | 0 | 8 | 4 |
| `isDistinctRedundant` | 36 | 0 | 0 | 0 | 0 | 36 | 0 |
| `isLikeOrGlob` | 50 | 0 | 0 | 5 | 0 | 36 | 9 |
| `optimizeAggregateUseOfIndexedExpr` | 9 | 0 | 3 | 0 | 0 | 2 | 4 |
| `pushDownWhereTerms` | 50 | 0 | 21 | 7 | 1 | 19 | 2 |
| `resolveExprStep` | 50 | 0 | 5 | 7 | 0 | 25 | 13 |
| `roundFunc` | 33 | 0 | 0 | 0 | 0 | 33 | 0 |
| `sqlite3AtoF` | 50 | 0 | 1 | 0 | 0 | 20 | 29 |
| `sqlite3ConstructBloomFilter` | 28 | 0 | 0 | 4 | 0 | 22 | 2 |
| `sqlite3DeleteFrom` | 50 | 0 | 4 | 7 | 0 | 29 | 10 |
| `sqlite3ExprAffinity` | 34 | 0 | 6 | 18 | 0 | 5 | 5 |
| `sqlite3ExprAnd` | 12 | 0 | 0 | 3 | 0 | 4 | 5 |
| `sqlite3ExprCodeIN` | 50 | 0 | 13 | 2 | 0 | 26 | 9 |
| `sqlite3ExprCodeTarget` | 50 | 0 | 3 | 6 | 0 | 23 | 18 |
| `sqlite3ExprCollSeq` | 45 | 0 | 0 | 11 | 0 | 20 | 14 |
| `sqlite3ExprImpliesExpr` | 17 | 0 | 0 | 3 | 0 | 12 | 2 |
| `sqlite3ExprImpliesNonNullRow` | 14 | 0 | 0 | 4 | 0 | 4 | 6 |
| `sqlite3ExprSkipCollate` | 1 | 0 | 0 | 1 | 0 | 0 | 0 |
| `sqlite3ExprSkipCollateAndLikely` | 5 | 0 | 0 | 3 | 0 | 2 | 0 |
| `sqlite3GenerateConstraintChecks` | 50 | 0 | 6 | 2 | 0 | 34 | 8 |
| `sqlite3GenerateIndexKey` | 26 | 0 | 0 | 5 | 0 | 16 | 5 |
| `sqlite3IndexAffinityStr` | 1 | 0 | 0 | 1 | 0 | 0 | 0 |
| `sqlite3Select` | 50 | 0 | 7 | 7 | 0 | 31 | 5 |
| `sqlite3TreeViewExpr` | 50 | 0 | 50 | 0 | 0 | 0 | 0 |
| `sqlite3WhereCodeOneLoopStart` | 50 | 0 | 4 | 11 | 0 | 30 | 5 |
| `sqlite3WhereEnd` | 50 | 0 | 9 | 13 | 2 | 22 | 4 |
| `substExpr` | 50 | 0 | 2 | 12 | 3 | 14 | 19 |
| `whereLoopAddBtreeIndex` | 50 | 0 | 10 | 5 | 0 | 32 | 3 |
| `wherePathSatisfiesOrderBy` | 50 | 0 | 3 | 10 | 0 | 37 | 0 |
| `whereUsablePartialIndex` | 22 | 0 | 0 | 2 | 0 | 9 | 11 |
| 合计 | 1388 | 0 | 161 | 207 | 12 | 735 | 273 |

- 能编译且代码确实变了的 1227 个；其中可观察 273 个（22%），占全部变异体的 20%。
- 可观察变异体里，行为签名（在哪些库的哪些查询上不同）互不相同的有 169 种。

## 按变异类型

| 类型 | 变异体 | 不同的改动位置 | 可编译且有变化 | 可观察 | 其中现有 oracle 抓不到 |
| --- | --- | --- | --- | --- | --- |
| 0->1 | 237 | 237 | 212 | 37 | 17 |
| 1->0 | 147 | 147 | 139 | 25 | 10 |
| and->or | 142 | 142 | 126 | 35 | 15 |
| const+1 | 63 | 63 | 54 | 7 | 4 |
| eq->ne | 188 | 188 | 162 | 50 | 29 |
| ge->gt | 37 | 37 | 37 | 3 | 1 |
| gt->ge | 44 | 44 | 39 | 0 | 0 |
| le->lt | 10 | 10 | 9 | 2 | 2 |
| lt->le | 100 | 100 | 91 | 6 | 2 |
| ne->eq | 104 | 104 | 89 | 24 | 9 |
| negate-if | 233 | 233 | 214 | 71 | 31 |
| or->and | 83 | 83 | 55 | 13 | 5 |

## 可观察变异体的暴露程度

| 变异体 | 位置 | 改动 | 暴露它的库数 | 不同的查询条数 | 现有 oracle 抓到 |
| --- | --- | --- | --- | --- | --- |
| `sqlite3ExprImpliesNonNullRow#011` | 第 122550 行 | `0` → `1` | 90 | 464 | NoREC, TLP |
| `sqlite3ExprAnd#003` | 第 116267 行 | `( pRight==0 )` → `(!( pRight==0 ))` | 88 | 633 | NoREC, TLP |
| `sqlite3ExprAnd#004` | 第 116267 行 | `==` → `!=` | 88 | 633 | NoREC, TLP |
| `substExpr#034` | 第 156997 行 | `==` → `!=` | 77 | 161 | EET, NoREC, SubqueryBarrier, TLP |
| `substExpr#035` | 第 156997 行 | `&&` → `\|\|` | 77 | 161 | EET, NoREC, SubqueryBarrier, TLP |
| `sqlite3ExprCodeIN#001` | 第 119475 行 | `( sqlite3ExprCheckIN(pParse, pExpr) )` → `(!( sqlite3ExprCheckIN(pParse, pExpr) ))` | 65 | 137 | EET, NoREC, TLP |
| `sqlite3ExprCodeIN#002` | 第 119479 行 | `( pParse->db->mallocFailed )` → `(!( pParse->db->mallocFailed ))` | 65 | 137 | EET, NoREC, TLP |
| `sqlite3ExprCodeIN#012` | 第 119550 行 | `<` → `<=` | 65 | 132 | EET, NoREC, TLP |
| `sqlite3ExprCodeIN#014` | 第 119550 行 | `!=` → `==` | 65 | 133 | EET, NoREC, TLP |
| `sqlite3WhereEnd#022` | 第 181688 行 | `( pLevel->addrLikeRep )` → `(!( pLevel->addrLikeRep ))` | 64 | 157 | DistinctUnion, EET, SubqueryBarrier, TLP |
| `sqlite3AtoF#001` | 第 38975 行 | `( (v = (unsigned)z[0] - '0')<10 )` → `(!( (v = (unsigned)z[0] - '0')<10 ))` | 63 | 264 | EET, NoREC, SubqueryBarrier, TLP |
| `sqlite3ExprImpliesNonNullRow#007` | 第 122543 行 | `( sqlite3ExprImpliesNonNullRow(p->pLeft,` → `(!( sqlite3ExprImpliesNonNullRow(p->pLef` | 62 | 160 | EET, NoREC, TLP |
| `impliesNotNullRow#000` | 第 122407 行 | `( ExprHasProperty(pExpr, EP_OuterON) )` → `(!( ExprHasProperty(pExpr, EP_OuterON) )` | 60 | 115 | 无 |
| `sqlite3ExprCodeIN#015` | 第 119551 行 | `!=` → `==` | 57 | 116 | EET, NoREC, TLP |
| `sqlite3ExprCodeIN#024` | 第 119560 行 | `!=` → `==` | 57 | 115 | EET, NoREC, TLP |
| `exprCommute#006` | 第 171841 行 | `( pExpr->op>=TK_GT )` → `(!( pExpr->op>=TK_GT ))` | 55 | 198 | DistinctUnion, EET, NoREC, TLP |
| `sqlite3ExprCodeTarget#021` | 第 120815 行 | `1` → `0` | 44 | 71 | EET, TLP |
| `impliesNotNullRow#003` | 第 122436 行 | `( pWalker->u.iCur==pExpr->iTable )` → `(!( pWalker->u.iCur==pExpr->iTable ))` | 44 | 80 | EET, NoREC, TLP |
| `impliesNotNullRow#004` | 第 122436 行 | `==` → `!=` | 44 | 80 | EET, NoREC, TLP |
| `constructAutomaticIndex#045` | 第 175099 行 | `( pLevel->regFilter )` → `(!( pLevel->regFilter ))` | 43 | 132 | DistinctUnion, EET, NoREC, TLP |
| `sqlite3WhereEnd#013` | 第 181655 行 | `!=` → `==` | 40 | 686 | EET, NoREC, TLP |
| `sqlite3AtoF#018` | 第 38996 行 | `( sqlite3Isspace(z[0]) )` → `(!( sqlite3Isspace(z[0]) ))` | 39 | 118 | CountWrap, DistinctUnion, EET, NoREC, SubqueryBarrier, TLP |
| `sqlite3ExprCodeTarget#033` | 第 120903 行 | `1` → `0` | 38 | 226 | DistinctUnion, EET, NoREC, TLP |
| `sqlite3AtoF#043` | 第 39063 行 | `==` → `!=` | 36 | 112 | 无 |
| `sqlite3AtoF#027` | 第 39021 行 | `( mState==0 )` → `(!( mState==0 ))` | 33 | 120 | 无 |
| `sqlite3AtoF#028` | 第 39021 行 | `0` → `1` | 33 | 120 | 无 |
| `constructAutomaticIndex#034` | 第 175018 行 | `( (idxCols & cMask)==0 )` → `(!( (idxCols & cMask)==0 ))` | 33 | 106 | DistinctUnion, EET, NoREC, TLP |
| `constructAutomaticIndex#035` | 第 175018 行 | `==` → `!=` | 33 | 106 | DistinctUnion, EET, NoREC, TLP |
| `sqlite3AtoF#029` | 第 39022 行 | `==` → `!=` | 32 | 155 | 无 |
| `substExpr#033` | 第 156997 行 | `( pExpr->op==TK_IF_NULL_ROW && pExpr->iT` → `(!( pExpr->op==TK_IF_NULL_ROW && pExpr->` | 31 | 73 | CountWrap, DistinctUnion, EET, SubqueryBarrier, TLP |
| `computeNumericType#005` | 第 98533 行 | `( (rc&2)==0 && sqlite3Atoi64(pMem->z, &i` → `(!( (rc&2)==0 && sqlite3Atoi64(pMem->z, ` | 31 | 72 | DistinctUnion, EET, SubqueryBarrier, TLP |
| `computeNumericType#007` | 第 98533 行 | `==` → `!=` | 31 | 72 | 无 |
| `computeNumericType#009` | 第 98533 行 | `&&` → `\|\|` | 31 | 72 | DistinctUnion, EET, SubqueryBarrier, TLP |
| `computeNumericType#002` | 第 98532 行 | `( rc<=0 )` → `(!( rc<=0 ))` | 30 | 66 | 无 |
| `computeNumericType#008` | 第 98533 行 | `0` → `1` | 30 | 66 | 无 |
| `computeNumericType#003` | 第 98532 行 | `<=` → `<` | 28 | 64 | 无 |
| `constructAutomaticIndex#030` | 第 175008 行 | `0` → `1` | 28 | 97 | DistinctUnion, EET, NoREC, TLP |
| `sqlite3ExprCodeTarget#017` | 第 120698 行 | `2` → `3` | 22 | 22 | EET, TLP |
| `sqlite3AtoF#003` | 第 38977 行 | `1` → `0` | 22 | 57 | 无 |
| `sqlite3ExprCodeIN#013` | 第 119550 行 | `\|\|` → `&&` | 22 | 31 | EET, NoREC, TLP |
（只列暴露最广的 40 个，共 273 个）

现有 oracle（TLP、NoREC、EET、SubqueryBarrier、DistinctUnion、CountWrap）在同一批查询上**抓不到**的可观察变异体：125/273。

## 局限

- 机械变异：在 C 源码上做替换（比较符、逻辑运算、整数常量、`if` 取反），不是真实 bug 的分布。模型变异见 `mutant_llm.py`。
- 「没有查询看得出差异」既包含等价变异体，也包含现有简单查询池触及不到的路径（没有聚合、分组、窗口函数、复合查询）。
- 查询建在开发集 bug 的数据库上，不是随机生成的库。
- 编译用 -O0，和发布构建的优化级别不同；基线用同样的选项，所以比较是自洽的。
- 每个函数最多抽样 60 个位置，按变异类型分层，种子固定。
