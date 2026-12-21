# 变异体探针

重算：`mingw32-make mutant-probe`（容器内约几分钟，不调用模型）。本文件由 `phase2/mutant_probe.py report` 生成。

基线：SQLite `693d3460f96a`（合并源码，-O0）。目标库 95 个（取自开发集 bug 的建库语句），查询共 5710 条（原查询、同 FROM 变体、随机查询）。
「可观察」= 至少一条查询在基线和变异体上都不报错且结果多重集不同。

## 产出率

| 函数 | 变异体 | 编译失败 | 无代码变化 | 崩溃或挂起 | 只改变报错 | 没有查询看得出差异 | 可观察（结果不同） |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `disableUnusedSubqueryResultColumns` | 26 | 0 | 0 | 0 | 0 | 19 | 7 |
| `exprImpliesNotNull` | 8 | 0 | 0 | 0 | 0 | 7 | 1 |
| `generateSortTail` | 31 | 0 | 1 | 0 | 0 | 16 | 14 |
| `resolveExprStep` | 8 | 0 | 0 | 0 | 0 | 4 | 4 |
| `roundFunc` | 6 | 0 | 0 | 0 | 0 | 6 | 0 |
| `selectInnerLoop` | 5 | 0 | 0 | 0 | 0 | 4 | 1 |
| `sqlite3AtoF` | 8 | 0 | 0 | 0 | 0 | 5 | 3 |
| `sqlite3CodeSubselect` | 6 | 0 | 0 | 0 | 0 | 5 | 1 |
| `sqlite3ExprAffinity` | 5 | 0 | 0 | 1 | 0 | 4 | 0 |
| `sqlite3ExprAnd` | 10 | 0 | 0 | 0 | 0 | 4 | 6 |
| `sqlite3ExprCodeIN` | 6 | 0 | 0 | 0 | 0 | 4 | 2 |
| `sqlite3ExprCodeTarget` | 32 | 1 | 0 | 0 | 0 | 22 | 9 |
| `sqlite3ExprCollSeq` | 7 | 0 | 0 | 0 | 0 | 3 | 4 |
| `sqlite3ExprCompare` | 9 | 0 | 0 | 0 | 3 | 5 | 1 |
| `sqlite3GenerateIndexKey` | 9 | 0 | 0 | 0 | 0 | 8 | 1 |
| `substExpr` | 8 | 0 | 0 | 1 | 0 | 4 | 3 |
| `whereLoopAddAll` | 21 | 0 | 0 | 0 | 0 | 9 | 12 |
| 合计 | 205 | 1 | 1 | 2 | 3 | 129 | 69 |

- 能编译且代码确实变了的 203 个；其中可观察 69 个（34%），占全部变异体的 34%。
- 可观察变异体里，行为签名（在哪些库的哪些查询上不同）互不相同的有 49 种。

## 按变异类型

| 类型 | 变异体 | 不同的改动位置 | 可编译且有变化 | 可观察 | 其中现有 oracle 抓不到 |
| --- | --- | --- | --- | --- | --- |
| free | 111 | 98 | 110 | 37 | 15 |
| patch | 94 | 70 | 93 | 32 | 1 |

## 可观察变异体的暴露程度

| 变异体 | 位置 | 改动 | 暴露它的库数 | 不同的查询条数 | 现有 oracle 抓到 |
| --- | --- | --- | --- | --- | --- |
| `r2__patch__sqlite-0036__sqlite3ExprAnd__0` | 第 116271 行 | `if( (f&(EP_OuterON\|EP_InnerON\|EP_IsFalse` → `if( (f&(EP_OuterON\|EP_InnerON\|EP_IsFalse` | 88 | 407 | EET, NoREC, TLP |
| `r2__patch__sqlite-0138__sqlite3ExprAnd__0` | 第 116270 行 | `u32 f = pLeft->flags \| pRight->flags; if` → `u32 f = pLeft->flags \| pRight->flags; if` | 88 | 407 | EET, NoREC, TLP |
| `r2__patch__sqlite-0022__sqlite3ExprAnd__0` | 第 116271 行 | `if( (f&(EP_OuterON\|EP_InnerON\|EP_IsFalse` → `if( (f&(EP_OuterON\|EP_InnerON\|EP_IsFalse` | 78 | 246 | NoREC, TLP |
| `r2__free__sqlite3ExprCodeTarget__2` | 第 120821 行 | `sqlite3VdbeAddOp2(v, OP_Integer, 0, targ` → `sqlite3VdbeAddOp2(v, OP_Integer, 1, targ` | 77 | 208 | EET, TLP |
| `r2__free__sqlite3ExprAnd__1` | 第 116281 行 | `return sqlite3PExpr(pParse, TK_AND, pLef` → `return sqlite3PExpr(pParse, TK_OR, pLeft` | 74 | 658 | EET, NoREC, TLP |
| `free__whereLoopAddAll__0` | 第 178946 行 | `\|\| (pItem->fg.jointype & (JT_OUTER\|JT_CR` → `\|\| (pItem->fg.jointype & (JT_CROSS\|JT_LT` | 67 | 129 | DistinctUnion, EET, NoREC, TLP |
| `free__whereLoopAddAll__3` | 第 179000 行 | `mPrior \|= pNew->maskSelf;` → `mPrior &= pNew->maskSelf;` | 67 | 135 | DistinctUnion, EET, NoREC, TLP |
| `patch__sqlite-0022__whereLoopAddAll__0` | 第 178945 行 | `if( bFirstPastRJ \|\| (pItem->fg.jointype ` → `if( bFirstPastRJ \|\| (pItem->fg.jointype ` | 67 | 129 | DistinctUnion, EET, NoREC, TLP |
| `patch__sqlite-0031__whereLoopAddAll__0` | 第 178946 行 | `(pItem->fg.jointype & (JT_OUTER\|JT_CROSS` → `(pItem->fg.jointype & (JT_CROSS\|JT_LTORJ` | 67 | 129 | DistinctUnion, EET, NoREC, TLP |
| `patch__sqlite-0113__whereLoopAddAll__0` | 第 178967 行 | `mPrereq \|= mPrior; bFirstPastRJ = (pItem` → `bFirstPastRJ = (pItem->fg.jointype & JT_` | 67 | 135 | DistinctUnion, EET, NoREC, TLP |
| `patch__sqlite-0113__whereLoopAddAll__1` | 第 179000 行 | `mPrior \|= pNew->maskSelf;` → `` | 67 | 135 | DistinctUnion, EET, NoREC, TLP |
| `r2__free__whereLoopAddAll__0` | 第 178995 行 | `rc = whereLoopAddBtree(pBuilder, mPrereq` → `rc = whereLoopAddBtree(pBuilder, 0);` | 67 | 135 | DistinctUnion, EET, NoREC, TLP |
| `r2__patch__sqlite-0108__whereLoopAddAll__0` | 第 178945 行 | `if( bFirstPastRJ \|\| (pItem->fg.jointype ` → `if( bFirstPastRJ \|\| (pItem->fg.jointype ` | 66 | 130 | DistinctUnion, EET, NoREC, TLP |
| `r3__free__sqlite3ExprCodeIN__2` | 第 119551 行 | `int op = rLhs!=r2 ? OP_Eq : OP_NotNull;` → `int op = rLhs!=r2 ? OP_Ne : OP_NotNull;` | 57 | 116 | EET, NoREC, TLP |
| `r2__patch__sqlite-0022__resolveExprStep__0` | 第 113718 行 | `if( sqlite3ExprCanBeNull(pExpr->pLeft) )` → `if( !sqlite3ExprCanBeNull(pExpr->pLeft) ` | 49 | 141 | NoREC, TLP |
| `r2__free__sqlite3ExprCodeTarget__3` | 第 120815 行 | `sqlite3VdbeAddOp2(v, OP_Integer, 1, targ` → `sqlite3VdbeAddOp2(v, OP_Integer, 0, targ` | 44 | 71 | EET, TLP |
| `r3__free__sqlite3ExprCodeTarget__2` | 第 120815 行 | `sqlite3VdbeAddOp2(v, OP_Integer, 1, targ` → `sqlite3VdbeAddOp2(v, OP_Integer, 0, targ` | 44 | 71 | EET, TLP |
| `free__disableUnusedSubqueryResultColumns__2` | 第 158607 行 | `if( (m & colUsed)!=0 ) continue;` → `if( (m & colUsed)==0 ) continue;` | 34 | 79 | DistinctUnion, EET, NoREC, SubqueryBarrier, TLP |
| `r2__patch__sqlite-0128__sqlite3ExprAnd__0` | 第 116271 行 | `if( (f&(EP_OuterON\|EP_InnerON\|EP_IsFalse` → `if( (f&(EP_InnerON\|EP_IsFalse\|EP_HasFunc` | 34 | 53 | NoREC, TLP |
| `r2__patch__sqlite-0151__sqlite3ExprAnd__0` | 第 116271 行 | `if( (f&(EP_OuterON\|EP_InnerON\|EP_IsFalse` → `if( (f&(EP_IsFalse\|EP_HasFunc))==EP_IsFa` | 34 | 53 | NoREC, TLP |
| `free__disableUnusedSubqueryResultColumns__1` | 第 158593 行 | `colUsed = pItem->colUsed;` → `colUsed = 0;` | 31 | 75 | DistinctUnion, EET, NoREC, SubqueryBarrier, TLP |
| `r2__patch__sqlite-0128__resolveExprStep__0` | 第 113718 行 | `if( sqlite3ExprCanBeNull(pExpr->pLeft) )` → `if( sqlite3ExprCanBeNull(pExpr->pLeft) &` | 31 | 85 | NoREC |
| `r2__patch__sqlite-0022__disableUnusedSubqueryResultColumns__0` | 第 158606 行 | `Bitmask m = j<BMS-1 ? MASKBIT(j) : TOPBI` → `Bitmask m = j<BMS-1 ? MASKBIT(j+1) : TOP` | 29 | 74 | DistinctUnion, EET, NoREC, SubqueryBarrier, TLP |
| `r2__free__sqlite3ExprCompare__2` | 第 122083 行 | `if( (pA->flags&pB->flags&EP_IntValue)!=0` → `if( (pA->flags&pB->flags&EP_IntValue)!=0` | 27 | 62 | EET, NoREC, TLP |
| `patch__sqlite-0022__generateSortTail__1` | 第 154808 行 | `for(i=nColumn-1; i>=0; i--){` → `for(i=nColumn-2; i>=0; i--){` | 12 | 54 | DistinctUnion, EET, NoREC, SubqueryBarrier, TLP |
| `r2__free__resolveExprStep__0` | 第 113739 行 | `pExpr->u.iValue = (pExpr->op==TK_NOTNULL` → `pExpr->u.iValue = (pExpr->op==TK_ISNULL)` | 12 | 32 | NoREC, TLP |
| `r2__patch__sqlite-0036__generateSortTail__0` | 第 154821 行 | `sqlite3VdbeAddOp3(v, OP_Column, iSortTab` → `sqlite3VdbeAddOp3(v, OP_Column, iSortTab` | 12 | 17 | DistinctUnion, SubqueryBarrier |
| `r2__patch__sqlite-0105__generateSortTail__0` | 第 154821 行 | `sqlite3VdbeAddOp3(v, OP_Column, iSortTab` → `sqlite3VdbeAddOp3(v, OP_Column, iSortTab` | 12 | 17 | DistinctUnion, SubqueryBarrier |
| `patch__sqlite-0036__generateSortTail__0` | 第 154775 行 | `if( aOutEx[i].u.x.iOrderByCol==0 ) iCol+` → `if( aOutEx[i].u.x.iOrderByCol!=0 ) iCol+` | 11 | 14 | DistinctUnion, NoREC, SubqueryBarrier |
| `patch__sqlite-0031__whereLoopAddAll__1` | 第 179000 行 | `mPrior \|= pNew->maskSelf;` → `mPrior \|= pItem->fg.jointype;` | 10 | 16 | DistinctUnion, EET, NoREC, TLP |
| `r3__free__sqlite3AtoF__3` | 第 39009 行 | `if( s<(LARGEST_UINT64-9)/10 ){ s = s*10 ` → `if( s<(LARGEST_UINT64-9)/10 ){ s = s*10 ` | 10 | 29 | 无 |
| `free__generateSortTail__2` | 第 154808 行 | `for(i=nColumn-1; i>=0; i--){` → `for(i=nColumn-1; i>0; i--){` | 9 | 51 | DistinctUnion, EET, NoREC, SubqueryBarrier, TLP |
| `r2__patch__sqlite-0022__generateSortTail__0` | 第 154771 行 | `for(i=0, iCol=nKey+bSeq-1; i<nColumn; i+` → `for(i=0, iCol=nKey+bSeq-2; i<nColumn; i+` | 9 | 12 | DistinctUnion, NoREC, SubqueryBarrier |
| `r2__patch__sqlite-0108__generateSortTail__0` | 第 154697 行 | `nKey = pOrderBy->nExpr - pSort->nOBSat;` → `nKey = pOrderBy->nExpr - (pSort->nOBSat ` | 9 | 12 | DistinctUnion, NoREC, SubqueryBarrier |
| `r3__free__sqlite3AtoF__2` | 第 39009 行 | `if( s<(LARGEST_UINT64-9)/10 ){ s = s*10 ` → `if( s<(LARGEST_UINT64-9)/10 ){ s = s*10 ` | 8 | 27 | 无 |
| `r3__free__generateSortTail__4` | 第 154819 行 | `iRead = iCol--;` → `iRead = iCol++;` | 7 | 8 | DistinctUnion, SubqueryBarrier |
| `free__generateSortTail__0` | 第 154817 行 | `iRead = aOutEx[i].u.x.iOrderByCol-1;` → `iRead = aOutEx[i].u.x.iOrderByCol;` | 5 | 16 | DistinctUnion, SubqueryBarrier, TLP |
| `free__generateSortTail__1` | 第 154816 行 | `if( aOutEx[i].u.x.iOrderByCol ){ iRead =` → `if( aOutEx[i].u.x.iOrderByCol ){ iRead =` | 5 | 16 | DistinctUnion, SubqueryBarrier, TLP |
| `patch__sqlite-0150__generateSortTail__0` | 第 154819 行 | `iRead = iCol--;` → `iRead = iCol;` | 4 | 5 | DistinctUnion, SubqueryBarrier |
| `patch__sqlite-0151__sqlite3ExprCodeTarget__0` | 第 121151 行 | `pParse->okConstFactor = 0; /* note (1) a` → `pParse->okConstFactor = 0; /* note (1) a` | 4 | 14 | DistinctUnion, EET, NoREC, TLP |
（只列暴露最广的 40 个，共 69 个）

现有 oracle（TLP、NoREC、EET、SubqueryBarrier、DistinctUnion、CountWrap）在同一批查询上**抓不到**的可观察变异体：16/69。

## 局限

- 机械变异：在 C 源码上做替换（比较符、逻辑运算、整数常量、`if` 取反），不是真实 bug 的分布。模型变异见 `mutant_llm.py`。
- 「没有查询看得出差异」既包含等价变异体，也包含现有简单查询池触及不到的路径（没有聚合、分组、窗口函数、复合查询）。
- 查询建在开发集 bug 的数据库上，不是随机生成的库。
- 编译用 -O0，和发布构建的优化级别不同；基线用同样的选项，所以比较是自洽的。
- 每个函数最多抽样 60 个位置，按变异类型分层，种子固定。
