"""The 3.5G report: does choosing inputs that pass the mutated position raise strict coverage."""
from __future__ import annotations

from . import common as c
from .report import ENTRY, Book, commands, n, names, need, pc, s, short, span, table

COHORT = {"G14": "**G14　普通表，14 个目标（主队列）**", "G5V": "G5V　虚拟表，5 个目标", "G7T": "G7T　旧模板到得了的 7 个目标"}
GROUP = {"Hist": "历史生成（M1–M5 平均）", "M0": "无历史 M0", "Copy5": "直接复用 Copy5"}


def effect(b: Book, cohort: str, group: str, metric: str, right: str = "R"):
    return b.row("g_effects", cohort=cohort, group=group, left="L", right=right, metric=metric)


def facts(b: Book) -> dict:
    d = b.js("decision")
    g = {m: effect(b, "G14", "Hist", m) for m in "SDROY"}
    need(all(effect(b, k, a, m, r).left_value == 0 == effect(b, k, a, m, r).right_value for k in COHORT for a in GROUP for m in "SY" for r in "RV"), "no raw Hit and no strict pass for any group, cohort or strategy")
    need(all(effect(b, "G14", a, m, r).difference > 0 for a in GROUP for m in "RO" for r in "RV"), "guided inputs raise reach and change for every group, against both references")
    need(g["R"].loo_min > 0 and g["O"].loo_min > 0, "and after dropping any function")
    old = b.csv("g_old_relations")
    v5 = old[old.target_id.str.contains("allocateIndexInfo")]
    need(len(v5) == 15 and (v5.old_any == 1).all() and (old[~old.index.isin(v5.index)].old_any == 0).all(), "the old library passes strictly on all virtual-table targets under every strategy, and nowhere else")
    hits = b.csv("g_hits")
    need(set(hits.cohort) == {"G5V"} and hits.in_five_slot_sets_of.isna().all() and (hits.hit_cells == hits.confirmed_cells).all() and not hits.neutral_targets.any() and not hits.alarm_targets.any(), "Hits come from four old relations that no five-slot set holds")
    out = b.csv("g_reached_outcomes")
    t7 = out[(out.cohort == "G7T") & (out.tier != "N")]
    need(not t7[["F1", "F2", "Hit"]].to_numpy().any() and t7.target_unknown.sum() > 0, "every passing cell of G7T ends without a result")
    return dict(d=d, g=g, hits=hits, t7=t7, out=out, follow=b.csv("g_followup_f2"), never=d["g_never_reached"])


def text(b: Book) -> str:
    x = facts(b)
    d, g, hits, t7, out, follow, never = (x[k] for k in ("d", "g", "hits", "t7", "out", "follow", "never"))
    val = b.csv("g_validity")
    chk = lambda check, cohort: val[(val.check == check) & (val.cohort == cohort)].iloc[0]  # noqa: E731
    need(d["primary"]["G_pp"] == 0 and d["g_draws"]["sd"] == 0, "primary difference is zero in every draw")
    need(all(chk(k, z).n == chk("targets", z).n for k in ("equal_budget", "L_differs_from_every_R") for z in COHORT), "equal budgets, and the guided choice is never the random one")
    need(len(never) == 4 == chk("never_reached_in_pool", "G14").n, "four targets never reached")
    main = []
    for k in COHORT:
        for m, label in (("R", "经过"), ("O", "输出有变化"), ("Y", "原始 Hit")):
            r, w = effect(b, k, "Hist", m), effect(b, k, "Hist", m, "V")
            main.append([COHORT[k], label + "，每百输入", n(r.left_value, 1), n(r.right_value, 1), n(w.right_value, 1), s(r.difference, 1), s(w.difference, 1)])
        r, w = effect(b, k, "Hist", "S"), effect(b, k, "Hist", "S", "V")
        main.append([COHORT[k], "**严格覆盖，%**", n(r.left_value, 2), n(r.right_value, 2), n(w.right_value, 2), f"**{s(r.difference)}**", s(w.difference)])
    group = [[GROUP[a], *(f"{n(effect(b, 'G14', a, m).right_value, 1)} → {n(effect(b, 'G14', a, m).left_value, 1)}" for m in "RO"), f"{n(effect(b, 'G14', a, 'Y').right_value)} → {n(effect(b, 'G14', a, 'Y').left_value)}", f"{n(effect(b, 'G14', a, 'S').right_value)} → {n(effect(b, 'G14', a, 'S').left_value)}"] for a in GROUP]
    cond = {k: b.row("g_conditionals", cohort="G14", group="Hist", strategy=k) for k in "LRV"}
    need(cond["L"]["Y|O"] == 0 and cond["L"]["O|R"] > 0.3, "after passing, output changes often, and is never told apart")
    dr = b.csv("g_random_draws")
    dr = dr[(dr.cohort == "G14") & (dr.group == "Hist")]
    need(dr.R_R.max() < g["R"].left_value and dr.R_O.max() < g["O"].left_value, "the guided choice beats every random draw on reach and change")
    blocks = b.csv("g_by_block")
    blocks = blocks[(blocks.group == "Hist") & (blocks.block != "both")]
    br = [[COHORT[r.cohort], {"block0": "第一块", "block1": "第二块"}[r.block], f"{n(r.R_R, 1)} → {n(r.L_R, 1)}", f"{n(r.R_O, 1)} → {n(r.L_O, 1)}", n(r.L_S, 2), s(r.L_minus_R_pp)] for r in blocks.itertuples()]
    need((blocks[blocks.cohort == "G14"].L_O > blocks[blocks.cohort == "G14"].R_O).all(), "both blocks agree on change")
    t = b.csv("g_by_target")
    t = t[(t.group == "Hist") & (t.cohort == "G14")].sort_values(["function", "target_id"])
    per = [[short(r.target_id), n(r.databases), n(r.pool_reach_inputs), f"{n(100 * r.R_R, 1)} → {n(100 * r.L_R, 1)}", f"{n(100 * r.R_O, 1)} → {n(100 * r.L_O, 1)}", n(r.L_Y), n(r.L_S)] for r in t.itertuples()]
    halves = {m: (chk(f"split_halves_{m}", "G14").value, float(chk(f"split_halves_{m}", "G14").note.split()[1])) for m in ("reach", "change")}
    need(all(a > z for a, z in halves.values()), "the guided choice also helps templates it was not ranked by")
    vt = chk("virtual_against_plain_table", "G5V")
    need(vt.n == 5 and vt.value == 0, "the virtual-table targets are reached on virtual tables only")
    vo = effect(b, "G5V", "Hist", "R")
    hr = [[f"`{r.relation[:12]}`", f"`{r.lhs}`<br>`{r.rhs}`", n(r.targets), n(r.databases), n(r.hit_cells)] for r in hits.itertuples()]
    u = t7.groupby("target_id").target_unknown.sum()
    uu = [[short(k), n(q)] for k, q in u.items()]
    f14 = follow[follow.cohort == "G14"]
    f5 = follow[follow.cohort == "G5V"]
    need((f14.inputs_with_f2_and_hit == 0).all(), "no G14 input with both")
    ff = [[COHORT[r.cohort].replace("*", "").split("　")[0], short(r.target_id), n(r.inputs_with_f2), n(r.databases), n(r.templates_with_f2), n(r.inputs_with_f2_and_hit)] for r in follow.itertuples()]
    drop = val[val.check == "dropped_databases"]
    dd = "；".join(f"{short(r.item)} {n(r.n)} 个" for r in drop.itertuples())
    run, ref = b.js("g_score_run"), b.js("g_reference_run")
    need(run["cells"]["expected"] == run["cells"]["observed"] and run["confirm"]["yes"] == run["confirm"]["asked"], "all scoring cells measured, all raw Hits confirmed")
    cost = b.csv("g_strategy_costs")
    cl = cost[(cost.cohort == "G14")].set_index("strategy")
    ref7 = val[val.check == "g7t_archived_texts"]
    zero = effect(b, "G14", "Hist", "S")
    need(zero.missing_low == zero.missing_high == 0, "no missing result could change the strict difference")
    gap = chk("zero_layers", "G14")
    changed7 = {m: effect(b, "G7T", "Hist", m) for m in "DR"}
    need(changed7["D"].difference < 0, "in G7T the guided choice loses judgeable inputs")
    ohist, ocopy = (b.row("g_between", cohort="G14", left=p, right=q, strategy="R", metric="O").difference for p, q in (("Hist", "Copy5"), ("Hist", "M0")))
    return f"""# 3.5G　让输入经过变异位置，严格覆盖会不会增加

**一句话回答：经过和输出变化都上去了，严格覆盖没有动。** 主队列上，按参考版的位置计数挑输入，每百个输入里经过变异位置的从 {n(g["R"].right_value, 1)} 个升到 {n(g["R"].left_value, 1)} 个，输出有变化的从 {n(g["O"].right_value, 1)} 个升到 {n(g["O"].left_value, 1)} 个；但原始 Hit 仍是 0，严格覆盖差 **{s(g["S"].difference)} 个百分点**。新增的变化全部是“两侧一起错”。

协议 `{c.SPEC}`。候选、名额和评分规则沿用 3.5，本轮只换输入。没有模型请求。

三种选法，每个目标、每个库、每个查询家族选同样多的输入：
- **L**：优先选在参考版上能经过已知变异位置的输入。
- **R**：随机选，重复 20 次取平均。
- **V**：只优先选多数模板可判定的输入，用来检查 L 的好处是不是只来自“可判定”。

## 1　主表：历史生成的五名额组合

{table(["队列", "读数", "L", "R", "V", "L − R", "L − V"], main, left=2)}

- 分母：每目标 5 个历史组 × 3 次重复等权，目标等权。G14 来自 4 个函数、13 个二进制。**主读数是 G14 的严格覆盖差，{s(g["S"].difference)} 个百分点**；20 次随机抽样每次都是 0，缺测不可能改变它（上下界都是 0）。
- 全零只说明这批名额在这个输入池里没有拿到严格成功，不能解释成“两种选法等效”。
- 逐个去掉函数后，L − R 的经过差在 {span(g["R"].loo_min, g["R"].loo_max, 1)} 之间，变化差在 {span(g["O"].loo_min, g["O"].loo_max, 1)} 之间，方向不变。

**三类候选同样受益，也同样止步。** G14，R → L，每百输入：

{table(["候选", "经过", "输出有变化", "原始 Hit", "严格覆盖，%"], group)}

经过之后输出有变化的比例不低（L 下 {pc(cond["L"]["O|R"])}，R 下 {pc(cond["R"]["O|R"])}），随后能区分的比例是 0。所以在已经经过的输入上，挡住严格覆盖的是**关系两侧一起偏离**。没经过的输入仍占多数，而且有 {n(len(never))} 个目标一次都没经过（第 3 节）。

## 2　检查这个比较是否成立

{table(["检查", "结果"], [
    ["预算相等", f"{n(chk('targets', 'G14').n + chk('targets', 'G5V').n + chk('targets', 'G7T').n)}/26 个目标每层名额相等；L 与每一次 R 都不同"],
    ["排序与受评模板分开", f"用一半模板排序、另一半评估：经过率 {pc(halves['reach'][0])} 对随机 {pc(halves['reach'][1])}，变化率 {pc(halves['change'][0])} 对 {pc(halves['change'][1])}。好处不是自己给自己打分"],
    ["两个独立库块", "见下表，方向一致"],
    ["随机抽样波动", f"20 次 R 的经过率 {n(dr.R_R.min(), 1)}–{n(dr.R_R.max(), 1)}，标准差 {n(dr.R_R.std(), 2)}，都低于 L"],
    ["盲评", "评分任务不含选法、名次和分数；选择锁写入并提交之后，变异程序才看到新输入"],
    ["排序没有信息的层", f"G14 有 {pc(gap.value)} 的层（{n(gap.n)} 个）全池无一经过，按冻结的平局规则选满，没有删除"],
    ["建库结果与参考版不同", f"{n(drop.n.sum())} 个（目标，库）组合对所有选法一起剔除：{dd}。若整块剔除，主差仍是 {s(chk('whole_block_dropped', 'G14').value)}"]], left=2)}

{table(["队列", "库块", "经过 R → L", "变化 R → L", "L 严格，%", "L − R"], br, left=2)}

## 3　逐目标（G14）

{table(["目标", "可用的库", "池中能经过的输入（共 1,024）", "经过 R → L", "变化 R → L", "L 的 Hit", "L 严格"], per)}

- **{n(len(never))} 个目标在 1,024 个新输入上一次都没经过：{names(never)}。** 只能说这个生成器没碰到，不能据此移出基准。
- `mech2:optimizeAggregateUseOfIndexedExpr#003` 经过了但输出从不变化。内部没出错，还是出错没传到输出，现有计数分不开。

## 4　只能在虚拟表环境中评价的目标

**5 个 `allocateIndexInfo` 目标。** 同样的表结构和查询，放在虚拟表上全部能经过，换成普通表 {n(vt.value)} 个能经过。

- 在虚拟表里，随机选的输入已有 {n(vo.right_value, 1)}% 经过，L 没有多少提升空间。
- 历史、M0、Copy5 三类五名额组合都是 0 个原始 Hit。**但原 32 个旧关系在 L、V 和每一次 R 下都严格覆盖全部 5 个目标。** 起作用的是 {n(len(hits))} 条关系，没有一条出现在这些目标的任何五名额组合里：

{table(["关系", "模板", "目标", "库", "命中格"], hr, left=2)}

- 所以这 5 个目标原来打不中，首先是环境里没有虚拟表；环境补上之后，差的是**选中了哪几条关系**，不是选哪些输入。
- 这 5 个目标只有 1 个函数、4 个二进制，按一个案例看。旧关系是全库逐条评分，不能和五名额组合直接比强弱。

## 5　7 个旧模板能到的目标：一经过就报错

{table(["目标", "经过的格，全部没有结果"], uu)}

这 7 个目标在新输入上容易经过，但凡经过变异位置，变异程序都报错或崩溃，没有一格得到可比较的结果。比较两侧结果的关系对它们不起作用。L 反而让可判定的输入减少（每百输入 {n(changed7["D"].right_value, 1)} → {n(changed7["D"].left_value, 1)}）。旧档的 {n(ref7.n.sum())} 条文本重测时 {n(ref7.n.sum())} 条都能到达，计数逐字相同的占 {pc((ref7.value * ref7.n).sum() / ref7.n.sum())}。它们适合用“报错或崩溃即异常”的检查，不该算进区分能力的分母。这是看到结果后的建议，本轮分母没有改。

## 6　留给后续的同输入案例

方案要求把新增的 F2 另列，不并入本轮的 F24：

{table(["队列", "目标", "有 F2 的输入", "库", "涉及的关系", "同一输入也有 Hit"], ff, left=2)}

G14 有 {n(len(f14))} 个目标出现 F2，没有一个输入同时有 Hit。3.5F 里成功的三条扩展关系没有在这些输入上测过，所以它们可以当作没看过结果的检验材料。

## 7　成本

- 参考版：{n(ref["reference"]["texts"])} 条文本，每条另跑两次计数；{n(ref["reference"]["wall_seconds"], 0)} 秒。变异版：{n(run["cells"]["observed"])} 格，{n(run["cells"]["mut_texts"])} 次执行，{n(run["cells"]["wall_seconds"], 0)} 秒；{n(run["confirm"]["asked"])} 个原始 Hit 全部确认。
- 评分预算相同不等于总成本相同：L 在评分前要把整个池在参考版上跑完并计数，R 不需要。新增严格目标是 {n(cl.extra_strict_targets_over_R["L"])} 个，**每新增一个目标的成本无法计算**。

## 8　结论等级与限制

| 说法 | 等级 | 依据 |
|---|---|---|
| 知道位置时，能用参考版挑出更多经过的输入 | **支持** | 经过 {n(g["R"].right_value, 1)} → {n(g["R"].left_value, 1)}，两块一致，隔离检查一致 |
| 经过更多会带来更多输出变化 | **支持，限于 2 个函数** | 变化 {n(g["O"].right_value, 1)} → {n(g["O"].left_value, 1)}，来自 `computeNumericType` 和 `sqlite3AtoF` |
| 经过更多会带来更多严格覆盖 | **没有看到** | {n(zero.left_value)} 对 {n(zero.right_value)} |
| 继续投入位置引导 | **暂缓投入** | 本轮多出来的变化全部是 F2 |

- **最主要限制：** 目标是按旧结果里“没经过”挑的，G14 只有 4 个函数；选输入用了已知的变异位置，真实测试里不知道。
- “经过”是参考版上的执行计数，不是变异程序内部状态的观测。
- 随机输入下，历史生成比 Copy5 的变化率差 {s(ohist)}，比 M0 差 {s(ocopy)}（每百输入），三组严格覆盖都是 0，新输入上看不到历史的额外作用。

## 9　原始表与重算

公开表在 `phase3/results/{c.RESULTS.name}/`：`g_effects.csv`、`g_conditionals.csv`、`g_by_target.csv`、`g_by_block.csv`、`g_random_draws.csv`、`g_validity.csv`、`g_selection.csv`、`g_pool.csv`、`g_hits.csv`、`g_old_relations.csv`、`g_reached_outcomes.csv`、`g_followup_f2.csv`、`g_halves.csv`、`g_paths.csv`、`g_support.csv`、`g_between.csv`、`g_strategy_costs.csv`、`selection_lock.json`。

{commands("# 容器 /work", f"{ENTRY} g --stage reference --jobs 8 --resume", "# 宿主机，只读参考侧", f"{ENTRY} g --stage select", f"{ENTRY} lock --stage selection", "# 容器 /work", f"{ENTRY} g --stage score --jobs 14 --resume", "# 宿主机", f"{ENTRY} analyze", f"{ENTRY} report", f"{ENTRY} verify")}
"""
