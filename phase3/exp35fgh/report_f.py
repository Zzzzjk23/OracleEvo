"""The 3.5F report: can another relation tell a joint deviation apart."""
from __future__ import annotations

from . import common as c
from .report import ENTRY, Book, commands, n, names, need, pc, short, table

BEST = {"rescued": "严格获救", "neutral": "原始 Hit，但中性排除", "ref_veto": "原始 Hit，但参考误报否决", "not_confirmed": "原始 Hit，确认未通过", "other_input_only": "只在别的输入上成功",
        "other_input_raw_only": "只在别的输入上有原始 Hit", "compared_no_hit": "比较过，没有 Hit", "no_comparable": "没有可比较的关系"}
VIEW = {"F24": "**主库 59 个关系，24 个目标（主读数）**", "F4": "其中 F4：旧反例 558 个 K", "other_20": "其余 20 个目标", "without_old_witness": "去掉唯一的旧反例模板", "Gclean": "去掉历史卡用过的库（Gclean）",
        "other_structure": "只算结构不同的替代", "F_expand": "**扩展库 223 个关系，另表**", "F_expand_never_misfires": "扩展库，去掉在任何库上误报过的关系", "F_expand_Gclean": "扩展库，Gclean",
        "F5B": "F5B：5 个 B2 目标", "F5B_without_c93ada_starts": "F5B，去掉 `c93ada823031` 的起点"}


def facts(b: Book) -> dict:
    """The numbers both this report and the summary quote, each checked once."""
    v = {k: b.row("f_support", view=k) for k in VIEW}
    rel = b.csv("f_relations")
    win = rel[(rel["view"] == "F_expand") & (rel.rescued_targets > 0)].sort_values(["rescued_targets", "relation"], ascending=[False, True])
    old = rel[rel["view"] == "F24"]
    side = b.csv("f_shared_side").groupby("view")[["shared_triples", "triples_F2", "triples_F1", "triples_Hit", "triples_ref_unknown", "triples_ref_alarm", "triples_target_unknown"]].sum()
    by = b.csv("f_rescue_by_target")
    need(v["F24"].rescued_targets == 0 and v["F24"].rescued_targets_high == 0 and v["F24"].targets == 24, "no target rescued by the main library")
    need(v["F_expand"].rescued_targets == v["F_expand"].fixed_side_targets > 0, "every rescued target keeps one side")
    need(len(old) == 1 and old.iloc[0].raw_hit_keys == v["F24"].raw_hit_keys, "all raw Hits of the main library come from one relation")
    need((win.cards_showing_it == 0).all(), "no rescuing relation was on a history card")
    return dict(v=v, win=win, old=old.iloc[0], side=side, by=by)


def text(b: Book) -> str:
    x = facts(b)
    v, win, old, side, by = x["v"], x["win"], x["old"], x["side"], x["by"]
    main, more, strictish, f4 = v["F24"], v["F_expand"], v["F_expand_never_misfires"], v["F4"]
    rep, ctl = b.csv("f_replay"), b.csv("f_controls").set_index("check")
    bg = b.js("decision")["background"]
    s1, s2 = side.loc["F24"], side.loc["F_expand"]
    top = win.iloc[0]
    need(f4.rescued_keys == 0 and f4["keys"] == 558 and f4.raw_hit_keys == 558, "the 558 old counterexamples all still hit and none survives")
    need((rep.exit == "neutral").all() and (rep.neutral_queries_caught == 1).all() and (rep.reference_alarms == 0).all() and (rep.alone_hit_twice == rep.alone_keys).all() and (rep.confirmed_at_key == rep.old_hit_keys).all(),
         "the old witnesses are stable, confirmed and excluded by the neutral rule only")
    need((rep.archive_neutral & ~rep.archive_covers & rep.archive_confirmed).all(), "the archive says the same")
    need(s1.triples_F2 / s1.shared_triples > 0.9, "most one-side attempts of the main library still move both sides")
    need(main.comparable_keys == main["keys"] and main.shared_keys < main["keys"], "every key has something to compare, not every key has a shared side")
    need(bg["f2_raw"] > 0 and bg["f1_raw"] == 0 and bg["f2_strict"] == bg["f1_strict"] == 0, "F2 inputs get raw Hits, F1 inputs none, neither gets a strict one")
    need(v["F5B"].raw_hit_keys == 0 and v["F5B"].shared_keys == 0, "F5B has no shared side and no Hit")
    need(v["F_expand"].cross_database_targets > 0 and strictish.cross_database_targets == 0, "cross-database support comes only from the relation that misfires elsewhere")
    need(top.reference_misfires > 0 and (win.reference_misfires.iloc[1:] == 0).all(), "only the widest relation misfires elsewhere")
    e = by[by["view"] == "F_expand"].set_index("target_id")
    none = sorted(e[e["best"] == "no_comparable"].index)
    veto = e[e["best"] == "ref_veto"]
    noside = by[(by["view"] == "F24")].set_index("target_id")
    had = set(b.csv("f_shared_side").query("view == 'F24' and shared_keys > 0").target_id)
    without = sorted(set(noside.index) - had)
    need(len(without) == main.targets - main.shared_targets, "targets without a shared side")
    expansion = b.row("f_expansion", view="F_expand")
    score, conf = b.js("f_score_run"), b.js("f_controls_run")["summary"]
    stages = [score[k] for k in ("f59", "expand", "f5b")]
    need(all(z["expected"] == z["observed"] and not z["retried"] for z in stages), "all F cells measured")
    cells = sum(z["observed"] for z in stages)
    rows = [[VIEW[k], n(v[k].targets), n(v[k]["keys"]), f"{n(v[k].shared_keys)} / {n(v[k].shared_targets)}", f"{n(v[k].raw_hit_keys)} / {n(v[k].raw_hit_targets)}", f"{n(v[k].rescued_keys)} / {n(v[k].rescued_targets)}",
             f"{n(v[k].fixed_side_keys)} / {n(v[k].fixed_side_targets)}", n(v[k].rescued_functions), n(v[k].cross_database_targets)] for k in VIEW]
    replay = [[short(r.target_id), "是" if r.in_f4 else "否", n(r.old_hit_keys), n(r.still_hit_now), f"{n(r.alone_hit_twice)} / {n(r.alone_keys)}", n(r.reference_alarms), n(r.confirmed_at_key), f"{n(r.neutral_queries_caught)} 条命中", "0"] for r in rep.itertuples()]
    relations = [[f"`{r.relation[:12]}`", r.source.replace("full-think/", "").replace("card-general/", ""), n(r.rescued_targets), n(r.rescued_keys), r.rescued_functions.replace(";", "、"), f"{n(r.reference_misfires)}（{r.misfire_databases}）" if r.reference_misfires else "0", n(r.databases_measured), n(r.cards_showing_it)] for r in win.itertuples()]
    per = [[short(t), r.function, BEST[r["best"]], n(r["keys"]), n(r.databases), n(r.keys_rescued), n(r.fixed_side_keys), n(r.cross_database_pairs)] for t, r in e.sort_values(["function"]).iterrows() if r["best"] != "no_comparable"]
    ex = b.csv("f_exits")
    ex = [[{"F24": "主库", "F24_expand": "扩展库", "F5B": "F5B"}[r.scope], {"neutral": "中性排除", "no_raw_hit": "没有原始 Hit", "ref_veto": "参考误报否决", "strict": "严格通过", "not_confirmed": "确认未通过"}[r.exit], n(r.pairs), n(r.targets)] for r in ex.itertuples() if not r.scope.endswith("_clean")]
    templates = "\n".join(f"- `{r.relation[:12]}`（救回 {n(r.rescued_targets)} 个目标）\n  - 左：`{r.lhs}`\n  - 右：`{r.rhs}`" for r in win.itertuples())
    return f"""# 3.5F　两侧一起出错时，换一条关系能不能区分

**一句话回答：用原来的 59 个关系不能，0/24；用事先锁定的扩展库可以，救回 {n(more.rescued_targets)}/24，而且全部保住了原来出错的那一侧。** 但这 {n(more.rescued_targets)} 个目标只靠 {n(len(win))} 条关系，其中 {n(top.rescued_targets)} 个靠同一条；那一条在别的库上有 {n(top.reference_misfires)} 处参考误报，去掉它还剩 {n(strictish.rescued_targets)} 个目标。所以结论是“存在可用的对照”，不是“已有一套能推广的办法”。

协议 `{c.SPEC}`。看过旧结果之后提出的存在性检查，没有模型请求，原报告和原评分不变。

几个词：
- **K**：一个目标加一个基础输入（库 + 查询）。
- **一起出错（F2）**：参考版上两侧相等，变异版上两侧仍相等，但都偏离了参考值，所以这条关系看不出错误。
- **严格获救**：另一条关系在同一个 K 上产生 Hit，重复确认两次成功，并且在该目标的全部输入上没有参考误报、没有被中性检查排除；原来的起点单独重跑两次仍是 F2。
- **保持一侧**：新旧两个查询对共享一条逐字相同的 SQL，而且这一侧在参考版和变异版上的输出都不变。

## 1　三个必答问题

| 问题 | 回答 |
|---|---|
| 558 个旧反例经严格审查剩多少？ | **0 个。** 它们全部仍是原始 Hit，也都能重复确认，但只来自 1 条关系，被中性检查排除 |
| 24 个目标中多少在同一个 K 获救？多少保留同一出错侧？ | 主库 **0 和 0**；扩展库 **{n(more.rescued_targets)} 和 {n(more.fixed_side_targets)}**（{n(more.rescued_keys)} 个 K，其中 {n(more.fixed_side_keys)} 个 K 能保持一侧），分布在 {n(more.rescued_functions)} 个函数 |
| 有多少没有可比较的替代？ | 主库里每个 K 都有可评分的替代；{n(main["keys"] - main.shared_keys)} 个 K、{n(len(without))} 个目标找不到能共享一侧的。扩展库里 {n(len(none))} 个目标、{n(main["keys"] - more["keys"])} 个 K 没有这种机会，按方案没有评分 |

## 2　各名单的支持与结果

“K / 目标”两个数分别是 K 数和目标数。一个目标最多计一次成功，不同行之间有重叠，不能相加。

{table(["名单", "目标", "K", "能共享一侧", "原始 Hit", "严格获救", "其中保持一侧", "获救函数", "跨库复现的目标"], rows)}

- 扩展库不是重新挑的。候选清单（{n(expansion.planned_pairs)} 个关系与目标对）在读任何新结果之前按“能否共享一侧”写好并锁定，{n(expansion.admitted_pairs)} 对通过准入。它与主库分表，**不改变主读数 F = 0/24**。
- “去掉误报关系”一行是看到结果后加的描述：主规则只要求在该目标自己的输入上不误报。
- 严格获救的 {n(more.rescued_keys)} 个 K 里，{n(more.rescued_keys - more.fixed_side_keys)} 个没有能保持一侧的替代，触发方式可能也变了，证据弱一级。
- 本实验补测 {n(cells)} 格，没有重试，没有缺测。

## 3　主库为什么是 0

**旧反例的逐级去向。** 五个目标的全部旧命中（{n(main.raw_hit_keys)} 个 K）都来自 `{old.relation[:12]}`：

{table(["目标", "属于 F4", "旧命中 K", "现在仍命中", "单独重跑命中", "参考误报", "该 K 确认成功", "中性查询", "严格获救"], replay)}

- 中性检查：把关系套在与错误无关的中性查询上，如果仍然报错，说明触发条件写死在模板里，不是从输入里发现的。这条关系自带 `COLLATE NOCASE … BETWEEN`，而这些变异体都在处理排序规则的函数里。另写的一份判定和旧档的记录都给出同样结果，规则没有为此放宽。
- 排除它之后，主库一个原始 Hit 都没有。

**换了对照，多数还是一起错。** 主库里能共享一侧的尝试共 {n(s1.shared_triples)} 次，{pc(s1.triples_F2 / s1.shared_triples)} 仍然是两侧一起偏离，只有 {n(s1.triples_Hit)} 次产生 Hit，且全部来自上面那条关系。问题不在误报（{n(s1.triples_ref_alarm)} 次）或无定义（{n(s1.triples_ref_unknown)} 次），而是换上的另一侧也给出了同样偏离的结果。

## 4　扩展库里是哪几条关系成功了

{table(["关系", "来源 bug / 编号", "救回目标", "K", "函数", "参考误报（库）", "测过的库", "在 3.5 历史卡上出现"], relations, left=2)}

{templates}

- 三条关系来自两个真实 bug：`sqlite-0022`（CAST 到 NUMERIC 不再转成整数）和 `sqlite-0031`（BETWEEN 里的 COLLATE 被忽略），都在开发集里。它们检查的性质和被救回的函数是同一类事：数值转换和排序规则。**这提示“按查询用到的语义选关系”值得试，目前只是线索，没有检验。**
- 它们从没出现在 3.5 的历史卡上，所以历史生成和直接复用两组都没有机会看到。
- `{win.iloc[-1].relation[:12]}` 与被中性检查排除的 `{old.relation[:12]}` 是同一个写法，都把触发条件写进了模板。它通过了规则，但 {n(win.iloc[-1].rescued_targets)} 个目标的证据应看得更轻。

逐目标（扩展库，只列有可比较关系的 {n(len(per))} 个目标）：

{table(["目标", "函数", "最好的去向", "K", "库", "获救 K", "保持一侧的 K", "跨库复现的模板对"], per, left=3)}

没有可比较关系的 {n(len(none))} 个：{names(none)}。

- {names(veto.index)} 在每个 K 上都得到了原始 Hit，但范围里含有误报的 `{top.misfire_databases}`，整对否决。
- 跨库复现的 {n(more.cross_database_targets)} 个目标全部依赖那条会误报的关系；去掉它之后跨库复现为 {n(strictish.cross_database_targets)}。

## 5　对照

{table(["对照", "结果"], [
    ["旧档 11 对严格通过，重新执行", f"{n(ctl.same_verdict['archived_strict_pairs'])}/{n(ctl.n['archived_strict_pairs'])} 判定相同，并集仍是 {n(ctl.targets['archived_strict_pairs'])} 个目标"],
    ["旧档 17 对误报否决、3 对中性排除", f"{n(ctl.same_verdict['archived_ref_veto_pairs'])}/{n(ctl.n['archived_ref_veto_pairs'])}，{n(ctl.same_verdict['archived_neutral_pairs'])}/{n(ctl.n['archived_neutral_pairs'])} 判定相同"],
    ["逐格重测", f"{n(conf['cells'])} 格中 {n(conf['cells_different'])} 格不同，全部在 {names(conf['unstable_targets'])}：它读未初始化的内存，同一批跑两次结果也不同。它不在 F24"],
    ["起点格单独重跑", f"{n(ctl.n['start_cells_f2_twice'])} 格，两次都是 F2 的 {n(ctl.same_verdict['start_cells_f2_twice'])} 格，交换左右后仍是 F2 的 {n(ctl.same_verdict['start_cells_f2_backward'])} 格"],
    ["F2 输入对同目标、同关系、同库的 F1 输入", f"配上 {n(bg['pairs'])} 对，{n(bg['unmatched'])} 个配不上。原始 Hit {n(bg['f2_raw'])} 对 {n(bg['f1_raw'])}；严格 {n(bg['f2_strict'])} 对 {n(bg['f1_strict'])}"]], left=2)}

最后一行说明：“输出已经偏离”能标出原始 Hit 出现的地方，但在主库里没有带来严格成功，不足以单独当选样信号。

## 6　F5B：五个从没上过卡的 B2 目标

{n(v["F5B"]["keys"])} 个 K、{n(v["F5B"].start_cells)} 个起点，59 个关系在同一个 K 上一次 Hit 都没有，也没有能共享一侧的替代。去掉 `c93ada823031` 的起点后剩 {n(v["F5B_without_c93ada_starts"]["keys"])} 个 K，结果一样。这些目标的“输出有变化”目前没有任何可用的对照。

## 7　评分对的去向

{table(["库", "最终状态", "关系与目标对", "目标"], ex, left=2)}

## 8　结论等级与限制

| 说法 | 等级 | 依据 |
|---|---|---|
| 同一个输入、同一条出错的 SQL，可以用别的合法关系得到严格证据 | **仅限案例** | 扩展库 {n(more.fixed_side_targets)} 个目标、{n(more.fixed_side_functions)} 个函数、{n(len(win))} 条关系 |
| 现有 59 个关系够用 | **不成立** | 0/24 |
| 一起出错的事件不可区分 | **不能这样说** | 只测了已有的关系库，扩展库就找到了反例 |
| 放宽中性检查 | **不建议** | 被它排除的只有 1 条写死触发条件的关系 |

- **最主要限制：** 24 个目标只有 3 个函数，是按旧结果里“有 F2”挑出来的；成功集中在一条关系上。不能外推到新函数。
- F2 只有手里有正确参考版时才看得见。真实测试里看不到它，所以“保留出错侧”目前是诊断手段，要变成方法，还需要一条不看参考答案也能执行的选关系规则。
- F24 的 K 不独立，没有给区间。

## 9　原始表与重算

公开表在 `phase3/results/{c.RESULTS.name}/`：`f_support.csv`、`f_replay.csv`、`f_rescue_by_target.csv`、`f_shared_side.csv`、`f_relations.csv`、`f_expansion.csv`、`f_controls.csv`、`f_exits.csv`、`decision.json`。

{commands("# 容器 /work", f"{ENTRY} f --stage anchors", f"{ENTRY} f --stage controls --jobs 14 --resume", f"{ENTRY} f --stage score --jobs 14 --resume", "# 宿主机", f"{ENTRY} analyze", f"{ENTRY} report", f"{ENTRY} verify")}
"""
