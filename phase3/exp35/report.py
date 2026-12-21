"""OracleEvo 3.5 v1 reports (docs/exp35_impl.md section 9).

Reads aggregates only. Percentages are the stored values, printed to two decimal places.
"""
from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

import pandas as pd

from phase3.exp35 import common

FILES = (
    "comparisons.csv", "by_fold.csv", "by_repeat.csv", "by_function.csv",
    "leave_one_out.csv", "production.csv", "diagnostic_noalarm.csv", "decisions.json",
)
LEVELS = {
    "strong": "较强的回顾性支持",
    "expand": "值得扩大复验",
    "hold": "暂不扩大",
    "insufficient": "证据不足",
}
DIRECT = ("M1-M0", "M2-M1", "M3-M2", "M4-M3", "M5-M4")
REPORTS = {
    "A": ("3.5A_failure_memory.md", "3.5A 失败经验", ("M2-M1", "M1-M0", "M2-M0"), "M2-M1"),
    "B": ("3.5B_pairing.md", "3.5B 成败对应", ("M3-M2", "M3-M3S", "M3S-M2"), "M3-M2"),
    "C": ("3.5C_trace.md", "3.5C 历史分歧", ("M4-M3", "M5-M4", "M5-M5S", "M5-M3", "M5-M0"), "M5-M4"),
}


def _missing(value):
    return value is None or (isinstance(value, float) and math.isnan(value)) or (
        isinstance(value, str) and value.strip() in {"", "nan", "None"})


def _num(value, digits=0):
    """Counts. Whole numbers stay integers."""
    if _missing(value):
        return "NA"
    number = float(value)
    if math.isnan(number):
        return "NA"
    if digits == 0 or abs(number - round(number)) < 1e-6:
        return str(int(round(number)))
    return f"{number:.{digits}f}"


def _pp(value):
    """Percentage points, always two decimal places."""
    if _missing(value):
        return "NA"
    number = float(value)
    if math.isnan(number):
        return "NA"
    return f"{number:.2f}"


def _read_table(path: Path, text_cols: tuple[str, ...]) -> pd.DataFrame:
    frame = pd.read_csv(path, encoding="utf-8-sig")
    for col in text_cols:
        if col not in frame.columns:
            continue
        frame[col] = frame[col].apply(lambda value: "" if _missing(value) else str(value))
    return frame


def _load(results: Path):
    missing = [name for name in FILES if not (results / name).is_file()]
    if missing:
        raise ValueError(f"results dir missing {missing}")
    text = ("cohort", "variant", "eligibility", "contrast", "metric", "verdict",
            "function", "arm", "stat", "key")
    data = {
        "comparisons": _read_table(results / "comparisons.csv", text),
        "folds": _read_table(results / "by_fold.csv", text),
        "reps": _read_table(results / "by_repeat.csv", text),
        "functions": _read_table(results / "by_function.csv", text),
        "lofo": _read_table(results / "leave_one_out.csv", text),
        "production": _read_table(results / "production.csv", text),
        "diagnostic": _read_table(results / "diagnostic_noalarm.csv", text + ("note",)),
        "decisions": common.read_json(results / "decisions.json"),
    }
    return data


def _where(frame, **want):
    out = frame
    for key, value in want.items():
        out = out[out[key].astype(str) == str(value)]
    return out


def _one(frame, **want):
    found = _where(frame, **want)
    if len(found) != 1:
        raise ValueError(f"expected one row for {want}, found {len(found)}")
    return found.iloc[0]


def _maybe(frame, **want):
    found = _where(frame, **want)
    if len(found) > 1:
        raise ValueError(f"expected at most one row for {want}, found {len(found)}")
    return None if found.empty else found.iloc[0]


def _table(headers, rows):
    head = "| " + " | ".join(headers) + " |"
    bar = "| " + " | ".join("---" for _ in headers) + " |"
    body = ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows]
    return "\n".join([head, bar, *body])


def _contrast_line(row):
    return (f"{row.contrast}：仅本组 {_num(row.n10, 0)} 个目标次，丢掉 {_num(row.n01, 0)} 个目标次，"
            f"平均每轮净增 {_pp(row.mean_targets_per_round)} 个目标（{_pp(row.delta_pp)} 个百分点）。")


def _main_row(comp, cohort, contrast, metric="any_strict", variant="main", eligibility="main"):
    return _one(comp, cohort=cohort, variant=variant, eligibility=eligibility,
                contrast=contrast, metric=metric)


def _prod(prod, **want):
    return _maybe(prod, **want)


def _screen_questions(data, contrasts):
    comp = data["comparisons"]
    lines = ["## 第一屏", ""]
    lines.append("以下数字来自 `comparisons.csv`、`decisions.json` 和 `production.csv`。")
    lines.append("")
    lines.append("### 1. 相对直接对照，多覆盖几个目标，丢掉几个")
    lines.append("")
    for contrast in DIRECT:
        if contrast not in contrasts and contrast not in DIRECT:
            continue
        row = _maybe(comp, cohort="G122", variant="main", eligibility="main",
                     contrast=contrast, metric="any_strict")
        if row is not None:
            lines.append(f"- {_contrast_line(row)}")
    lines.append("")
    lines.append("### 2. 真实链接是否高于普通列表和打乱链接")
    lines.append("")
    for contrast, metric in (("M3-M2", "any_strict"), ("M3-M3S", "any_strict"),
                             ("M3-M2", "new_increment"), ("M3-M2", "reuse_only")):
        row = _main_row(comp, "G122", contrast, metric)
        lines.append(f"- G122 {contrast} {metric}：{_pp(row.delta_pp)} 个百分点"
                     f"（区间 {_pp(row.ci_low_pp)} 到 {_pp(row.ci_high_pp)}）。")
    lines.append("")
    lines.append("### 3. 给出 Reach 之后，历史分歧是否还有增量")
    lines.append("")
    for contrast in ("M4-M3", "M5-M4", "M5-M5S"):
        row = _main_row(comp, "G122", contrast)
        lines.append(f"- G122 {contrast}：{_pp(row.delta_pp)} 个百分点"
                     f"（区间 {_pp(row.ci_low_pp)} 到 {_pp(row.ci_high_pp)}）。")
    lines.append("")
    lines.append("### 4. 去一函数、共同预算、D25 的方向，以及误报和适用率")
    lines.append("")
    lines.append(_direction_table(data))
    lines.append("")
    lines.append(_alarm_applicability(data))
    lines.append("")
    lines.append("### 5. 哪些结果可以进入下一步")
    lines.append("")
    lines.extend(_decision_lines(data))
    lines.append("")
    lines.append("结果模式按预先写好的条件逐条对照，不代替上面的等级。")
    return lines


def _direction_table(data):
    comp = data["comparisons"]
    rows = []
    for experiment, contrast in (("A", "M2-M1"), ("B", "M3-M2"), ("C", "M5-M4")):
        main = _main_row(comp, "G122", contrast)
        budget = _maybe(comp, cohort="G122", variant="budget", eligibility="main",
                        contrast=contrast, metric="any_strict")
        d25 = _maybe(comp, cohort="D25", variant="main", eligibility="main",
                     contrast=contrast, metric="any_strict")
        rows.append([
            experiment, contrast, _pp(main.drop_top_pp),
            "NA" if budget is None else _pp(budget.delta_pp),
            "NA" if d25 is None else _pp(d25.delta_pp),
        ])
    return _table(["实验", "主比较", "去掉最大正贡献函数后", "共同预算", "D25"], rows)


def _alarm_applicability(data):
    prod = data["production"]
    bits = []
    for arm in ("M1", "M2", "M3", "M4", "M5"):
        alarm = _prod(prod, cohort="G122", variant="main", arm=arm, stat="ref_alarm_rate", key="")
        rate = _prod(prod, cohort="G122", variant="main", arm=arm, stat="applicable_rate", key="main")
        alarm_txt = "NA" if alarm is None else _pp(100 * float(alarm.value))
        rate_txt = "NA" if rate is None or _missing(rate.value) else _pp(100 * float(rate.value))
        bits.append(f"{arm} 参考误报率 {alarm_txt}%，适用率 {rate_txt}%")
    return "；".join(bits) + "。"


def _decision_lines(data):
    lines = []
    decisions = data["decisions"]["decisions"]
    for experiment in ("A", "B", "C"):
        item = decisions[experiment]
        level = item["level"]
        tags = "+".join(item.get("tags") or []) or "无"
        warnings = "+".join(item.get("warnings") or []) or "无"
        lines.append(
            f"- {experiment}（{item['contrast']}）等级 {level}（{LEVELS.get(level, level)}），"
            f"标记 {tags}，工程预警 {warnings}。"
        )
        if item.get("alarm_diff_pp") is not None:
            lines.append(f"  参考误报率差 {_pp(item['alarm_diff_pp'])} 个百分点。")
        if item.get("cost_ratio") is not None:
            lines.append(
                f"  五槽逻辑单侧次数比 {_pp(item['cost_ratio'])}"
                "（logical_sides，缓存前按单侧执行回算；不是共享墙钟）。"
            )
        if item.get("output_token_ratio") is not None:
            lines.append(f"  五槽输出 token 比 {_pp(item['output_token_ratio'])}。")
    matched = [row for row in data["decisions"]["patterns"] if row.get("matched")]
    if not matched:
        lines.append("- 没有命中预设结果模式。")
    for row in matched:
        lines.append(f"- 命中「{row['when']}」。建议：{row['action']}")
    return lines


def _comparison_table(comp, contrasts):
    rows = []
    for cohort in ("G122", "D25"):
        for contrast in contrasts:
            row = _maybe(comp, cohort=cohort, variant="main", eligibility="main",
                         contrast=contrast, metric="any_strict")
            if row is None:
                continue
            rows.append([
                cohort, contrast, _num(row.n11, 0), _num(row.n10, 0), _num(row.n01, 0),
                _num(row.n00, 0), _pp(row.delta_pp), f"{_pp(row.ci_low_pp)} 到 {_pp(row.ci_high_pp)}",
                _pp(row.mean_targets_per_round), _pp(100 * float(row.coverage_x)),
                _pp(100 * float(row.coverage_y)), row.verdict or "",
            ])
    return _table(
        ["队列", "比较", "都覆盖", "仅本组", "仅对照", "都未覆盖", "百分点", "区间",
         "每轮净增", "本组覆盖率%", "对照覆盖率%", "判定"],
        rows,
    )


def _slice_table(frame, contrasts, columns, headers, cohort=None):
    part = frame[frame["contrast"].isin(contrasts) & (frame["variant"] == "main")
                 & (frame["eligibility"] == "main") & (frame["metric"] == "any_strict")]
    if cohort is not None:
        part = part[part["cohort"] == cohort]
    rows = []
    for _, row in part.iterrows():
        cells = []
        for name in columns:
            if name in {"cohort", "contrast", "function", "rep", "fold"}:
                cells.append(_num(row[name], 0) if name in {"rep", "fold"} else row[name])
            elif name in {"n_targets", "n11", "n10", "n01", "n00", "net"}:
                cells.append(_num(row[name], 0))
            else:
                cells.append(_pp(row[name]))
        rows.append(cells)
    if not rows:
        return "这一项没有主口径行。"
    return _table(headers, rows)


def _other_views(comp, primary):
    """Sensitivity rows for the report's primary contrast. Values are copied from comparisons.csv."""
    want = comp[(comp["contrast"] == primary) & (comp["cohort"].isin(["G122", "D25"]))]
    keep = []
    for _, row in want.iterrows():
        basic = row.variant == "main" and row.eligibility == "main" and row.metric == "any_strict"
        if basic:
            continue
        keep.append(row)
    rows = []
    for row in keep:
        rows.append([
            row.cohort, row.variant, row.eligibility, row.metric,
            _num(row.n_targets, 0), _num(row.n10, 0), _num(row.n01, 0),
            _pp(row.delta_pp), f"{_pp(row.ci_low_pp)} 到 {_pp(row.ci_high_pp)}",
            _pp(row.func_equal_pp), _pp(row.drop_top_pp),
        ])
    if not rows:
        return "没有其他口径。"
    return _table(
        ["队列", "口径", "资格", "指标", "目标数", "仅本组", "仅对照", "百分点", "区间",
         "函数等权", "去一函数后"],
        rows,
    )


def _input_counts(prod, variant):
    row = _prod(prod, cohort="G122", variant=variant, arm="", stat="targets_with_inputs", key="main")
    if row is None:
        return f"{variant}：结果里没有剩余输入目标数。"
    return (f"{variant}：仍有输入的目标 {_num(row.numerator, 0)} / {_num(row.denominator, 0)}。")


def _cost_lines(prod):
    lines = []
    part = prod[(prod["stat"].isin(["input_tokens_per_5slots", "output_tokens_per_5slots",
                                    "wall_per_5slots", "logical_per_5slots", "new_struct",
                                    "effective_new", "reuse", "duplicate"]))
                & (prod["key"].astype(str).isin(["", "nan"]))]
    for _, row in part.iterrows():
        key = "" if _missing(row.key) or str(row.key) == "nan" else str(row.key)
        if key:
            continue
        lines.append(f"- {row.arm} {row.stat}：{_pp(row.value)}（分子 {_num(row.numerator, 0)}，"
                     f"分母 {_num(row.denominator, 0)}）。")
    return lines or ["- 没有成本或产出行。"]


def _invalid_lines(prod):
    lines = []
    part = prod[prod["stat"].isin(["invalid", "verdict_fail"])]
    for _, row in part.iterrows():
        key = "" if _missing(row.key) or str(row.key) in {"", "nan"} else str(row.key)
        lines.append(f"- {row.arm} {row.stat} {key}：每 100 名额 {_pp(row.value)}，"
                     f"计数 {_num(row.numerator, 0)}。")
    return lines or ["- 没有无效或验证失败行。"]


def _diagnostic_lines(data):
    frame = data["diagnostic"]
    lines = [
        "这两项不参与等级。noalarm_coverage 只用全部评价目标上都没有已观察参考误报的候选，重算主口径覆盖。",
        "prefix_ref_alarm_rate 是共同预算前缀内的参考误报率（前缀误报数 / 前缀内参考有定义数）。",
    ]
    notes = []
    for _, row in frame.iterrows():
        text = "" if _missing(row.note) else str(row.note)
        if text and text not in notes:
            notes.append(text)
        if row.stat == "prefix_ref_alarm_rate" and row.key not in {"", "main"}:
            continue
        value = "NA" if _missing(row.value) else _pp(row.value)
        lines.append(f"- {row.cohort} {row.arm} {row.stat} {row.key}：{value}。")
    for text in notes:
        if text.startswith("NA"):
            lines.append(text)
    return lines


def _limits():
    return "\n".join([
        "## 限制",
        "",
        "这些比较是回顾性的，用的是开发集上已经冻结的候选。",
        "交叉折共享历史，条件区间不能代替重新抽历史、换模型或重新生成。",
        "全轮只有一个模型，重复只有三轮。",
        "验证是有限的随机库，不是全部输入上的证明。",
        "结构新颖只相对冻结目录。目录里没有的结构，仍可能是已知写法的别名未能规范化的情况。",
        "没有独立的回归批次。全零的区间不能解释为两组严格等效。",
        "D25 先把同一修复的 15 个组合平均，再按修复簇抽样，不能当成 375 个独立样本。",
    ])


def _footer(results: Path, reports: Path, paths: list[Path]):
    lines = ["## 文件与重算", ""]
    lines.append("重算命令：")
    lines.append("")
    lines.append("```")
    lines.append("python -m phase3.exp35 analyze && python -m phase3.exp35 report")
    lines.append(f"python -m phase3.exp35 analyze --results-dir {results}")
    lines.append(f"python -m phase3.exp35 report --results-dir {results} --reports-dir {reports}")
    lines.append("```")
    lines.append("")
    lines.append("本报告读到的结果文件 sha256：")
    lines.append("")
    for path in sorted(paths, key=lambda item: item.name):
        lines.append(f"- `{path.name}` {common.sha256_file(path)}")
    return lines


def _body(data, contrasts, primary):
    comp, prod = data["comparisons"], data["production"]
    lines = ["## 四格、区间和覆盖", "", _comparison_table(comp, contrasts), ""]
    lines += ["## 分折", "", _slice_table(
        data["folds"], contrasts, ["cohort", "contrast", "fold", "sum_d", "n_targets"],
        ["队列", "比较", "折", "差的和", "目标数"]), ""]
    lines += ["## 重复", "", _slice_table(
        data["reps"], contrasts, ["cohort", "contrast", "rep", "n11", "n10", "n01", "n00", "net"],
        ["队列", "比较", "重复", "都覆盖", "仅本组", "仅对照", "都未覆盖", "净增"]), ""]
    lines += ["## 函数", "",
              "G122 按函数分组。D25 没有函数名，下表和去一函数、函数等权、有净差的组数按修复簇（cluster_id）分组，列名仍是 function。",
              "", _slice_table(
        data["functions"], contrasts, ["cohort", "contrast", "function", "sum_d", "n_targets", "mean_d"],
        ["队列", "比较", "函数", "差的和", "目标数", "函数内均值"]), ""]
    lines += ["## 去一函数", "", _slice_table(
        data["lofo"], contrasts, ["cohort", "contrast", "function", "delta_pp", "n_targets"],
        ["队列", "比较", "去掉的函数", "百分点", "剩余目标"]), ""]
    lines += ["## 其他口径", "",
              "下表是同一主比较的资格、预算、六基线共同定义、排除卡库、旧池零覆盖和新结构指标。",
              "", _other_views(comp, primary), ""]
    lines += ["## 负对照", ""]
    if "M3-M3S" in contrasts or "M5-M5S" in contrasts:
        lines.append("负对照的四格和区间在上面的主表里。")
    else:
        lines.append("本实验的直接对照不是置换组。置换负对照见 3.5B 和 3.5C。")
    lines.append("")
    lines += ["## 新结构独立贡献", ""]
    for contrast in contrasts:
        row = _maybe(comp, cohort="G122", variant="main", eligibility="main",
                     contrast=contrast, metric="new_increment")
        if row is not None:
            lines.append(f"- G122 {contrast} 新结构独立贡献 {_pp(row.delta_pp)} 个百分点。")
    lines.append("")
    lines += ["## 共同预算", ""]
    budget = _maybe(comp, cohort="G122", variant="budget", eligibility="main",
                    contrast=primary, metric="any_strict")
    if budget is None:
        lines.append("没有共同预算行。")
    else:
        lines.append(f"G122 {primary} 在共同预算下为 {_pp(budget.delta_pp)} 个百分点"
                     f"（区间 {_pp(budget.ci_low_pp)} 到 {_pp(budget.ci_high_pp)}）。")
    lines.append("")
    lines += ["## 六基线共同定义子集", ""]
    six = _maybe(comp, cohort="G122", variant="six_def", eligibility="main",
                 contrast=primary, metric="any_strict")
    if six is None:
        lines.append("没有 six_def 行。")
    else:
        lines.append(f"G122 {primary} 的 six_def 差为 {_pp(six.delta_pp)} 个百分点。")
    lines.append(_input_counts(prod, "six_def"))
    lines.append("")
    lines += ["## 排除卡库", ""]
    excl = _maybe(comp, cohort="G122", variant="excl_card_db", eligibility="main",
                  contrast=primary, metric="any_strict")
    if excl is None:
        lines.append("没有 excl_card_db 行。")
    else:
        lines.append(f"G122 {primary} 排除卡库后差为 {_pp(excl.delta_pp)} 个百分点。")
    lines.append(_input_counts(prod, "excl_card_db"))
    lines.append("")
    lines += ["## D25", ""]
    d25 = _maybe(comp, cohort="D25", variant="main", eligibility="main",
                 contrast=primary, metric="any_strict")
    if d25 is None:
        lines.append("没有 D25 行。")
    else:
        lines.append(f"D25 {primary} 为 {_pp(d25.delta_pp)} 个百分点"
                     f"（区间 {_pp(d25.ci_low_pp)} 到 {_pp(d25.ci_high_pp)}，"
                     f"每轮净增 {_pp(d25.mean_targets_per_round)} 个目标）。")
    lines.append("")
    lines += ["## 误报", ""]
    for arm in common.ARMS:
        alarm = _prod(prod, cohort="G122", variant="main", arm=arm, stat="ref_alarm_rate", key="")
        share = _prod(prod, cohort="G122", variant="main", arm=arm, stat="alarm_candidate_rate", key="")
        per = _prod(prod, cohort="G122", variant="main", arm=arm, stat="alarms_per_5slots", key="")
        if alarm is None:
            continue
        lines.append(
            f"- {arm}：参考误报率 {_pp(100 * float(alarm.value)) if not _missing(alarm.value) else 'NA'}%，"
            f"至少一次误报的有效候选比例 "
            f"{_pp(100 * float(share.value)) if share is not None and not _missing(share.value) else 'NA'}%，"
            f"每五槽误报 {_pp(per.value) if per is not None else 'NA'} 次。"
        )
    lines.append("")
    lines += ["## 适用率", ""]
    for arm in common.ARMS:
        rate = _prod(prod, cohort="G122", variant="main", arm=arm, stat="applicable_rate", key="main")
        if rate is None:
            continue
        shown = "NA" if _missing(rate.value) else _pp(100 * float(rate.value))
        lines.append(f"- {arm}：适用率 {shown}%（可实例化 {_num(rate.numerator, 0)} / 输入 {_num(rate.denominator, 0)}）。")
    lines.append("")
    lines += ["## 成本和产出", ""]
    lines.append(
        "组间成本比是每五槽 logical_sides（缓存前回算的单侧执行数）之比，另报每五槽输出 token 之比。"
        "costs.csv 的墙钟列 wall_seconds 或 wall_seconds_shared 是共享批次的时间，只展示，不用于预警。"
    )
    lines.append("")
    lines.extend(_cost_lines(prod))
    lines.append("")
    lines.extend(_invalid_lines(prod))
    lines.append("")
    lines += ["## 事后诊断", ""]
    lines.extend(_diagnostic_lines(data))
    lines.append("")
    lines += ["## 判定和结果模式", ""]
    lines.extend(_decision_lines(data))
    lines.append("")
    lines.append(_limits())
    lines.append("")
    return lines


def _document(kind, data, results: Path, reports: Path):
    name, title, contrasts, primary = REPORTS[kind]
    lines = [f"# {title}", ""]
    lines.extend(_screen_questions(data, contrasts))
    lines.append("")
    lines.extend(_body(data, contrasts, primary))
    lines.extend(_footer(results, reports, [results / item for item in FILES]))
    lines.append("")
    return name, "\n".join(lines)


def _summary(data, results: Path, reports: Path):
    lines = ["# 3.5 总览", ""]
    lines.extend(_screen_questions(data, DIRECT))
    lines.append("")
    lines.append("三份分项报告分别写失败经验、成败对应和历史分歧。下面只重复主比较的四格。")
    lines.append("")
    lines.extend(_body(data, DIRECT, "M3-M2"))
    lines.extend(_footer(results, reports, [results / item for item in FILES]))
    lines.append("")
    return "3.5_summary.md", "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="phase3.exp35 report",
                                     description="Write the OracleEvo 3.5 v1 markdown reports from aggregates.")
    parser.add_argument("--results-dir", type=Path, default=common.RESULTS)
    parser.add_argument("--reports-dir", type=Path, default=common.REPORTS)
    parser.add_argument("--build-dir", type=Path, default=common.BUILD,
                        help="Accepted for a uniform CLI. Report does not read it.")
    try:
        args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    except SystemExit as exc:
        return int(exc.code or 0)
    results = Path(args.results_dir)
    reports = Path(args.reports_dir)
    data = _load(results)
    written = []
    for kind in ("A", "B", "C"):
        name, text = _document(kind, data, results, reports)
        common.atomic_write_text(reports / name, text)
        written.append(name)
    name, text = _summary(data, results, reports)
    common.atomic_write_text(reports / name, text)
    written.append(name)
    print("\n".join(written))
    return 0
