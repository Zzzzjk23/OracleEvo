"""The 3.5E report: where a failing cell stops."""
from __future__ import annotations

import pandas as pd

from . import common as c
from .report_d2 import NA, commands, csv, f, i, js, need, pc, rng, s, table

DOMAIN = {"A": "A　历史卡原样本", "B1": "B1　同变异体新输入", "B2": "B2　同函数新变异体", "Cclean": "C-clean　留出函数，Gclean 输入", "C": "**C　留出函数，原始 G122**"}
TIER = {"N": "N　两侧都没经过", "S": "S　两侧都经过，计数相同", "C": "C　两侧都经过，计数不同", "P": "P　只有一侧经过", "U": "U　无法判定"}
STATE = {"never_reached_full_scan": "全部可判定格都没经过（已全量扫描）", "reached_in_sample": "抽样里就见到经过", "reached_in_full_scan": "全量扫描后才见到经过", "unknown_mapping": "位置映射不可靠，未知"}

# Read from the SQLite source at the mutants' base commit, see logs/decisions.md (2026-12-17, 3.5E 位置归类).
WRITE_ONLY = {"sqlite3DeleteFrom": "DELETE 语句、触发器和删表时的外键处理（`parse.y:992`、`trigger.c:1228`、`fkey.c:902`）", "sqlite3GenerateConstraintChecks": "INSERT、UPDATE（`insert.c:1604`、`update.c:1062`）",
              "convertToWithoutRowidTable": "CREATE TABLE … WITHOUT ROWID（`build.c:2867`）"}
VIRTUAL_ONLY = "allocateIndexInfo"


def share(domain: str, tier: str, outcome: str = "F1"):
    x = csv("e_trace_outcomes")
    return x[(x.domain == domain) & (x.trace_tier == tier) & (x.outcome == outcome)].iloc[0]


def rate(domain: str, tier: str = "reached"):
    x = csv("e_rates_by_tier")
    return x[(x.domain == domain) & (x.trace_tier == tier)].iloc[0]


def bound(name: str, events: str = "F1"):
    x = csv("e_bounds")
    return x[(x.comparison == name) & (x.events == events)].iloc[0]


def states() -> pd.Series:
    return csv("e_f1_targets").state.value_counts()


def old_panel_targets() -> pd.DataFrame:
    """F1-only targets where an old preselected template changed output on a shared input, with their trace state."""
    x = csv("d2_old_panel_by_target")
    x = x[(x.group == "F1_only") & (x.rule == "exact") & (x.inputs_with_difference > 0)]
    return x.merge(csv("e_f1_targets")[["target_id", "state"]], on="target_id")


def e() -> str:
    fun, pt, rs = csv("e_event_funnel"), csv("e_pair_target"), js("e_rejection_summary")
    g, d25 = (fun[(fun.cohort == k) & (fun.scope == "all")].iloc[0] for k in ("G122", "D25"))
    st, back, f1 = states(), csv("e_background_reach"), csv("e_f1_targets")
    tr = js("trace_summary")
    reach, own, near = rate("C"), rate("Cclean"), {k: rate(k) for k in ("A", "B1", "B2")}
    for k in ("A", "B1"):
        need(near[k].changed_rate > 2 * own.changed_rate and near[k].hit_share_of_changed > own.hit_share_of_changed and bound(f"{k} - Cclean", "defined").low > 0, f"{k} is higher on all three steps")
    need(abs(near["B2"].changed_rate - own.changed_rate) < 0.005 and near["B2"].hit_share_of_changed > own.hit_share_of_changed and bound("B2 - Cclean", "defined").direction == "undetermined", "B2 differs from C only on the last step")
    n1, u1 = share("C", "N"), share("C", "U")
    r1 = [share("C", k) for k in "SCP"]
    b = bound("C")
    seen = int(st["reached_in_sample"] + st["reached_in_full_scan"])
    need(n1.share_of_outcome > 0.5 and b.high < 0.5, "most F1 events are N even at the upper bound")
    need(all(share(k, "N", o).sampled == 0 for k in DOMAIN for o in ("F2", "Hit")), "every changed cell has a reach record")
    need(tr["measure"]["control"]["tiers"] == {"match": tr["measure"]["control"]["unit_targets"]}, "control tiers all match")
    need(reach.unchanged_rate > 0.9 and reach.F2_share_of_changed > 0.5, "after reaching, output rarely changes and both sides mostly change together")
    need(st.sum() == 87 and (f1.scan_U.sum() == 0), "87 targets, full scans have no unknown")
    need(set(rs["alarm_classes"]) <= {"relation_wrong_row_count", "relation_wrong_values"}, "alarms are stable wrong relations")
    old = old_panel_targets()
    need(not (old.state == "never_reached_full_scan").any(), "no old-panel counterexample among never-reached targets")
    never = back[back.state == "never_reached_full_scan"]
    write = f1[f1.function.isin(WRITE_ONLY)]
    whole_fn = csv("d2_matrix_support")
    need(len(write) == whole_fn.function.isin(WRITE_ONLY).sum() and write.state.isin(["never_reached_full_scan", "unknown_mapping"]).all(), "every write-path target is F1-only and never seen reached")
    wb = back[back.function.isin(WRITE_ONLY)]
    need((wb.dbs == wb.dbs_with_identical_setup).all() and not wb.old_texts_reaching.any(), "write-path mutants leave the same data after setup and no archived query reaches them")
    silent = never[~never.old_reached]
    n_write, n_virtual = int(silent.function.isin(WRITE_ONLY).sum()), int((silent.function == VIRTUAL_ONLY).sum())
    rest = silent[~silent.function.isin([*WRITE_ONLY, VIRTUAL_ONLY])].function.value_counts()
    cluster = csv("e_matched_tiers")
    cs = cluster[(cluster.source == "cluster_full") & (cluster.left == "C") & (cluster.right == "S")].iloc[0]
    ps = cluster[(cluster.source == "cluster_full") & (cluster.left == "P") & (cluster.right == "S")].iloc[0]
    need(cs.hit_ci_low < 0 < cs.hit_ci_high and cs.changed_ci_low < 0 < cs.changed_ci_high and ps.hit_ci_low < 0 < ps.hit_ci_high, "no clear tier advantage inside matched inputs")
    names = [("missing_slot", "模板缺槽位，没有实例"), ("invalid_sql", "展开后不是合法 SQL"), ("ref_unknown", "参考结果未定义"), ("ref_alarm", "参考两侧已经不等（误报）"), ("target_unknown", "目标侧结果未定义"),
             ("F1", "F1：目标两侧都等于参考"), ("F2", "F2：目标两侧一起偏离参考"), ("hit", "Hit：目标两侧不同")]
    funnel = [[name, i(g["n_" + k]), pc(g["n_" + k] / g.events, 2), i(d25["n_" + k]), pc(d25["n_" + k] / d25.events, 2)] for k, name in names]
    cond = [["可判定 / 全部格", pc(g.defined_rate, 1), pc(d25.defined_rate, 1)], ["输出有变化 / 可判定", pc(g.changed_rate, 3), pc(d25.changed_rate, 1)],
            ["Hit / 输出有变化", pc(g.hit_rate_of_changed, 1), pc(d25.hit_rate_of_changed, 2)], ["参考误报 / 参考可判定", pc(g.alarm_rate_of_reference_defined, 2), pc(d25.alarm_rate_of_reference_defined, 2)]]
    status = csv("e_event_status")
    stat = "；".join(f"{r.outcome}：{i(r.events)} 格为 {r.reason.split(':')[1]}" for r in status[status.cohort == "G122"].itertuples())
    lv = {"no_defined": "无可判定", "F1_only": "只见 F1", "F2_no_hit": "有 F2 无 Hit", "raw_rejected": "原始 Hit 未通过", "strict": "严格通过"}
    levels = []
    for k, name in lv.items():
        x, y = (pt[(pt.cohort == z) & (pt.level == k)].iloc[0] for z in ("G122", "D25"))
        levels.append([name, i(x.pairs), i(x.targets), i(x.targets_also_alarm), i(x.targets_also_unknown), i(y.pairs), i(y.targets)])
    rj = pt[(pt.cohort == "G122") & (pt.level == "raw_rejected")].iloc[0]
    q = csv("e_rejection")
    q9 = q[q.target_level == "raw_rejected"]
    nine = [[f"`{t}`", i(len(x)), i(x.structure.nunique()), i(x.n_hit.sum()), f"{i(x.n_ref_alarm.min())}–{i(x.n_ref_alarm.max())}", f"{i(x.alarm_dbs.min())}–{i(x.alarm_dbs.max())}", "是" if (x.shared_dbs > 0).any() else "否", "否" if not x.confirm_started.any() else "是"]
            for t, x in q9.groupby("target_id")]
    trace_rows = [[TIER[k], *(f"{i(z.sampled)} → {i(z.weighted)}（{pc(z.share_of_outcome)}）" for o in ("F1", "F2", "Hit") for z in [share("C", k, o)]), pc(share("C", k).function_equal_share_of_outcome)] for k in c.TIERS]
    by_domain = [[DOMAIN[k], i(sum(share(k, t).weighted for t in c.TIERS)), *(pc(share(k, t).share_of_outcome) for t in c.TIERS), rng(100 * bound(k).low, 100 * bound(k).high, 1, False) + "%"] for k in DOMAIN]
    ex = csv("e_pair_exits")
    ex = ex[ex.scope == "all"].set_index("domain")
    stages = []
    for k in DOMAIN:
        z, w = rate(k), bound(k, "defined")
        e1 = ex.loc[k] if k in ex.index else None
        stages.append([DOMAIN[k], f"{pc(w.low)}–{pc(w.high)}" if w.high > w.low else pc(w.low), pc(z.changed_rate), pc(z.hit_share_of_changed), NA if e1 is None else f"{i(e1.strict)} / {i(e1.raw_hit)}"])
    diffs = []
    for k in ("B1 - Cclean", "B2 - Cclean", "B1 - B2", "A - B1"):
        w = bound(k, "defined")
        word = {"positive": "左侧更高", "negative": "左侧更低", "undetermined": "**证据不足**"}
        diffs.append([k.replace("-", "−").replace("Cclean", "C-clean"), rng(100 * w.low, 100 * w.high, 1), word[w.direction], rng(100 * w.function_equal_low, 100 * w.function_equal_high, 1), word[w.function_equal_direction]])
    exits = [[DOMAIN[k], *(i(ex.loc[k, z]) for z in ("pairs", "pairs_with_alarm", "raw_hit", "alarm_veto", "not_confirmed", "neutral_rule", "strict")), f"{i(ex.loc[k, 'strict_targets'])} / {i(ex.loc[k, 'raw_targets'])}"] for k in ex.index]
    full = [["C，原始 G122", "7,223", i(pt[pt.cohort == "G122"].pairs_with_alarm.sum()), i(sum(rs["pairs"].values())), i(rs["pairs"]["alarm_veto"]), "0", i(rs["pairs"]["neutral_rule"]), i(rs["pairs"]["strict"]), f"{i(rs['targets_strict'])} / {i(rs['targets_strict'] + rs['targets_raw_not_covered'])}"]]
    cond_rows = [[TIER[k], i(z.weighted), pc(z.unchanged_rate), pc(z.changed_rate, 2), pc(z.hit_rate, 2), pc(z.hit_share_of_changed, 1)] for k in ("S", "C", "P") for z in [rate("C", k)]]
    matched = []
    for r in cluster[cluster.source == "cluster_full"].itertuples():
        matched.append([f"{r.left} − {r.right}", i(r.inputs), f"{i(r.targets)} / {i(r.functions)}", s(100 * r.changed_difference, 1), rng(100 * r.changed_ci_low, 100 * r.changed_ci_high, 1), s(100 * r.hit_difference, 1), rng(100 * r.hit_ci_low, 100 * r.hit_ci_high, 1)])
    page = [[STATE[k], i(st[k]), i(f1[f1.state == k].function.nunique()), i(f1[f1.state == k].sampled.sum()), i(f1[f1.state == k].scanned_cells.sum()), f"{i((back[back.state == k].old_reached).sum())} / {i(st[k])}"] for k in STATE]
    sup = csv("e_trace_support")
    sc = sup[(sup.domain == "C")]
    sr = [[DOMAIN[r.domain], i(r.sampled_units), i(r.represented_units), i(r.reliable_units), pc(r.reliable_weight_share), i(r.unknown_cont_logic), i(r.unknown_missing + r.unknown_order + r.unknown_no_slots), f"{i(r.targets_fully_unknown)} / {i(r.targets)}"] for r in sup[sup.scope == "all"].itertuples()]
    lost = sorted(x.split(":", 1)[1] for x in sc[(sc.scope != "all") & (sc.reliable_units == 0)].scope)
    partly = int(((sc.scope != "all") & (sc.reliable_units > 0) & (sc.targets_fully_unknown > 0)).sum())
    appendix = [[f"`{r.target_id}`", STATE[r.state].split("（")[0], i(r.defined_cells), i(r.sampled), pc(r.reliable_sampled / r.sampled, 0), f"{i(r.sampled_N)} / {i(r.sampled_S)} / {i(r.sampled_C)} / {i(r.sampled_P)}", NA if r.state == "unknown_mapping" else pc(r.reach_low, 2), "0%–100%" if r.state == "unknown_mapping" else "无未知",
                 NA if not r.scanned_cells else f"{i(r.scan_S + r.scan_C + r.scan_P)} / {i(r.scanned_cells)}", i(back.set_index("target_id").old_texts_reaching[r.target_id])] for r in f1.itertuples()]
    return f"""# 3.5E　失败停在哪一步

**一句话回答：大多停在最前面，执行没有经过被改动的位置。** 留出函数上“可判定但毫无变化”的事件里，{pc(n1.share_of_outcome)} 没有任何经过记录，{pc(sum(x.share_of_outcome for x in r1))} 可靠地经过了却没有输出变化，{pc(u1.share_of_outcome)} 无法判定；即使把未知全部算成经过，经过的比例也不超过 {pc(b.high)}。经过之后还有两道损失：只有 {pc(reach.changed_rate)} 会改变输出，改变了的里面只有 {pc(reach.hit_share_of_changed)} 能被两侧关系区分出来。

协议 `{c.SPEC}`，回顾性诊断。“经过”指**参考程序**上对应变异位置的执行计数，是可达的代理量，不是对变异程序内部状态的观测。

## 1　第一层：4,403,573 个评分格的去向

{table(["互斥状态", "G122 格数", "占比", "D25 格数", "占比"], funnel)}

{table(["条件比例", "G122", "D25"], cond)}

未定义的细分（G122）：{stat}。D25 用的是已参与过开发的真实修复回归，测试程序和建库条件都不同，这里只作原结果复核，**不能把两列的差解释成真实 bug 与变异体的本质差异**。

每个候选与目标对、每个目标，按最高证据归入一级：

{table(["最高等级", "G122 对", "G122 目标", "其中还见过参考误报的目标", "其中还见过未知的目标", "D25 对", "D25 目标"], levels)}

先剔除在该目标上有参考误报的候选再重算：9 个“原始 Hit 未通过”的目标里 {i(rj.after_dropping_alarm_pairs_F2_no_hit)} 个退到“有 F2 无 Hit”，{i(rj.after_dropping_alarm_pairs_F1_only)} 个退到“只见 F1”，没有一个升为严格通过。其余等级不动。

## 2　审查损失：9 个原始命中但未覆盖的目标

{i(sum(rs["pairs"].values()))} 个有原始命中的候选与目标对：**{i(rs["pairs"]["alarm_veto"])} 对被参考误报否决，{i(rs["pairs"]["strict"] + rs["pairs"]["neutral_rule"])} 对确认成功，其中 {i(rs["pairs"]["neutral_rule"])} 对被中性样本规则排除，{i(rs["pairs"]["strict"])} 对严格通过。** 被否决的 17 对只含 {i(rs["raw_events_in_vetoed_pairs"])} 个原始命中事件，占全部 {i(rs["raw_events_total"])} 个的 {pc(rs["raw_events_in_vetoed_pairs"] / rs["raw_events_total"])}。17/31 是这 31 对的去向，不是一般误报率。

{table(["目标", "被否决的候选", "结构", "原始命中格", "每候选误报格", "误报涉及库数", "命中与误报同库", "启动过确认"], nine)}

- 9 个目标全部是参考误报否决，确认步骤**从未启动**。其中 {i(rs["vetoed_targets_sharing_hit_and_alarm_db"])} 个目标的命中和误报出现在同一个库。
- 造成否决的只有 {i(rs["vetoed_candidates"])} 个模板、{i(rs["vetoed_structures"])} 个结构，在多个目标上反复出现。
- 把这 17 对涉及的误报在参考程序上各重跑两次（{i(js("replay_summary")["alarms"]["distinct_reference_units"])} 个不同单元），结果全部稳定：{i(rs["alarm_classes"]["relation_wrong_values"])} 次是两侧值不同，{i(rs["alarm_classes"]["relation_wrong_row_count"])} 次是行数不同。没有格式差异，没有结果不稳。**证据等级是“关系本身在这些输入上不成立”**；是模板写错还是漏了适用前提，脚本分不出来，记为未知。
- 中性样本规则排除的 3 对涉及 {i(rs["neutral_targets"])} 个目标，两个目标都另有候选严格通过。**取消这条规则，覆盖目标仍是 {i(rs["targets_if_neutral_rule_ignored"])} 个**，最终并集不受影响。

## 3　第二层：执行有没有经过变异位置

### 3.1　抽样与记录质量

每个（目标，模板）内 F2、Hit 全取，F1 按固定哈希取前 12 个，权重 N/n。先锁定名单再读计数；加权总数精确还原各域的 F1、F2、Hit 全量计数。

{table(["分析域", "抽样单元", "代表的可判定格", "可靠", "可靠权重", "映射不可靠", "缺失、无位置或顺序不稳", "完全未知的目标"], sr)}

- 复用旧档文本 {i(tr["measure"]["texts_archived"])} 条，新测 {i(tr["measure"]["texts_measured"])} 条，正反两个顺序各一遍。旧档与新测对照 {i(tr["measure"]["control"]["unit_targets"])} 个单元 × 目标，等级**全部一致**。
- 未知只有一个来源：原分类器标为 `cont_logic`（条件逻辑跨行，位置对不准）的 19 个目标。只看可靠记录会完全丢掉 `{"`、`".join(lost)}`，另有 {partly} 个函数丢掉一部分目标。
- 自检：五个域里全部 F2 和 Hit 都有经过记录，没有一个落在 N。代理量与输出证据不矛盾。

### 3.2　原始 C：经过等级 × 结果

格式为“抽样数 → 加权格数（占该结果的比例）”。

{table(["等级", "F1", "F2", "Hit", "F1 占比，函数等权"], trace_rows)}

F1 中可达比例的未知范围是 {rng(100 * b.low, 100 * b.high, 1, False)}%（抽样标准误 {f(100 * b.se_reached, 2)} 个百分点）；函数等权 {rng(100 * b.function_equal_low, 100 * b.function_equal_high, 1, False)}%，目标等权 {rng(100 * b.target_equal_low, 100 * b.target_equal_high, 1, False)}%，同二进制先合并 {rng(100 * b.binary_equal_low, 100 * b.binary_equal_high, 1, False)}%。**不论哪种口径、未知怎么算，没经过的都占多数。**

### 3.3　各层级的 F1 停在哪

{table(["分析域", "F1 加权格数", *(f"{k}" for k in c.TIERS), "可达比例范围"], by_domain)}

## 4　第三层：三道损失分开看

{table(["分析域", "经过变异位置 / 可判定", "输出有变化 / 经过", "Hit / 输出有变化", "严格通过对 / 原始命中对"], stages)}

**A、B1 的三步都高于 C-clean，不是某一步单独起作用。B2 则不同**：经过之后的输出变化率已经和 C-clean 一样低，是否更常经过证据不足，只有最后一步更高。各域的目标集合不同（B1 的目标都是历史卡），这是描述，不是因果比较。

可达比例之差（百分点，范围只反映未知记录，不是置信区间）：

{table(["比较", "事件加权范围", "判断", "函数等权范围", "判断"], diffs)}

候选与目标对的最终去向：

{table(["分析域", "对", "有参考误报的对", "原始命中", "误报否决", "未确认", "中性样本排除", "严格通过", "目标：严格 / 原始"], exits + full)}

B1、B2 里被中性样本规则排除的对明显多于 C：这些变异体用最普通的样本也能触发，说明它们本来就容易。

## 5　两侧走法不同，是否更容易命中

可靠可达的 C 域事件：

{table(["等级", "加权格数", "仍无变化", "输出有变化", "Hit", "Hit / 输出有变化"], cond_rows)}

P 的最后一列是 100%，几乎是定义的结果：只有一侧经过变异位置时，通常只有那一侧会变。真正的问题是 P 很少引起变化。

更公平的比较是同一个目标、同一个输入上同时有两种等级的模板。每个目标按哈希预抽 20 个输入，测完该输入上全部可判定模板：

{table(["比较", "可配对输入", "目标 / 函数", "输出变化率差（百分点）", "95% 函数簇区间", "Hit 率差（百分点）", "95% 函数簇区间"], matched)}

配对以后，C 对 S 的输出变化率和 Hit 率差都包含 0，P 对 S 的 Hit 率差也包含 0。**没有证据表明挑“走法不同”的模板能带来更多命中。** P 的输出变化率反而低于 S 和 C。

## 6　87 个只见 F1 的目标

{table(["本轮候选的执行证据", "目标", "函数", "抽样单元", "全量扫描格", "旧模板在同样的库里经过过（背景）"], page)}

- **{i(st["never_reached_full_scan"])} 个目标从未被经过**：所有合格模板、所有可判定格都查过，没有未知。这里无法命中与关系写得好不好无关。

这 {i(st["never_reached_full_scan"])} 个按“为什么到不了”再分（旧模板的记录只作背景）：

{table(["原因", "目标", "依据"], [
    ["**只读查询原理上执行不到**：写入和建表代码", i(n_write), "调用点：" + "；".join(f"`{k}` 来自 {v}" for k, v in WRITE_ONLY.items()) + "。Oracle 每侧只允许单条 SELECT（`phase2/oracle.py:46`）"],
    ["只有查询虚拟表才会执行", i(n_virtual), "`allocateIndexInfo` 只在 `where.c:4893` 的虚拟表规划中调用"],
    ["普通查询可达，但现有库和查询都没触发", i(rest.sum()), "、".join(f"`{k}` {v}" for k, v in rest.items()) + "；38 个旧 Oracle 在同样的库里也从没经过"],
    ["旧模板经过了很多次，本轮模板没有", i(never.old_reached.sum()), "、".join(f"`{k}` {v}" for k, v in never[never.old_reached].function.value_counts().items()) + "；缺的是模板形式"]], text=True)}

- **连同位置不可靠的，G122 里共有 {len(write)} 个目标（{len(WRITE_ONLY)} 个函数）落在写入和建表代码里。** 在它们用到的全部 {i(wb.dbs.sum())} 个（目标，库）组合里，变异体与参考版建库后的数据都相同；旧 Oracle 的归档文本（每个目标至少 {i(wb.old_texts.min())} 条）也一次都没经过。只读查询执行不到这些代码，所以只含 SELECT 的 Oracle **不可能**命中，再好的候选也一样。它们占 122 个分母的 {pc(len(write) / 122, 0)}，此前所有组的覆盖率都被同等稀释，组间差的方向不受影响。
- **{seen} 个目标经过了但始终没有输出变化**。可能是内部状态没变，也可能变了没传到输出；没有内部测量点，两者分不开。
- **{i(st["unknown_mapping"])} 个未知**，全部因为位置映射不可靠，需要先修映射才能判断。
- D2 找到的 {len(old)} 个旧模板反例，{i((old.state == "reached_in_sample").sum())} 个落在“经过了”，{i((old.state == "unknown_mapping").sum())} 个落在“未知”，没有一个落在“从未经过”，两份证据一致。

逐目标明细见文末附录。

## 7　能说到哪，不能说到哪

| 说法 | 本轮证据 |
|---|---|
| 多数失败事件没有经过变异位置的记录 | 直接测量，未知范围不改变结论 |
| 经过之后多数仍无输出变化 | 直接测量（C 域 {pc(reach.unchanged_rate)}） |
| 经过但没有变化，是因为内部没有出错 | **不知道。** 没有能逐事件对齐的内部状态记录 |
| 内部出错了但没传到输出 | **不知道。** 同上，本轮没有新增插桩 |
| F2 说明两侧走了同一条路 | 不能这样说。F2 只说明最终输出一起偏离 |
| 没经过是候选的错，还是输入的错 | 部分可分：{n_write} 个目标是 Oracle 形式所限，{n_virtual + int(rest.sum())} 个偏向输入池，{i(never.old_reached.sum())} 个偏向模板形式，其余没有直接对照 |

## 8　限制

- 参考程序上的计数只覆盖变异位置所在行；变异若改变了到达该位置之前的控制流，代理会有偏差。
- F1 层每个（目标，模板）最多 12 个样本，比例估计可用，“从未经过”的说法只用于做过全量扫描的目标。
- 可达范围和抽样标准误没有合并成一个区间；函数之间的差异远大于抽样误差。

## 9　重算

位置计数在容器里跑，其余在宿主机：

{commands("outcomes", "trace --stage sample", "trace --resume --stage measure supplement", "analyze")}

结果表：`phase3/results/35de_v1/` 下的 `e_event_funnel.csv`、`e_event_status.csv`、`e_pair_target.csv`、`e_rejection.csv`、`e_rejection_summary.json`、`e_trace_support.csv`、`e_trace_outcomes.csv`、`e_rates_by_tier.csv`、`e_bounds.csv`、`e_matched_tiers.csv`、`e_pair_exits.csv`、`e_f1_targets.csv`、`e_background_reach.csv`、`trace_lock.json`、`trace_summary.json`。独立路线复核见 `verify.json` 的 `separate_trace` 和 `trace_retier.json`。

## 附录　87 个目标逐个列出

“可达比例”是 F1 加权比例；“旧模板经过”是 38 个旧 Oracle 在该目标所用库里的文本数，仅作背景。

{table(["目标", "状态", "可判定格", "抽样", "可靠率", "N / S / C / P", "可达比例", "未知范围", "全量扫描：经过 / 总数", "旧模板经过"], appendix)}
"""
