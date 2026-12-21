"""The 3.5H report (what history adds, and where it stops) and the F/G/H summary."""
from __future__ import annotations

import re

from . import common as c
from . import report_f, report_g
from .report import ENTRY, Book, commands, n, names, need, pc, s, short, span, table

ARM = {"Hist": "历史生成（M1–M5 平均）", "M0": "M0　无历史", "M1": "M1　成功历史", "M2": "M2　加失败历史", "M3": "M3　加真实配对", "M3S": "M3S　配对打乱", "M4": "M4　加经过信息", "M5": "M5　加走法等级",
       "M5S": "M5S　等级打乱", "Copy5": "**Copy5　直接复用**"}
METRIC = {"slots": ("合格名额，每 5 个", 2), "D": ("可判定，每千输入", 0), "R": ("经过，每千输入", 1), "O": ("输出有变化，每千输入", 2), "Y": ("原始 Hit，每千输入", 2), "S": ("**严格覆盖，%**", 2)}
WHAT = {("M2", "M1"): "失败历史", ("M3", "M2"): "真实配对", ("M3", "M3S"): "配对是否要正确", ("M4", "M3"): "经过信息", ("M5", "M4"): "走法等级", ("M5", "M5S"): "等级是否要正确",
        ("Hist", "Copy5"): "**生成，对直接复用**", ("Hist", "M0"): "历史，对无历史", ("M1", "Copy5"): "同样材料，生成对复用", ("Copy5", "M0"): "直接复用，对无历史"}


def pair(b: Book, left: str, right: str, metric: str, variant: str = "all", scope: str = "G122"):
    return b.row("h_paired", scope=scope, variant=variant, left=left, right=right, metric=metric)


def ci(r, digits: int = 2) -> str:
    return span(r.ci_low, r.ci_high, digits)


def facts(b: Book) -> dict:
    cp, m0 = ({m: pair(b, "Hist", k, m) for m in METRIC} for k in ("Copy5", "M0"))
    src = b.csv("h_sources")
    need(cp["S"].difference < 0 and cp["S"].ci_high < 0 and cp["S"].loo_max < 0, "history is below direct reuse, also after dropping any function")
    need(all(cp[m].difference < 0 and (cp[m].ci_high > 0) == (m in "RY") for m in METRIC), "history is below direct reuse on every layer, with two intervals touching zero")
    need(m0["slots"].ci_low > 0 and m0["D"].ci_low > 0 and m0["R"].ci_low > 0 and m0["O"].ci_low < 0 < m0["O"].ci_high and m0["Y"].difference < 0 and m0["S"].ci_low < 0 < m0["S"].ci_high, "the gain over M0 is clear up to reach and gone afterwards")
    need(not src.new_and_no_copy_subset.any(), "no target is covered only by a new structure")
    kept = {v: b.row("h_novelty", group="Hist", variant=v) for v in ("no_copy_exact", "no_copy_struct", "new_only")}
    need(all(0 < k.strict_kept < 0.5 for k in kept.values()), "most strict coverage goes away without the copies")
    sen = b.csv("h_sensitivity")
    main = sen[(sen.left == "Hist") & (sen.right == "Copy5")].set_index("check")
    need((main.estimate < 0).all(), "every sensitivity reading keeps the sign")
    return dict(cp=cp, m0=m0, src=src, kept=kept, sen=sen, main=main, d=b.js("decision"), uns=b.js("h_unstable"))


def text(b: Book) -> str:
    x = facts(b)
    cp, m0, src, kept, sen, main, uns = (x[k] for k in ("cp", "m0", "src", "kept", "sen", "main", "uns"))
    rates = b.csv("h_stage_rates")
    rates = rates[(rates.scope == "G122") & (rates.variant == "all")].set_index("group")
    stage = [[METRIC[m][0], n(m0[m].right_value, METRIC[m][1]), n(m0[m].left_value, METRIC[m][1]), n(cp[m].right_value, METRIC[m][1]), f"{s(m0[m].difference, METRIC[m][1])}（{ci(m0[m], METRIC[m][1])}）", f"{s(cp[m].difference, METRIC[m][1])}（{ci(cp[m], METRIC[m][1])}）"] for m in METRIC]
    arms = [[ARM[a], n(r.valid_slots, 2), pc(r.requests_with_any, 0), n(r.D_per_1000, 0), n(r.R_per_1000, 1), n(r.O_per_1000, 2), n(r.Y_per_1000, 2), pc(r["R|D"]), pc(r["O|R"]), pc(r["Y|O"], 0), n(r.strict_pct, 2), n(r.strict_targets)] for a, r in rates.reindex(list(ARM)).iterrows()]
    contrast = [[WHAT[k], f"{k[0]} − {k[1]}", *(s(pair(b, *k, m).difference, METRIC[m][1]) for m in ("slots", "R", "O", "Y")), f"{s(pair(b, *k, 'S').difference)}（{ci(pair(b, *k, 'S'))}）", n(pair(b, *k, "S").n_nonzero_functions)] for k in WHAT]
    nov = b.csv("h_novelty")
    label = {"all": "原样", "no_copy_exact": "去掉与本批成功模板相同的", "no_copy_struct": "再去掉同结构的", "new_only": "只留旧目录没有的新结构"}
    reuse = [[ARM[g_], label[r.variant], n(r.valid_slots, 2), pc(r.empty_sets_pct / 100, 0), n(r.O_per_1000, 2), n(r.Y_per_1000, 2), n(r.strict_pct, 2), pc(r.strict_kept, 0)] for g_ in ("Hist", "M1", "M4") for r in nov[nov.group == g_].itertuples()]
    role = b.csv("h_roles")
    copied = lambda a: int(role[(role.arm == a) & role.role_exact.isin(["success_only", "success_and_failure"])].slots.sum())  # noqa: E731
    total = lambda a: int(role[role.arm == a].slots.sum())  # noqa: E731
    need(copied("M4") / total("M4") > copied("M3") / total("M3"), "M4 copies more than M3")
    m4 = {m: pair(b, "M4", "M3", m) for m in METRIC}
    need(m4["S"].difference > 0 and m4["R"].ci_low < 0 < m4["R"].ci_high, "the weak M4 signal does not come with a clear reach gain")
    m4n = b.row("h_novelty", group="M4", variant="no_copy_exact")
    m3n = b.row("h_novelty", group="M3", variant="no_copy_exact")
    tgt = b.csv("h_by_target").set_index("target_id")
    sources = [[short(r.target_id), n(tgt.Hist_S[r.target_id] * 100, 1), n(tgt.Copy5_S[r.target_id] * 100, 1), n(tgt.M0_S[r.target_id] * 100, 1), n(r.templates_copied_exact), n(r.templates_other_old), n(r.templates_new), "是" if r.new_and_no_copy_subset else "否"] for r in src.itertuples()]
    unseen = src[src.no_copy_subset]
    need((unseen.hist_sets.sum() == 1) and (unseen.m0_sets == 1).all() and len(src) == 8, "eight strict targets, the three out of reach for Copy5 come from M0 but for one set")
    sname = {"all_targets": "122 个目标等权（主口径）", "function_equal": "按函数等权", "binary_equal": "相同二进制先平均", "applicable_104_targets": "去掉 18 个写入、建表目标", "gclean": "Gclean，严格条件重算", "matched_slots_S": "合格名额数拉平后的严格覆盖",
             "same_budget": "执行预算拉平", "same_budget_full_veto": "执行预算拉平，另加全域误报否决"}
    both = {k: sen[(sen.left == "Hist") & (sen.right == k)].set_index("check") for k in ("Copy5", "M0")}
    sens = [[v, *(f"{s(both[k].estimate[q])}（{span(both[k].ci_low[q], both[k].ci_high[q])}）" for k in ("Copy5", "M0"))] for q, v in sname.items()]
    mm = both["M0"].loc["matched_slots_S"]
    need(mm.estimate < 0 < mm.ci_high, "with equal valid slots the gain over M0 is gone")
    share = float(re.search(r"comparable share ([0-9.]+)", mm.note).group(1))
    sh = {k: b.row("h_shared_support", left="Hist", right=k) for k in ("Copy5", "M0")}
    shared = [[f"Hist 对 {k}", *(f"{n(r[f'{m}_both_per_1000'], 2)} / {n(r[f'{m}_left_only_per_1000'], 2)} / {n(r[f'{m}_right_only_per_1000'], 2)}" for m in "DRO"), n(r.targets_with_common_O), f"{pc(r.Y_rate_left)} 对 {pc(r.Y_rate_right)}"] for k, r in sh.items()]
    b2 = b.csv("h_b2_cases").set_index("view")
    bname = {"history_arms": "原样，五个历史组", "without_c93ada": "去掉 `c93ada823031`", "without_templates_of_046_cards": "去掉 `#046` 卡涉及的模板", "without_batches_with_046_card": "去掉含 `#046` 卡的批次", "one_target_per_binary": "每个二进制只留一个目标", "M0": "M0"}
    b2r = [[bname[k], n(r.comparisons), f"{n(r.b2_O)} 对 {n(r.c_O)}", f"{n(r.b2_Y)} 对 {n(r.c_Y)}", f"{n(r.b2_S)} 对 {n(r.c_S)}", f"{n(r.b2_union_S)} 对 {n(r.c_union_S)}"] for k, r in b2.iterrows()]
    h0, h1, hb = b2.loc["history_arms"], b2.loc["without_c93ada"], b2.loc["without_batches_with_046_card"]
    need(h0.b2_S == h1.b2_S and h1.b2_O < h0.b2_O and h0.b2_union_S == h0.c_union_S and hb.b2_O + hb.c_O == 0, "the extra change in B2 comes from one template and does not become strict coverage; without the batches nothing can be compared")
    gb = b.csv("g_between")
    gg = [[k, p, *(s(gb[(gb.cohort == k) & (gb.left == "Hist") & (gb.right == p) & (gb.strategy == "R") & (gb.metric == m)].difference.iloc[0]) for m in "ROS")] for k in ("G14", "G5V", "G7T") for p in ("Copy5", "M0")]
    need(all(float(r[-1].replace("−", "-")) == 0 for r in gg), "no strict difference on the new inputs")
    costs, miss = b.csv("costs").set_index("step"), b.js("missing")
    need(miss["h_cells_not_measured"] == 0 and miss["h_count_shards"]["expected"] == miss["h_count_shards"]["observed"], "H is complete")
    need(not uns["pairs_that_could_turn_strict"], "the unstable program cannot hide a strict pass")
    al = {k: rates.alarm_rate[k] for k in ("Hist", "Copy5", "M0")}
    ex = b.csv("h_exits").set_index("group")
    return f"""# 3.5H　历史帮助了哪个阶段

**一句话回答：历史让模型写出更多合格、可判定、能经过的关系，但到“能区分”这一步收益就没了，而且不如直接照抄。** 严格覆盖：历史生成 {n(cp["S"].left_value, 2)}%，直接复用提示里展示的 5 个成功模板 {n(cp["S"].right_value, 2)}%，无历史 {n(m0["S"].right_value, 2)}%。主读数（历史生成 − 直接复用）是 **{s(cp["S"].difference)} 个百分点（95% 区间 {ci(cp["S"])}）**。没有一个目标是只靠新写出的结构才覆盖的。

协议 `{c.SPEC}`。对 3.5 已冻结结果的回顾性比较，没有模型请求，没有新候选。

- **Copy5**：把同一批提示里 8 张成功卡的模板去重后剩 6–7 个，枚举所有“取 5 个”的组合，每个组合都完整评分再平均。它不需要调用模型。
- **历史生成（Hist）**：M1–M5 五组各自的五名额结果等权平均，不是 25 个名额的并集。
- 分母：G122 的 122 个目标、21 个函数、112 个二进制，每个目标只用留出它的那一折，3 次重复。目标等权；区间按整函数抽样 10,000 次。

## 1　收益在哪一层出现，在哪一层消失

{table(["阶段", "M0", "历史生成", "Copy5", "历史 − M0（95% 区间）", "历史 − Copy5（95% 区间）"], stage)}

**相对 M0：**
- **第一次出现在最前面的合格率。** M0 的 15 次请求里有 {pc(1 - rates.requests_with_any["M0"], 0)} 一个合格候选都没有，历史组没有这种情况；按目标加权的合格名额是 {n(m0["slots"].left_value, 2)} 对 {n(m0["slots"].right_value, 2)}。
- 收益带到可判定和经过；到“输出有变化”时区间已跨 0。
- **在原始 Hit 这一层消失**（{s(m0["Y"].difference)}），严格覆盖只差 {s(m0["S"].difference)} 个百分点，区间跨 0。
- 把两边的合格名额数拉平（只能用 M0 至少有一个合格候选的 {pc(share, 0)} 配对），严格覆盖差变为 {s(mm.estimate)} 个百分点。也就是说，历史带来的是“写得对”，没有看到“选得准”。

**相对 Copy5：哪一层都没有出现过收益。** 每一层的点估计都低于直接复用；经过和原始 Hit 两层的区间上端略过 0，其余各层整个区间都在 0 以下。

可读性检查：严格覆盖有差异的只有 {n(cp["S"].n_nonzero_targets)} 个目标、{n(cp["S"].n_nonzero_functions)} 个函数，刚好够给区间；逐个去掉函数，差值在 {span(cp["S"].loo_min, cp["S"].loo_max)} 之间，符号不变。122 个目标的 {s(cp["S"].difference)} 个百分点相当于每轮少覆盖约 {n(abs(cp["S"].difference) * 122 / 100, 1)} 个目标。

## 2　各组明细

{table(["组", "合格名额", "至少 1 个合格", "可判定", "经过", "变化", "Hit", "经过 / 可判定", "变化 / 经过", "Hit / 变化", "严格，%", "覆盖过的目标"], arms)}

- “可判定、经过、变化、Hit”都是每千个已分配输入里，五个名额至少有一个做到的次数。“变化 / 经过”要求是同一个候选。“覆盖过的目标”是各次重复的并集，Copy5 的是所有取法的并集，不能直接比大小。
- 有 19 个目标的变异位置对不上计数，经过与否未知，表里按“未经过”计；全部算经过时，历史、M0、Copy5 分别是每千输入 {n(rates.R_high_per_1000["Hist"], 0)}、{n(rates.R_high_per_1000["M0"], 0)}、{n(rates.R_high_per_1000["Copy5"], 0)}，排序不变。
- 参考误报率：历史 {pc(al["Hist"], 2)}，M0 {pc(al["M0"], 2)}，Copy5 {pc(al["Copy5"], 2)}，没有触发预警。历史组的 {n(ex.pairs["Hist"])} 个候选与目标对里，有误报的 {n(ex.pairs_with_alarm["Hist"])} 对，严格通过 {n(ex.strict["Hist"])} 对。

## 3　预先规定的全部比较

{table(["问题", "比较", "合格名额", "经过", "变化", "Hit", "严格，百分点（95% 区间）", "有差异的函数"], contrast, left=2)}

- **生成本身没有增值**：M1 与 Copy5 用的材料最接近，M1 低 {n(abs(pair(b, "M1", "Copy5", "S").difference), 2)} 个百分点。
- **M4 的弱正向信号不是来自“经过”**：M4 − M3 的严格差是 {s(m4["S"].difference)}，经过只多 {n(m4["R"].difference, 1)}‰ 且区间跨 0。M4 照抄成功模板的名额是 {n(copied("M4"))}/{n(total("M4"))}，M3 是 {n(copied("M3"))}/{n(total("M3"))}；去掉照抄的名额后，两组严格覆盖都是 {n(m4n.strict_pct, 2)}%{"" if round(m4n.strict_pct, 6) == round(m3n.strict_pct, 6) else f"（M3 为 {n(m3n.strict_pct, 2)}%）"}。照抄得多，是与数据相符的解释，不是因果证明。
- 失败历史、真实配对、走法等级都没有看到清楚的作用；打乱对照与真实版本也分不开。这些辅助比较有差异的函数只有 2–4 个，只能当描述。

## 4　去掉直接复用还剩什么

{table(["组", "保留哪些名额", "合格名额", "空组合", "变化，每千", "Hit，每千", "严格，%", "严格保留"], reuse, left=2)}

去掉与本批成功模板相同的名额，历史组的严格覆盖只剩 {pc(kept["no_copy_exact"].strict_kept, 0)}；只留新结构，剩 {pc(kept["new_only"].strict_kept, 0)}。这里只是把名额拿掉，没有让模型重新生成，所以测的是结果依赖谁，不是“禁止照抄时模型会怎样”。

**8 个有过严格覆盖的目标，逐个看来源：**

{table(["目标", "历史，%", "Copy5，%", "M0，%", "照抄的模板", "其他旧模板", "新模板", "只靠新结构且 Copy5 做不到"], sources)}

- 新模板覆盖到的目标，Copy5 也都能覆盖。
- Copy5 覆盖不到的 {n(len(unseen))} 个（{names(unseen.target_id)}）都由 M0 的一个组合拿到，历史五组合计只有 {n(unseen.hist_sets.sum())} 个组合做到过。
- `{uns["target"]}` 会读未初始化的内存，同一查询放在别的查询后面时常报错。它在 H 里没有结果的 {n(uns["cells"])} 格已逐格单独重跑 {n(uns["repeats"])} 次：{n(uns["hits_alone"])} 格变成 Hit，但都属于已经通过的那一对，**没有一组的严格覆盖会因此改变**。

## 5　拉平条件后的结果

{table(["口径", "历史 − Copy5", "历史 − M0"], sens)}

每一行的区间各自独立抽样，所以主口径那行与开头的区间末位略有不同；主结论用开头的。

- 历史低于 Copy5，不是因为合格名额少（拉平后仍是 {s(main.estimate["matched_slots_S"])}），也不是因为执行预算不同。
- M0 那一列在拉平名额时，有 {pc(1 - share, 0)} 的配对因为 M0 没有合格候选而无法比较，没有计入这一行；主口径仍把它们算作 M0 得 0 分。

**共同输入上的比较**（每千输入，两边都有 / 只有历史 / 只有对方）：

{table(["比较", "可判定", "经过", "变化", "有共同变化的目标", "共同变化里的 Hit 率，历史对对方"], shared)}

在两边都引起变化的同一批输入上，历史的 Hit 率并不更高。这张表只用于诊断，条件本身受候选影响。

## 6　B2 特例与 `#046` 卡

3.5DE 里“从没上过卡的 B2 目标输出变化更多”的现象，逐模板拆开：

{table(["口径", "成对比较", "输出有变化，B2 对 C", "原始 Hit", "严格", "并集严格目标"], b2r)}

- 多出来的变化有 {n(h0.b2_O - h1.b2_O)} 个来自同一个模板 `c93ada823031`；去掉它后是 {n(h1.b2_O)} 对 {n(h1.c_O)}，严格结果不变。
- B2 多出的 {n(h0.extra_targets)} 个目标只对应 {n(h0.extra_binaries)} 个二进制，没有一个变成严格覆盖。
- **`#046` 的污染无法排除。** 去掉含它的批次后只剩 {n(hb.comparisons)} 对比较、{n(hb.targets)} 个目标，两边都没有变化，无法估计。只去掉模板，不能消除它在生成时的影响；真正的检验需要重新抽卡、重新生成。

## 7　新输入上的辅助检查（来自 3.5G 的随机选法）

{table(["队列", "历史对谁", "经过，每百输入", "变化，每百输入", "严格，百分点"], gg, left=2)}

换了新输入，三类候选的严格覆盖都是 0，没有看到历史的额外作用。

## 8　成本

Copy5 不需要模型请求。历史组的生成费已在 3.5 支付，本轮没有再次调用（{n(costs.logical_cells["model_requests"])} 次）。每个目标的逻辑执行量：历史 {n(rates.sides["Hist"])}，Copy5 {n(rates.sides["Copy5"])}，M0 {n(rates.sides["M0"])} 次。本轮为枚举 Copy5 的 195 个组合补测了 {n(costs.logical_cells["h_copy5"])} 格，这是研究开销，实际使用只需一个组合。

## 9　结论等级与限制

| 说法 | 等级 | 依据 |
|---|---|---|
| 历史提高合格率和适用机会 | **支持** | 合格名额 {n(m0["slots"].right_value, 2)} → {n(m0["slots"].left_value, 2)} |
| 历史驱动的生成比直接复用更有用 | **不支持** | {s(cp["S"].difference)}（{ci(cp["S"])}） |
| 直接复用比无历史更好 | **证据不足** | {s(pair(b, "Copy5", "M0", "S").difference)}（{ci(pair(b, "Copy5", "M0", "S"))}） |
| 继续扩展复杂记忆 | **暂缓投入** | 去掉照抄后只剩 {pc(kept["no_copy_exact"].strict_kept, 0)}，没有新结构独有的成功 |

- **最主要限制：** 严格覆盖极低，122 个目标里只有 8 个曾被任何一组覆盖，差值来自 {n(cp["S"].n_nonzero_targets)} 个目标。
- 区间不含模型重新生成、重新抽历史卡和换一批变异体的波动。
- 只有一个模型、一套提示模板。结论是“这次的历史生成没有超过直接复用”，不是“历史不可能有用”。

## 10　原始表与重算

公开表在 `phase3/results/{c.RESULTS.name}/`：`h_stage_rates.csv`、`h_paired.csv`、`h_shared_support.csv`、`h_novelty.csv`、`h_sources.csv`、`h_sensitivity.csv`、`h_b2_cases.csv`、`h_b2_pairs.csv`、`h_cells.csv`、`h_exits.csv`、`h_by_target.csv`、`h_roles.csv`、`h_unstable.csv`、`missing.json`。

{commands("# 宿主机", f"{ENTRY} h --stage portfolios", "# 容器 /work", f"{ENTRY} h --stage score --jobs 14 --resume", f"{ENTRY} h --stage trace --jobs 14 --resume", f"{ENTRY} replay --stage unstable", "# 宿主机", f"{ENTRY} analyze", f"{ENTRY} report", f"{ENTRY} verify")}
"""


def summary(b: Book) -> str:
    f, g, h = report_f.facts(b), report_g.facts(b), facts(b)
    main, more, strictish = (f["v"][k] for k in ("F24", "F_expand", "F_expand_never_misfires"))
    cp, m0, kept = h["cp"], h["m0"], h["kept"]
    gr, go, gs = (g["g"][k] for k in "ROS")
    rows = {r["row"]: r for r in h["d"]["rows"]}
    need(not rows["history_generation"]["met"] and rows["light_history_or_copy"]["met"] and rows["keep_the_deviating_side"]["met"] and not rows["input_conditions"]["met"], "decision rows behind the recommendation")
    top = f["win"].iloc[0]
    s1 = f["side"].loc["F24"]
    f14 = g["follow"][g["follow"].cohort == "G14"]
    miss = b.js("missing")
    need(not miss["groups_not_run"] and not miss["unfinished_shards"], "nothing left unmeasured")
    label = {"history_generation": ("H 同时优于 Copy5 和 M0，且达到 3 个百分点", "在新目标上验证历史生成"), "light_history_or_copy": ("H 的差异主要在合格率，或去复用后增益消失", "保留轻量示例与直接复用，暂缓复杂记忆"),
             "keep_the_deviating_side": ("F 在不同函数有保持一侧的严格获救，而 H 没有额外收益", "优先研究保留出错侧、选择有效对照"), "input_conditions": ("G 的 L 优于 R 和 V，并跨库增加严格覆盖", "优先研究输入条件"),
             "split_transmission_and_library": ("G 只提高经过、没提高变化，F 也缺机会", "分开处理观测和关系库"), "check_validator_and_preconditions": ("变化很多，但严格获救接近零，损失在误报或中性排除", "先查适用前提和验证器"),
             "more_independent_cases": ("结果高度集中", "先补有分辨力的独立案例")}
    need(set(label) == set(rows), "every decision row is shown")
    why = {"keep_the_deviating_side": "成立，依据是扩展库；主库为 0", "check_validator_and_preconditions": "成立，但损失只来自 1 条写死触发条件的关系", "split_transmission_and_library": "不成立：变化也提高了"}
    dec = [[label[k][0], why.get(k, "成立" if r["met"] else "不成立"), label[k][1]] for k, r in rows.items()]
    need(rows["check_validator_and_preconditions"]["met"] and not rows["split_transmission_and_library"]["met"] and rows["more_independent_cases"]["met"], "notes on the decision rows")
    return f"""# 3.5F、3.5G、3.5H 综合结论

**一句话回答：在能让程序出错的输入上，最可信的瓶颈是对照关系。** 关系的两侧一起给出偏离的结果，比较不出差别。多给经过变异位置的输入，得到的是更多这样的“一起错”；让模型读历史再写，平均还不如直接照抄历史。**下一轮只优先投入一项：给定一个查询，怎样选出会区分的关系。**

协议 `{c.SPEC}`。三项实验都只用已归档的变异和候选，模型请求 0 次，旧报告和旧评分没有改动。分项报告：[3.5F](3.5F_oracle_rescue.md)、[3.5G](3.5G_reach_intervention.md)、[3.5H](3.5H_memory_attribution.md)。

## 1　三个主读数

| 实验 | 问题 | 主读数 | 判断 |
|---|---|---:|---|
| F | 两侧一起出错时，换关系能否区分 | 主库 **{n(main.rescued_targets)}/24**；另表的扩展库 {n(more.rescued_targets)}/24 | 仅限案例 |
| G | 多经过变异位置，严格覆盖是否增加 | **{s(gs.difference)} 个百分点**（14 个目标） | 暂缓投入 |
| H | 历史生成是否优于直接复用 | **{s(cp["S"].difference)} 个百分点**（{ci(cp["S"])}，122 个目标） | 暂缓投入 |

三个数的分母不同，不能横向比大小。

## 2　为什么瓶颈是关系

1. **输入这一关可以打开，但后面没有跟上。** 按位置计数挑输入，每百个输入里经过的从 {n(gr.right_value, 1)} 升到 {n(gr.left_value, 1)}，输出有变化的从 {n(go.right_value, 1)} 升到 {n(go.left_value, 1)}，原始 Hit 仍是 0。历史、无历史、直接复用三类候选都一样。
2. **环境补上之后，差的也是关系。** 5 个虚拟表目标换到虚拟表上，随机输入就大多能经过；五名额组合一个都没打中，而旧库里有 {n(len(g["hits"]))} 条关系在每种选法下都能严格覆盖全部 5 个。这 {n(len(g["hits"]))} 条关系没有进入任何一组五名额。
3. **同一个输入、同一条出错的 SQL，换对关系就能区分。** 扩展库在 {n(more.fixed_side_targets)} 个目标、{n(more.fixed_side_functions)} 个函数上做到了。反过来，主库里保住一侧再换另一侧，{pc(s1.triples_F2 / s1.shared_triples)} 的尝试仍然一起偏离，随便换没有用。
4. **历史没有教会选关系。** 历史组的好处停在合格率和适用机会；去掉照抄的模板，严格覆盖只剩 {pc(kept["no_copy_exact"].strict_kept, 0)}；没有一个目标只靠新结构覆盖。救回扩展库 {n(more.rescued_targets)} 个目标的 {n(len(f["win"]))} 条关系从没出现在历史卡上。

**是没选中，还是库里没有？两种都有。** 已有的关系就能区分 F 的 {n(more.rescued_targets)} 个目标和 G 的 5 个虚拟表目标，只是没被选进五名额；F 其余 {n(main.targets - more.rescued_targets)} 个目标，测过的关系都不行，其中 {n(more.targets - more.comparable_targets)} 个在扩展库里连可比较的机会都没有。先做“选”，因为它不用造新关系就能检验。

适用范围：在全部 122 个目标上，最大的数量损失仍是“没经过”（3.5E）。这里说的是经过之后的瓶颈，以及三项干预里唯一得到新严格成功的是换关系。

## 3　各方向的投入决定

| 方向 | 决定 | 依据 |
|---|---|---|
| 给定查询选对照关系 | **仅限案例，列为下一轮唯一优先项** | {n(more.fixed_side_targets)} 个目标、{n(more.fixed_side_functions)} 个函数；{n(top.rescued_targets)} 个靠同一条关系，去掉它剩 {n(strictish.rescued_targets)} 个 |
| 历史驱动的关系生成、复杂记忆 | **暂缓投入** | 比直接复用低 {n(abs(cp["S"].difference), 2)} 个百分点，没有新结构独有的成功 |
| 直接复用展示过的成功模板 | **保留为便宜的基线** | {n(cp["S"].right_value, 2)}% 对无历史 {n(m0["S"].right_value, 2)}%，相对无历史的优势证据不足（{ci(pair(b, "Copy5", "M0", "S"))}） |
| 位置引导选输入 | **暂缓投入** | 严格覆盖没有增加；而且真实测试里不知道变异位置 |
| 放宽验证规则 | **不做** | 中性检查排除的是 1 条写死触发条件的关系 |

按方案的判读表逐行核对：

{table(["证据组合", "本轮是否成立", "方案给的建议"], dec, left=3)}

多行同时成立时，方案要求先看独立的严格成功。本轮新增的严格成功只来自“换关系”，所以选它。方案的原话是“保留已偏离的一侧”，但真实测试里看不到哪一侧偏离，所以下一轮要检验的是不看参考答案也能执行的选法。

## 4　下一轮的最小实验

**问题：只看查询文本，能不能选出会区分的关系？** 选的时候不看变异体，也不看“两侧一起错”的标记，因为真实测试里看不到它。

1. 先写好选关系的规则并锁定。候选规则：按查询涉及的语义（数值转换、排序规则、连接、聚合等）匹配关系检查的性质。这个想法来自 F 的三条关系，目前没有检验过。
2. **第一步很便宜，不用模型：** 把规则选出的五条关系放到 G 的新输入上。G14 有 {n(len(f14))} 个目标在那里出现了“一起错”，F 里成功的三条关系没有在这些输入上测过。
3. 对照用两组：Copy5，以及从同一关系库随机取五条。
4. 再换到从没用过的函数上做一次。G14 出现“一起错”的只有 `computeNumericType` 和 `sqlite3AtoF`，与 F 的成功函数相同，第一步通过只能说明换输入仍有效，不能说明换函数有效。

**什么结果会推翻这个建议：**
- 那三条关系在 G14 的新输入上严格成功为 0：说明 F 的成功依赖旧输入，这条线索不成立。
- 按语义选的五条不比随机五条或 Copy5 多覆盖目标：说明关系库里有能用的关系，但没有办法事先选出来，应转去做新关系的生成。
- 新函数上一起错的输入换遍全库都不能区分：瓶颈是库里缺关系，不是选择。
- 重新抽卡、重新生成后，历史组出现 Copy5 做不到的新结构成功，并在至少 5 个函数上有差异：历史生成应重新提上来。

## 5　需要一起看的限制

- **成功集中。** F 的 24 个目标只有 3 个函数，是按旧结果挑的；{n(top.rescued_targets)} 个成功靠同一条关系，而它在 `{top.misfire_databases}` 上有 {n(top.reference_misfires)} 处参考误报。
- F 的主库结果是 0/24，扩展库是预先锁定的另一张表。建议建立在扩展库上，强度是“值得做一次小实验”，不是“已经证实”。
- G 的虚拟表目标只有 1 个函数；7 个 G7T 目标一经过就报错，比较结果的关系对它们无效，应改用报错检查。
- H 的差值来自 {n(cp["S"].n_nonzero_targets)} 个目标；区间不含重新生成和重新抽历史的波动；`#046` 卡的污染排除不了。
- `{h["uns"]["target"]}` 结果不稳定，逐格复查后不影响任何结论，但以后不宜再当覆盖目标。
- “经过”是参考版上的计数，没有观测变异程序内部状态。

## 6　完整性与重算

F、G、H 的评分格和计数全部测完，缺测 0，没有未完成的分片。G 有 {n(miss["g_target_databases_dropped"])} 个（目标，库）组合因变异版建库结果不同，对所有选法一起剔除。锁定之后的每次代码改动和理由在 `amendments.json`；旧文件哈希、独立复算、重新生成逐字节比较的结果在 `verify.json`。

{commands("# 宿主机，读已完成的分片重算全部表和报告", f"{ENTRY} analyze", f"{ENTRY} report", f"{ENTRY} verify")}

从头执行的顺序见方案第 8 节和各分项报告末尾；公开表在 `phase3/results/{c.RESULTS.name}/`，逐行判定在 `decision.json`。
"""
