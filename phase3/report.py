"""Rebuild the Phase 3 reports from result files already on disk.

Does not run SQL, train a model, or modify any result file.

    python phase3/report.py
    python phase3/report.py --results phase3/results/v1 --build builds/_phase3/v1 --out reports/phase3
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from phase2.divergence_case import KILLED, SAME, SAME_WRONG, UNDEFINED
from phase3 import common

OUTCOME_CODE = {SAME: "F1", SAME_WRONG: "F2", KILLED: "Hit", UNDEFINED: "MUT_UNKNOWN"}
DESIGN_PLAN = {"H": 4785, "R": 4524, "overlap": 639, "union": 8670}
DESIGN_TIERS = {"N": 210, "S": 409, "C": 361, "P": 223}
DESIGN_KINDS = {"F1": 546, "F2": 38, "Hit": 0}
DESIGN_PAIR_TOTAL = 584
LABEL_ZH = {
    "strong_support": "实用幅度有较强支持",
    "support": "支持继续",
    "not_practical": "未达到实用幅度",
    "reverse": "反向",
    "insufficient": "证据不足",
}
SUPPORT_LABELS = {"strong_support", "support", "实用幅度有较强支持", "支持继续"}
RESEARCH_ROWS = (
    ("3.1 支持，3.2 未支持", "候选覆盖集合与重叠关系，静态组合可作为强基线", "动态记忆是否值得额外开销"),
    ("3.2 支持，3.3 的增益被 Reach 吸收", "场景条件下的有效性、适用率和支持度", "“两边走法不同”能否独立指导设计"),
    ("3.3 在已知位置有效，Blind 无增益", "把位置分歧保留为历史分析字段", "未来场景中如何获得有效的事前信号"),
    ("3.3 的不对称增量稳定，3.4 也可复核", "记录同一场景中哪些走法差异与哪类失败共同出现，并保留反例", "这种记录能否跨任务改善候选设计，交给后续 3.5–3.7"),
    ("各结果随函数或库反转，或独立样本极少", "记录证据范围和反例，保留简单基线", "先补独立复核样本，暂不扩建记忆结构"),
)
REPORTS = (
    "3.0_data.md",
    "3.1_complementarity.md",
    "3.2_conditional.md",
    "3.3_divergence.md",
    "3.4_failure.md",
    "summary.md",
)


def is_support(label) -> bool:
    if isinstance(label, dict):
        label = label.get("label")
    return label in SUPPORT_LABELS


def label_text(value) -> str:
    if isinstance(value, dict):
        if "label" not in value or value.get("label") is None:
            return "缺失：label"
        value = value["label"]
    if value is None or value == "":
        return "缺失：label"
    return LABEL_ZH.get(value, str(value))


def research_matches(facts: dict) -> list[int]:
    """Pick design-table rows from stored labels and flags. Index matches RESEARCH_ROWS."""
    picked = []
    if facts.get("s31") and not facts.get("s32"):
        picked.append(0)
    if facts.get("s32") and facts.get("reach_only") is True:
        picked.append(1)
    if facts.get("s33") and facts.get("blind_stable") is False:
        picked.append(2)
    if facts.get("asymmetry_focus") is True and facts.get("memory_candidate") is True:
        picked.append(3)
    if facts.get("scope_flip") or facts.get("few_samples"):
        picked.append(4)
    return picked


def applicability_sentence(inter_label, avail_label) -> str:
    if inter_label is None or avail_label is None:
        return "缺失：完整交集或实际可用性的判定，不能区分适用性与适用后的检测能力。"
    inter, avail = is_support(inter_label), is_support(avail_label)
    if avail and not inter:
        return "实际可用性提升而完整交集无提升，优先保留「是否能用」的信息。"
    if inter and not avail:
        return "完整交集有提升，但实际可用性未达到支持条件，适用性是瓶颈。"
    if inter and avail:
        return "完整交集与实际可用性都达到支持条件。只有可靠的折外换选收益才支持记录场景偏好。"
    return "完整交集与实际可用性都未达到支持条件。只有可靠的折外换选收益才支持记录场景偏好。"


def divergence_sentences(conclusions) -> str:
    if not isinstance(conclusions, dict):
        return "缺失：conclusions。"
    parts = []
    if conclusions.get("reach_only") is True:
        parts.append("D 优于 C 但 Asym 不优于 Reach，只支持可达性信息。")
    if conclusions.get("d_better_than_c") is True and conclusions.get("blind_stable") is False:
        parts.append("只有已知位置分歧有效而 Blind 无增益，可作为历史诊断依据，尚不能作为未知任务的在线选择依据。")
    if conclusions.get("asymmetry_focus") is True:
        parts.append("不对称增量满足设计里列为后续研究重点的附加条件。")
    if conclusions.get("blind_stable") is True:
        parts.append("Blind 也稳定有增益，才值得另测可获得性与采集开销。")
    if conclusions.get("single_side_only") is True:
        parts.append("只支持「单侧经过有信息」。")
    flags = "，".join(
        f"{key}={conclusions.get(key)}"
        for key in ("d_better_than_c", "reach_only", "asymmetry_focus", "blind_stable", "single_side_only")
    )
    parts.append(f"记录的结论标志：{flags}。")
    return "".join(parts)


def decision_lines(text: str) -> list[str]:
    """Rows dated 2026-12-16 whose stage cell starts with ``3.``."""
    found = []
    for line in text.splitlines():
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) >= 2 and cells[0] == "2026-12-16" and cells[1].startswith("3."):
            found.append(line.strip())
    return found


def question_lines(text: str) -> list[str]:
    found = []
    for line in text.splitlines():
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 2 or cells[0] in ("日期", "---"):
            continue
        task = cells[1]
        if task.startswith("3.") or "阶段 3" in task or "phase3" in task.lower():
            found.append(line.strip())
    return found


def _finite(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def fmt_count(value) -> str:
    if value is None or value == "":
        return "NA"
    if isinstance(value, str):
        text = value.strip()
        if text in ("", "NA", "nan"):
            return "NA"
        try:
            value = float(text) if "." in text else int(text)
        except ValueError:
            return text
    if not _finite(value):
        return "NA"
    if isinstance(value, float) and abs(value - round(value)) < 1e-6:
        value = int(round(value))
    if isinstance(value, int) or (isinstance(value, float) and value == int(value)):
        return f"{int(value):,}"
    return f"{value:,.3f}"


def fmt_rate(value) -> str:
    if value is None or value == "":
        return "NA"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "NA"
    if not math.isfinite(number):
        return "NA"
    if number != 0 and abs(number) < 5e-4:
        return f"{number:.5f}"
    return f"{number:.3f}"


def fmt_ll(value) -> str:
    if value is None or value == "":
        return "NA"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "NA"
    if not math.isfinite(number):
        return "NA"
    return f"{number:.5f}"


def fmt_den(denominator) -> str:
    if denominator is None or denominator == "":
        return "缺失：分母"
    try:
        den = float(denominator)
    except (TypeError, ValueError):
        return "缺失：分母"
    if den == 0:
        return "NA（分母为 0）"
    return fmt_count(denominator)


def fmt_div(numerator, denominator) -> str:
    shown = fmt_den(denominator)
    if shown.startswith("缺失") or shown.startswith("NA"):
        return shown
    return f"{fmt_count(numerator)}/{shown}"


def miss(name: str) -> str:
    return f"缺失：{name}"


def _exclusive_brief(value) -> str:
    if isinstance(value, dict):
        return f"{fmt_count(len(value))} 个键"
    if _finite(value):
        return fmt_count(value)
    return miss("exclusive")


def pick(obj, *path):
    current = obj
    walked = []
    for key in path:
        walked.append(str(key))
        if not isinstance(current, dict) or key not in current or current[key] is None:
            return None
        current = current[key]
    return current


def cell(value) -> str:
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\n", " ")


def md_table(rows: list[dict], columns: list[str]) -> str:
    if not rows:
        return "（无行）\n"
    head = "| " + " | ".join(columns) + " |"
    rule = "| " + " | ".join("---" for _ in columns) + " |"
    body = ["| " + " | ".join(cell(row.get(col, miss(col))) for col in columns) + " |" for row in rows]
    return "\n".join([head, rule, *body]) + "\n"


def xml_escape(value) -> str:
    return (str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))


def display(path: Path) -> str:
    try:
        return path.resolve().relative_to(common.REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


class Store:
    def __init__(self):
        self.used: list[Path] = []

    def _take(self, path: Path) -> Path | None:
        if path.is_file():
            self.used.append(path)
            return path
        return None

    def json(self, path: Path):
        found = self._take(path)
        if found is None:
            return None
        try:
            return json.loads(found.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            return {"_parse_error": str(exc)}

    def csv(self, path: Path):
        found = self._take(path)
        if found is None:
            return None
        with found.open(encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))

    def text(self, path: Path):
        found = self._take(path)
        if found is None:
            return None
        return found.read_text(encoding="utf-8")

    def paths(self) -> list[Path]:
        seen = []
        for path in self.used:
            if path not in seen:
                seen.append(path)
        return seen


def footer(store: Store, command: str, collapse_shards: bool = False) -> str:
    lines = ["## 重算命令", "", f"重算命令：`{command}`。该命令只读结果文件，不执行 SQL，不训练模型。", "",
             "## 本报告用到的结果文件及其 sha256", ""]
    paths = store.paths()
    if not paths:
        lines.append("缺失：没有读到结果文件。")
    shards = [path for path in paths if path.name == "db_meta.json" and "shards" in path.parts]
    listed = [path for path in paths if path not in shards] if collapse_shards else paths
    for path in listed:
        lines.append(f"- `{display(path)}` `{common.sha256_file(path)}`")
    if collapse_shards and shards:
        lines.append(
            f"- 分片 `db_meta.json` 共 {fmt_count(len(shards))} 个。"
            "完整清单见各库分片目录中的 `db_meta.json`（索引 `shards_index.json`）。"
        )
    lines.append("")
    lines.append("未读取 parquet 明细。报告不从明细重新计算指标。")
    return "\n".join(lines) + "\n"


_LIST = re.compile(r"(-|\d+\.) ")


def md_paragraphs(text: str) -> str:
    """Blank line between adjacent text lines so Markdown keeps them apart; tables, lists, code stay contiguous."""
    out, fence = [], False
    for line in text.split("\n"):
        s = line.strip()
        prev = out[-1].strip() if out else ""
        if s.startswith("```"):
            if not fence and prev:
                out.append("")
            fence = not fence
            out.append(line)
            continue
        if fence or not s or not prev or prev.startswith("```"):
            out.append(line)
            continue
        same_table = s.startswith("|") and prev.startswith("|")
        same_list = bool(_LIST.match(s)) and bool(_LIST.match(prev))
        if not (same_table or same_list):
            out.append("")
        out.append(line)
    return "\n".join(out)


def write_text(path: Path, text: str) -> None:
    if path.suffix == ".md":
        text = md_paragraphs(text)
    common.atomic_write_text(path, text if text.endswith("\n") else text + "\n")


def positive_count(values) -> tuple[int | None, int | None]:
    if isinstance(values, list):
        usable = [item for item in values if _finite(item)]
        return sum(item > 0 for item in usable), len(usable) if values else 0
    if isinstance(values, dict):
        nums = []
        for item in values.values():
            if _finite(item):
                nums.append(item)
            elif isinstance(item, dict):
                for key in ("diff", "relative", "primary", "absolute"):
                    if _finite(item.get(key)):
                        nums.append(item[key])
                        break
        return sum(item > 0 for item in nums), len(nums)
    return None, None


def interval(record, lo_key="lo", hi_key="hi", kind="rate") -> str:
    if not isinstance(record, dict):
        return miss("区间")
    formatter = fmt_ll if kind == "ll" else fmt_rate
    missing = [key for key in (lo_key, hi_key) if key not in record or record.get(key) is None]
    if missing:
        return miss(",".join(missing))
    return f"[{formatter(record[lo_key])}, {formatter(record[hi_key])}]"


def load_metas(build: Path, index: dict | None, store: Store) -> list[dict]:
    if not isinstance(index, dict):
        return []
    metas = []
    for name in sorted(index):
        path = build / "shards" / name / "db_meta.json"
        meta = store.json(path)
        if isinstance(meta, dict):
            meta = dict(meta)
            meta["_db"] = name
            metas.append(meta)
        else:
            metas.append({"_db": name, "_missing": True})
    return metas


def stable_names(results: Path) -> list[str]:
    if not results.is_dir():
        return []
    return sorted(path.name for path in results.iterdir() if "_stable" in path.name and path.is_file())


def quote_block(lines: list[str], empty: str) -> str:
    if not lines:
        return empty + "\n"
    blocks = []
    for line in lines:
        blocks.append("```")
        blocks.append(line)
        blocks.append("```")
    return "\n".join(blocks) + "\n"


def section_resources(metas: list[dict], index) -> str:
    lines = ["## 执行资源", ""]
    if index is None:
        lines.append(miss("shards_index.json"))
        return "\n".join(lines) + "\n"
    if not metas:
        lines.append(miss("db_meta.json"))
        return "\n".join(lines) + "\n"
    rows = []
    seconds, rss_self, rss_child, nbytes, errors = [], [], [], [], []
    for meta in metas:
        name = meta.get("_db")
        if meta.get("_missing"):
            rows.append({"库": name, "耗时秒": miss("seconds"), "自身峰值KiB": miss("maxrss_self_kib"),
                         "子进程峰值KiB": miss("maxrss_children_kib"), "分片字节": miss("shard_bytes"),
                         "setup": miss("setup_status")})
            continue
        rows.append({
            "库": name,
            "耗时秒": fmt_count(meta.get("seconds")) if "seconds" in meta else miss("seconds"),
            "自身峰值KiB": fmt_count(meta.get("maxrss_self_kib")) if "maxrss_self_kib" in meta else miss("maxrss_self_kib"),
            "子进程峰值KiB": fmt_count(meta.get("maxrss_children_kib")) if "maxrss_children_kib" in meta else miss("maxrss_children_kib"),
            "分片字节": fmt_count(meta.get("shard_bytes")) if "shard_bytes" in meta else miss("shard_bytes"),
            "setup": meta.get("setup_status", miss("setup_status")),
        })
        if _finite(meta.get("seconds")):
            seconds.append(meta["seconds"])
        if _finite(meta.get("maxrss_self_kib")):
            rss_self.append((meta["maxrss_self_kib"], name))
        if _finite(meta.get("maxrss_children_kib")):
            rss_child.append((meta["maxrss_children_kib"], name))
        if _finite(meta.get("shard_bytes")):
            nbytes.append(meta["shard_bytes"])
        for message in meta.get("setup_errors") or []:
            errors.append(f"{name}: {message}")
    lines.append(f"分片索引中的库数：{fmt_count(len(metas))}。")
    lines.append(f"总耗时（各库 `seconds` 之和）：{fmt_count(sum(seconds)) if seconds else miss('seconds')} 秒。")
    if seconds:
        ordered = sorted(seconds)
        mid = ordered[len(ordered) // 2] if len(ordered) % 2 else (ordered[len(ordered) // 2 - 1] + ordered[len(ordered) // 2]) / 2
        lines.append(f"耗时分布：最小 {fmt_count(ordered[0])}，中位 {fmt_count(mid)}，最大 {fmt_count(ordered[-1])} 秒。")
    else:
        lines.append(miss("耗时分布"))
    if rss_self:
        peak, db = max(rss_self)
        lines.append(f"自身峰值内存：{fmt_count(peak)} KiB（{db}）。")
    else:
        lines.append(miss("maxrss_self_kib"))
    if rss_child:
        peak, db = max(rss_child)
        lines.append(f"子进程峰值内存：{fmt_count(peak)} KiB（{db}）。")
    else:
        lines.append(miss("maxrss_children_kib"))
    lines.append(f"分片总字节数：{fmt_count(sum(nbytes)) if nbytes else miss('shard_bytes')}。")
    lines.append(f"setup_errors 条数：{fmt_count(len(errors))}。" + (" " + "；".join(errors) if errors else ""))
    lines.append("跳过数量：" + miss("跳过数量") + "。`db_meta.json` 没有该字段。")
    lines.append("")
    lines.append(md_table(rows[:TABLE_CAP], ["库", "耗时秒", "自身峰值KiB", "子进程峰值KiB", "分片字节", "setup"]))
    lines.append(f"完整表见各库 `db_meta.json`（共 {fmt_count(len(rows))} 行）。")
    return "\n".join(lines)


def section_funnel(rows) -> str:
    lines = ["## 统一漏斗", ""]
    if rows is None:
        lines.append(miss("funnel.csv"))
        return "\n".join(lines) + "\n"
    columns = ["granularity", "cohort", "setup_flag", "attempts", "no_slot", "not_expanded", "ref_unknown",
               "ref_mismatch", "mut_unknown", "F1", "F2", "Hit", "n_defined", "trace_unreliable",
               "unstable_setup_dbs", "unstable_mutant_dbs"]
    formatted = []
    for row in rows:
        formatted.append({col: fmt_count(row[col]) if col in row and col not in ("granularity", "cohort", "setup_flag") else row.get(col, miss(col)) for col in columns})
    lines.append("同一张表同时有 opp（机会）和 units（改写对）两种粒度，以及 H、R、P 与 setup 层。")
    lines.append("`n_defined` 应为 F1+F2+Hit。下表数字来自 `funnel.csv`，没有重新加总核对以外的计算。")
    bad = []
    for row in rows:
        try:
            defined = int(row["n_defined"])
            parts = int(row["F1"]) + int(row["F2"]) + int(row["Hit"])
            attempts = int(row["attempts"])
            steps = sum(int(row[key]) for key in ("no_slot", "not_expanded", "ref_unknown", "ref_mismatch", "mut_unknown")) + defined
        except (KeyError, TypeError, ValueError):
            bad.append(miss("漏斗字段"))
            continue
        if defined != parts or attempts != steps:
            bad.append(f"{row.get('granularity')}/{row.get('cohort')}/{row.get('setup_flag')}: n_defined={defined}, F1+F2+Hit={parts}, attempts={attempts}, 前序+defined={steps}")
    lines.append("逐行核对：" + ("全部行满足 n_defined=F1+F2+Hit 且 attempts 等于前序步骤与 defined 之和。" if not bad else "；".join(bad)))
    lines.append("")
    lines.append(md_table(formatted, columns))
    return "\n".join(lines)


def compat_totals_text(totals) -> str | None:
    if not isinstance(totals, dict) or not all(isinstance(totals.get(k), dict) for k in ("old", "new")):
        return None
    return "；".join(f"{k} 旧 {fmt_count(totals['old'].get(k))} / 新 {fmt_count(totals['new'].get(k))}"
                    for k in ("n", "defined", "killed"))


def section_compat(rows, unstable, exclude, totals=None) -> str:
    lines = ["## 历史兼容核对", ""]
    lines.append("设计记载的旧汇总是 n=1,827,581、defined=1,774,701。")
    text = compat_totals_text(totals)
    lines.append(("全库总和（`compat_totals.json`，" + f"{fmt_count(totals.get('databases'))} 个库）：" + text + "。")
                 if text else miss("compat_totals.json") + "。")
    lines.append("下面的和只加 `replay_diff.csv` 里的差异键。")
    if rows is None:
        lines.append(miss("replay_diff.csv"))
    else:
        base, panel = [], []
        for row in rows:
            (panel if row.get("tier") == "killed_by" else base).append(row)
        lines.append(f"差异键数：{fmt_count(len(rows))}。其中 tier=killed_by 的行：{fmt_count(len(panel))}。其余差异键：{fmt_count(len(base))}。")
        totals = {key: 0 for key in ("old_n", "old_defined", "old_killed", "new_n", "new_defined", "new_killed")}
        blanks = {key: 0 for key in totals}
        non_numeric = {key: 0 for key in totals}
        mutants = {}
        for row in base:
            mutants.setdefault(row.get("mutant_id", miss("mutant_id")), 0)
            mutants[row["mutant_id"] if "mutant_id" in row else miss("mutant_id")] += 1
            for key in totals:
                raw = row.get(key, "")
                if raw in ("", None):
                    blanks[key] += 1
                    continue
                try:
                    totals[key] += int(raw)
                except (TypeError, ValueError):
                    non_numeric[key] += 1
        lines.append("基线差异键上的旧/新之和：" + "，".join(f"{key}={fmt_count(totals[key])}（空 {fmt_count(blanks[key])}）" for key in totals) + "。")
        if any(non_numeric.values()):
            lines.append("非整数单元格未计入上面的和：" + "，".join(f"{key}={fmt_count(non_numeric[key])}" for key in totals if non_numeric[key]) + "。")
        lines.append("涉及变异体及键数：" + ("，".join(f"{name} {fmt_count(count)}" for name, count in sorted(mutants.items())) if mutants else "无。"))
        if panel:
            panel_mutants = sorted({row.get("mutant_id", "") for row in panel})
            lines.append("killed_by 差异涉及变异体：" + "，".join(panel_mutants) + "。")
        lines.append("")
        show = []
        for row in rows:
            show.append({key: (row.get(key) if row.get(key) not in ("", None) else "空") for key in
                         ("db", "oracle", "mutant_id", "tier", "old_n", "old_defined", "old_killed", "new_n", "new_defined", "new_killed")})
        lines.append(md_table(show[:TABLE_CAP], ["db", "oracle", "mutant_id", "tier", "old_n", "old_defined", "old_killed", "new_n", "new_defined", "new_killed"]))
        lines.append(cap_note("replay_diff.csv", len(show)))
    lines.append("## 兼容核对与不稳定变异体")
    lines.append("")
    if not isinstance(unstable, dict):
        lines.append(miss("unstable_mutants.json") + "。原因分类没有写入结果文件，本报告不根据重试日志另行分类。")
    else:
        lines.append(f"差异行数：{fmt_count(unstable.get('diff_rows', miss('diff_rows')))}。")
        counted = cause_table(unstable)
        if counted is None:
            lines.append(miss("causes"))
        else:
            lines.append("按 `causes` 计数：")
            lines.append(md_table(counted, ["cause", "计数"]))
        mutants = unstable.get("mutants")
        if isinstance(mutants, dict):
            cause_rows = []
            for name, info in sorted(mutants.items()):
                databases = info.get("databases")
                cause_rows.append({
                    "变异体": name,
                    "原因": info.get("cause", miss("cause")),
                    "差异键": fmt_count(info.get("diff_keys")) if isinstance(info, dict) and "diff_keys" in info else miss("diff_keys"),
                    "库数": fmt_count(len(databases)) if isinstance(databases, list) else miss("databases"),
                    "uniq_diff_keys": fmt_count(info.get("uniq_diff_keys")) if isinstance(info, dict) and "uniq_diff_keys" in info else miss("uniq_diff_keys"),
                })
            lines.append(md_table(cause_rows, ["变异体", "原因", "差异键", "库数", "uniq_diff_keys"]))
        else:
            lines.append(miss("mutants"))
    if isinstance(exclude, list):
        lines.append(f"稳定子集排除个数（`exclude_stable.json` 长度）：{fmt_count(len(exclude))}。")
    else:
        lines.append("稳定子集排除个数：" + miss("exclude_stable.json") + "。")
    return "\n".join(lines) + "\n"


def section_budget(metas) -> str:
    lines = ["## 执行预算", ""]
    rows = budget_rows(metas)
    if not rows:
        lines.append(miss("guard"))
        lines.append("这些语句算作变异侧未定义（MUT_UNKNOWN）。")
        return "\n".join(lines) + "\n"
    lines.append("来源各库 `db_meta.json` 的 `guard`。`budget_statements` 的值是记入预算的语句数。")
    lines.append("这些语句算作变异侧未定义（MUT_UNKNOWN）。")
    lines.append(md_table(rows, ["库", "变异体", "budget语句数", "预算秒数"]))
    return "\n".join(lines) + "\n"


def section_singleton(payload) -> str:
    lines = ["## 单例核对", ""]
    lines.append("期望（设计 3.0E）：按 owner 计 N/S/C/P = 210/409/361/223；按物理对计 P+C 为 584 = F1 546 + F2 38 + Hit 0。")
    lines.append("分片侧计数没有写入 `singleton_case.json`。" + miss("分片侧 N/S/C/P 与 F1/F2/Hit") + "。")
    if not isinstance(payload, dict):
        lines.append(miss("singleton_case.json"))
        return "\n".join(lines) + "\n"
    lines.append(f"变异体：{payload.get('mutant', miss('mutant'))}。tiers_match_stored：{payload.get('tiers_match_stored', miss('tiers_match_stored'))}。")
    for key, title in (("tiers_recomputed", "独立复现 tiers_recomputed"), ("tiers_stored", "归档 tiers_stored")):
        got = payload.get(key)
        if not isinstance(got, dict):
            lines.append(f"{title}：" + miss(key))
            continue
        same = {name: got.get(name) for name in DESIGN_TIERS} == DESIGN_TIERS and set(got) == set(DESIGN_TIERS)
        shown = "，".join(f"{name}={fmt_count(got.get(name))}" for name in ("N", "S", "C", "P"))
        lines.append(f"{title}：{shown}。与期望 {'一致' if same else '不一致'}。")
    outcomes = payload.get("asym_outcomes_total")
    if not isinstance(outcomes, dict):
        lines.append(miss("asym_outcomes_total"))
    else:
        mapped = {}
        unknown = []
        for name, count in outcomes.items():
            code = OUTCOME_CODE.get(name)
            if code is None:
                unknown.append(name)
            else:
                mapped[code] = mapped.get(code, 0) + count
        for code in DESIGN_KINDS:
            mapped.setdefault(code, 0)
        total = sum(mapped.get(code, 0) for code in ("F1", "F2", "Hit"))
        same = mapped == DESIGN_KINDS and total == DESIGN_PAIR_TOTAL and not unknown
        lines.append("独立复现的不对称结局：" + "，".join(f"{code}={fmt_count(mapped.get(code, 0))}" for code in ("F1", "F2", "Hit"))
                     + f"，合计 {fmt_count(total)}。与期望 {'一致' if same else '不一致'}。")
        if unknown:
            lines.append("未映射的结局键：" + "，".join(unknown) + "。")
    return "\n".join(lines) + "\n"


def section_rh(plan, outcome_rows) -> str:
    lines = ["## R∖H", ""]
    lines.append("设计说明：R\\H 按历史不可观察性筛过，不把它当随机总体。队列 R 的漏斗含与 H 重合的记录，不是 R\\H。")
    counts = plan.get("counts") if isinstance(plan, dict) else None
    if not isinstance(counts, dict):
        lines.append(miss("replay_plan.json counts"))
    else:
        shown = {key: counts.get(key) for key in ("H", "R", "overlap", "union")}
        lines.append("重放计划 counts：" + "，".join(f"{key}={fmt_count(shown[key]) if shown[key] is not None else miss(key)}" for key in shown) + "。")
        if all(_finite(shown[key]) for key in ("R", "overlap")):
            lines.append(f"R−重合 = {fmt_count(shown['R'] - shown['overlap'])}。")
        else:
            lines.append(miss("R-overlap"))
        same = shown == DESIGN_PLAN
        lines.append("与设计文档 3.0B 的计划计数（H 4,785、R 4,524、重合 639、并集 8,670）" + ("一致。" if same else "不一致。"))
    if outcome_rows is None:
        lines.append(miss("34_outcome_counts.csv"))
    else:
        chosen = [row for row in outcome_rows if row.get("dimension") == "R_minus_H"]
        if not chosen:
            lines.append(miss("dimension=R_minus_H"))
        else:
            lines.append("来源 `34_outcome_counts.csv` 中 dimension=R_minus_H 的行。")
            columns = ["cohort", "layer", "value", "F1", "F2", "Hit", "defined", "misses", "mutants"]
            formatted = [{col: fmt_count(row[col]) if col in row and col not in ("cohort", "layer", "value") else row.get(col, miss(col)) for col in columns} for row in chosen]
            lines.append(md_table(formatted, columns))
    return "\n".join(lines)


def section_support(payload) -> str:
    lines = ["## support.json 与是否补 Q", ""]
    if not isinstance(payload, dict):
        lines.append(miss("support.json"))
        return "\n".join(lines) + "\n"
    checks = payload.get("checks")
    if not isinstance(checks, dict):
        lines.append(miss("checks"))
    else:
        rows = []
        for name, item in checks.items():
            if not isinstance(item, dict):
                rows.append({"检查": name, "计数": miss(name), "阈值": miss("threshold"), "达到": miss("met")})
            else:
                rows.append({"检查": name, "计数": fmt_count(item.get("count")) if "count" in item else miss("count"),
                             "阈值": fmt_count(item.get("threshold")) if "threshold" in item else miss("threshold"),
                             "达到": item.get("met", miss("met"))})
        lines.append(md_table(rows, ["检查", "计数", "阈值", "达到"]))
    trigger = payload.get("trigger_q", miss("trigger_q"))
    lines.append(f"trigger_q：{trigger}。判定：{'补 Q' if trigger is True else '不补 Q' if trigger is False else trigger}。")
    diagnostics = payload.get("diagnostics")
    if isinstance(diagnostics, dict):
        for name, item in diagnostics.items():
            if isinstance(item, dict):
                lines.append(f"{name}：计数 {fmt_count(item.get('count'))}，分母 {fmt_count(item.get('total'))}，比例 {fmt_rate(item.get('rate')) if _finite(item.get('rate')) else item.get('rate', miss('rate'))}。")
            else:
                lines.append(f"{name}：" + miss(name))
    else:
        lines.append(miss("diagnostics"))
    return "\n".join(lines) + "\n"


def render_30(loaded, store, command, decisions) -> str:
    manifest, freeze, config = loaded["manifest"], loaded["freeze"], loaded["config"]
    lines = ["# 3.0 数据", "", "本报告只转写已有结果文件。", ""]
    lines.append("## 输入规模")
    lines.append("")
    if not isinstance(manifest, dict):
        lines.append(miss("manifest.json"))
    else:
        counts = manifest.get("counts")
        lines.append("来源 `manifest.json` 的 `counts`。" if isinstance(counts, dict) else miss("counts"))
        if isinstance(counts, dict):
            rows = [{"项": key, "数": fmt_count(value) if _finite(value) else value} for key, value in counts.items()]
            lines.append(md_table(rows, ["项", "数"]))
        allocation = manifest.get("allocation")
        if isinstance(allocation, dict):
            lines.append(f"allocation.additional={fmt_count(allocation.get('additional'))}，random_pairs={fmt_count(allocation.get('random_pairs'))}，shared={fmt_count(allocation.get('shared'))}，panel_size={fmt_count(allocation.get('panel_size'))}。")
            folds = allocation.get("folds")
            if isinstance(folds, list):
                lines.append(md_table([{key: fmt_count(row.get(key)) for key in ("fold", "functions", "gaps", "mutants")} for row in folds],
                                      ["fold", "functions", "gaps", "mutants"]))
        else:
            lines.append(miss("allocation"))
        lines.append(f"protocol：{manifest.get('protocol', miss('protocol'))}。assignment_hash：{manifest.get('assignment_hash', miss('assignment_hash'))}。status：{manifest.get('status', miss('status'))}。")
    lines.append("## 冻结指纹")
    lines.append("")
    if not isinstance(freeze, dict):
        lines.append(miss("freeze.json"))
    else:
        lines.append(f"代码提交 git_rev：{freeze.get('git_rev', miss('git_rev'))}。")
        lines.append(f"protocol：{freeze.get('protocol', miss('protocol'))}。seed：{freeze.get('seed', miss('seed'))}。")
        versions = freeze.get("versions")
        lines.append("版本：" + (json.dumps(versions, ensure_ascii=False) if isinstance(versions, dict) else miss("versions")) + "。")
        recorded = {"config_sha256": freeze.get("config_sha256"), "manifest_sha256": freeze.get("manifest_sha256")}
        current = {}
        for name, filename in (("config_sha256", "config.json"), ("manifest_sha256", "manifest.json")):
            path = store.paths()
            match = [item for item in path if item.name == filename]
            current[name] = common.sha256_file(match[-1]) if match else None
        for name in recorded:
            left, right = recorded[name], current[name]
            if left is None:
                lines.append(miss(name))
            elif right is None:
                lines.append(f"{name} 记录值 `{left}`。当前文件：" + miss(filename if False else name))
            else:
                lines.append(f"{name} 记录值 `{left}`。当前文件 `{right}`。{'一致' if left == right else '不一致'}。")
        mutants = freeze.get("mutants_sha256")
        lines.append(f"mutants_sha256 条数：{fmt_count(len(mutants)) if isinstance(mutants, dict) else miss('mutants_sha256')}。")
        binaries = freeze.get("binaries_sha256")
        if isinstance(binaries, dict):
            lines.append("binaries_sha256：" + "，".join(f"`{key}` `{value}`" for key, value in binaries.items()) + "。")
        else:
            lines.append(miss("binaries_sha256"))
        lines.append(f"sites_sha256：{freeze.get('sites_sha256', miss('sites_sha256'))}。")
    if not isinstance(config, dict):
        lines.append(miss("config.json"))
    lines.append("## 重放计划")
    lines.append("")
    plan = loaded["plan"]
    counts = plan.get("counts") if isinstance(plan, dict) else None
    if not isinstance(counts, dict):
        lines.append(miss("replay_plan.json"))
    else:
        lines.append("来源 `replay_plan.json` 的 `counts`，只读这四项，不展开 jobs。")
        lines.append("，".join(f"{key}={fmt_count(counts.get(key)) if counts.get(key) is not None else miss(key)}" for key in ("H", "R", "overlap", "union")) + "。")
    info = loaded["build_info"]
    if isinstance(info, dict):
        databases = info.get("databases")
        lines.append(f"分析表 `build_info.json` 的库：{', '.join(databases) if isinstance(databases, list) else miss('databases')}。")
        rows = info.get("rows")
        lines.append("分析表行数：" + (json.dumps(rows, ensure_ascii=False) if isinstance(rows, dict) else miss("rows")) + "。")
        manifest_dbs = pick(loaded["manifest"], "counts", "databases")
        if isinstance(databases, list) and _finite(manifest_dbs):
            lines.append(f"分析表库数 {fmt_count(len(databases))}，清单库数 {fmt_count(manifest_dbs)}。")
    else:
        lines.append(miss("build_info.json"))
    lines.append(section_resources(loaded["metas"], loaded["index"]))
    lines.append(section_funnel(loaded["funnel"]))
    lines.append("## UNSTABLE_SETUP 与 trace 不可靠")
    lines.append("")
    if loaded["funnel"] is None:
        lines.append(miss("funnel.csv"))
    else:
        for row in loaded["funnel"]:
            if row.get("granularity") == "opp" and row.get("setup_flag") == "all":
                lines.append(f"opp / {row.get('cohort')} / all：trace_unreliable={fmt_count(row.get('trace_unreliable'))}，unstable_setup_dbs={fmt_count(row.get('unstable_setup_dbs'))}，unstable_mutant_dbs={fmt_count(row.get('unstable_mutant_dbs'))}。")
        statuses = {}
        for meta in loaded["metas"]:
            statuses[meta.get("setup_status", miss("setup_status"))] = statuses.get(meta.get("setup_status", miss("setup_status")), 0) + 1
        lines.append("db_meta setup_status 计数：" + "，".join(f"{key}={fmt_count(value)}" for key, value in sorted(statuses.items())) + "。")
    lines.append(section_compat(loaded["diff"], loaded["unstable"], loaded.get("exclude_stable"), loaded.get("compat_totals")))
    lines.append(section_budget(loaded["metas"]))
    lines.append(section_singleton(loaded["singleton"]))
    lines.append(section_rh(loaded["plan"], loaded["outcome"]))
    lines.append(section_support(loaded["support"]))
    lines.append("## 偏离与决定")
    lines.append("")
    lines.append(quote_block(decisions, "没有 2026-12-16 且阶段名以 3. 开头的决定行。"))
    names = loaded["stable_names"]
    lines.append("敏感性文件：" + ("，".join(f"`{name}`" for name in names) if names else miss("*_stable 结果文件")) + "。")
    lines.append("")
    lines.append(footer(store, command, collapse_shards=True))
    return "\n".join(lines)


def k_coverage_svg(rows, primary) -> str:
    width, height = 760, 420
    series = {}
    if rows:
        for row in rows:
            if row.get("pool") == "clean" and row.get("layer") == "B" and row.get("universe") == "gap" and row.get("strategy") in ("random", "top", "greedy"):
                try:
                    series.setdefault(row["strategy"], []).append((int(float(row["k"])), float(row["coverage"])))
                except (TypeError, ValueError):
                    continue
        for values in series.values():
            values.sort()
    colors = {"random": "#6b7280", "top": "#305bbc", "greedy": "#00756c"}
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
             '<rect width="100%" height="100%" fill="white"/>',
             '<text x="16" y="24" font-family="sans-serif" font-size="14" fill="#18354a">3.1 K–Coverage（clean，层 B，gap）与折外边际增量</text>']
    if not series:
        parts.append(f'<text x="16" y="56" font-family="sans-serif" font-size="14">{xml_escape(miss("31_coverage.csv 的 clean/B/gap"))}</text></svg>')
        return "\n".join(parts) + "\n"
    left, top, plot_w, plot_h = 48, 40, 320, 150
    ks = sorted({k for values in series.values() for k, _ in values})
    ymax = max(value for values in series.values() for _, value in values)
    ymax = 1 if ymax <= 0 else ymax

    def xy(index, value):
        x = left + (0 if len(ks) == 1 else plot_w * index / (len(ks) - 1))
        y = top + plot_h - plot_h * (value / ymax)
        return x, y

    parts.append(f'<rect x="{left}" y="{top}" width="{plot_w}" height="{plot_h}" fill="none" stroke="#d0d7de"/>')
    for name, values in series.items():
        lookup = dict(values)
        points = []
        for index, k in enumerate(ks):
            if k in lookup:
                x, y = xy(index, lookup[k])
                points.append(f"{x:.1f},{y:.1f}")
        if points:
            parts.append(f'<polyline fill="none" stroke="{colors[name]}" stroke-width="2" points="{" ".join(points)}"/>')
        parts.append(f'<text x="{left + plot_w + 8}" y="{top + 16 + 18 * list(series).index(name)}" font-family="sans-serif" font-size="12" fill="{colors[name]}">{xml_escape(name)}</text>')
    for index, k in enumerate(ks):
        x, _ = xy(index, 0)
        parts.append(f'<text x="{x - 6:.1f}" y="{top + plot_h + 16}" font-family="sans-serif" font-size="11" fill="#18354a">{k}</text>')
    marginals = []
    if isinstance(primary, dict):
        for name, key in (("top", "marginal_top"), ("greedy", "marginal_greedy")):
            values = primary.get(key)
            if isinstance(values, list):
                marginals.append((name, values))
    base_y = 250
    parts.append(f'<text x="16" y="{base_y - 8}" font-family="sans-serif" font-size="12" fill="#18354a">折外边际增量（primary.marginal_top / marginal_greedy）</text>')
    if not marginals:
        parts.append(f'<text x="16" y="{base_y + 16}" font-family="sans-serif" font-size="12">{xml_escape(miss("marginal_top/marginal_greedy"))}</text>')
    else:
        longest = max(len(values) for _, values in marginals)
        peak = max([0, *[value for _, values in marginals for value in values if _finite(value)]]) or 1
        for slot, (name, values) in enumerate(marginals):
            color = colors[name]
            for index, value in enumerate(values):
                if not _finite(value):
                    continue
                bar_h = 80 * value / peak
                x = 48 + index * (640 / max(longest, 1))
                y = base_y + 90 - bar_h + slot * 0
                parts.append(f'<rect x="{x + slot * 6:.1f}" y="{y:.1f}" width="6" height="{bar_h:.1f}" fill="{color}"/>')
            parts.append(f'<text x="16" y="{base_y + 110 + 16 * slot}" font-family="sans-serif" font-size="12" fill="{color}">{xml_escape(name)}</text>')
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def heatmap_svg(rows) -> str:
    chosen = [row for row in (rows or []) if row.get("cohort") == "H" and row.get("setup") == "false"]
    oracles = sorted({row.get("oracle", "") for row in chosen})
    scenes = sorted({row.get("g", "") for row in chosen})
    if not chosen:
        body = f'<text x="16" y="40" font-family="sans-serif" font-size="14">{xml_escape(miss("32_support.csv 的 H/setup=false"))}</text>'
        return f'<svg xmlns="http://www.w3.org/2000/svg" width="640" height="80" viewBox="0 0 640 80"><rect width="100%" height="100%" fill="white"/>{body}</svg>\n'
    cell_w, cell_h, left, top = 118, 42, 168, 36
    width = left + cell_w * len(oracles) + 16
    height = top + cell_h * len(scenes) + 28
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
             '<rect width="100%" height="100%" fill="white"/>',
             '<text x="12" y="20" font-family="sans-serif" font-size="14" fill="#18354a">3.2 Oracle×g 命中率（H，setup=false，conditional_hit_rate）</text>']
    lookup = {(row.get("g"), row.get("oracle")): row for row in chosen}
    for col, oracle in enumerate(oracles):
        short = oracle.split("/")[-1]
        parts.append(f'<text x="{left + col * cell_w + 4}" y="{top - 8}" font-family="sans-serif" font-size="10" fill="#18354a">{xml_escape(short)}</text>')
    for row_i, scene in enumerate(scenes):
        parts.append(f'<text x="8" y="{top + row_i * cell_h + 24}" font-family="sans-serif" font-size="10" fill="#18354a">{xml_escape(scene)}</text>')
        for col, oracle in enumerate(oracles):
            item = lookup.get((scene, oracle), {})
            raw = item.get("conditional_hit_rate")
            try:
                rate = float(raw)
                shade = int(255 - 180 * max(0.0, min(rate, 1.0)))
                text = fmt_rate(rate)
            except (TypeError, ValueError):
                shade, text = 245, miss("conditional_hit_rate")
            mutants = item.get("n_mutants", miss("n_mutants"))
            databases = item.get("n_databases", miss("n_databases"))
            x, y = left + col * cell_w, top + row_i * cell_h
            parts.append(f'<rect x="{x}" y="{y}" width="{cell_w - 2}" height="{cell_h - 2}" fill="rgb({shade},{shade},255)" stroke="#d0d7de"/>')
            parts.append(f'<text x="{x + 4}" y="{y + 16}" font-family="sans-serif" font-size="11" fill="#18354a">{xml_escape(text)}</text>')
            parts.append(f'<text x="{x + 4}" y="{y + 32}" font-family="sans-serif" font-size="10" fill="#18354a">{xml_escape(f"m={mutants} db={databases}")}</text>')
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def folds_svg(main) -> str:
    comparisons = main.get("comparisons") if isinstance(main, dict) else None
    cd = comparisons.get("C->D") if isinstance(comparisons, dict) else None
    asym = comparisons.get("Reach->Asym") if isinstance(comparisons, dict) else None
    width, height = 760, 280
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
             '<rect width="100%" height="100%" fill="white"/>',
             '<text x="16" y="22" font-family="sans-serif" font-size="14" fill="#18354a">3.3 各折 C→D 相对降幅与 Reach→Asym 绝对差</text>']
    if not isinstance(cd, dict) or not isinstance(asym, dict):
        parts.append(f'<text x="16" y="52" font-family="sans-serif" font-size="14">{xml_escape(miss("C->D 或 Reach->Asym"))}</text></svg>')
        return "\n".join(parts) + "\n"

    def panel(title, record, y0, kind):
        folds = record.get("folds") if isinstance(record.get("folds"), dict) else {}
        keys = sorted(folds, key=lambda item: int(item) if str(item).isdigit() else str(item))
        values = []
        for key in keys:
            item = folds[key]
            number = item.get("relative") if kind == "rate" else item.get("absolute")
            values.append(number if _finite(number) else None)
        parts.append(f'<text x="16" y="{y0}" font-family="sans-serif" font-size="12" fill="#18354a">{xml_escape(title)} 总体 {xml_escape(interval(record, kind=kind))}</text>')
        nums = [value for value in values if value is not None]
        peak = max([abs(value) for value in nums], default=1) or 1
        for index, value in enumerate(values):
            x = 40 + index * 70
            if value is None:
                parts.append(f'<text x="{x}" y="{y0 + 40}" font-family="sans-serif" font-size="10">{xml_escape(miss(keys[index]))}</text>')
                continue
            bar = 50 * value / peak
            y = y0 + 70 if value >= 0 else y0 + 70 - abs(bar)
            color = "#00756c" if value >= 0 else "#9a3412"
            parts.append(f'<rect x="{x}" y="{y + (0 if value >= 0 else 0)}" width="28" height="{abs(bar):.1f}" fill="{color}"/>')
            shown = fmt_rate(value) if kind == "rate" else fmt_ll(value)
            parts.append(f'<text x="{x}" y="{y0 + 96}" font-family="sans-serif" font-size="10" fill="#18354a">{xml_escape(keys[index])}:{xml_escape(shown)}</text>')

    panel("C→D 相对降幅", cd, 48, "rate")
    panel("Reach→Asym 绝对 Log Loss 差", asym, 160, "ll")
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def outcome_svg(block, layer) -> str:
    width, height = 640, 220
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
             '<rect width="100%" height="100%" fill="white"/>',
             f'<text x="16" y="22" font-family="sans-serif" font-size="14" fill="#18354a">3.4 有定义配对的三类比例（{xml_escape(layer)}）与漏检内 F2</text>']
    if not isinstance(block, dict):
        parts.append(f'<text x="16" y="52" font-family="sans-serif" font-size="14">{xml_escape(miss("counts.total"))}</text></svg>')
        return "\n".join(parts) + "\n"
    defined = block.get("defined")
    try:
        defined_n = float(defined)
    except (TypeError, ValueError):
        defined_n = 0
    if defined_n == 0:
        parts.append(f'<text x="16" y="52" font-family="sans-serif" font-size="14">{xml_escape("NA（分母为 0）")}</text></svg>')
        return "\n".join(parts) + "\n"
    colors = {"F1": "#305bbc", "F2": "#b45309", "Hit": "#00756c"}
    x = 16
    for name in ("F1", "F2", "Hit"):
        try:
            share = float(block.get(name, 0)) / defined_n
        except (TypeError, ValueError):
            share = 0
        bar = 560 * share
        parts.append(f'<rect x="{x}" y="40" width="{bar:.1f}" height="28" fill="{colors[name]}"/>')
        parts.append(f'<text x="{x + 4}" y="86" font-family="sans-serif" font-size="12" fill="#18354a">{xml_escape(name)} {xml_escape(fmt_rate(share))} ({xml_escape(fmt_count(block.get(name)))}/{xml_escape(fmt_count(defined))})</text>')
        x += bar
    misses = block.get("misses")
    try:
        miss_n = float(misses)
        f2 = float(block.get("F2", 0))
        rate = block.get("F2_given_miss")
        rate_n = float(rate) if rate not in (None, "") else (f2 / miss_n if miss_n else None)
    except (TypeError, ValueError):
        miss_n, rate_n = None, None
    if miss_n in (None, 0) or rate_n is None:
        bottom = "NA（分母为 0）" if miss_n == 0 else miss("F2_given_miss")
    else:
        bottom = f"漏检内 F2 {fmt_rate(rate_n)}，分母 {fmt_count(miss_n)}"
        parts.append(f'<rect x="16" y="130" width="{560 * max(0.0, min(rate_n, 1.0)):.1f}" height="24" fill="#b45309"/>')
    parts.append(f'<text x="16" y="176" font-family="sans-serif" font-size="13" fill="#18354a">{xml_escape(bottom)}</text></svg>')
    return "\n".join(parts) + "\n"


def effect_view(record, kind="rate") -> dict:
    pos, usable = positive_count(record.get("fold_diffs") if "fold_diffs" in record else record.get("folds"))
    if record.get("positive_folds") is not None:
        pos = record.get("positive_folds")
    return {
        "效应": fmt_ll(record.get("absolute")) if kind == "ll" and "absolute" in record and "delta" not in record else fmt_rate(record.get("delta", record.get("relative", record.get("point")))),
        "区间": interval(record, "ci_low" if "ci_low" in record else "lo", "ci_high" if "ci_high" in record else "hi", kind),
        "分子": fmt_count(record.get("numerator")) if "numerator" in record else miss("numerator"),
        "分母": fmt_den(record.get("denominator")) if "denominator" in record else miss("denominator"),
        "为正折": miss("positive_folds") if pos is None else f"{fmt_count(pos)}/{fmt_count(usable if record.get('computable_folds') is None else record.get('computable_folds'))}",
        "簇": fmt_count(record.get("effective_clusters", record.get("n_clusters", record.get("clusters")))) if any(key in record for key in ("effective_clusters", "n_clusters", "clusters")) else miss("n_clusters"),
        "判定": label_text(record.get("verdict", record.get("label"))),
    }


def walk_effects(node, path=()):
    if isinstance(node, dict) and "delta" in node and ("label" in node or "verdict" in node):
        yield path, node
        return
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "primary":
                continue
            if isinstance(value, dict):
                yield from walk_effects(value, path + (key,))


TABLE_CAP = 30
POLICY_COHORTS = ("H", "R", "P")
POLICY_SPLITS = ("function", "db", "strict")
POLICY_COMPARISONS = ("intersection", "availability")
CAUSE_ORDER = ("nondeterministic", "unexplained", "uniq_only")


def raw_label(value):
    if isinstance(value, dict):
        return value.get("label")
    return value


def fold_text(record) -> str:
    if not isinstance(record, dict):
        return miss("positive_folds")
    pos, usable = positive_count(record.get("fold_diffs") if "fold_diffs" in record else record.get("folds"))
    if record.get("positive_folds") is not None:
        pos = record.get("positive_folds")
    if not _finite(pos):
        return miss("positive_folds")
    den = record.get("computable_folds")
    if den is None:
        den = usable
    if den is None:
        return fmt_count(pos)
    return f"{fmt_count(pos)}/{fmt_count(den) if _finite(den) else den}"


def cap_note(filename: str, total: int) -> str:
    return f"完整表见 `phase3/results/v1/{filename}`（共 {fmt_count(total)} 行）。"


def policy_grid(cohorts) -> list[dict]:
    """One row per cohort and split. Each cell is that cell's own label."""
    rows = []
    cohorts = cohorts if isinstance(cohorts, dict) else {}
    for cohort in POLICY_COHORTS:
        node = cohorts.get(cohort)
        for split in POLICY_SPLITS:
            split_node = node.get(split) if isinstance(node, dict) else None
            row = {"队列": cohort, "切分": split}
            for comparison in POLICY_COMPARISONS:
                record = split_node.get(comparison) if isinstance(split_node, dict) else None
                if not isinstance(record, dict) or record.get("label", record.get("verdict")) is None:
                    row[comparison] = miss(comparison if not isinstance(record, dict) else "label")
                else:
                    row[comparison] = label_text(record.get("label", record.get("verdict")))
            rows.append(row)
    return rows


def choice_main_rows(rows) -> list[dict] | None:
    """H, function, intersection, setup=false rows from 32_choices.csv."""
    if rows is None:
        return None
    kept = []
    for row in rows:
        setup = str(row.get("setup", "")).strip().lower()
        if (row.get("cohort") == "H" and row.get("split") == "function"
                and row.get("comparison") == "intersection" and setup == "false"):
            kept.append(row)

    def fold_key(row):
        text = str(row.get("fold", ""))
        return (0, int(text)) if text.isdigit() else (1, text)

    kept.sort(key=fold_key)
    return kept


def true_keys(mapping) -> list[str] | None:
    if not isinstance(mapping, dict):
        return None
    return [name for name, flag in mapping.items() if flag is True]


def count_block(summary, layer):
    block = pick(summary, "H", "counts", layer, "total")
    return block if isinstance(block, dict) else None


def divergence_label(summary):
    if not isinstance(summary, dict):
        return None
    conclusions = pick(summary, "runs", "H", "function", "conclusions")
    if isinstance(conclusions, dict) and conclusions.get("verdict") is not None:
        return raw_label(conclusions.get("verdict"))
    return raw_label(pick(summary, "runs", "H", "function", "main", "verdict"))


def failure_label(summary):
    if not isinstance(summary, dict):
        return None
    return raw_label(pick(summary, "H", "function", "primary", "verdict"))


def cohort_verdicts(runs) -> list[dict]:
    """Each cohort's own conclusion label. Missing cohorts stay missing."""
    rows = []
    runs = runs if isinstance(runs, dict) else {}
    for cohort in POLICY_COHORTS:
        splits = runs.get(cohort)
        if not isinstance(splits, dict):
            rows.append({"队列": cohort, "切分": miss(cohort), "判定": miss(cohort)})
            continue
        names = ["function"] if "function" in splits else []
        names.extend(name for name in splits if name not in names)
        if not names:
            rows.append({"队列": cohort, "切分": miss("split"), "判定": miss("verdict")})
            continue
        for split in names:
            subsets = splits.get(split)
            conclusions = subsets.get("conclusions") if isinstance(subsets, dict) else None
            main = subsets.get("main") if isinstance(subsets, dict) else None
            label = None
            if isinstance(conclusions, dict) and conclusions.get("verdict") is not None:
                label = conclusions.get("verdict")
            elif isinstance(main, dict):
                label = main.get("verdict")
            rows.append({"队列": cohort, "切分": split, "判定": label_text(label)})
    return rows


def agreement_text(main_label, stable_label, present: bool) -> str:
    main_text = label_text(main_label)
    if not present:
        return f"主判定 {main_text}。稳定子集判定：{miss('稳定子集')}。是否一致：缺失。"
    stable_text = label_text(stable_label)
    left, right = raw_label(main_label), raw_label(stable_label)
    if left in (None, "") or right in (None, ""):
        same = "缺失"
    else:
        same = "是" if left == right else "否"
    return f"主判定 {main_text}。稳定子集判定：{stable_text}。是否一致：{same}。"


def sensitivity_row(name, record, point_key, mutants) -> dict:
    if not isinstance(record, dict):
        return {"跑": name, "判定": miss("label"), "点估计": miss(point_key), "区间": miss("区间"),
                "正向折数": miss("positive_folds"), "变异体数": miss("n_mutants")}
    point = record.get(point_key)
    return {
        "跑": name,
        "判定": label_text(record.get("label", record.get("verdict"))),
        "点估计": fmt_rate(point) if point is not None else miss(point_key),
        "区间": interval(record),
        "正向折数": fold_text(record),
        "变异体数": fmt_count(mutants) if _finite(mutants) else miss("n_mutants"),
    }


def budget_rows(metas) -> list[dict]:
    rows = []
    for meta in metas or []:
        guard = meta.get("guard") if isinstance(meta, dict) else None
        if not isinstance(guard, dict):
            continue
        seconds = fmt_count(guard.get("budget_seconds")) if "budget_seconds" in guard else miss("budget_seconds")
        statements = guard.get("budget_statements")
        if not isinstance(statements, dict):
            rows.append({"库": meta.get("_db", miss("库")), "变异体": miss("budget_statements"),
                         "budget语句数": miss("budget_statements"), "预算秒数": seconds})
            continue
        for mutant in sorted(statements):
            rows.append({"库": meta.get("_db", miss("库")), "变异体": mutant,
                         "budget语句数": fmt_count(statements[mutant]), "预算秒数": seconds})
    return rows


def cause_table(unstable) -> list[dict] | None:
    if not isinstance(unstable, dict) or not isinstance(unstable.get("causes"), dict):
        return None
    causes = unstable["causes"]
    return [{"cause": name, "计数": fmt_count(causes[name]) if name in causes else miss(name)} for name in CAUSE_ORDER]


def render_31(loaded, store, command) -> str:
    summary = loaded["s31"]
    primary = summary.get("primary") if isinstance(summary, dict) else None
    lines = ["# 3.1 组合是否值得优化", ""]
    if not isinstance(primary, dict):
        lines.append("## 结论")
        lines.append("")
        lines.append(miss("31_summary.json primary"))
    else:
        pos = primary.get("positive_folds", miss("positive_folds"))
        folds = primary.get("computable_folds", miss("computable_folds"))
        lines.append("## 结论")
        lines.append("")
        lines.append(
            f"判定：{label_text(primary.get('verdict'))}。"
            f"层 {primary.get('layer', miss('layer'))}，池 {primary.get('pool', miss('pool'))}，K={fmt_count(primary.get('k', miss('k')))}。"
            f"主效应 Coverage(Greedy)−Coverage(Top)={fmt_rate(primary.get('delta')) if 'delta' in primary else miss('delta')}，"
            f"95% 区间 {interval(primary, 'ci_low', 'ci_high')}。"
            f"分子 Greedy {fmt_count(primary.get('numerator_greedy')) if 'numerator_greedy' in primary else miss('numerator_greedy')}，"
            f"Top {fmt_count(primary.get('numerator_top')) if 'numerator_top' in primary else miss('numerator_top')}，"
            f"分母 {fmt_den(primary.get('denominator')) if 'denominator' in primary else miss('denominator')}。"
            f"有效簇 {fmt_count(primary.get('effective_clusters')) if 'effective_clusters' in primary else miss('effective_clusters')}。"
            f"方向为正的折数 {fmt_count(pos) if _finite(pos) else pos}/{fmt_count(folds) if _finite(folds) else folds}。"
        )
        reasons = primary.get("verdict_reasons")
        if isinstance(reasons, list) and reasons:
            lines.append("判定理由：" + "；".join(str(item) for item in reasons) + "。")
        delta_min = pick(loaded["config"], "delta", "31_coverage")
        lines.append(f"实用差值 δ：{fmt_rate(delta_min) if delta_min is not None else miss('delta.31_coverage')}。来源 `config.json`。")
    lines.append("## 主比较")
    lines.append("")
    if isinstance(primary, dict):
        four = primary.get("four_cell") if isinstance(primary.get("four_cell"), dict) else {}
        lines.append("四格：均命中 {both}，仅 Greedy {greedy_only}，仅 Top {top_only}，均未命中 {neither}。".format(
            **{key: fmt_count(four[key]) if key in four else miss(key) for key in ("both", "greedy_only", "top_only", "neither")}))
        lines.append(f"Jaccard：{fmt_rate(primary.get('jaccard')) if 'jaccard' in primary else miss('jaccard')}。空集合数：{fmt_count(primary.get('empty_set_count')) if 'empty_set_count' in primary else miss('empty_set_count')}。")
        lines.append(f"并集上界分子：{fmt_count(primary.get('union_ceiling_numerator')) if 'union_ceiling_numerator' in primary else miss('union_ceiling_numerator')}。")
        by_k = primary.get("by_k")
        if isinstance(by_k, dict):
            rows = []
            for key in sorted(by_k, key=lambda item: float(item) if str(item).replace('.', '', 1).isdigit() else 0):
                item = by_k[key]
                rows.append({"K": key, "Greedy": fmt_count(item.get("numerator_greedy")), "Top": fmt_count(item.get("numerator_top")),
                             "差": fmt_rate(item.get("delta")), "区间": interval(item, "ci_low", "ci_high"),
                             "仅Greedy": fmt_count(pick(item, "four_cell", "greedy_only")), "仅Top": fmt_count(pick(item, "four_cell", "top_only"))})
            lines.append(md_table(rows, ["K", "Greedy", "Top", "差", "区间", "仅Greedy", "仅Top"]))
        else:
            lines.append(miss("by_k"))
        fold_rows = []
        for item in primary.get("fold_diffs") or []:
            if isinstance(item, dict):
                fold_rows.append({key: fmt_count(item.get(key)) if key != "fold" else item.get(key, miss("fold")) for key in ("fold", "diff", "greedy", "top", "n")})
        lines.append("逐折：" if fold_rows else miss("fold_diffs"))
        if fold_rows:
            lines.append(md_table(fold_rows, ["fold", "diff", "greedy", "top", "n"]))
    lines.append("## 次要与敏感性")
    lines.append("")
    contrasts = summary.get("contrasts") if isinstance(summary, dict) else None
    if isinstance(contrasts, dict):
        rows = []
        for pool, universes in contrasts.items():
            if not isinstance(universes, dict):
                continue
            for universe, layers in universes.items():
                if not isinstance(layers, dict):
                    continue
                for layer, item in layers.items():
                    if isinstance(item, dict):
                        rows.append({"池": pool, "集合": universe, "层": layer, "差": fmt_rate(item.get("delta")),
                                     "区间": interval(item, "ci_low", "ci_high"),
                                     "Greedy": fmt_count(item.get("numerator_greedy")), "Top": fmt_count(item.get("numerator_top")),
                                     "分母": fmt_count(item.get("denominator"))})
        lines.append(md_table(rows, ["池", "集合", "层", "差", "区间", "Greedy", "Top", "分母"]))
    else:
        lines.append(miss("contrasts"))
    if isinstance(primary, dict):
        for key in ("drop1", "drop3", "cost_individual", "cost_marginal"):
            item = primary.get(key)
            if isinstance(item, dict):
                lines.append(f"{key}：差 {fmt_rate(item.get('delta')) if 'delta' in item else '—'}，分子 {json.dumps({k: item.get(k) for k in item if k != 'four_cell'}, ensure_ascii=False)}。")
            else:
                lines.append(f"{key}：" + miss(key))
        lines.append(f"lofo_sign_flip：{primary.get('lofo_sign_flip', miss('lofo_sign_flip'))}。lofo_refit：{primary.get('lofo_refit', miss('lofo_refit'))}。")
        influential = primary.get("lofo_most_influential")
        lines.append("影响最大的函数：" + (json.dumps(influential, ensure_ascii=False) if isinstance(influential, dict) else miss("lofo_most_influential")) + "。")
        lofo = primary.get("lofo")
        if isinstance(lofo, list):
            rows = [{"函数": item.get("function", miss("function")), "去掉后差": fmt_rate(item.get("delta")),
                     "绝对变化": fmt_rate(item.get("abs_change")), "去掉条数": fmt_count(item.get("n_removed"))} for item in lofo if isinstance(item, dict)]
            lines.append(md_table(rows, ["函数", "去掉后差", "绝对变化", "去掉条数"]))
        else:
            lines.append(miss("lofo"))
    if isinstance(summary, dict):
        lines.append(f"闭式随机与模拟的最大绝对差：{fmt_count(summary.get('random_closed_form_max_abs_diff')) if 'random_closed_form_max_abs_diff' in summary else miss('random_closed_form_max_abs_diff')}。")
        real = summary.get("real")
        if isinstance(real, dict):
            rows = []
            for pool, strategies in real.items():
                if not isinstance(strategies, dict):
                    continue
                for strategy, modes in strategies.items():
                    if not isinstance(modes, dict):
                        continue
                    for mode, by_k in modes.items():
                        if not isinstance(by_k, dict):
                            continue
                        for k, item in by_k.items():
                            if isinstance(item, dict):
                                rows.append({"池": pool, "策略": strategy, "模式": mode, "K": k,
                                             "命中": fmt_count(item.get("n_hit")), "目标": fmt_count(item.get("n_targets")),
                                             "修复提交": fmt_count(item.get("n_fix_commits")),
                                             "误报目标": fmt_count(item.get("n_false_alarm_targets")),
                                             "误报次数": fmt_count(item.get("sum_false_alarms")),
                                             "命中ID": ",".join(item.get("hit_ids") or [])})
            lines.append(md_table(rows, ["池", "策略", "模式", "K", "命中", "目标", "修复提交", "误报目标", "误报次数", "命中ID"]))
        else:
            lines.append(miss("real"))
        counts = summary.get("counts")
        if isinstance(counts, dict):
            lines.append("矩阵规模：" + "，".join(f"{key}={fmt_count(value) if _finite(value) else json.dumps(value, ensure_ascii=False)}" for key, value in counts.items() if key != "pool_stats") + "。")
        issues = summary.get("issues")
        lines.append("错误：" + ("无。" if issues == [] else json.dumps(issues, ensure_ascii=False) if issues is not None else miss("issues")))
    coverage = loaded["coverage"]
    if coverage is None:
        lines.append(miss("31_coverage.csv"))
    else:
        keep = [row for row in coverage if row.get("strategy") in ("random", "top", "greedy", "greedy_minus_top", "random_sim", "union_ceiling", "cost_individual", "cost_marginal")]
        columns = ["pool", "layer", "universe", "strategy", "k", "numerator", "denominator", "coverage", "ci_low", "ci_high"]
        formatted = []
        for row in keep:
            formatted.append({col: (fmt_rate(row.get(col)) if col in ("coverage", "ci_low", "ci_high") and row.get(col) not in ("", None) else fmt_count(row.get(col)) if col in ("numerator", "denominator", "k") and row.get(col) not in ("", None) else row.get(col, miss(col))) for col in columns})
        lines.append(f"`31_coverage.csv` 保留策略后的行数 {fmt_count(len(formatted))}（原行数 {fmt_count(len(coverage))}）。")
        lines.append(md_table(formatted, columns))
    lines.append("## 图")
    lines.append("")
    lines.append("![3.1 K–Coverage](fig/31_coverage.svg)")
    lines.append("")
    lines.append("## 局限")
    lines.append("")
    lines.append("主判定取层 B。层 A 只作描述。次要池、全列、真实目标、去一函数和成本对照不替换主比较。")
    if isinstance(primary, dict) and primary.get("greedy_advantage") is False:
        lines.append(f"记录的 greedy_advantage 为 false。并集上界分子 {fmt_count(primary.get('union_ceiling_numerator')) if 'union_ceiling_numerator' in primary else miss('union_ceiling_numerator')}。")
    lines.append("耗时：" + (fmt_count(summary.get("elapsed_sec")) + " 秒。" if isinstance(summary, dict) and "elapsed_sec" in summary else miss("elapsed_sec")))
    lines.append("跳过：" + miss("跳过数量"))
    lines.append("")
    lines.append(footer(store, command))
    return "\n".join(lines)


def _rate_field(record, key) -> str:
    if not isinstance(record, dict) or key not in record:
        return miss(key)
    return fmt_rate(record.get(key))


def render_32(loaded, store, command) -> str:
    summary = loaded["s32"] if isinstance(loaded["s32"], dict) else {}
    primary = summary.get("primary") if isinstance(summary.get("primary"), dict) else None
    lines = ["# 3.2 哪些场景值得换 Oracle", ""]
    lines.append("## 结论")
    lines.append("")
    if primary is None:
        lines.append(miss("32_summary.json primary"))
        avail_label = None
        inter_label = None
    else:
        scope = primary.get("scope") or summary.get("primary_scope")
        verdict = label_text(primary.get("label"))
        if scope:
            verdict = f"{verdict}；{scope}"
        lines.append(
            f"判定：{verdict}。主效应 1000×（条件选择命中率 − 全局选择命中率）="
            f"{fmt_rate(primary.get('delta')) if 'delta' in primary else miss('delta')}，"
            f"95% 区间 {interval(primary)}。"
            f"方向为正的折数 {fold_text(primary)}。"
            f"有效簇 {fmt_count(primary.get('n_clusters')) if 'n_clusters' in primary else miss('n_clusters')}。"
        )
        if isinstance(primary.get("reasons"), list):
            lines.append("判定理由：" + "；".join(str(item) for item in primary["reasons"]) + "。")
        delta_min = pick(loaded["config"], "delta", "32_hits_per_1000")
        lines.append(f"实用差值 δ：{fmt_rate(delta_min) if delta_min is not None else miss('delta.32_hits_per_1000')}。")
        inter_label = primary.get("label")
        avail = pick(summary, "cohorts", primary.get("cohort", "H"), primary.get("split", "function"), "availability")
        avail_label = avail.get("label") if isinstance(avail, dict) else None
        if isinstance(avail, dict):
            lines.append(f"实际可用性对照的差：{fmt_rate(avail.get('delta')) if 'delta' in avail else miss('delta')}，区间 {interval(avail)}，判定 {label_text(avail.get('label'))}。")
        else:
            lines.append(miss("availability"))
        upper = primary.get("upper_minus_global")
        if _finite(upper) and _finite(delta_min) and upper < delta_min:
            lines.append(f"可达上界相对 Global 的增益 {fmt_rate(upper)} 小于实用差值，该池可改善空间有限。")
        elif upper is None:
            lines.append(miss("upper_minus_global"))
        lines.append(applicability_sentence(inter_label, avail_label))
    lines.append("## 主比较")
    lines.append("")
    if isinstance(primary, dict):
        lines.append(f"队列 {primary.get('cohort', miss('cohort'))}，切分 {primary.get('split', miss('split'))}，比较 {primary.get('comparison', miss('comparison'))}，setup {primary.get('setup', miss('setup'))}。")
        lines.append(f"相同选择比例 {fmt_rate(primary.get('same_rate')) if 'same_rate' in primary else miss('same_rate')}，"
                     f"换选胜/平/负 {fmt_rate(primary.get('switch_win')) if 'switch_win' in primary else miss('switch_win')}/"
                     f"{fmt_rate(primary.get('switch_tie')) if 'switch_tie' in primary else miss('switch_tie')}/"
                     f"{fmt_rate(primary.get('switch_loss')) if 'switch_loss' in primary else miss('switch_loss')}。")
        lines.append(f"仅条件命中的变异体 {fmt_count(primary.get('only_conditional_mutants')) if 'only_conditional_mutants' in primary else miss('only_conditional_mutants')}，"
                     f"仅全局命中的变异体 {fmt_count(primary.get('only_global_mutants')) if 'only_global_mutants' in primary else miss('only_global_mutants')}。")
        main_row = {
            "条件选择每千次": _rate_field(primary, "conditional_per_1000"),
            "全局选择每千次": _rate_field(primary, "global_per_1000"),
            "均匀随机每千次": _rate_field(primary, "uniform_per_1000"),
            "上界每千次": _rate_field(primary, "upper_per_1000"),
            "Δ每千次": _rate_field(primary, "delta"),
            "95%区间": interval(primary),
            "正向折数": fold_text(primary),
            "换选率": _rate_field(primary, "switch_rate"),
            "回退率": _rate_field(primary, "fallback_rate"),
            "机会数": fmt_count(primary.get("n_opportunities")) if "n_opportunities" in primary else miss("n_opportunities"),
            "变异体数": fmt_count(primary.get("n_mutants")) if "n_mutants" in primary else miss("n_mutants"),
            "有效簇": fmt_count(primary.get("n_clusters")) if "n_clusters" in primary else miss("n_clusters"),
            "加权差": fmt_count(primary.get("numerator")) if "numerator" in primary else miss("numerator"),
            "总权重": fmt_den(primary.get("denominator")) if "denominator" in primary else miss("denominator"),
        }
        lines.append(md_table([main_row], list(main_row)))
    lines.append("各格判定用该格自己的 label。")
    lines.append(md_table(policy_grid(summary.get("cohorts") if isinstance(summary, dict) else {}),
                          ["队列", "切分", *POLICY_COMPARISONS]))
    lines.append("## 逐折选中的 oracle")
    lines.append("")
    lines.append("H 主比较：function、intersection、setup=false。数字来自 `32_choices.csv`，本报告不从 parquet 重算。")
    chosen = choice_main_rows(loaded.get("choices"))
    if chosen is None:
        lines.append(miss("32_choices.csv"))
    elif not chosen:
        lines.append(miss("32_choices.csv 的 H/function/intersection/setup=false"))
    else:
        shown = []
        for row in chosen:
            shown.append({
                "fold": row.get("fold", miss("fold")),
                "全局oracle": row.get("global_oracle", miss("global_oracle")),
                "条件不同oracle数": fmt_count(row.get("n_cond_oracles")) if row.get("n_cond_oracles") not in ("", None) else miss("n_cond_oracles"),
                "global每千次": fmt_rate(row.get("global_per_1000")) if row.get("global_per_1000") not in ("", None) else miss("global_per_1000"),
                "cond每千次": fmt_rate(row.get("conditional_per_1000")) if row.get("conditional_per_1000") not in ("", None) else miss("conditional_per_1000"),
                "uniform每千次": fmt_rate(row.get("uniform_per_1000")) if row.get("uniform_per_1000") not in ("", None) else miss("uniform_per_1000"),
                "upper每千次": fmt_rate(row.get("upper_per_1000")) if row.get("upper_per_1000") not in ("", None) else miss("upper_per_1000"),
            })
        lines.append(md_table(shown, ["fold", "全局oracle", "条件不同oracle数", "global每千次", "cond每千次", "uniform每千次", "upper每千次"]))
    lines.append("## 稳定子集敏感性")
    lines.append("")
    stable = loaded.get("s32_stable") if isinstance(loaded.get("s32_stable"), dict) else None
    stable_primary = stable.get("primary") if isinstance(stable, dict) else None
    sens_rows = [
        sensitivity_row("主跑", primary, "delta", primary.get("n_mutants") if isinstance(primary, dict) else None),
        sensitivity_row("stable", stable_primary, "delta", stable_primary.get("n_mutants") if isinstance(stable_primary, dict) else None),
    ]
    if stable is None:
        sens_rows[1] = {"跑": "stable", "判定": miss("32_summary_stable.json"), "点估计": miss("32_summary_stable.json"),
                        "区间": miss("32_summary_stable.json"), "正向折数": miss("32_summary_stable.json"),
                        "变异体数": miss("32_summary_stable.json")}
    lines.append(md_table(sens_rows, ["跑", "判定", "点估计", "区间", "正向折数", "变异体数"]))
    lines.append("## 次要与敏感性")
    lines.append("")
    rows = []
    for path, record in walk_effects(summary.get("cohorts") or {}, ()):
        is_primary_path = isinstance(primary, dict) and path[:3] == (primary.get("cohort"), primary.get("split"), primary.get("comparison"))
        if not is_primary_path:
            pos, usable = positive_count(record.get("fold_diffs"))
            if record.get("positive_folds") is not None:
                pos = record["positive_folds"]
            verdict = label_text(record.get("label", record.get("verdict")))
            notes = []
            if "sign_flip" in record:
                notes.append(f"sign_flip={record.get('sign_flip')}")
            if record.get("function"):
                notes.append(f"去掉 {record.get('function')}")
            if "contribution" in record:
                notes.append(f"贡献 {fmt_count(record.get('contribution'))}")
            if notes:
                verdict = verdict + "；" + "，".join(notes)
            rows.append({"路径": "/".join(path), "差": fmt_rate(record.get("delta")), "区间": interval(record),
                         "加权差": fmt_count(record.get("numerator")) if "numerator" in record else miss("numerator"),
                         "总权重": fmt_den(record.get("denominator")) if "denominator" in record else miss("denominator"),
                         "机会数": fmt_count(record.get("n_opportunities")) if "n_opportunities" in record else miss("n_opportunities"),
                         "为正折": fmt_count(pos) if _finite(pos) else miss("positive_folds"),
                         "簇": fmt_count(record.get("n_clusters")) if "n_clusters" in record else miss("n_clusters"),
                         "判定": verdict})
        sensitivity = record.get("sensitivity")
        if isinstance(sensitivity, dict):
            for mass, item in sensitivity.items():
                if isinstance(item, dict) and "delta" in item:
                    rows.append({"路径": "/".join(path + (f"prior{mass}",)), "差": fmt_rate(item.get("delta")), "区间": interval(item),
                                 "加权差": fmt_count(item.get("numerator")) if "numerator" in item else miss("numerator"),
                                 "总权重": fmt_den(item.get("denominator")) if "denominator" in item else miss("denominator"),
                                 "机会数": fmt_count(item.get("n_opportunities")) if "n_opportunities" in item else miss("n_opportunities"),
                                 "为正折": miss("positive_folds"), "簇": miss("n_clusters"), "判定": label_text(item.get("label"))})
    lines.append(md_table(rows[:TABLE_CAP], ["路径", "差", "区间", "加权差", "总权重", "机会数", "为正折", "簇", "判定"]))
    lines.append(cap_note("32_summary.json", len(rows)))
    for title, key, filename, columns in (
        ("支持度", "support_rows", "32_support.csv", ["cohort", "setup", "g", "oracle", "expandable_rate", "ref_holds_rate", "mut_defined_rate", "conditional_hit_rate", "hits_per_1000", "n_mutants", "n_databases"]),
        ("排名相关", "rank", "32_rank.csv", ["cohort", "kind", "split", "fold", "g", "g2", "n_common", "spearman", "top1_agree"]),
        ("交互", "interaction", "32_interaction.csv", ["cohort", "split", "setup", "row_type", "fold", "ll_additive", "ll_interaction", "relative_reduction", "ci_low", "ci_high", "same_direction"]),
    ):
        table = loaded[key]
        if table is None:
            lines.append(miss(filename))
            continue
        formatted = []
        for row in table[:TABLE_CAP]:
            item = {}
            for col in columns:
                raw = row.get(col, miss(col))
                if col in ("expandable_rate", "ref_holds_rate", "mut_defined_rate", "conditional_hit_rate", "spearman", "relative_reduction", "ci_low", "ci_high") and raw not in ("", None) and raw != miss(col):
                    item[col] = fmt_rate(raw)
                elif col in ("hits_per_1000",) and raw not in ("", None) and raw != miss(col):
                    item[col] = fmt_rate(raw)
                elif col in ("ll_additive", "ll_interaction") and raw not in ("", None) and raw != miss(col):
                    item[col] = fmt_ll(raw)
                elif col in ("n_mutants", "n_databases", "n_common") and raw not in ("", None):
                    item[col] = fmt_count(raw)
                else:
                    item[col] = raw
            formatted.append(item)
        lines.append(f"{title}：")
        lines.append(md_table(formatted, columns))
        lines.append(cap_note(filename, len(table)))
    lines.append("## 图")
    lines.append("")
    lines.append("![3.2 Oracle×g](fig/32_heatmap.svg)")
    lines.append("")
    lines.append("## 局限")
    lines.append("")
    lines.append("主比较是 H 的完整交集。实际可用性、R、P、按库、严格复核、平滑 5/20 和去一函数都不替换主比较。")
    info = loaded["build_info"]
    if isinstance(info, dict) and isinstance(info.get("databases"), list):
        lines.append(f"本结果读到的分析表库：{', '.join(info['databases'])}。")
    lines.append("耗时：" + (f"{fmt_count(summary.get('elapsed_sec'))} 秒。" if "elapsed_sec" in summary else miss("elapsed_sec")))
    lines.append("错误：" + miss("错误") + "。跳过：" + miss("跳过数量") + "。")
    lines.append("")
    lines.append(footer(store, command))
    return "\n".join(lines)


def comparison_rows(runs) -> list[dict]:
    rows = []
    if not isinstance(runs, dict):
        return rows
    for cohort, splits in runs.items():
        if not isinstance(splits, dict):
            continue
        for split, subsets in splits.items():
            if not isinstance(subsets, dict):
                continue
            for subset, report in subsets.items():
                comparisons = report.get("comparisons") if isinstance(report, dict) else None
                if not isinstance(comparisons, dict):
                    continue
                for name, item in comparisons.items():
                    if not isinstance(item, dict):
                        continue
                    pos, usable = positive_count(item.get("folds"))
                    rows.append({"队列": cohort, "切分": split, "子集": subset, "比较": name,
                                 "相对": fmt_rate(item.get("relative")) if "relative" in item else miss("relative"),
                                 "绝对LL": fmt_ll(item.get("absolute")) if "absolute" in item else miss("absolute"),
                                 "区间": interval(item), "为正折": fmt_count(pos) if pos is not None else miss("folds"),
                                 "可算折": fmt_count(usable) if usable is not None else miss("folds"),
                                 "判定": label_text(item.get("verdict"))})
    return rows


def outcome_layer(summary):
    counts = pick(summary, "H", "counts")
    if not isinstance(counts, dict):
        return None, None
    for layer in ("all", "query", "setup"):
        block = pick(counts, layer, "total")
        if isinstance(block, dict):
            return layer, block
    return None, None


def render_33(loaded, store, command) -> str:
    summary = loaded["s33"] if isinstance(loaded["s33"], dict) else {}
    runs = summary.get("runs") if isinstance(summary.get("runs"), dict) else {}
    main = pick(runs, "H", "function", "main")
    conclusions = pick(runs, "H", "function", "conclusions")
    primary = pick(main, "comparisons", "C->D") if isinstance(main, dict) else None
    lines = ["# 3.3 走法不同额外解释了什么", ""]
    lines.append("## 结论")
    lines.append("")
    if not isinstance(primary, dict):
        lines.append(miss("33_summary.json runs.H.function.main.comparisons.C->D"))
    else:
        pos, usable = positive_count(primary.get("folds"))
        verdict = label_text(conclusions.get("verdict") if isinstance(conclusions, dict) else primary.get("verdict"))
        if isinstance(conclusions, dict) and conclusions.get("scope_dependent"):
            verdict += "；依赖样本范围"
        lines.append(
            f"判定：{verdict}。主效应 1−LL(D)/LL(C)={fmt_rate(primary.get('relative')) if 'relative' in primary else miss('relative')}，"
            f"95% 区间 {interval(primary)}。绝对 Log Loss 差 {fmt_ll(primary.get('absolute')) if 'absolute' in primary else miss('absolute')}，"
            f"绝对差区间 {interval(primary, 'abs_lo', 'abs_hi', 'll')}。"
            f"分子是折外加权对数损失的相对降幅，分母 LL(C)="
            f"{fmt_ll(pick(main, 'models', 'C', 'll')) if pick(main, 'models', 'C', 'll') is not None else miss('models.C.ll')}。"
            f"有效簇 {fmt_count(main.get('clusters')) if isinstance(main, dict) and 'clusters' in main else miss('clusters')}。"
            f"方向为正的折数 {fmt_count(pos) if pos is not None else miss('folds')}/{fmt_count(usable) if usable is not None else miss('folds')}。"
        )
        if isinstance(primary.get("verdict"), dict) and isinstance(primary["verdict"].get("reasons"), list):
            lines.append("判定理由：" + "；".join(primary["verdict"]["reasons"]) + "。")
        delta_min = pick(loaded["config"], "delta", "33_relative_ll")
        lines.append(f"实用差值 δ：{fmt_rate(delta_min) if delta_min is not None else miss('delta.33_relative_ll')}。")
        lines.append(divergence_sentences(conclusions))
    lines.append("## 主比较")
    lines.append("")
    if isinstance(main, dict):
        lines.append(f"行数 {fmt_count(main.get('rows')) if 'rows' in main else miss('rows')}，正例 {fmt_count(main.get('positives')) if 'positives' in main else miss('positives')}，"
                     f"函数 {fmt_count(main.get('functions')) if 'functions' in main else miss('functions')}，正簇 {fmt_count(main.get('pos_clusters')) if 'pos_clusters' in main else miss('pos_clusters')}，"
                     f"负簇 {fmt_count(main.get('neg_clusters')) if 'neg_clusters' in main else miss('neg_clusters')}。")
        decomp = main.get("decomposition")
        if isinstance(decomp, dict):
            lines.append("绝对 Log Loss 分解：" + "，".join(f"{key}={fmt_ll(value)}" for key, value in decomp.items()) + "。")
            if all(_finite(decomp.get(key)) for key in ("C->Reach", "Reach->Asym", "Asym->D")):
                total = decomp["C->Reach"] + decomp["Reach->Asym"] + decomp["Asym->D"]
                lines.append(f"三步绝对差之和 {fmt_ll(total)}。")
        else:
            lines.append(miss("decomposition"))
        models = main.get("models")
        if isinstance(models, dict):
            ll_rows = [{"模型": name, "LL": fmt_ll(item.get("ll")) if isinstance(item, dict) and "ll" in item else miss("ll"),
                        "AP": fmt_rate(item.get("ap")) if isinstance(item, dict) and "ap" in item else miss("ap")} for name, item in models.items()]
            lines.append(md_table(ll_rows, ["模型", "LL", "AP"]))
            c_ll, d_ll = pick(models, "C", "ll"), pick(models, "D", "ll")
            if _finite(c_ll) and _finite(d_ll):
                lines.append(f"LL(C)−LL(D)={fmt_ll(c_ll - d_ll)}。")
        else:
            lines.append(miss("models"))
    lines.append("## 各队列判定")
    lines.append("")
    lines.append("每个队列用自己的 `conclusions.verdict.label`。缺的队列不借用 H 的标签。")
    lines.append(md_table(cohort_verdicts(runs), ["队列", "切分", "判定"]))
    lines.append("## 次要与敏感性")
    lines.append("")
    compared = comparison_rows(runs)
    shown = prioritize_main_split(compared, TABLE_CAP)
    lines.append(md_table(shown, ["队列", "切分", "子集", "比较", "相对", "绝对LL", "区间", "为正折", "可算折", "判定"]))
    lines.append(cap_note("33_summary.json", len(compared)))
    if isinstance(runs, dict):
        flag_rows = []
        for cohort, splits in runs.items():
            if not isinstance(splits, dict):
                continue
            for split, subsets in splits.items():
                item = subsets.get("conclusions") if isinstance(subsets, dict) else None
                if isinstance(item, dict):
                    flag_rows.append({"队列": cohort, "切分": split, "判定": label_text(item.get("verdict")),
                                      "reach_only": item.get("reach_only", miss("reach_only")),
                                      "blind_stable": item.get("blind_stable", miss("blind_stable")),
                                      "asymmetry_focus": item.get("asymmetry_focus", miss("asymmetry_focus")),
                                      "scope_dependent": item.get("scope_dependent", miss("scope_dependent")),
                                      "reversals": json.dumps(item.get("reversals"), ensure_ascii=False) if "reversals" in item else miss("reversals")})
        lines.append(md_table(flag_rows, ["队列", "切分", "判定", "reach_only", "blind_stable", "asymmetry_focus", "scope_dependent", "reversals"]))
        for cohort, splits in runs.items():
            if not isinstance(splits, dict):
                continue
            for split, subsets in splits.items():
                negative = subsets.get("negative") if isinstance(subsets, dict) else None
                if isinstance(negative, dict):
                    lines.append(f"负对照 {cohort}/{split}：真实 LL(Reach)−LL(D)={fmt_ll(negative.get('real_difference')) if 'real_difference' in negative else miss('real_difference')}，"
                                 f"置换均值 {fmt_ll(negative.get('perm_mean')) if 'perm_mean' in negative else miss('perm_mean')}，"
                                 f"可交换覆盖 {fmt_rate(negative.get('coverage')) if 'coverage' in negative else miss('coverage')}，"
                                 f"加权覆盖 {fmt_rate(negative.get('weighted_coverage')) if 'weighted_coverage' in negative else miss('weighted_coverage')}。")
    strata = loaded["strata"]
    if strata is None:
        lines.append(miss("33_tier_strata.csv"))
    else:
        columns = ["cohort", "tier", "rows", "hits", "hit_given_tier", "tier_given_hit"]
        formatted = [{col: fmt_rate(row.get(col)) if col in ("hit_given_tier", "tier_given_hit") and row.get(col) not in ("", None) else fmt_count(row.get(col)) if col in ("rows", "hits") else row.get(col, miss(col)) for col in columns} for row in strata]
        lines.append(md_table(formatted[:TABLE_CAP], columns))
        lines.append(cap_note("33_tier_strata.csv", len(formatted)))
    lines.append("## 稳定子集敏感性")
    lines.append("")
    stable = loaded.get("s33_stable") if isinstance(loaded.get("s33_stable"), dict) else None
    lines.append(md_table([
        _divergence_sensitivity("主跑", summary if summary else None),
        _divergence_sensitivity("stable", stable),
    ], ["跑", "判定", "点估计", "区间", "正向折数", "变异体数"]))
    lines.append("## 图")
    lines.append("")
    lines.append("![3.3 折差](fig/33_folds.svg)")
    lines.append("")
    lines.append("## 局限")
    lines.append("")
    lines.append("主比较是 H、按函数、C→D 的相对对数损失降幅。Reach、Asym、Blind、R、按库和负对照分开列出。")
    lines.append(f"耗时：{fmt_count(summary.get('seconds')) + ' 秒。' if 'seconds' in summary else miss('seconds')}")
    if isinstance(main, dict):
        lines.append(f"缺失折：{json.dumps(main.get('missing_folds'), ensure_ascii=False) if 'missing_folds' in main else miss('missing_folds')}。")
    lines.append("错误：" + miss("错误") + "。")
    lines.append("")
    lines.append(footer(store, command))
    return "\n".join(lines)


def _divergence_sensitivity(name, summary) -> dict:
    if not isinstance(summary, dict):
        missing = miss("33_summary_stable.json" if name == "stable" else "33_summary.json")
        return {"跑": name, "判定": missing, "点估计": missing, "区间": missing,
                "正向折数": missing, "变异体数": missing}
    primary = pick(summary, "runs", "H", "function", "main", "comparisons", "C->D")
    main = pick(summary, "runs", "H", "function", "main")
    mutants = main.get("n_mutants") if isinstance(main, dict) else None
    label = divergence_label(summary)
    if not isinstance(primary, dict):
        return {"跑": name, "判定": label_text(label), "点估计": miss("relative"), "区间": miss("区间"),
                "正向折数": miss("folds"), "变异体数": fmt_count(mutants) if _finite(mutants) else miss("n_mutants")}
    stamped = dict(primary, label=label)
    return sensitivity_row(name, stamped, "relative", mutants)


def _failure_sensitivity(name, summary) -> dict:
    if not isinstance(summary, dict):
        missing = miss("34_summary_stable.json" if name == "stable" else "34_summary.json")
        return {"跑": name, "判定": missing, "点估计": missing, "区间": missing,
                "正向折数": missing, "变异体数": missing}
    primary = pick(summary, "H", "function", "primary")
    mutants = pick(summary, "H", "counts", "query", "total", "mutants")
    if not isinstance(primary, dict):
        return {"跑": name, "判定": miss("primary"), "点估计": miss("point"), "区间": miss("区间"),
                "正向折数": miss("positive_folds"),
                "变异体数": fmt_count(mutants) if _finite(mutants) else miss("n_mutants")}
    return sensitivity_row(name, primary, "point", mutants)


def failure_gap(record, config) -> str:
    if not isinstance(record, dict):
        return miss("primary")
    thresholds = {"测试折": (pick(record, "replication", "test_folds"), 3), "可验证格": (pick(record, "replication", "verifiable"), 5)}
    agreement = pick(record, "replication", "agreement")
    bits = []
    label = pick(record, "primary", "verdict", "label")
    if not is_support(label):
        bits.append(f"交互判定为 {label_text(label)}，未达到支持。")
    for name, (got, need) in thresholds.items():
        if got is None:
            bits.append(f"{name}：" + miss(name))
        elif _finite(got) and got < need:
            bits.append(f"{name} {fmt_count(got)}，设计要求至少 {fmt_count(need)}。")
    if agreement is None:
        bits.append("一致率缺失。测试没有共同机会时不把缺失当一致。")
    elif _finite(agreement) and agreement < 0.7:
        bits.append(f"一致率 {fmt_rate(agreement)}，设计要求至少 0.700。")
    min_f2 = pick(config, "34", "min_train_functions")
    if bits:
        return "样本不足：" + "".join(bits) + (f"配置中的最小训练函数数：{fmt_count(min_f2)}。" if min_f2 is not None else "")
    return "可重复性门槛均达到。"


def render_34(loaded, store, command) -> str:
    summary = loaded["s34"] if isinstance(loaded["s34"], dict) else {}
    main = pick(summary, "H", "function")
    primary = main.get("primary") if isinstance(main, dict) else None
    lines = ["# 3.4 漏检时两边发生了什么", ""]
    lines.append("## 结论")
    lines.append("")
    if not isinstance(primary, dict):
        lines.append(miss("34_summary.json H.function.primary"))
    else:
        lines.append(f"主结果判定：{label_text(primary.get('verdict'))}。")
        lines.append(scope_check_text(summary))
        lines.append(
            f"主效应 1−LL(F交互)/LL(F加性)="
            f"{fmt_rate(primary.get('point')) if 'point' in primary else miss('point')}，"
            f"95% 区间 {interval(primary)}。"
            f"绝对差 {fmt_ll(primary.get('absolute')) if 'absolute' in primary else miss('absolute')}。"
            f"加性 LL {fmt_ll(primary.get('before')) if 'before' in primary else miss('before')}，"
            f"交互 LL {fmt_ll(primary.get('after')) if 'after' in primary else miss('after')}。"
            f"分子是相对降幅，分母是加性模型的折外对数损失。"
            f"有效簇 {fmt_count(primary.get('n_clusters')) if 'n_clusters' in primary else miss('n_clusters')}。"
            f"方向为正的折数 {fold_text(primary)}。"
        )
        cohort_rows = []
        for cohort in POLICY_COHORTS:
            item = pick(summary, cohort, "function", "primary")
            if not isinstance(item, dict):
                cohort_rows.append({"队列": cohort, "点估计": miss(cohort), "区间": miss(cohort),
                                    "正向折数": miss(cohort), "标签": miss(cohort)})
                continue
            cohort_rows.append({
                "队列": cohort,
                "点估计": fmt_rate(item.get("point")) if "point" in item else miss("point"),
                "区间": interval(item),
                "正向折数": fold_text(item),
                "标签": label_text(item.get("verdict")),
            })
        lines.append(md_table(cohort_rows, ["队列", "点估计", "区间", "正向折数", "标签"]))
        reasons = pick(primary, "verdict", "reasons")
        if isinstance(reasons, list) and reasons:
            lines.append("判定理由：" + "；".join(reasons) + "。")
        delta_min = pick(loaded["config"], "delta", "34_relative_ll")
        lines.append(f"实用差值 δ：{fmt_rate(delta_min) if delta_min is not None else miss('delta.34_relative_ll')}。")
        if isinstance(main, dict):
            oracle = main.get("oracle_effect")
            if isinstance(oracle, dict):
                lines.append(f"F场景到 F加性的相对变化 {fmt_rate(oracle.get('point')) if 'point' in oracle else miss('point')}，区间 {interval(oracle)}，判定 {label_text(oracle.get('verdict'))}。")
            else:
                lines.append(miss("oracle_effect"))
            lines.append(f"F1 为主：{main.get('F1_dominant', summary.get('H', {}).get('F1_dominant', miss('F1_dominant')))}。")
            if pick(summary, "H", "F1_dominant") is True:
                lines.append("F1 为主，最终结果观测不足。")
            lines.append(f"F2 主要来自 setup：{pick(summary, 'H', 'F2_mainly_setup') if pick(summary, 'H', 'F2_mainly_setup') is not None else miss('F2_mainly_setup')}。")
            if pick(summary, "H", "F2_mainly_setup") is True:
                lines.append("F2 主要来自 setup=true，标为建库相关。")
            share = pick(summary, "H", "setup_share_of_F2")
            lines.append(f"setup 占 F2 的比例：{fmt_rate(share) if _finite(share) else miss('setup_share_of_F2')}。")
        lines.append(failure_gap({"primary": primary, "replication": main.get("replication") if isinstance(main, dict) else None}, loaded["config"]))
    lines.append("## 主比较")
    lines.append("")
    layer, block = outcome_layer(summary)
    if isinstance(block, dict):
        lines.append(f"有定义配对来自 H.counts.{layer}.total：F1 {fmt_count(block.get('F1'))}，F2 {fmt_count(block.get('F2'))}，Hit {fmt_count(block.get('Hit'))}，defined {fmt_den(block.get('defined')) if 'defined' in block else miss('defined')}。")
        lines.append(f"漏检 {fmt_count(block.get('misses')) if 'misses' in block else miss('misses')}，漏检内 F2 比例 {fmt_rate(block.get('F2_given_miss')) if _finite(block.get('F2_given_miss')) else miss('F2_given_miss')}。")
    else:
        lines.append(miss("H.counts.*.total"))
    if isinstance(main, dict):
        replication = main.get("replication")
        lines.append("可重复性：" + (json.dumps(replication, ensure_ascii=False) if isinstance(replication, dict) else miss("replication")) + "。")
        lines.append(f"memory_candidate：{main.get('memory_candidate', miss('memory_candidate'))}。interaction_stable：{main.get('interaction_stable', miss('interaction_stable'))}。oracle_stable：{main.get('oracle_stable', miss('oracle_stable'))}。")
    lines.append("## 次要与敏感性")
    lines.append("")
    rows = []
    for cohort in ("H", "R", "P"):
        node = summary.get(cohort)
        if not isinstance(node, dict):
            rows.append({"队列": cohort, "切分": miss(cohort), "项": miss(cohort), "效应": miss(cohort), "区间": miss(cohort), "判定": miss(cohort)})
            continue
        for split, report in node.items():
            if not isinstance(report, dict) or "primary" not in report:
                continue
            for name in ("primary", "oracle_effect"):
                item = report.get(name)
                if isinstance(item, dict):
                    rows.append({"队列": cohort, "切分": split, "项": name, "效应": fmt_rate(item.get("point")) if "point" in item else miss("point"),
                                 "区间": interval(item), "判定": label_text(item.get("verdict")),
                                 "为正折": fmt_count(item.get("positive_folds")) if "positive_folds" in item else miss("positive_folds"),
                                 "簇": fmt_count(item.get("n_clusters")) if "n_clusters" in item else miss("n_clusters")})
            dropped = report.get("without_largest")
            if isinstance(dropped, dict):
                rows.append({"队列": cohort, "切分": split, "项": "without_largest", "效应": fmt_rate(dropped.get("primary")) if _finite(dropped.get("primary")) else miss("primary"),
                             "区间": miss("区间"), "判定": f"reversed={dropped.get('reversed', miss('reversed'))}",
                             "为正折": miss("positive_folds"), "簇": miss("n_clusters")})
            sensitivity = report.get("sensitivity")
            if isinstance(sensitivity, dict):
                for name, item in sensitivity.items():
                    if name == "by_query_source" and isinstance(item, dict):
                        for source, source_item in item.items():
                            if isinstance(source_item, dict):
                                rows.append({"队列": cohort, "切分": split, "项": f"source:{source}", "效应": fmt_rate(source_item.get("primary")) if "primary" in source_item else miss("primary"),
                                             "区间": miss("区间"), "判定": miss("label"), "为正折": miss("positive_folds"), "簇": miss("n_clusters")})
                    elif isinstance(item, dict):
                        rows.append({"队列": cohort, "切分": split, "项": name, "效应": fmt_rate(item.get("primary")) if "primary" in item else miss("primary"),
                                     "区间": miss("区间"), "判定": miss("label"), "为正折": miss("positive_folds"), "簇": miss("n_clusters")})
    lines.append(md_table(rows, ["队列", "切分", "项", "效应", "区间", "判定", "为正折", "簇"]))
    outcome = loaded["outcome"]
    if outcome is None:
        lines.append(miss("34_outcome_counts.csv"))
    else:
        columns = ["cohort", "layer", "dimension", "value", "F1", "F2", "Hit", "defined", "misses", "mutants", "F2_given_miss"]
        formatted = []
        for row in outcome:
            item = {}
            for col in columns:
                raw = row.get(col, miss(col))
                if col in ("F1", "F2", "Hit", "defined", "misses", "mutants") and raw not in ("", None, miss(col)):
                    item[col] = fmt_count(raw)
                elif col == "F2_given_miss" and raw not in ("", None, miss(col)):
                    item[col] = fmt_rate(raw)
                else:
                    item[col] = raw
            formatted.append(item)
        lines.append(md_table(formatted[:TABLE_CAP], columns))
        lines.append(cap_note("34_outcome_counts.csv", len(formatted)))
    misses = loaded["misses"]
    if misses is None:
        lines.append(miss("34_common_misses.csv"))
    else:
        columns = [key for key in ("cohort", "oracle_a", "oracle_b", "both_defined", "common", "both_F1", "both_F2", "mixed", "F2_diff") if not misses or key in misses[0] or key in ("oracle_a", "oracle_b")]
        formatted = []
        for row in misses:
            item = {}
            for col in columns:
                raw = row.get(col, miss(col))
                item[col] = fmt_rate(raw) if col == "F2_diff" and raw not in ("", None) else (fmt_count(raw) if col in ("both_defined", "common", "both_F1", "both_F2", "mixed") and raw not in ("", None) else raw)
            formatted.append(item)
        lines.append(md_table(formatted[:TABLE_CAP], columns))
        lines.append(cap_note("34_common_misses.csv", len(formatted)))
    replication = loaded["replication"]
    lines.append("replication.csv 行数：" + (fmt_count(len(replication)) if replication is not None else miss("34_replication.csv")) + "。")
    if replication:
        lines.append(md_table(replication[:TABLE_CAP], list(replication[0].keys())))
        lines.append(cap_note("34_replication.csv", len(replication)))
    slice1 = summary.get("slice1") if isinstance(summary, dict) else None
    if isinstance(slice1, dict):
        scalar = {key: value for key, value in slice1.items() if not isinstance(value, (list, dict))}
        lists = {key: len(value) for key, value in slice1.items() if isinstance(value, list)}
        lines.append("切片计数：" + json.dumps(scalar, ensure_ascii=False) + "。名单长度：" + json.dumps(lists, ensure_ascii=False) + "。")
    else:
        lines.append(miss("slice1"))
    lines.append("## 稳定子集敏感性")
    lines.append("")
    stable = loaded.get("s34_stable") if isinstance(loaded.get("s34_stable"), dict) else None
    lines.append(md_table([
        _failure_sensitivity("主跑", summary if summary else None),
        _failure_sensitivity("stable", stable),
    ], ["跑", "判定", "点估计", "区间", "正向折数", "变异体数"]))
    lines.append("## 图")
    lines.append("")
    lines.append("![3.4 结局比例](fig/34_outcomes.svg)")
    lines.append("")
    lines.append("## 局限")
    lines.append("")
    lines.append("主比较是 H、按函数、加性模型到交互模型的相对对数损失降幅。Oracle 主效应、R、P、按库和去一函数不替换主比较。")
    lines.append(f"耗时：{fmt_count(summary.get('seconds')) + ' 秒。' if isinstance(summary, dict) and 'seconds' in summary else miss('seconds')}")
    lines.append("错误：" + miss("错误") + "。跳过：拟合对象里 `skipped` 字段见各折 fits；汇总层没有单独的跳过总数，" + miss("跳过数量") + "。")
    lines.append("")
    lines.append(footer(store, command))
    return "\n".join(lines)


def primary_facts(loaded) -> dict:
    s31 = loaded["s31"] if isinstance(loaded["s31"], dict) else {}
    s32 = loaded["s32"] if isinstance(loaded["s32"], dict) else {}
    s33 = loaded["s33"] if isinstance(loaded["s33"], dict) else {}
    s34 = loaded["s34"] if isinstance(loaded["s34"], dict) else {}
    p31 = s31.get("primary") if isinstance(s31.get("primary"), dict) else {}
    p32 = s32.get("primary") if isinstance(s32.get("primary"), dict) else {}
    conclusions = pick(s33, "runs", "H", "function", "conclusions") or {}
    p33 = pick(s33, "runs", "H", "function", "main", "comparisons", "C->D") or {}
    p34 = pick(s34, "H", "function", "primary") or {}
    label31 = p31.get("verdict")
    label32 = p32.get("label")
    label33 = (conclusions.get("verdict") or {}).get("label") if isinstance(conclusions.get("verdict"), dict) else p33.get("verdict", {}).get("label") if isinstance(p33.get("verdict"), dict) else None
    label34 = p34.get("verdict", {}).get("label") if isinstance(p34.get("verdict"), dict) else None
    scope = any([
        p31.get("verdict") == "依赖样本范围",
        bool(p32.get("scope") or s32.get("primary_scope")),
        bool(isinstance(conclusions, dict) and (conclusions.get("scope_dependent") or any((conclusions.get("reversals") or {}).values()))),
        bool(s34.get("sample_dependent")),
    ])
    support = loaded["support"] if isinstance(loaded["support"], dict) else {}
    databases = pick(loaded["build_info"], "databases")
    manifest_dbs = pick(loaded["manifest"], "counts", "databases")
    few = bool(support.get("trigger_q") is True or (isinstance(databases, list) and _finite(manifest_dbs) and len(databases) < manifest_dbs)
               or any(_finite(item.get(key)) and item.get(key) < 10 for item, key in ((p31, "effective_clusters"), (p32, "n_clusters"), (p34, "n_clusters")) if isinstance(item, dict)))
    main33 = pick(s33, "runs", "H", "function", "main") or {}
    if isinstance(main33, dict) and _finite(main33.get("clusters")) and main33.get("clusters") < 10:
        few = True
    return {
        "s31": is_support(label31), "s32": is_support(label32), "s33": is_support(label33),
        "reach_only": conclusions.get("reach_only") if isinstance(conclusions, dict) else None,
        "blind_stable": conclusions.get("blind_stable") if isinstance(conclusions, dict) else None,
        "asymmetry_focus": conclusions.get("asymmetry_focus") if isinstance(conclusions, dict) else None,
        "memory_candidate": s34.get("memory_candidate") if "memory_candidate" in s34 else pick(s34, "H", "function", "memory_candidate"),
        "scope_flip": scope, "few_samples": few,
        "label31": label31, "label32": label32, "label33": label33, "label34": label34,
        "p31": p31, "p32": p32, "p33": p33, "p34": p34, "main33": main33, "main34": pick(s34, "H", "function") or {},
        "conclusions": conclusions,
    }


def counterexample(facts) -> dict:
    p31, p32, p33 = facts["p31"], facts["p32"], facts["p33"]
    folds = p31.get("fold_diffs") if isinstance(p31.get("fold_diffs"), list) else []
    worst31 = min((item for item in folds if isinstance(item, dict) and _finite(item.get("diff"))), key=lambda item: item["diff"], default=None)
    text31 = "无逐折差。" if not folds else (f"差最小的折 {worst31.get('fold')} 为 {fmt_count(worst31.get('diff'))}" if worst31 else miss("fold_diffs"))
    if isinstance(p31.get("four_cell"), dict):
        text31 += f"；仅 Top {fmt_count(p31['four_cell'].get('top_only'))}，仅 Greedy {fmt_count(p31['four_cell'].get('greedy_only'))}"
    diffs = [item for item in (p32.get("fold_diffs") or []) if _finite(item)]
    text32 = f"最小折差 {fmt_rate(min(diffs))}" if diffs else miss("fold_diffs")
    text32 += f"；仅全局命中变异体 {fmt_count(p32.get('only_global_mutants')) if 'only_global_mutants' in p32 else miss('only_global_mutants')}"
    afolds = p33.get("folds") if isinstance(p33.get("folds"), dict) else {}
    rels = [(key, item.get("relative")) for key, item in afolds.items() if isinstance(item, dict) and _finite(item.get("relative"))]
    text33 = f"C→D 相对降幅最小的折 {min(rels, key=lambda item: item[1])[0]} 为 {fmt_rate(min(rels, key=lambda item: item[1])[1])}" if rels else miss("folds")
    main34 = facts["main34"] if isinstance(facts["main34"], dict) else {}
    text34 = f"最大贡献函数 {main34.get('largest_function', miss('largest_function'))}；可验证格 {fmt_count(pick(main34, 'replication', 'verifiable')) if pick(main34, 'replication', 'verifiable') is not None else miss('verifiable')}"
    return {"3.1": text31, "3.2": text32, "3.3": text33, "3.4": text34}


def cohort_label_line(labels) -> str:
    """One label per cohort, in H / R / P order."""
    labels = labels if isinstance(labels, dict) else {}
    return "；".join(f"{cohort} {label_text(labels.get(cohort))}" for cohort in POLICY_COHORTS)


def function_verdict_label(subsets):
    """3.3: conclusions.verdict, else main.verdict. Same order as cohort_verdicts."""
    if not isinstance(subsets, dict):
        return None
    conclusions = subsets.get("conclusions")
    main = subsets.get("main")
    if isinstance(conclusions, dict) and conclusions.get("verdict") is not None:
        return conclusions.get("verdict")
    if isinstance(main, dict):
        return main.get("verdict")
    return None


def function_cohort_labels(runs) -> dict:
    runs = runs if isinstance(runs, dict) else {}
    labels = {}
    for cohort in POLICY_COHORTS:
        splits = runs.get(cohort)
        subsets = splits.get("function") if isinstance(splits, dict) else None
        labels[cohort] = function_verdict_label(subsets)
    return labels


def scope_text(loaded) -> dict:
    loaded = loaded if isinstance(loaded, dict) else {}
    s32 = loaded.get("s32") if isinstance(loaded.get("s32"), dict) else {}
    cohorts = s32.get("cohorts") if isinstance(s32.get("cohorts"), dict) else {}
    labels32 = {cohort: pick(cohorts, cohort, "function", "intersection", "label") for cohort in POLICY_COHORTS}
    runs = pick(loaded.get("s33"), "runs") if isinstance(loaded.get("s33"), dict) else {}
    s34 = loaded.get("s34") if isinstance(loaded.get("s34"), dict) else {}
    labels34 = {cohort: pick(s34, cohort, "function", "primary", "verdict") for cohort in POLICY_COHORTS}
    return {
        "3.1": "不适用",
        "3.2": cohort_label_line(labels32),
        "3.3": cohort_label_line(function_cohort_labels(runs if isinstance(runs, dict) else {})),
        "3.4": cohort_label_line(labels34),
    }


def scope_check_text(summary) -> str:
    if not isinstance(summary, dict):
        return "范围检查：" + miss("direction_reversals") + "。最终结论：" + miss("conclusion") + "。"
    flipped = true_keys(summary.get("direction_reversals"))
    conclusion = summary.get("conclusion", miss("conclusion"))
    if flipped is None:
        return "范围检查：" + miss("direction_reversals") + f"。最终结论：{conclusion}。"
    shown = "、".join(flipped) if flipped else "无"
    return f"范围检查：direction_reversals 中为 true 的项：{shown}。最终结论：{conclusion}。"


def stability_lines(facts, loaded) -> list[str]:
    facts = facts if isinstance(facts, dict) else {}
    loaded = loaded if isinstance(loaded, dict) else {}
    s32_stable = loaded.get("s32_stable") if isinstance(loaded.get("s32_stable"), dict) else None
    s33_stable = loaded.get("s33_stable") if isinstance(loaded.get("s33_stable"), dict) else None
    s34_stable = loaded.get("s34_stable") if isinstance(loaded.get("s34_stable"), dict) else None
    lines = ["3.1：不适用（3.1 只用归档命中矩阵，不涉及重放稳定性）。"]
    bits = (
        ("3.2", facts.get("label32"), pick(s32_stable, "primary", "label") if s32_stable else None, s32_stable is not None),
        ("3.3", facts.get("label33"), divergence_label(s33_stable) if s33_stable else None, s33_stable is not None),
        ("3.4", facts.get("label34"), failure_label(s34_stable) if s34_stable else None, s34_stable is not None),
    )
    for name, main_label, stable_label, present in bits:
        lines.append(f"{name}：{agreement_text(main_label, stable_label, present)}")
    return lines


def decision_preview_rows(lines: list[str]) -> list[dict]:
    """Date, subject (column 2) and the first 60 characters of the decision cell.

    A pipe inside the decision text is joined back; the reason stays the last cell.
    """
    rows = []
    for line in lines:
        cells = [item.strip() for item in line.strip().strip("|").split("|")]
        if not cells:
            continue
        subject = cells[1] if len(cells) > 1 else miss("主题")
        if len(cells) >= 4:
            body = "|".join(cells[2:-1]).strip()
        elif len(cells) == 3:
            body = cells[2]
        else:
            body = ""
        rows.append({"日期": cells[0], "主题": subject, "前60字符": body[:60]})
    return rows


def question_titles_on(text, date: str = "2026-12-16") -> list[str] | None:
    """Titles (column 2) of open-question rows on ``date``. None if the file was not read."""
    if text is None:
        return None
    found = []
    for line in text.splitlines():
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 2 or cells[0] in ("日期", "---", "") or set(cells[0]) <= set("-: "):
            continue
        if cells[0] == date:
            found.append(cells[1])
    return found


def _as_int(value):
    if isinstance(value, bool) or value is None or value == "":
        return None
    if isinstance(value, int):
        return value
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or abs(number - round(number)) > 1e-6:
        return None
    return int(round(number))


def replay_db_count(loaded):
    loaded = loaded if isinstance(loaded, dict) else {}
    index = loaded.get("index")
    if isinstance(index, dict):
        return len(index)
    info = loaded.get("build_info")
    databases = info.get("databases") if isinstance(info, dict) else None
    if isinstance(databases, list):
        return len(databases)
    metas = loaded.get("metas")
    if isinstance(metas, list):
        return len(metas)
    return None


def baseline_killed_sums(rows):
    """Old/new killed summed on baseline diff keys. killed_by rows are excluded, as in section_compat."""
    if not isinstance(rows, list):
        return None
    old = new = 0
    for row in rows:
        if not isinstance(row, dict) or row.get("tier") == "killed_by":
            continue
        for key, slot in (("old_killed", "old"), ("new_killed", "new")):
            raw = row.get(key, "")
            if raw in ("", None):
                continue
            try:
                number = int(raw)
            except (TypeError, ValueError):
                continue
            if slot == "old":
                old += number
            else:
                new += number
    return old, new


def budget_statement_total(metas):
    if not isinstance(metas, list):
        return None
    total = 0
    found = False
    for meta in metas:
        guard = meta.get("guard") if isinstance(meta, dict) else None
        statements = guard.get("budget_statements") if isinstance(guard, dict) else None
        if not isinstance(statements, dict):
            continue
        for value in statements.values():
            number = value if _finite(value) else None
            if number is None:
                number = _as_int(value)
            if number is None:
                continue
            total += number
            found = True
    return total if found else None


def layer_a_delta(summary):
    """Greedy−Top on the all-column layer. Key path: contrasts.<primary.pool>.all.A.delta."""
    if not isinstance(summary, dict):
        return None
    primary = summary.get("primary")
    pool = primary.get("pool") if isinstance(primary, dict) else None
    if not pool:
        return None
    return pick(summary, "contrasts", pool, "all", "A", "delta")


def prioritize_main_split(rows, cap: int = TABLE_CAP) -> list[dict]:
    """All H/function rows, then at most ``cap`` rows from every other cohort or split."""
    main, other = [], []
    for row in rows or []:
        if row.get("队列") == "H" and row.get("切分") == "function":
            main.append(row)
        else:
            other.append(row)
    return main + other[:cap]


def conditional_choice_brief(rows) -> str:
    chosen = choice_main_rows(rows)
    if chosen is None:
        return miss("32_choices.csv")
    if not chosen:
        return miss("32_choices.csv 的 H/function/intersection/setup=false")
    single = 0
    order, counts = [], {}
    for row in chosen:
        if _as_int(row.get("n_cond_oracles")) == 1:
            single += 1
        oracle = row.get("global_oracle")
        if oracle in ("", None):
            oracle = miss("global_oracle")
        if oracle not in counts:
            order.append(oracle)
            counts[oracle] = 0
        counts[oracle] += 1
    listed = "，".join(f"{name} {fmt_count(counts[name])} 折" for name in order)
    return (
        f"H 主比较（function、intersection、setup=false）共 {fmt_count(len(chosen))} 折，"
        f"条件策略只用 1 个 oracle 的折数 {fmt_count(single)}。"
        f"全局选中的 oracle 及折数：{listed}。"
    )


def tier_given_hit(rows, cohort: str, tier: str):
    if not isinstance(rows, list):
        return None
    for row in rows:
        if row.get("cohort") == cohort and row.get("tier") == tier:
            raw = row.get("tier_given_hit")
            if raw in ("", None):
                return None
            try:
                number = float(raw)
            except (TypeError, ValueError):
                return None
            return number if math.isfinite(number) else None
    return None


def _paragraph_30(loaded) -> str:
    db_count = replay_db_count(loaded)
    db_text = fmt_count(db_count) if db_count is not None else miss("重放库数")
    counts = pick(loaded.get("plan"), "counts") if isinstance(loaded, dict) else None
    if not isinstance(counts, dict):
        combos = "H=" + miss("H") + "，R=" + miss("R") + "，并集=" + miss("union")
    else:
        def one(key):
            value = counts.get(key)
            return fmt_count(value) if value is not None and value != "" else miss(key)
        combos = f"H={one('H')}，R={one('R')}，并集={one('union')}"
    totals_text = compat_totals_text(loaded.get("compat_totals") if isinstance(loaded, dict) else None)
    killed_text = "全库：" + totals_text if totals_text else "全库总和" + miss("compat_totals.json")
    unstable = loaded.get("unstable") if isinstance(loaded, dict) else None
    causes = unstable.get("causes") if isinstance(unstable, dict) else None
    if not isinstance(causes, dict):
        cause_text = miss("causes")
    else:
        cause_text = "，".join(
            f"{name}={fmt_count(causes[name]) if name in causes else miss(name)}" for name in CAUSE_ORDER
        )
    budget = budget_statement_total(loaded.get("metas") if isinstance(loaded, dict) else None)
    budget_text = fmt_count(budget) if budget is not None else miss("budget_statements")
    support = loaded.get("support") if isinstance(loaded, dict) else None
    if not isinstance(support, dict) or "trigger_q" not in support:
        q_text = miss("trigger_q")
    elif support.get("trigger_q") is True:
        q_text = "补 Q"
    elif support.get("trigger_q") is False:
        q_text = "不补 Q"
    else:
        q_text = str(support.get("trigger_q"))
    return (
        f"3.0：重放库数 {db_text}。"
        f"重放计划组合数 {combos}（来源 replay_plan.json 的 counts）。"
        f"兼容核对（基线 oracle 汇总）{killed_text}。"
        f"不稳定变异体按 cause 计数：{cause_text}。"
        f"执行预算语句总数 {budget_text}。"
        f"是否补 Q：{q_text}。"
    )


def _paragraph_31(loaded, facts) -> str:
    summary = loaded.get("s31") if isinstance(loaded, dict) and isinstance(loaded.get("s31"), dict) else {}
    primary = summary.get("primary") if isinstance(summary.get("primary"), dict) else {}
    if isinstance(facts, dict) and "label31" in facts:
        verdict = label_text(facts.get("label31"))
    else:
        verdict = label_text(primary.get("verdict"))
    greedy = fmt_count(primary.get("numerator_greedy")) if "numerator_greedy" in primary else miss("numerator_greedy")
    top = fmt_count(primary.get("numerator_top")) if "numerator_top" in primary else miss("numerator_top")
    delta = fmt_rate(primary.get("delta")) if "delta" in primary else miss("delta")
    span = interval(primary, "ci_low", "ci_high") if primary else miss("区间")
    layer_a = layer_a_delta(summary)
    layer_a_text = fmt_rate(layer_a) if layer_a is not None else miss("contrasts.all.A.delta")
    return (
        f"3.1：Layer B 主判定 {verdict}。"
        f"Greedy 覆盖 {greedy}，Top 覆盖 {top}，Δ={delta}，区间 {span}。"
        f"历史矩阵内部（Layer A）Δ={layer_a_text}；用其他函数的互补关系选下一组（Layer B）Δ={delta}，判定 {verdict}。"
    )


def _paragraph_32(loaded, facts) -> str:
    summary = loaded.get("s32") if isinstance(loaded, dict) and isinstance(loaded.get("s32"), dict) else {}
    primary = summary.get("primary") if isinstance(summary.get("primary"), dict) else {}
    if isinstance(facts, dict) and "label32" in facts:
        verdict = label_text(facts.get("label32"))
    else:
        verdict = label_text(primary.get("label"))
    rates = "，".join([
        f"条件每千次 {_rate_field(primary, 'conditional_per_1000')}",
        f"全局每千次 {_rate_field(primary, 'global_per_1000')}",
        f"均匀每千次 {_rate_field(primary, 'uniform_per_1000')}",
        f"上界每千次 {_rate_field(primary, 'upper_per_1000')}",
        f"换选率 {_rate_field(primary, 'switch_rate')}",
    ])
    choice = conditional_choice_brief(loaded.get("choices") if isinstance(loaded, dict) else None)
    stable = loaded.get("s32_stable") if isinstance(loaded, dict) and isinstance(loaded.get("s32_stable"), dict) else None
    stable_primary = stable.get("primary") if isinstance(stable, dict) else None
    if not isinstance(stable_primary, dict):
        stable_text = "稳定子集判定 " + miss("32_summary_stable.json") + "，Δ=" + miss("delta") + "，区间 " + miss("区间")
    else:
        stable_text = (
            f"稳定子集判定 {label_text(stable_primary.get('label'))}，"
            f"Δ={_rate_field(stable_primary, 'delta')}，区间 {interval(stable_primary)}"
        )
    return f"3.2：主判定 {verdict}。{rates}。{choice}{stable_text}。"


def _paragraph_33(loaded, facts) -> str:
    summary = loaded.get("s33") if isinstance(loaded, dict) and isinstance(loaded.get("s33"), dict) else {}
    runs = summary.get("runs") if isinstance(summary.get("runs"), dict) else {}
    main = pick(runs, "H", "function", "main")
    primary = pick(main, "comparisons", "C->D") if isinstance(main, dict) else None
    if isinstance(facts, dict) and "label33" in facts:
        verdict = label_text(facts.get("label33"))
    else:
        verdict = label_text(divergence_label(summary))
    if isinstance(primary, dict):
        relative = fmt_rate(primary.get("relative")) if "relative" in primary else miss("relative")
        span = interval(primary)
    else:
        relative, span = miss("relative"), miss("区间")
    decomp = main.get("decomposition") if isinstance(main, dict) else None
    if isinstance(decomp, dict):
        def step(key):
            return fmt_ll(decomp[key]) if key in decomp and decomp[key] is not None else miss(key)
        steps = f"C→Reach {step('C->Reach')}，Reach→Asym {step('Reach->Asym')}，Asym→D {step('Asym->D')}"
    else:
        steps = miss("decomposition")
    blind = pick(runs, "H", "function", "blind", "comparisons", "C->Blind")
    if isinstance(blind, dict):
        blind_text = f"相对降幅 {fmt_rate(blind['relative']) if 'relative' in blind else miss('relative')}，判定 {label_text(blind.get('verdict'))}"
    else:
        blind_text = miss("C->Blind")
    both = pick(runs, "H", "function", "both_reached", "comparisons", "C->D")
    if isinstance(both, dict):
        both_text = f"相对降幅 {fmt_rate(both['relative']) if 'relative' in both else miss('relative')}，判定 {label_text(both.get('verdict'))}"
    else:
        both_text = miss("both_reached")
    interaction = pick(runs, "H", "function", "interaction", "comparisons", "C->D")
    interaction_text = label_text(interaction.get("verdict")) if isinstance(interaction, dict) else miss("interaction")
    tier = tier_given_hit(loaded.get("strata") if isinstance(loaded, dict) else None, "H", "P")
    tier_text = fmt_rate(tier) if tier is not None else miss("tier_given_hit")
    return (
        f"3.3：主判定 {verdict}。"
        f"C→D 相对降幅 {relative}，区间 {span}。"
        f"三步绝对分解：{steps}。"
        f"Blind {blind_text}。"
        f"both_reached 子集 C→D {both_text}。"
        f"强对照 interaction 子集 C→D 的判定 {interaction_text}。"
        f"各队列判定：{cohort_label_line(function_cohort_labels(runs))}。"
        f"H 的 P 级占命中比例 tier_given_hit={tier_text}。"
    )


def _paragraph_34(loaded, facts) -> str:
    summary = loaded.get("s34") if isinstance(loaded, dict) and isinstance(loaded.get("s34"), dict) else {}
    if isinstance(facts, dict) and "label34" in facts:
        verdict = label_text(facts.get("label34"))
    else:
        verdict = label_text(failure_label(summary) if summary else None)
    bits = []
    for cohort in POLICY_COHORTS:
        item = pick(summary, cohort, "function", "primary")
        if not isinstance(item, dict):
            bits.append(f"{cohort} 点估计 {miss(cohort)}，区间 {miss(cohort)}")
        else:
            point = fmt_rate(item.get("point")) if "point" in item else miss("point")
            bits.append(f"{cohort} 点估计 {point}，区间 {interval(item)}")
    host = summary.get("H") if isinstance(summary.get("H"), dict) else {}
    f1_text = str(host["F1_dominant"]) if "F1_dominant" in host else miss("F1_dominant")
    f2_text = str(host["F2_mainly_setup"]) if "F2_mainly_setup" in host else miss("F2_mainly_setup")
    share = host.get("setup_share_of_F2") if "setup_share_of_F2" in host else None
    share_text = fmt_rate(share) if _finite(share) else miss("setup_share_of_F2")
    extra = ""
    if host.get("F1_dominant") is True:
        extra += "F1 为主，最终结果观测不足。"
    if host.get("F2_mainly_setup") is True:
        extra += "F2 主要来自 setup=true，标为建库相关。"
    return (
        f"3.4：主判定 {verdict}。{scope_check_text(summary if summary else None)}"
        f"{'；'.join(bits)}。"
        f"F1 为主：{f1_text}。F2 主要来自 setup：{f2_text}，比例 {share_text}。"
        f"{extra}"
    )


def _paragraph_next(facts, questions_text) -> str:
    matched = research_matches(facts if isinstance(facts, dict) else {})
    if not matched:
        body = "没有与当前判定 label 匹配的行。"
    else:
        bits = []
        for index in matched:
            observed, keep, open_item = RESEARCH_ROWS[index]
            bits.append(f"观察到的结果：{observed}。下一步值得保留的内容：{keep}。当前证据仍未回答的部分：{open_item}。")
        body = "".join(bits)
    titles = question_titles_on(questions_text)
    if titles is None:
        listed = miss("open_questions.md")
    elif not titles:
        listed = "没有 2026-12-16 的待确认问题"
    else:
        listed = "；".join(titles)
    return f"对后续的含义：{body}2026-12-16 待确认问题标题：{listed}。"


def research_conclusion_paragraphs(loaded, facts, questions_text) -> list[str]:
    """Fixed-template paragraphs. Every number is read from ``loaded`` or written as 缺失."""
    loaded = loaded if isinstance(loaded, dict) else {}
    facts = facts if isinstance(facts, dict) else {}
    return [
        _paragraph_30(loaded),
        _paragraph_31(loaded, facts),
        _paragraph_32(loaded, facts),
        _paragraph_33(loaded, facts),
        _paragraph_34(loaded, facts),
        _paragraph_next(facts, questions_text),
    ]


def render_summary(loaded, store, command, decisions, questions, questions_text=None) -> str:
    facts = primary_facts(loaded)
    examples = counterexample(facts)
    scopes = scope_text(loaded)
    p31, p32, p33, p34 = facts["p31"], facts["p32"], facts["p33"], facts["p34"]
    main33, main34 = facts["main33"] if isinstance(facts["main33"], dict) else {}, facts["main34"] if isinstance(facts["main34"], dict) else {}
    pos31 = p31.get("positive_folds")
    pos32 = p32.get("positive_folds")
    pos33, usable33 = positive_count(p33.get("folds"))
    pos34 = p34.get("positive_folds")
    rows = [
        {"实验": "3.1", "主效应": fmt_rate(p31.get("delta")) if "delta" in p31 else miss("delta"),
         "区间": interval(p31, "ci_low", "ci_high"),
         "分子/分母": f"{fmt_count(p31.get('numerator_greedy')) if 'numerator_greedy' in p31 else miss('numerator_greedy')}-{fmt_count(p31.get('numerator_top')) if 'numerator_top' in p31 else miss('numerator_top')}/{fmt_count(p31.get('denominator')) if 'denominator' in p31 else miss('denominator')}",
         "方向为正的折数": fmt_count(pos31) if pos31 is not None else miss("positive_folds"),
         "主要反例": examples["3.1"], "H/R/P": scopes["3.1"], "判定": label_text(facts["label31"])},
        {"实验": "3.2", "主效应": fmt_rate(p32.get("delta")) if "delta" in p32 else miss("delta"),
         "区间": interval(p32),
         "分子/分母": (
             f"加权差 {fmt_count(p32.get('numerator')) if 'numerator' in p32 else miss('numerator')}；"
             f"总权重 {fmt_den(p32.get('denominator')) if 'denominator' in p32 else miss('denominator')}；"
             f"机会数 {fmt_count(p32.get('n_opportunities')) if 'n_opportunities' in p32 else miss('n_opportunities')}"
         ),
         "方向为正的折数": fmt_count(pos32) if pos32 is not None else miss("positive_folds"),
         "主要反例": examples["3.2"], "H/R/P": scopes["3.2"],
         "判定": label_text(facts["label32"]) + (f"；{p32.get('scope') or (loaded['s32'] or {}).get('primary_scope')}" if isinstance(loaded.get("s32"), dict) and (p32.get("scope") or loaded["s32"].get("primary_scope")) else "")},
        {"实验": "3.3", "主效应": fmt_rate(p33.get("relative")) if "relative" in p33 else miss("relative"),
         "区间": interval(p33),
         "分子/分母": f"{fmt_ll(p33.get('absolute')) if 'absolute' in p33 else miss('absolute')}/{fmt_ll(pick(main33, 'models', 'C', 'll')) if pick(main33, 'models', 'C', 'll') is not None else miss('models.C.ll')}",
         "方向为正的折数": fmt_count(pos33) if pos33 is not None else miss("folds"),
         "主要反例": examples["3.3"], "H/R/P": scopes["3.3"],
         "判定": label_text(facts["label33"]) + ("；依赖样本范围" if isinstance(facts["conclusions"], dict) and facts["conclusions"].get("scope_dependent") else "")},
        {"实验": "3.4", "主效应": fmt_rate(p34.get("point")) if "point" in p34 else miss("point"),
         "区间": interval(p34),
         "分子/分母": f"{fmt_ll(p34.get('absolute')) if 'absolute' in p34 else miss('absolute')}/{fmt_ll(p34.get('before')) if 'before' in p34 else miss('before')}",
         "方向为正的折数": fmt_count(pos34) if pos34 is not None else miss("positive_folds"),
         "主要反例": examples["3.4"], "H/R/P": scopes["3.4"],
         "判定": label_text(facts["label34"]) + ("；依赖样本范围" if isinstance(loaded.get("s34"), dict) and loaded["s34"].get("sample_dependent") else "")},
    ]
    lines = ["# 阶段 3 总表", "", md_table(rows, ["实验", "主效应", "区间", "分子/分母", "方向为正的折数", "主要反例", "H/R/P", "判定"])]
    lines.append("## 四句话")
    lines.append("")
    if "numerator_greedy" in p31 and "numerator_top" in p31:
        net = p31["numerator_greedy"] - p31["numerator_top"]
        net_text = fmt_count(net)
    else:
        net_text = miss("numerator_greedy")
    four = p31.get("four_cell") if isinstance(p31.get("four_cell"), dict) else {}
    lines.append(
        f"1. 相同的五个名额下，Greedy 覆盖 {fmt_count(p31.get('numerator_greedy')) if 'numerator_greedy' in p31 else miss('numerator_greedy')} 个缺口，"
        f"Top 覆盖 {fmt_count(p31.get('numerator_top')) if 'numerator_top' in p31 else miss('numerator_top')} 个，净差 {net_text}，"
        f"分母 {fmt_count(p31.get('denominator')) if 'denominator' in p31 else miss('denominator')}，"
        f"Coverage 差 {fmt_rate(p31.get('delta')) if 'delta' in p31 else miss('delta')}，95% 区间 {interval(p31, 'ci_low', 'ci_high')}。"
        f"去掉训练排名第一后的差 {fmt_rate(pick(p31, 'drop1', 'delta')) if pick(p31, 'drop1', 'delta') is not None else miss('drop1.delta')}，"
        f"去掉前三后的差 {fmt_rate(pick(p31, 'drop3', 'delta')) if pick(p31, 'drop3', 'delta') is not None else miss('drop3.delta')}。"
        f"lofo_sign_flip={p31.get('lofo_sign_flip', miss('lofo_sign_flip'))}。"
        f"四格仅 Greedy {fmt_count(four['greedy_only']) if 'greedy_only' in four else miss('four_cell.greedy_only')}，"
        f"仅 Top {fmt_count(four['top_only']) if 'top_only' in four else miss('four_cell.top_only')}。"
        f"exclusive_greedy {_exclusive_brief(p31.get('exclusive_greedy')) if 'exclusive_greedy' in p31 else miss('exclusive_greedy')}，"
        f"exclusive_top {_exclusive_brief(p31.get('exclusive_top')) if 'exclusive_top' in p31 else miss('exclusive_top')}。"
    )
    avail = pick(loaded["s32"], "cohorts", "H", "function", "availability") if isinstance(loaded.get("s32"), dict) else None
    lines.append(
        f"2. 给定相同输入和一次检查机会，完整交集上知道场景每千次多 {fmt_rate(p32.get('delta')) if 'delta' in p32 else miss('delta')} 次命中"
        f"（条件 {fmt_rate(p32.get('conditional_per_1000')) if 'conditional_per_1000' in p32 else miss('conditional_per_1000')}，"
        f"全局 {fmt_rate(p32.get('global_per_1000')) if 'global_per_1000' in p32 else miss('global_per_1000')}，"
        f"区间 {interval(p32)}，分子 {fmt_count(p32.get('numerator')) if 'numerator' in p32 else miss('numerator')}，"
        f"分母 {fmt_den(p32.get('denominator')) if 'denominator' in p32 else miss('denominator')}）。"
        f"实际可用性的差 {fmt_rate(avail.get('delta')) if isinstance(avail, dict) and 'delta' in avail else miss('availability.delta')}，"
        f"判定 {label_text(avail.get('label')) if isinstance(avail, dict) else miss('availability')}。"
        f"{applicability_sentence(p32.get('label'), avail.get('label') if isinstance(avail, dict) else None)}"
    )
    decomp = main33.get("decomposition") if isinstance(main33, dict) else None
    if isinstance(decomp, dict) and all(_finite(decomp.get(key)) for key in ("C->Reach", "Reach->Asym", "Asym->D")):
        parts = f"可达性 {fmt_ll(decomp['C->Reach'])}，不对称 {fmt_ll(decomp['Reach->Asym'])}，单侧与双侧 {fmt_ll(decomp['Asym->D'])}"
    else:
        parts = miss("decomposition")
    blind = pick(loaded["s33"], "runs", "H", "function", "blind", "comparisons", "C->Blind")
    lines.append(
        f"3. C 到 D 的相对降幅 {fmt_rate(p33.get('relative')) if 'relative' in p33 else miss('relative')}，区间 {interval(p33)}，绝对差 {fmt_ll(p33.get('absolute')) if 'absolute' in p33 else miss('absolute')}。"
        f"三步绝对 Log Loss：{parts}。不提供目标位置时，Blind 相对降幅 {fmt_rate(blind.get('relative')) if isinstance(blind, dict) and 'relative' in blind else miss('C->Blind.relative')}，"
        f"绝对差 {fmt_ll(blind.get('absolute')) if isinstance(blind, dict) and 'absolute' in blind else miss('C->Blind.absolute')}，判定 {label_text(blind.get('verdict') if isinstance(blind, dict) else None)}。"
        f"{divergence_sentences(facts['conclusions'])}"
    )
    s34 = loaded["s34"] if isinstance(loaded.get("s34"), dict) else {}
    query_block = count_block(s34, "query")
    setup_block = count_block(s34, "setup")

    def _pair_counts(block, source):
        if not isinstance(block, dict):
            return f"F1 {miss('F1')}、F2 {miss('F2')}（来源 {source}，有定义配对 {miss('defined')}）"
        return (f"F1 {fmt_count(block.get('F1'))}、F2 {fmt_count(block.get('F2'))}"
                f"（来源 {source}，有定义配对 {fmt_count(block.get('defined')) if 'defined' in block else miss('defined')}）")

    lines.append(
        f"4. 漏检里 {_pair_counts(query_block, 'H.counts.query.total（query-only，setup=false）')}。"
        f"{failure_gap({'primary': p34, 'replication': main34.get('replication') if isinstance(main34, dict) else None}, loaded['config'])}"
        f"{'F1 为主，最终结果观测不足。' if pick(s34, 'H', 'F1_dominant') is True else ''}"
        f"{'F2 主要来自 setup=true，标为建库相关。' if pick(s34, 'H', 'F2_mainly_setup') is True else ''}"
    )
    lines.append(f"setup=true 的计数：{_pair_counts(setup_block, 'H.counts.setup.total')}。")
    lines.append("## 综合研究结论")
    lines.append("")
    lines.extend(research_conclusion_paragraphs(loaded, facts, questions_text))
    lines.append("## 主判定与稳定子集")
    lines.append("")
    lines.extend(stability_lines(facts, loaded))
    lines.append("## 结果如何影响后续研究")
    lines.append("")
    lines.append(f"匹配用的记录：3.1 支持={facts['s31']}，3.2 支持={facts['s32']}，3.3 支持={facts['s33']}，reach_only={facts['reach_only']}，blind_stable={facts['blind_stable']}，asymmetry_focus={facts['asymmetry_focus']}，memory_candidate={facts['memory_candidate']}，scope_flip={facts['scope_flip']}，few_samples={facts['few_samples']}。")
    matched = research_matches(facts)
    if not matched:
        lines.append("没有与当前判定 label 匹配的行。")
    for index in matched:
        observed, keep, open_item = RESEARCH_ROWS[index]
        lines.append(f"观察到的结果：{observed}。下一步值得保留的内容：{keep}。当前证据仍未回答的部分：{open_item}。")
    lines.append("## 不足与偏离")
    lines.append("")
    info = loaded["build_info"] if isinstance(loaded.get("build_info"), dict) else {}
    databases = info.get("databases")
    manifest_dbs = pick(loaded["manifest"], "counts", "databases")
    if isinstance(databases, list):
        lines.append(f"3.2–3.4 读到的分析表库数 {fmt_count(len(databases))}。清单库数 {fmt_count(manifest_dbs) if manifest_dbs is not None else miss('counts.databases')}。")
    else:
        lines.append(miss("build_info.json"))
    trigger = pick(loaded["support"], "trigger_q")
    lines.append(f"是否补 Q：{trigger if trigger is not None else miss('trigger_q')}。结果目录的漏斗队列没有名为 Q 的行。")
    lines.append("决定原文：")
    preview = decision_preview_rows(decisions)
    if preview:
        lines.append(md_table(preview, ["日期", "主题", "前60字符"]))
    else:
        lines.append("没有 2026-12-16 且阶段名以 3. 开头的决定行。")
    lines.append("全文见 `logs/decisions.md`。")
    lines.append("待核对问题：")
    lines.append(quote_block(questions, "待核对问题里没有阶段名以 3. 开头的行。"))
    lines.append("stable 文件：" + ("，".join(loaded["stable_names"]) if loaded["stable_names"] else miss("*_stable 结果文件")) + "。")
    lines.append("")
    lines.append(footer(store, command, collapse_shards=True))
    return "\n".join(lines)


def load_inputs(results: Path, build: Path, decisions: Path, questions: Path) -> tuple[dict, Store]:
    store = Store()
    loaded = {
        "manifest": store.json(results / "manifest.json"),
        "config": store.json(results / "config.json"),
        "freeze": store.json(results / "freeze.json"),
        "plan": store.json(results / "replay_plan.json"),
        "index": store.json(results / "shards_index.json"),
        "diff": store.csv(results / "replay_diff.csv"),
        "compat_totals": store.json(results / "compat_totals.json"),
        "unstable": store.json(results / "unstable_mutants.json"),
        "funnel": store.csv(results / "funnel.csv"),
        "support": store.json(results / "support.json"),
        "exclude_stable": store.json(results / "exclude_stable.json"),
        "s31": store.json(results / "31_summary.json"),
        "s32": store.json(results / "32_summary.json"),
        "s33": store.json(results / "33_summary.json"),
        "s34": store.json(results / "34_summary.json"),
        "s31_stable": store.json(results / "31_summary_stable.json"),
        "s32_stable": store.json(results / "32_summary_stable.json"),
        "s33_stable": store.json(results / "33_summary_stable.json"),
        "s34_stable": store.json(results / "34_summary_stable.json"),
        "choices": store.csv(results / "32_choices.csv"),
        "coverage": store.csv(results / "31_coverage.csv"),
        "support_rows": store.csv(results / "32_support.csv"),
        "rank": store.csv(results / "32_rank.csv"),
        "interaction": store.csv(results / "32_interaction.csv"),
        "strata": store.csv(results / "33_tier_strata.csv"),
        "outcome": store.csv(results / "34_outcome_counts.csv"),
        "misses": store.csv(results / "34_common_misses.csv"),
        "replication": store.csv(results / "34_replication.csv"),
        "build_info": store.json(build / "tables" / "build_info.json"),
        "singleton": store.json(build / "singleton_case.json"),
        "decisions_text": store.text(decisions),
        "questions_text": store.text(questions),
    }
    loaded["metas"] = load_metas(build, loaded["index"], store)
    loaded["stable_names"] = stable_names(results)
    for name in loaded["stable_names"]:
        path = results / name
        if name.endswith(".json"):
            store.json(path)
        elif name.endswith(".csv"):
            store.csv(path)
        elif path.suffix.lower() in {".parquet", ".svg"}:
            continue
        else:
            store.text(path)
    return loaded, store


def generate(results: Path, build: Path, out: Path, decisions: Path, questions: Path, command: str = "python phase3/report.py") -> list[Path]:
    """Write the five experiment reports, the summary and the SVG figures."""
    loaded, store = load_inputs(results, build, decisions, questions)
    decision_rows = decision_lines(loaded["decisions_text"] or "")
    question_rows = question_lines(loaded["questions_text"] or "")
    out.mkdir(parents=True, exist_ok=True)
    figure_dir = out / "fig"
    figure_dir.mkdir(parents=True, exist_ok=True)
    figures = {
        "31_coverage.svg": k_coverage_svg(loaded["coverage"], (loaded["s31"] or {}).get("primary") if isinstance(loaded["s31"], dict) else None),
        "32_heatmap.svg": heatmap_svg(loaded["support_rows"]),
        "33_folds.svg": folds_svg(pick(loaded["s33"], "runs", "H", "function", "main")),
        "34_outcomes.svg": outcome_svg(*outcome_layer(loaded["s34"] if isinstance(loaded["s34"], dict) else {})),
    }
    written = []
    for name, text in figures.items():
        path = figure_dir / name
        write_text(path, text)
        written.append(path)
    pages = {
        "3.0_data.md": render_30(loaded, store, command, decision_rows),
        "3.1_complementarity.md": render_31(loaded, store, command),
        "3.2_conditional.md": render_32(loaded, store, command),
        "3.3_divergence.md": render_33(loaded, store, command),
        "3.4_failure.md": render_34(loaded, store, command),
        "summary.md": render_summary(loaded, store, command, decision_rows, question_rows, loaded["questions_text"]),
    }
    for name, text in pages.items():
        path = out / name
        write_text(path, text)
        written.append(path)
    facts = primary_facts(loaded)
    print("PRIMARY",
          f"31={label_text(facts['label31'])}:{fmt_rate(facts['p31'].get('delta')) if 'delta' in facts['p31'] else miss('delta')}",
          f"32={label_text(facts['label32'])}:{fmt_rate(facts['p32'].get('delta')) if 'delta' in facts['p32'] else miss('delta')}",
          f"33={label_text(facts['label33'])}:{fmt_rate(facts['p33'].get('relative')) if 'relative' in facts['p33'] else miss('relative')}",
          f"34={label_text(facts['label34'])}:{fmt_rate(facts['p34'].get('point')) if 'point' in facts['p34'] else miss('point')}")
    for path in written:
        print(path)
    return written


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="从已有结果文件重建阶段 3 的五份报告、总表和 SVG。不执行 SQL，不训练模型。")
    parser.add_argument("--results", type=Path, default=common.RESULTS, help="结果目录，默认 phase3/results/v1")
    parser.add_argument("--build", type=Path, default=common.BUILD, help="构建目录，默认 builds/_phase3/v1")
    parser.add_argument("--out", type=Path, default=common.REPORTS, help="报告目录，默认 reports/phase3")
    parser.add_argument("--decisions", type=Path, default=common.REPO_ROOT / "logs" / "decisions.md")
    parser.add_argument("--questions", type=Path, default=common.REPO_ROOT / "logs" / "open_questions.md")
    args = parser.parse_args(argv)
    command = "python phase3/report.py"
    extras = []
    if args.results != common.RESULTS:
        extras.append(f"--results {args.results}")
    if args.build != common.BUILD:
        extras.append(f"--build {args.build}")
    if args.out != common.REPORTS:
        extras.append(f"--out {args.out}")
    if extras:
        command += " " + " ".join(extras)
    generate(args.results, args.build, args.out, args.decisions, args.questions, command)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
