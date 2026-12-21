"""The 3.5D1 report: cards, new inputs, new mutants, held-out functions."""
from __future__ import annotations

from . import common as c
from .report_d2 import NA, commands, csv, f, i, js, need, pc, rng, s, table

LEVEL = {"B1": "B1　同变异体新输入", "B2": "B2　同函数新变异体", "B2_never_card_binary": "B2 严格口径：二进制从未上过任何一批的卡"}


def paired(level: str, arm: str = "history", metric: str = "strict"):
    x = csv("d1_target_paired")
    return x[(x.level == level) & (x.arm == arm) & (x.metric == metric)].iloc[0]


def same_candidate(level: str, arm: str, metric: str = "portfolio_hit", support: str = "all"):
    x = csv("d1_candidate_paired")
    return x[(x.level == level) & (x.arm == arm) & (x.metric == metric) & (x.support == support)].iloc[0]


def cards(arm: str = "history_mean", subset: str = "all"):
    x = csv("d1_card_controls")
    return x[(x.arm == arm) & (x.subset == subset)].iloc[0]


def link(arm: str = "history", metric: str = "hit"):
    x = csv("d1_card_to_b1")
    return x[(x.arm == arm) & (x.metric == metric)].iloc[0]


def by_function(level: str, arm: str = "history", metric: str = "strict"):
    x = csv("d1_by_function")
    return x[(x.comparison == "same_target") & (x.level == level) & (x.arm == arm) & (x.metric == metric)]


def ci(r) -> str:
    return rng(r.ci_low, r.ci_high) if r.n_functions >= c.FROZEN["min_functions"] else "函数不足 5 个，不给"


def d1() -> str:
    a, m0, sub = cards(), cards("M0"), cards(subset="without_context_dependent_mutant")
    labels, probe = js("d1_label_check"), js("d1_label_probe")
    b1, b2, strict = paired("B1"), paired("B2"), paired("B2_never_card_binary")
    n1, n2, n3 = (paired(k, "history_minus_M0") for k in LEVEL)
    lk = link()
    sup = csv("d1_support").set_index("level")
    bad = list(probe["mutants_differing"])
    fixed_units = [u for u in probe["units"] if len(u["alone"]) == 1]
    restored = [u for u in fixed_units if set(u["in_context"]) == {u["label"]}]
    need(len(restored) == len(fixed_units) == probe["units_differing"] - 1, "every constant unit returns to its label in the original order")
    # complement of the strict level: the same mutant was a card in some other batch
    left, right, pairs = (int(b2[k] - strict[k]) for k in ("left_numerator", "right_numerator", "denominator"))
    fn2 = by_function("B2").set_index("function")
    own = csv("e_pair_exits").set_index(["domain", "scope"]).loc[("A", "all")]
    need(own.alarm_veto == 0 and own.not_confirmed + own.neutral_rule + own.strict == own.raw_hit, "no card hit is lost to a reference alarm")
    inr = fn2.loc["impliesNotNullRow"]
    coll = csv("e_pair_exits").set_index(["domain", "scope"]).loc[("B2", "sqlite3ExprCollSeq")]
    need(coll.strict == 0 and coll.neutral_rule + coll.alarm_veto == coll.raw_hit, "ExprCollSeq raw hits all end in the two exclusions")
    need(labels["archive_outcome_equal"] == 240 and probe["side_texts_missing"] == 0 and len(bad) == 1, "labels map back and one mutant explains the rest")
    need(probe["scored_cells"]["different"] == 0, "scored targets do not depend on the batch")
    need(a.raw_hit / a.cards < 0.5 and a.hit_after_removal < a.raw_hit / 2, "fewer than half the cards, most of it direct reuse")
    need(b1.ci_low > 0 and b1.loo_min > 0 and paired("B1", "M0").difference_pp == 0, "B1 above C and M0 flat")
    need(b2.n_functions == 3 and (fn2.difference_pp.abs() > 1).sum() == 1 and left == inr.left_numerator, "B2 strict gain comes from impliesNotNullRow only")
    need(abs(n3.difference_pp) < 0.5 and abs(strict.difference_pp) < 0.5, "no gain on never-card mutants")
    need(lk.ci_high < 0, "per-input hit rate drops from A to B1")
    need(same_candidate("B2_never_card_binary", "history").estimate_per_1000 < 0, "fixed candidates do no better on never-card mutants than on held-out targets")
    need(all(same_candidate(k, "old32").estimate_per_1000 * same_candidate(k, "history").estimate_per_1000 > 0 for k in LEVEL), "old panel points the same way on every level")
    support = [[LEVEL[k], i(r.batch_targets), i(r.targets), i(r.binaries), i(r.functions), r.targets_by_function.replace(";", "，"), f"{f(r.C_reused_by_batches_mean, 1)}（最多 {i(r.C_reused_by_batches_max)}）"]
               for k in LEVEL for r in [sup.loc[k]]]
    arms = [[x, i(r.defined), i(r.raw_hit), i(r.strict), i(r.own_success_in_portfolio), i(r.hit_after_removal), i(r.hit_after_struct_removal), f"{i(r.requests_without_hit)} / 15"]
            for x in c.ARMS for r in [cards(x)]]
    arms.append(["**五个历史组平均**", f(a.defined, 1), f"**{f(a.raw_hit, 1)}**", f(a.strict, 1), f(a.own_success_in_portfolio, 1), f"**{f(a.hit_after_removal, 1)}**", f(a.hit_after_struct_removal, 1), f"{i(a.requests_without_hit)} / 75"])
    roles = [[name, f(a[f"hit_by_{k}"], 1), f(a[f"hit_by_struct_{k}"], 1)] for k, name in
             (("success_only", "本批展示过的成功模板"), ("success_and_failure", "成功、失败两侧都展示过"), ("failure_only", "只作为失败展示过"),
              ("other_old", "其他旧模板"), ("new", "旧目录里没有的新模板"), ("unknown", "无法归类"))]
    bridge = [[x if x != "history" else "**五个历史组平均**", pc(r.A_rate), pc(r.B1_rate), s(100 * r.estimate, 1), rng(100 * r.ci_low, 100 * r.ci_high, 1), pc(link(x, "changed").A_rate), pc(link(x, "changed").B1_rate)]
              for x in ("M0", *c.HIST, "history") for r in [link(x)]]
    main = []
    for k in LEVEL:
        for arm, name in (("history", "五个历史组"), ("M0", "M0（无历史）"), ("history_minus_M0", "净差（历史 − M0）")):
            r = paired(k, arm)
            main.append([LEVEL[k].split("　")[0].split("：")[0] + "，" + name, NA if arm.endswith("M0") and arm != "M0" else f"{i(r.left_numerator)} / {i(r.denominator)}", NA if arm == "history_minus_M0" else f"{i(r.right_numerator)} / {i(r.denominator)}",
                         pc(r.left_rate_pp / 100) if arm != "history_minus_M0" else NA, pc(r.right_rate_pp / 100) if arm != "history_minus_M0" else NA, f"**{s(r.difference_pp)}**", ci(r), rng(r.loo_min, r.loo_max), f"{i(r.n_nonzero_functions)} / {i(r.n_functions)}"])
    cells = [[LEVEL[k].split("　")[0].split("：")[0] + "，" + {"strict": "严格覆盖", "raw": "原始命中"}[m], i(r.both), i(r.only_left), i(r.only_right), i(r.neither), i(r.left_from_unshared), i(r.right_from_unshared), f"{i(r.targets_with_difference)} / {i(r.targets)}", s(r.difference_pp)]
             for k in LEVEL for m in ("strict", "raw") for r in [paired(k, metric=m)]]
    funcs = []
    for k in ("B1", "B2"):
        raw, zero = by_function(k, metric="raw").set_index("function"), by_function(k, "M0").set_index("function")
        for fn, r in by_function(k).set_index("function").iterrows():
            funcs.append([f"{k}，`{fn}`", i(r.targets), f"{i(r.left_numerator)} 对 {i(r.right_numerator)}（共 {i(r.pairs)}）", s(r.difference_pp), s(zero.difference_pp[fn]), f"{i(raw.left_numerator[fn])} 对 {i(raw.right_numerator[fn])}", s(raw.difference_pp[fn])])
    arm_rows = [[x, *(f"{s(paired(k, x).difference_pp, 1)}" for k in LEVEL), *(f"{i(paired(k, x).left_numerator)} 对 {i(paired(k, x).right_numerator)}" for k in ("B1", "B2"))] for x in c.ARMS]
    robust = [[LEVEL[k].split("　")[0].split("：")[0], s(r.difference_pp), s(r.target_equal_pp), s(r.binary_equal_pp), s(r.rep_first_pp)] for k in LEVEL for r in [paired(k)]]
    fixed = []
    for k in LEVEL:
        for arm, name in (("history", "本轮五名额"), ("M0", "M0 五名额"), ("old32", "32 个旧模板（参照）")):
            r, z = same_candidate(k, arm), same_candidate(k, arm, "portfolio_changed")
            fixed.append([LEVEL[k].split("　")[0].split("：")[0] + "，" + name, f(r.left_per_1000, 1), f(r.right_per_1000, 1), f"**{s(r.estimate_per_1000, 1)}**", rng(r.ci_low_per_1000, r.ci_high_per_1000, 1) if r.n_functions >= 5 else "函数不足 5 个，不给",
                          s(z.estimate_per_1000, 1), s(same_candidate(k, arm, support="two_shared_dbs").estimate_per_1000, 1), pc(same_candidate(k, arm, "candidate_hit").codefined_share, 0)])
    single = [[LEVEL[k].split("　")[0].split("：")[0], f(r.left_per_1000, 1), f(r.right_per_1000, 1), s(r.estimate_per_1000, 1), s(z.estimate_per_1000, 1), pc(o.both_only_F1_share, 0)] for k in LEVEL
              for r, z, o in [(same_candidate(k, "history", "candidate_hit"), same_candidate(k, "history", "candidate_changed"), same_candidate(k, "old32"))]]
    t = csv("d1_transitions").pivot_table(index=["level", "from_right"], columns="to_left", values="cells")
    moves = [[f"{k}，留出目标为 {o}", *(i(t.loc[(k, o), z]) for z in ("F1", "F2", "Hit"))] for k in ("B1", "B2") for o in ("F1", "F2", "Hit")]
    need(t.loc[("B1", "Hit"), "Hit"] == 0 and t.loc[("B2", "Hit"), "Hit"] == 0, "no template hits both targets on one input")
    shift = csv("d1_clean_shift").set_index("arm").loc["all_arms_union"]
    need(shift.strict_lost == 0 and shift.strict_gained == 0, "dropping card databases keeps strict coverage")
    ov = js("replay_summary")
    return f"""# 3.5D1　候选自身能力与跨函数差距

**一句话回答：能力在离开历史样本时就大幅消失，不是到了陌生函数才消失。** 给模型看 8 张历史卡，五个名额平均只命中其中 {pc(a.raw_hit / a.cards, 0)}，去掉直接照搬本批成功模板的候选后剩 {pc(a.hit_after_removal / a.cards, 0)}。同一个变异体换一批输入，单个输入的命中率从 {pc(lk.A_rate)} 降到 {pc(lk.B1_rate)}。换到同一函数里**从未上过卡**的变异体，严格覆盖与完全陌生的函数没有差别（{s(strict.difference_pp)} 个百分点，无历史的 M0 是 {s(paired("B2_never_card_binary", "M0").difference_pp)}）。

协议 `{c.SPEC}`，回顾性诊断。没有模型请求，没有新模板；只在已冻结的模板、人工变异体和归档输入上补测了 {i(ov["events"]["observed"])} 个缺失格。

## 1　四个层级和支持度

A 是本批 8 张历史卡的原输入；B1、B2、C 都只用去掉全部卡片数据库后的 {i(js("plan_lock")["denominators"]["Gclean_inputs"])} 个输入（Gclean，122 个目标全部保留）。C 是同一个目标在它原来被留出的那一折里的五名额组合。

{table(["层级", "批次 × 目标", "目标", "二进制", "函数", "目标按函数分布", "每个 C 结果被引用次数"], support)}

另有 {i(sup.loc["alias"].batch_targets)} 个批次 × 目标只是同一二进制换了名字（alias），不计入 B2。**B2 只有 3 个函数，任何方向都只能说是这三个函数上的现象。**

补测前抽查 1,000 个新旧重叠格，八类状态 {i(ov["overlap"]["equal"])}/1,000 一致。122 个目标各抽若干格单独重跑，{i(probe["scored_cells"]["cells"])} 格全部与批量执行一致。

## 2　A：连历史样本都只命中四成

**历史标签本身可信。** 240 个标签（120 成功、97 个 F1、23 个 F2）全部能按原子对映射回旧档，展开文本逐字相同。重新执行时 {i(labels["remeasured_equal"])} 个相同，{i(labels["remeasured_different"])} 个不同（其中成功标签 {i(probe["success_labels_differing"])} 个），全部属于 `{bad[0]}`。涉及的 {i(probe["units_differing"])} 个不同单元中，{len(fixed_units)} 个单独跑 {i(probe["repeats"])} 次结果恒定但与标签不同，把旧批次的查询按原顺序整批重放两遍后，{len(restored)} 个全部回到原标签；另外 1 个单独跑时结果就不固定。所以这是该变异体的输出受同一进程里先前查询影响，不是映射错误；它不在 G122 里，不影响 B1、B2、C。去掉它占的 {i(probe["cards_on_those_mutants"])} 个卡位后，下面的结论不变（平均命中 {f(sub.raw_hit, 1)}/{i(sub.cards)}，去掉直接复用后 {f(sub.hit_after_removal, 1)}）。

每组 120 个卡位，数字是“至少一个名额做到”的卡数：

{table(["组", "可判定", "原始命中", "严格确认", "组合里含该卡的成功模板", "去掉本批成功模板后仍命中", "再去掉同结构后仍命中", "一张都没命中的请求"], arms)}

- M0 没看过任何历史，只命中 {i(m0.raw_hit)} 张，严格确认 {i(m0.strict)} 张。A 层的命中确实来自历史。
- 命中的卡里没有一张受参考误报影响。原始命中与严格确认之间的差来自复现确认和中性样本规则。
- 命中靠什么模板（五组平均卡数，同一张卡可被多类命中）：

{table(["来源", "按精确模板", "按结构"], roles)}

## 3　A → B1：同一批、同一变异体，只换输入

单个输入上“五个名额至少一个原始命中”的概率。A 按实际卡位平均，B1 库内输入等权、库等权，再按目标、函数等权。

{table(["组", "A 历史卡", "B1 新输入", "差（百分点）", "95% 函数簇区间", "A 有输出变化", "B1 有输出变化"], bridge)}

输出变化率同步下降，所以不是“变了但区分不出来”，而是换了输入以后多数时候连输出都不再变。**但 A 的卡本来就是从有成功记录的输入里挑出来的，这个落差里有一部分是挑选造成的，不能单凭它断言过拟合。**

## 4　主对照一：同一目标、同一批输入，换候选来源

左边用见过该变异体（B1）或该函数（B2）的批次的五名额，右边用该目标原来留出折的五名额（C），同组、同重复号配对。每行先在批次、目标内平均，再目标等权、函数等权。

{table(["层级，组", "左侧严格覆盖", "C 严格覆盖", "左侧比例", "C 比例", "差（百分点）", "95% 函数簇区间", "去掉任一函数", "非零函数"], main)}

“比例”按函数等权，与左边的原始计数口径不同。

{table(["层级，读数（五个历史组合计）", "两侧都有", "只左侧", "只 C", "都没有", "左侧来自独有候选", "C 来自独有候选", "有差别的目标", "差（百分点）"], cells)}

按函数拆开（五个历史组）：

{table(["层级，函数", "目标", "严格：左对 C", "严格差", "M0 严格差", "原始：左对 C", "原始差"], funcs)}

- **B1**：方向稳定，M0 为零，{i(b1.n_nonzero_functions)}/6 个函数非零。去掉 `selectInnerLoop`（1 个目标）后从 {s(b1.difference_pp, 1)} 降到 {s(b1.loo_min, 1)}，所以幅度很依赖单个目标。
- **B2 的 {s(b2.difference_pp)} 全部来自 `impliesNotNullRow` 的 {i(inr.targets)} 个目标。** 这两个变异体在别的批次里都当过历史卡，也就是早就知道旧模板打得中。把 B2 拆成两半：在别的批次上过卡的 {i(sup.loc["B2"].targets - sup.loc["B2_never_card_binary"].targets)} 个目标，左侧 {left}/{pairs}、C {right}/{pairs}；从没上过卡的 {i(strict.targets)} 个目标，左侧 {i(strict.left_numerator)}/{i(strict.denominator)}、C {i(strict.right_numerator)}/{i(strict.denominator)}，净差 {s(n3.difference_pp)}。
- `sqlite3ExprCollSeq` 在 B1、B2 都有原始命中的增加，但严格覆盖一个都没有：B2 的 {i(coll.raw_hit)} 个原始命中对里，{i(coll.neutral_rule)} 个被中性样本规则排除（最普通的样本也能触发该变异体），{i(coll.alarm_veto)} 个被参考误报否决。

各组（严格覆盖差，百分点）：

{table(["组", "B1 − C", "B2 − C", "B2 严格口径 − C", "B1 次数", "B2 次数"], arm_rows)}

B2 一列各组相差很大，因为只有 3 个函数、实际只有 2 个目标在变；不能用来给各组排名。换聚合口径：

{table(["层级（五个历史组）", "函数等权", "目标等权", "同二进制先合并", "同一重复先平均"], robust)}

## 5　主对照二：同一组候选、同一批输入，换目标

固定批次 b 的五个名额，把 B1 或 B2 的目标与本批留出折的每个目标放在共同输入上比较（每千个输入至少命中一次）。

{table(["层级，候选", "B 目标", "留出目标", "差", "95% 函数簇区间", "有输出变化的差", "至少两个共同库时的差", "单模板共同可判定"], fixed)}

单个模板、只看两侧都可判定的输入（每千次）：

{table(["层级", "B 目标命中", "留出目标命中", "命中差", "输出变化差", "旧模板在两侧都只见 F1 的输入"], single)}

同一模板、同一输入在两个目标上的状态（五个历史组的模板去重，列是 B 目标的状态）：

{table(["层级", "F1", "F2", "Hit"], moves)}

没有任何一个模板在同一输入上同时命中两边的目标。

**旧模板在三个层级上都与本轮候选同方向。** 上过卡的变异体对旧模板同样容易，从没上过卡的变异体对旧模板同样难。所以“换目标后变差”里有很大一部分是目标本身难度不同，不能归给“没见过这个函数”。

## 6　按预先写好的判读表

| 层级 | 固定目标的优势 | 固定候选的优势 | 判读 |
|---|---|---|---|
| B1 | 有（{s(b1.difference_pp, 1)}，M0 为 {s(paired("B1", "M0").difference_pp, 1)}） | 有（每千次 {s(same_candidate("B1", "history").estimate_per_1000, 1)}） | 看过这个变异体的案例确有帮助，同时这些目标本身更容易 |
| B2 全部 | 有（{s(b2.difference_pp, 1)}，M0 为 {s(paired("B2", "M0").difference_pp, 1)}） | 有（每千次 {s(same_candidate("B2", "history").estimate_per_1000, 1)}） | 只有一个函数、两个早知可命中的目标在支撑，属于探索性线索 |
| B2 严格口径 | 无（净差 {s(n3.difference_pp, 2)}） | 无（每千次 {s(same_candidate("B2_never_card_binary", "history").estimate_per_1000, 1)}） | 两侧都接近零；能力不足与观测不足分不开，也不能说“没有迁移损失” |

## 7　删掉卡片数据库有没有让 C 变差

八组合起来，完整 G122 输入上严格覆盖 {i(shift.strict_full)} 个目标，Gclean 上仍是 {i(shift.strict_clean)} 个，没有丢失或新增；原始命中从 {i(shift.raw_full)} 个降到 {i(shift.raw_clean)} 个。C 的低覆盖不是删库造成的。

## 8　限制

- G122 排除了六个基线已经命中的变异体，所以 B1、B2、C 都偏难。B1 的目标全是历史卡，按“旧模板命中过”挑选，本身偏易。
- B1 与 B2 的函数不同：B1 有 6 个函数，B2 只有 3 个，且 22/30 个目标在 `sqlite3ExprCodeTarget`。两层的绝对值不能直接相减。
- 同一个 C 结果最多被 {i(sup.loc["B2"].C_reused_by_batches_max)} 个批次引用，不是独立样本；区间按整个函数重抽，只反映函数差异。
- 同重复号只用于配对，网关是否遵守随机种子未核实。没有重新抽历史，也没有重新生成。

## 9　重算

补测与标签核对在容器里跑，其余在宿主机：

{commands("plan", "replay --resume", "label_probe", "d1")}

结果表：`phase3/results/35de_v1/` 下的 `d1_support.csv`、`d1_card_controls.csv`、`d1_card_to_b1.csv`、`d1_target_paired.csv`、`d1_candidate_paired.csv`、`d1_transitions.csv`、`d1_by_function.csv`、`d1_leave_one_out.csv`、`d1_clean_shift.csv`、`d1_label_check.json`、`d1_label_probe.json`、`replay_summary.json`。独立路线复核见 `verify.json` 的 `separate_d1`。
"""
