"""Write the four reports. Numbers come from phase3/results/35de_v1 and, where cited, from the frozen 3.5 results."""
from __future__ import annotations

import argparse
import re

import pandas as pd

from . import common as c
from .report_d1 import by_function, cards, d1, link, paired, same_candidate
from .report_d2 import commands, csv, d2, f, i, js, need, pc, rng, s, swaps, table
from .report_e import VIRTUAL_ONLY, WRITE_ONLY, bound, e, rate, share, states


def earlier() -> dict:
    """The two earlier path results that question 6 refers to."""
    x = pd.read_csv(c.R35 / "comparisons.csv")
    row = x[(x.cohort == "G122") & (x.variant == "main") & (x.eligibility == "main") & (x.metric == "any_strict") & (x.contrast == "M5-M4")].iloc[0]
    text = (c.REPO_ROOT / "reports/phase3/3.3_divergence.md").read_text(encoding="utf-8")
    got = re.search(r"LL\(D\)/LL\(C\)=([\d.]+)，95% 区间 \[([\d.]+), ([\d.]+)\]", text)
    need(got and "Blind 无增益" in text, "3.3 conclusion wording")
    return dict(m5=row, ll=[pc(x) for x in got.groups()])


def summary() -> str:
    a, m0, lk, probe, labels = cards(), cards("M0"), link(), js("d1_label_probe"), js("d1_label_check")
    b1, b2, never = paired("B1"), paired("B2"), paired("B2_never_card_binary")
    net = paired("B2_never_card_binary", "history_minus_M0")
    n1, u1, reach = share("C", "N"), share("C", "U"), rate("C")
    through = sum(share("C", k).share_of_outcome for k in "SCP")
    main, st, back = swaps().loc["fail->Hit"], states(), csv("e_background_reach")
    old = csv("d2_old_panel").set_index(["group", "rule"])
    rs, w = js("e_rejection_summary"), earlier()
    write = back[back.function.isin(WRITE_ONLY)]
    dead = back[(back.state == "never_reached_full_scan")]
    silent = dead[~dead.old_reached]
    open_input = silent[~silent.function.isin([*WRITE_ONLY, VIRTUAL_ONLY])]
    n_virtual = int((silent.function == VIRTUAL_ONLY).sum())
    cm = csv("e_matched_tiers")
    cs = cm[(cm.source == "cluster_full") & (cm.left == "C") & (cm.right == "S")].iloc[0]
    b = bound("C")
    need(max(main.swap_candidate_per_1000, main.swap_input_per_1000) < 2, "both replacement rates below 2 per 1000")
    fn1, fn2 = (by_function(k).set_index("function") for k in ("B1", "B2"))
    raw1, raw2 = (by_function(k, metric="raw").set_index("function") for k in ("B1", "B2"))
    need(b.high < 0.5 and n1.share_of_outcome > 0.7, "reach is the first and largest loss")
    need(a.raw_hit / a.cards < 0.45 and abs(net.difference_pp) < 0.1, "cards and never-card wording")
    need(w["m5"].delta_pp < 0 and w["m5"].ci_high_pp > 0 and cs.hit_ci_low < 0 < cs.hit_ci_high, "path information has not turned into coverage")
    need(open_input.target_id.size + n_virtual + silent.function.isin(WRITE_ONLY).sum() + dead.old_reached.sum() == st["never_reached_full_scan"], "never-reached groups add up")
    seen = int(st["reached_in_sample"] + st["reached_in_full_scan"])
    stage = table(["分析域", "经过变异位置 / 可判定", "输出有变化 / 经过", "Hit / 输出有变化"],
                  [[n, f"{pc(x.low)}–{pc(x.high)}" if x.high > x.low else pc(x.low), pc(z.changed_rate), pc(z.hit_share_of_changed)]
                   for k, n in (("A", "A　历史卡原样本"), ("B1", "B1　同变异体新输入"), ("B2", "B2　同函数新变异体"), ("C", "C　留出函数")) for x, z in [(bound(k, "defined"), rate(k))]])
    head = table(["对照", "左侧", "C 或对侧", "差", "M0", "支持"], [
        ["A → B1，单输入命中率", pc(lk.A_rate), pc(lk.B1_rate), f"{s(100 * lk.estimate, 1)} 个百分点（{rng(100 * lk.ci_low, 100 * lk.ci_high, 1)}）", "0 → 0", "11 个目标，6 个函数"],
        ["B1 对 C，五名额严格覆盖", pc(b1.left_rate_pp / 100), pc(b1.right_rate_pp / 100), f"{s(b1.difference_pp, 1)} 个百分点（{rng(b1.ci_low, b1.ci_high, 1)}）", s(paired("B1", "M0").difference_pp, 1), "11 个目标，6 个函数"],
        ["B2 对 C，同上", pc(b2.left_rate_pp / 100), pc(b2.right_rate_pp / 100), f"{s(b2.difference_pp, 1)} 个百分点（3 个函数，不给区间）", s(paired("B2", "M0").difference_pp, 1), "30 个目标；差全部来自 1 个函数的 2 个目标"],
        ["B2 中从没上过卡的变异体对 C", pc(never.left_rate_pp / 100), pc(never.right_rate_pp / 100), f"{s(never.difference_pp, 2)} 个百分点", s(paired("B2_never_card_binary", "M0").difference_pp, 2), "23 个目标，2 个函数"]])
    return f"""# 3.5D1、3.5D2、3.5E 综合结论

**一句话回答：合格候选在留出函数上很少命中，首先是因为绝大多数执行根本没有经过被改动的代码。** 可判定但毫无变化的事件里，{pc(n1.share_of_outcome)} 没有经过记录，{pc(through)} 经过了仍无变化，{pc(u1.share_of_outcome)} 无法判定。经过之后也只有 {pc(reach.changed_rate)} 改变输出，其中 {pc(reach.hit_share_of_changed)} 能被区分。历史带来的能力基本只覆盖历史里出现过的那些变异体，没有看到它延伸到新变异体的证据。

协议 `{c.SPEC}`。这是看到 3.5A/B/C 结果之后提出的回顾性诊断：没有模型请求，没有新模板，3.5 的主评价和原报告不变。分项报告：[3.5D1](3.5D1_generalization.md)、[3.5D2](3.5D2_input_oracle.md)、[3.5E](3.5E_failure_stages.md)。

## 需要先知道的两件事

1. **G122 里有 {len(write)} 个目标（{pc(len(write) / 122, 0)}）不可能被现有形式的 Oracle 命中。** 它们的变异在删除、写入、建表代码里（`sqlite3DeleteFrom` {i((write.function == "sqlite3DeleteFrom").sum())} 个、`sqlite3GenerateConstraintChecks` {i((write.function == "sqlite3GenerateConstraintChecks").sum())} 个、`convertToWithoutRowidTable` {i((write.function == "convertToWithoutRowidTable").sum())} 个），而 Oracle 每侧只允许单条 SELECT，建库后的数据又与参考版相同。以前报告的覆盖率分母都含它们，组间差的方向不受影响。
2. **历史卡里有一个变异体的标签依赖执行上下文。** `{list(probe["mutants_differing"])[0]}` 占 {i(probe["cards_on_those_mutants"])}/120 个卡位，单独重跑有 {i(probe["success_labels_differing"])} 个成功标签不再出现，按旧批次原顺序重放又会回来。它不在 G122；去掉它不改变下面的结论。

## 1　连原历史成功样本都无法复现的占多少？去除直接复用后还剩多少？

- **旧标签**：120 个成功标签全部能映射回旧档；重跑 {i(labels["success_remeasured_equal"])} 个相同，{i(120 - labels["success_remeasured_equal"])} 个不同，全部来自上面那个变异体。没有映射错误。
- **本轮候选**：五个历史组平均只命中 {f(a.raw_hit, 1)}/120 张本批历史卡，也就是 **{pc(1 - a.raw_hit / a.cards, 0)} 的卡连原样本都没命中**；严格确认的是 {f(a.strict, 1)} 张。M0 命中 {i(m0.raw_hit)} 张。
- **去掉直接复用本批成功模板的候选后，剩 {f(a.hit_after_removal, 1)} 张（{pc(a.hit_after_removal / a.cards, 0)}）**；再去掉同结构的，剩 {f(a.hit_after_struct_removal, 1)} 张。
- 最主要限制：历史卡是按“有成功记录”挑出来的，这是最容易的条件。

## 2　同变异体换输入、同函数换变异体，哪一步下降更明显？

{head}

- **两步都降，但分界线不在“函数”，而在“这个变异体以前有没有被旧模板打中过”。** 在两层都出现的 `impliesNotNullRow` 上，B1 严格覆盖 {i(fn1.left_numerator["impliesNotNullRow"])}/{i(fn1.pairs["impliesNotNullRow"])}、B2 {i(fn2.left_numerator["impliesNotNullRow"])}/{i(fn2.pairs["impliesNotNullRow"])}，换变异体没有变差；但 B2 的这两个目标在别的批次里都是历史卡。从没上过卡的变异体上，优势消失（净差 {s(net.difference_pp)}）。
- **固定候选换目标的对照方向相同**：每千个共同输入，B1 目标比留出目标多命中 {f(same_candidate("B1", "history").estimate_per_1000, 1)} 次，B2 多 {f(same_candidate("B2", "history").estimate_per_1000, 1)} 次，B2 严格口径少 {f(-same_candidate("B2_never_card_binary", "history").estimate_per_1000, 1)} 次。旧模板在三层都同方向，说明很大一部分是目标本身难度不同。
- M0 在各层都接近零，没有同幅漂移。
- 最主要限制：B2 只有 3 个函数，只能当线索。

## 3　换候选、换输入，各有多少可比较机会？

- 共同可比的失败起点 {i(main.common_starts)} 个，覆盖全部 122 个目标；不可比 {i(main.not_comparable)} 个。
- 每千次替换变成 Hit：换候选 {f(main.swap_candidate_per_1000)}，换输入 {f(main.swap_input_per_1000)}，差 {s(main.diff_per_1000)}（{rng(main.diff_ci_low_per_1000, main.diff_ci_high_per_1000)}）。方向稳定，但绝对量太小，不足以说候选比输入更该负责。
- **{i(main.targets_neither)}/122 个目标两个方向都换不出 Hit，{i(swaps().loc["F1->O"].targets_neither)} 个连输出变化都换不出。**
- 没有看到超出随机打乱的“候选 × 输入”特殊匹配。
- 最主要限制：这是有限矩阵，不预测新模板的收益。

## 4　87 个只见 F1 的目标、19 个 F2 目标

87 个目标，本轮候选自己的执行证据：

{table(["状态", "目标", "能支持的解释"], [
    ["从未经过（全量扫描，无未知）", i(st["never_reached_full_scan"]), f"{i(silent.function.isin(WRITE_ONLY).sum())} 个是只读查询到不了的写入或建表代码；{n_virtual} 个只有虚拟表才到；{len(open_input)} 个现有库和查询没触发；{i(dead.old_reached.sum())} 个旧模板到得了、本轮模板到不了"],
    ["经过了但输出从不变化", i(seen), "内部没出错，还是出错没传到输出：**分不开**"],
    ["未知", i(st["unknown_mapping"]), "位置映射不可靠，需先修映射"]], text=True)}

19 个有 F2 无 Hit 的目标里，**{i(old.targets_with_difference[("F2_no_hit", "exact")])} 个**在同一个输入上有旧的预选模板（已排除相同模板）得到过原始 Hit，全部来自 `sqlite3ExprCollSeq`。87 个里有 {i(old.targets_with_difference[("F1_only", "exact")])} 个在同一输入上有旧模板能让输出变化。这些是没走严格流程的历史反例，不算覆盖。

最主要限制：“经过”是在参考程序上测的代理量，没有内部状态记录。

## 5　9 个目标的原始命中为什么没通过？

- 全部是参考误报否决：{i(rs["pairs"]["alarm_veto"])} 个候选与目标对，{i(rs["vetoed_candidates"])} 个模板反复造成，确认从未启动。误报重跑两次都稳定，是关系本身在那些输入上不成立，不是格式或波动。
- 中性样本规则排除 {i(rs["pairs"]["neutral_rule"])} 对，涉及 {i(rs["neutral_targets"])} 个目标，都另有候选严格通过。**对最终 {i(rs["targets_strict"])} 个目标的并集影响为 0。**
- 最主要限制：这 17 对只含 {i(rs["raw_events_in_vetoed_pairs"])} 个原始命中事件，属于少量命中被否决，不是“命中很多但审查太严”。

## 6　“执行路径不同”最多能说到哪一步？

- **能解释已知位置的历史差异**：3.3 中，已知变异位置时，加入走法分歧使折外损失相对下降 {w["ll"][0]}（{w["ll"][1]} 到 {w["ll"][2]}）；不知道位置时没有增益。
- **没有转化为跨函数选择收益**：3.5C 中给模型看走法等级（M5 对 M4）的覆盖差为 {s(w["m5"].delta_pp)} 个百分点（{rng(w["m5"].ci_low_pp, w["m5"].ci_high_pp)}）。
- 本轮在同一目标、同一输入上配对，两侧计数不同的模板比计数相同的模板，Hit 率差 {s(100 * cs.hit_difference, 1)} 个百分点（{rng(100 * cs.hit_ci_low, 100 * cs.hit_ci_high, 1)}），只有 {i(cs.inputs)} 个可配对输入、{i(cs.functions)} 个函数。
- 所以最多说到：**走法不同的前提是先经过变异位置，而现在绝大多数执行没经过。**
- 最主要限制：可配对的输入少，而且内部状态没有观测，不能说“走法不同”导致了或没有导致内部出错。

## 7　推荐的下一项最小实验

**先补“能经过变异位置的输入”，候选和评分规则都不动。**

1. 从分母里单列那 {len(write)} 个写入、建表目标（它们需要允许 DML 的新 Oracle 形式，是另一个问题）。
2. 对 {len(open_input)} 个“现有库和查询都没触发”的目标，再加 {n_virtual} 个虚拟表目标，只用**参考程序的位置计数**挑选输入，不看任何变异体结果；每个目标至少两个库。不调用模型。
3. 把 3.5 已冻结的五名额组合原样放到新输入上，读三个数：经过率、经过后的输出变化率、严格覆盖目标数。
4. 同时用 M0 和 32 个旧模板作对照，区分“输入变好了”和“候选本来就行”。

**什么结果会让这个建议失效：**

- 找不到能经过的输入：这些目标应当移出基准，问题在目标选择，不在输入。
- 经过率上去了，但输出变化率仍停在现在的 {pc(reach.changed_rate)} 左右，严格覆盖没有增加：瓶颈在关系或内部传播，应转去做内部状态观测或候选生成。
- M0 与历史组同样受益：说明输入是关键，历史仍没有作用。

暂不建议先做名额敏感性（3.5H）或扩大记忆结构：在没有经过变异位置的执行上，增加名额和历史都不会产生命中。模板复用（3.5F）值得做，但排在输入可达之后。

## 哪些解释有直接对照，哪些还分不开

{table(["解释", "状态", "依据"], [
    ["多数失败停在“没经过变异位置”", "**有直接证据**", f"C 域 F1 可达比例最多 {pc(b.high)}，各种加权都不过半"],
    ["候选主要复现历史，离开历史样本就变弱", "**有直接证据**", "A 去复用、A → B1、B1 对 C 三项同向；但 A 的样本经过挑选"],
    ["看过同一函数能帮到新变异体", "**没有证据支持**", "没上过卡的 23 个目标上净差接近 0；函数太少，也不能证明无效"],
    ["候选比输入更该负责，或反过来", "分不开", "两种替换都在每千次 2 次以下"],
    ["经过但无变化是因为内部没出错", "分不开", "没有内部状态观测"],
    ["目标难度与迁移损失", "分不开", "旧模板在 B1、B2 上与本轮候选同方向"]], text=True)}

从历史样本到留出函数，三道损失都变大；B2 的中间一步已经和 C 一样：

{stage}

各域目标集合不同，这是描述，不是因果比较。

## 完整性与重算

- 补测 {i(js("replay_summary")["events"]["observed"])} 个格，缺失 0；位置计数用到 {i(js("trace_summary")["measure"]["texts_needed"])} 条文本，缺失 0。新旧对照 1,000 个评分格、{i(js("trace_summary")["measure"]["control"]["unit_targets"])} 个位置等级，冲突 0。
- 旧结果文件的哈希在前后两次核对中不变；全部主表二次汇总逐字节一致；主读数另用一套独立代码重算一致，{i(js("trace_retier")["units"])} 个位置等级另写规则重判，不同 {i(js("trace_retier")["different"])} 个。见 `phase3/results/35de_v1/verify.json`。
- `replay`、`label_probe`、`trace` 的测量阶段和 `retier` 在容器里跑，其余在宿主机：

{commands("audit", "plan", "d2", "outcomes", "replay --resume", "label_probe", "d1", "trace --stage sample", "trace --resume --stage measure supplement", "retier", "outcomes", "analyze", "report", "verify")}

`plan` 在已有锁文件时会拒绝运行，这是故意的：改计划需要新的结果版本。
"""


def build() -> dict:
    return {"3.5D1_generalization.md": d1(), "3.5D2_input_oracle.md": d2(), "3.5E_failure_stages.md": e(), "3.5DE_summary.md": summary()}


def main(argv=None) -> int:
    argparse.ArgumentParser(prog="python -m phase3.exp35de report", description=__doc__).parse_args(argv)
    for name, text in build().items():
        if "nan" in re.findall(r"[A-Za-z]+", text):
            raise ValueError(f"{name}: an undefined number reached the text")
        c.atomic_write_text(c.REPO_ROOT / "reports/phase3" / name, text)
        print(name, len(text))
    return 0
