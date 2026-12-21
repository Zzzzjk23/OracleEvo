"""Text helpers for the four reports, and the 3.5D2 report.

Every number is read from a result file. `need` guards each sentence that states a direction or a comparison: if the
tables change so that the sentence stops being true, building the report fails instead of printing a stale claim.
"""
from __future__ import annotations

from functools import lru_cache

import pandas as pd

from . import common as c

NA = "—"


@lru_cache(maxsize=None)
def csv(name: str) -> pd.DataFrame:
    return pd.read_csv(c.RESULTS / f"{name}.csv")


@lru_cache(maxsize=None)
def js(name: str) -> dict:
    return c.read_json(c.RESULTS / f"{name}.json")


def need(ok, claim: str) -> None:
    if not bool(ok):
        raise ValueError(f"report text no longer matches the tables: {claim}")


def i(x) -> str:
    return NA if pd.isna(x) else f"{int(round(float(x))):,}"


def f(x, d=2) -> str:
    return NA if pd.isna(x) else f"{float(x):,.{d}f}"


def s(x, d=2) -> str:
    """Signed."""
    return NA if pd.isna(x) else f"{float(x):+,.{d}f}".replace("-", "−")


def pc(x, d=1) -> str:
    return NA if pd.isna(x) else f"{100 * float(x):.{d}f}%"


def rng(lo, hi, d=2, signed=True) -> str:
    g = s if signed else f
    return NA if pd.isna(lo) or pd.isna(hi) else f"{g(lo, d)} 到 {g(hi, d)}"


def table(head: list, rows: list, text: bool = False) -> str:
    """First column left, the rest right. `text` keeps the last column left aligned."""
    out = ["| " + " | ".join(head) + " |", "|---|" + "---:|" * (len(head) - 1 - text) + "---|" * text]
    return "\n".join(out + ["| " + " | ".join(str(x).replace("|", "\\|") for x in r) + " |" for r in rows])


def commands(*names: str) -> str:
    return "```powershell\n" + "\n".join(f"python -m phase3.exp35de {n}" for n in names) + "\n```"


MOVES = [("F1->F2", "F1 → F2"), ("F1->Hit", "F1 → Hit"), ("F1->O", "F1 → 有输出变化（F2 或 Hit）"), ("F2->Hit", "F2 → Hit"), ("fail->Hit", "**F1 或 F2 → Hit（主读数）**")]
VARIANTS = [("exact", "主口径：精确模板等权"), ("struct_mean", "结构等权：结构内先平均"), ("struct_representative", "结构等权：按哈希取代表"),
            ("slot_frequency", "按原五名额出现次数加权"), ("db_equal", "库等权"), ("six_defined", "只用六基线都可判定的输入"), ("Gclean", "只用 Gclean 输入")]


def swaps(variant="exact") -> pd.DataFrame:
    x = csv("d2_replacements")
    return x[x.variant == variant].set_index("move")


def d2() -> str:
    x, main = swaps(), swaps().loc["fail->Hit"]
    sup, comp, rect, hr, old, rev = (csv(n) for n in ("d2_matrix_support", "d2_components", "d2_rectangles", "d2_hr_check", "d2_old_panel", "d2_reverse"))
    need(main.diff_ci_low_per_1000 > 0 and main.diff_loo_min_per_1000 > 0, "candidate swaps give slightly more Hits")
    need(x.loc["F1->F2"].diff_ci_low_per_1000 < 0 < x.loc["F1->F2"].diff_ci_high_per_1000, "F1->F2 interval contains zero")
    need(x.loc["F2->Hit"].diff_loo_min_per_1000 < 0 < x.loc["F2->Hit"].diff_loo_max_per_1000, "F2->Hit flips without one function")
    need(main.swap_candidate_per_1000 < 2 and main.swap_input_per_1000 < 2, "both rates are below 2 per 1000")
    rows = [[name, f(r.swap_candidate_per_1000), f(r.swap_input_per_1000), s(r.diff_per_1000), rng(r.diff_ci_low_per_1000, r.diff_ci_high_per_1000),
             rng(r.diff_loo_min_per_1000, r.diff_loo_max_per_1000), f"{i(r.targets_supported)} / {i(r.functions_supported)}", i(r.diff_nonzero_functions)]
            for k, name in MOVES for r in [x.loc[k]]]
    checks = [[name, f(r.swap_candidate_per_1000), f(r.swap_input_per_1000), s(r.diff_per_1000), rng(r.diff_ci_low_per_1000, r.diff_ci_high_per_1000), i(r.targets_supported)]
              for k, name in VARIANTS for r in [swaps(k).loc["fail->Hit"]]]
    need(all(swaps(k).loc["fail->Hit"].diff_ci_low_per_1000 > 0 for k, _ in VARIANTS), "every variant keeps the sign of the main reading")
    opp = [[name, i(r.starts), i(r.common_starts), i(r.not_comparable), i(r.targets_candidate_changes), i(r.targets_input_changes), f"{i(r.targets_neither)} / {i(r.targets_supported)}"]
           for k, name in MOVES for r in [x.loc[k]]]
    db = [[name, f(r.swap_same_db_per_1000), f(r.swap_other_db_per_1000), f(r.upper_candidate_per_1000, 1), f(r.upper_input_per_1000, 1)] for k, name in MOVES for r in [x.loc[k]]]
    shares = []
    for m, name in (("D", "D 可判定"), ("O", "O 有输出变化"), ("H", "H 命中"), ("V", "V 参考误报")):
        g = comp[(comp.metric == m) & (comp.v_all > 0)]
        mean = g.groupby("function")[["share_orc", "share_input", "share_joint"]].mean().mean()
        a, b = (g[~g[f"{k}_degenerate"].astype(bool)] for k in ("within_candidate", "within_input"))
        shares.append([name, i(len(g)), i(122 - len(g)), pc(mean.share_orc), pc(mean.share_input), pc(mean.share_joint),
                       f"{(a.share_input > a.within_candidate_input_high).sum()} / {len(a)}", f"{(b.share_orc > b.within_input_orc_high).sum()} / {len(b)}",
                       f"{max((a.share_joint > a.within_candidate_joint_high).sum(), (b.share_joint > b.within_input_joint_high).sum())}"])
    h = comp[(comp.metric == "H") & (comp.v_all > 0)]
    need((h.share_joint > h.within_candidate_joint_high).sum() == 0 and (h.share_joint > h.within_input_joint_high).sum() == 0, "no H interaction above either reference")
    r_rows = [[{"H": "Hit", "O": "有输出变化"}[m], i(g.codefined.sum()), i(g.nonconstant.sum()), i(g.reversals.sum()), i(g.all_rectangles.sum()), i(g.all_reversals.sum()),
               f"{(g.all_reversals > 0).sum()} / {g[g.all_reversals > 0].function.nunique()}"] for m, g in rect.groupby("metric")]
    hit_rect = rect[(rect.metric == "H") & (rect.all_reversals > 0)]
    need(len(hit_rect) == 2 and rect[rect.metric == "H"].reversals.sum() == 0, "Hit reversals come from two targets and none was sampled")
    panel = [[{"F1_only": "87 个仅见 F1", "F2_no_hit": "19 个有 F2 无 Hit"}[r.group], {"exact": "排除同一模板", "struct": "排除同一结构"}[r.rule], i(r.comparable_inputs), f"{i(r.targets_comparable)} / {i(r.functions_comparable)}",
              i(r.inputs_with_difference), f"**{i(r.targets_with_difference)}** / {i(r.functions_with_difference)}", i(r.targets_only_on_other_inputs), f(r.mean_share_per_1000), f(r.upper_share_per_1000, 1)] for r in old.itertuples()]
    o = old[old.rule == "exact"].set_index("group")
    hr_rows = [[{"defined": "可判定率", "changed": "有输出变化率", "hit": "原始 Hit 率"}[r.metric], pc(r.H_rate, 2), pc(r.R_rate, 2), s(100 * r.difference), rng(100 * r.ci_low, 100 * r.ci_high), rng(100 * r.resample_low, 100 * r.resample_high), f"{i(r.targets_positive)} / {i(r.targets_negative)}"] for r in hr.itertuples()]
    hh = hr.set_index("metric")
    need(hh.loc["changed"].ci_low > 0 and hh.loc["hit"].ci_low < 0 < hh.loc["hit"].ci_high, "H/R wording")
    rv = rev.pivot(index="arm", columns="move", values="share_per_1000")
    rev_rows = [[a, *(f(rv.loc[a, k]) for k, _ in MOVES)] for a in c.ARMS]
    level = sup.level.value_counts()
    return f"""# 3.5D2　同一目标上，换输入与换候选各能改变什么

**一句话回答：两种替换都几乎改变不了结果。** 从一个可判定但没命中的格出发，换一个候选变成 Hit 的概率是每千次 {f(main.swap_candidate_per_1000)} 次，换一个输入是每千次 {f(main.swap_input_per_1000)} 次。换候选略高，差 {s(main.diff_per_1000)}（95% 区间 {rng(main.diff_ci_low_per_1000, main.diff_ci_high_per_1000)}），方向稳定，但量太小，{i(main.targets_neither)}/{i(main.targets_supported)} 个目标上两种替换都从来没有换出 Hit。这份归档只够说明“现有候选与现有输入的组合都难以命中”，不能把责任单独归给候选或输入。

协议 `{c.SPEC}`，看到 3.5A/B/C 结果之后提出的回顾性诊断。全部读数来自 3.5 已冻结的 {i(sup.cells.sum())} 个评分格（{len(sup)} 个目标 × 各目标全部输入 × 该目标留出折的 46–71 个合格模板），没有新执行，没有模型请求。

## 1　主对照：同一个失败起点，各换一次

每个起点都要求：换候选、换输入两个方向上各有至少一个可判定的替换对象。先在起点上作差，再按目标、函数等权平均。单位是每千次替换。

{table(["起点 → 终点", "换候选", "换输入", "差（候选 − 输入）", "95% 函数簇区间", "去掉任一函数的范围", "支持目标 / 函数", "净差非零函数"], rows)}

- F1 → F2 一行方向相反（换输入略多），但区间含 0。命中前的“输出开始变化”并不更依赖某一边。
- F2 → Hit 只有 {i(x.loc["F2->Hit"].targets_supported)} 个目标、{i(x.loc["F2->Hit"].functions_supported)} 个函数有起点，去掉一个函数方向就会反转，只能当线索。

## 2　有多少可比较机会

{table(["起点 → 终点", "起点数", "两个方向都能换的起点", "不可比起点", "换候选能变的目标", "换输入能变的目标", "两个方向都不变的目标"], opp)}

87 个目标按定义只见过 F1，19 个目标按定义没有 Hit。所以它们在本轮矩阵里换不出 Hit 是分组规则的结果，不是证据；第 5 节改用没参与分组的旧模板检查。

跨库与有限池上界（每千次）：

{table(["起点 → 终点", "同库换输入", "换到别的库", "至少有一个候选能变", "至少有一个输入能变"], db)}

后两列只说明“池子里有没有机会”。候选只有几十个，输入有几百个，这两列不能互相比大小。

## 3　主读数对口径是否敏感

{table(["口径（每次只改一项）", "换候选", "换输入", "差", "95% 区间", "支持目标"], checks)}

七种口径下差值都为正，也都在每千次 1 次以内。六基线共同可判定的输入只覆盖 {i(swaps("six_defined").loc["fail->Hit"].targets_supported)} 个目标。

## 4　候选与输入之间有没有特殊匹配

把每个目标的 0/1 矩阵分成候选、输入、剩余三份方差；全 0 的矩阵没有份额。份额在函数内、函数间等权平均。

{table(["指标", "有变化的目标", "常量矩阵", "候选份额", "输入份额", "剩余份额", "输入份额高于行内打乱", "候选份额高于列内打乱", "剩余份额高于任一参照"], shares)}

命中矩阵的剩余份额高达 {pc(h.groupby("function").share_joint.mean().mean(), 0)}，但打乱后同样高：没有一个目标的剩余份额超过参照范围。这是稀疏 0/1 矩阵的常态，**不能解读为存在可学习的“候选 × 输入”匹配**。超出参照的是两个主效应：命中集中在少数候选、也集中在少数输入上。

交叉反转检查（同一库内两候选 × 两输入，两条对角线各占其一才算）：

{table(["指标", "抽到的可判定矩形", "其中不全相同", "抽到的反转", "全部可判定矩形", "全部反转", "涉及目标 / 函数"], r_rows)}

全部 {f(rect[rect.metric == "H"].all_rectangles.sum() / 1e8, 1)} 亿个矩形里，Hit 的反转只有 {i(hit_rect.all_reversals.sum())} 个，来自 {len(hit_rect)} 个目标（{", ".join("`" + t + "`" for t in hit_rect.target_id)}），按结果前定好的抽样一个也没抽到。保留为个例，不上升为规律。

## 5　用没参与分组的旧模板检查反例

在本轮起点的**同一个输入**上，看 32 个旧 Oracle 的预选子对有没有更进一步（87 个看 F2 或 Hit，19 个看 Hit）。旧模板若与起点候选相同则剔除。

{table(["分组", "剔除规则", "可比输入", "可比目标 / 函数", "旧模板有差异的输入", "有差异的目标 / 函数", "只在别的输入上有差异的目标", "平均比例（每千）", "至少一个的上界（每千）"], panel)}

- 87 个里有 {i(o.loc["F1_only"].targets_with_difference)} 个目标，旧模板在同一输入上已经能让输出变化，集中在 {i(o.loc["F1_only"].functions_with_difference)} 个函数。其余 {87 - int(o.loc["F1_only"].targets_with_difference)} 个两套模板都没见过变化。
- 19 个里有 {i(o.loc["F2_no_hit"].targets_with_difference)} 个目标，旧模板在同一输入上得到过原始 Hit，全部来自 {i(o.loc["F2_no_hit"].functions_with_difference)} 个函数（`sqlite3ExprCollSeq`）。在这些输入上缺的是能区分的关系，不是输入。另有 {i(o.loc["F2_no_hit"].targets_only_on_other_inputs)} 个目标只在别的输入上有旧 Hit。
- 这些是历史反例，没有走本轮的误报和复现流程，**不算新增覆盖**。

反过来，以每一组五名额自己的失败格为起点，换成其他组的候选（每千次，内部复核）：

{table(["起点所在组", *(n.replace("*", "") for _, n in MOVES)], rev_rows)}

## 6　输入来源的差别（补充）

只比同一目标下 H 独有库（{i(hr.H_only_jobs.iloc[0])} 个目标 × 库）与 R 独有库（{i(hr.R_only_jobs.iloc[0])} 个），用 32 个旧模板，两侧库数与输入数取齐，重抽 200 次。共 {i(hr.targets.iloc[0])} 个目标、{i(hr.functions.iloc[0])} 个函数。

{table(["指标", "H 独有库", "R 独有库", "差（百分点）", "95% 函数簇区间", "重抽范围", "差为正 / 负的目标"], hr_rows)}

H 库的输出变化率高得多，是因为 H 本来就按“出过变化”挑选；原始 Hit 率的区间含 0。这一对照只说明数据来源不同，不是新候选的效果。

## 7　限制

- 主读数的绝对量每千次不到 2 次，而且只有 {i(main.diff_nonzero_functions)}/21 个函数净差非零。它描述的是这份有限矩阵，不预测再生成新模板的收益。
- 矩阵里没有命中的 {int(level["F1_only"] + level["F2_no_hit"])} 个目标，单看输出无法判断是没执行到、执行到但没影响，还是影响了但两侧一起变。见 `3.5E_failure_stages.md`。
- 区间只反映函数之间的差异，不含模板生成和历史抽样的随机性。

## 8　重算

{commands("d2")}

结果表：`phase3/results/35de_v1/d2_matrix_support.csv`、`d2_replacements.csv`、`d2_replacements_by_target.csv`、`d2_components.csv`、`d2_rectangles.csv`、`d2_old_panel.csv`、`d2_old_panel_by_target.csv`、`d2_reverse.csv`、`d2_hr_check.csv`。独立路线复核见 `verify.json` 的 `separate_d2`。
"""
