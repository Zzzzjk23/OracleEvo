"""T1：合并三个来源、按修复提交去重，写 corpus/candidates.jsonl 和 reports/t1_candidates.{json,md}。"""
from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from tools import collect_gitlog, collect_papers, collect_sqlancer, fossil_index  # noqa: E402

THRESHOLD = 80  # C1：候选少于这个数时停下讨论扩大来源
_PRIORITY = {"sqlancer-bugs": 0, "paper": 1, "git-log": 2}
COMMAND = "make candidates"


def _rank(rec: dict) -> int:
    return min(_PRIORITY[s["kind"]] for s in rec["source"])


def _unique(items: list) -> list:
    seen, out = set(), []
    for x in items:
        k = json.dumps(x, sort_keys=True, ensure_ascii=False)
        if k not in seen:
            seen.add(k)
            out.append(x)
    return out


def merge_group(group: list[dict]) -> dict:
    """合并共享修复提交的记录。标题、found_by 取优先级最高来源的；用例全部保留为变体。"""
    group = sorted(group, key=lambda r: (_rank(r), min(r["fix"]["dates"]), r["title"]))
    head = group[0]
    fixes: dict[str, tuple[str, str]] = {}
    for r in group:
        f = r["fix"]
        for fossil, git, date in zip(f["fossil"], f["git"], f["dates"]):
            fixes[git] = (date, fossil)
    ordered = sorted(fixes.items(), key=lambda kv: (kv[1][0], kv[0]))
    labels = _unique([r["found_by"] for r in group if r["found_by"] != "unknown"])
    refs = _unique([x for r in group for x in r.get("report_refs", [])])
    out = {
        "title": head["title"],
        "source": _unique([s for r in group for s in r["source"]]),
        "found_by": labels[0] if labels else "unknown",
        "report_url": next((r["report_url"] for r in group if r["report_url"]), None),
        "report_refs": refs,
        "fix": {"fossil": [v[1] for _, v in ordered], "git": [k for k, _ in ordered],
                "date": ordered[-1][1][0]},
        "test": _unique([t for r in group for t in r["test"]]),
        "expected_hint": "\n".join(_unique([r["expected_hint"] for r in group if r["expected_hint"]])) or None,
        "variants": len(group),
    }
    if len(labels) > 1:
        out["found_by_all"] = labels
    signal = next((r["signal"] for r in group if "signal" in r), None)
    if signal:
        out["signal"] = signal
    if any(r["fix"].get("matched_by") == "commit message cites report" for r in group) and len(
            {s["kind"] for r in group for s in r["source"]}) == 1:
        out["fix"]["matched_by"] = "commit message cites report"
    return out


def split_uncorroborated(records: list[dict]) -> tuple[list[dict], list[dict]]:
    """needs_corroboration 的记录只有当它的修复提交也出现在别的记录里时才保留。"""
    established = {sha for r in records if not r.get("needs_corroboration") for sha in r["fix"]["git"]}
    kept, dropped = [], []
    for r in records:
        if r.get("needs_corroboration") and not established.intersection(r["fix"]["git"]):
            s = r["source"][0]
            dropped.append({"source": f"paper:{s.get('paper')}", "entry": s.get("entry"), "title": r["title"],
                            "reason": "source does not say the commit is a fix and no other source confirms it: "
                                      + ", ".join(g[:10] for g in r["fix"]["git"])})
        else:
            kept.append(r)
    return kept, dropped


def drop_unacceptable(candidates: list[dict]) -> tuple[list[dict], list[dict]]:
    """合并后仍不满足 T1 验收的候选移到丢弃项，其余重新编号。"""
    kept, dropped = [], []
    for c in candidates:
        problems = validate(c)
        if problems:
            s = c["source"][0] if c.get("source") else {}
            dropped.append({"source": f"paper:{s['paper']}" if "paper" in s else s.get("kind", "?"),
                            "entry": s.get("entry"), "title": c["title"],
                            "reason": "; ".join(problems) + ": " + ", ".join(g[:10] for g in c["fix"]["git"])})
        else:
            kept.append({**c, "candidate_id": f"cand-{len(kept) + 1:04d}"})
    return kept, dropped


def dedupe(records: list[dict]) -> list[dict]:
    """同一个修复提交只算一个 bug（共享任一修复提交的记录归为一组，传递合并）。"""
    parent = list(range(len(records)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    owner: dict[str, int] = {}
    for i, r in enumerate(records):
        for sha in r["fix"]["git"]:
            if sha in owner:
                parent[find(i)] = find(owner[sha])
            else:
                owner[sha] = i
    groups: dict[int, list[dict]] = collections.defaultdict(list)
    for i, r in enumerate(records):
        groups[find(i)].append(r)
    merged = [merge_group(g) for g in groups.values()]
    merged.sort(key=lambda r: (r["fix"]["date"], r["fix"]["git"][-1]))
    return [{"candidate_id": f"cand-{n:04d}", **r} for n, r in enumerate(merged, 1)]


def validate(rec: dict) -> list[str]:
    """T1 验收：至少 1 个来源 URL、一个修复引用、一个用例或用例位置。"""
    problems = []
    if not any(s.get("url", "").startswith("http") for s in rec.get("source", [])):
        problems.append("no source URL")
    fix = rec.get("fix") or {}
    if not fix.get("fossil") or not fix.get("git"):
        problems.append("no fix reference")
    if not any(t.get("statements") or t.get("cases") or t.get("location") for t in rec.get("test", [])):
        problems.append("no test case or location")
    return problems


def primary_source(rec: dict) -> str:
    return min((s["kind"] for s in rec["source"]), key=_PRIORITY.__getitem__)


def report_key(ref: dict) -> str:
    return f"{ref['kind']}:{ref['ref'][:10] if 'T' not in ref['ref'] else ref['ref']}"


def summarize(candidates: list[dict]) -> dict:
    cross: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for c in candidates:
        cross[primary_source(c)][c["found_by"]] += 1
    combos = collections.Counter("+".join(sorted({s["kind"] for s in c["source"]}, key=_PRIORITY.__getitem__))
                                 for c in candidates)
    by_report: collections.Counter = collections.Counter()
    for c in candidates:
        for k in {report_key(r) for r in c.get("report_refs", [])}:
            by_report[k] += 1
    git_only = [c for c in candidates if primary_source(c) == "git-log"]
    return {
        "total": len(candidates),
        "threshold": THRESHOLD,
        "meets_threshold": len(candidates) >= THRESHOLD,
        "source_x_found_by": {k: dict(v) for k, v in sorted(cross.items(), key=lambda kv: _PRIORITY[kv[0]])},
        "source_combinations": dict(combos.most_common()),
        "non_sqlancer": sum(primary_source(c) != "sqlancer-bugs" for c in candidates),
        "git_log_only_signal": dict(collections.Counter(c.get("signal", "n/a") for c in git_only)),
        "by_fix_year": dict(sorted(collections.Counter(c["fix"]["date"][:4] for c in candidates).items())),
        "reports_cited_by_multiple_candidates": sum(n > 1 for n in by_report.values()),
        "candidates_sharing_a_report": sum(
            any(by_report[report_key(r)] > 1 for r in c.get("report_refs", [])) for c in candidates),
    }


def render_markdown(s: dict, funnel: dict, inputs: dict, dropped: list[dict]) -> str:
    cross = s["source_x_found_by"]
    cols = sorted({k for v in cross.values() for k in v}, key=lambda k: -sum(v.get(k, 0) for v in cross.values()))
    lines = ["# T1 候选统计（检查点 C1）", "", f"重算命令：`{COMMAND}`。本文件由 `tools/collect_candidates.py` 生成。", "",
             f"候选总数（按修复提交去重后）：**{s['total']}**；C1 门槛 {s['threshold']}，"
             f"{'达到' if s['meets_threshold'] else '未达到'}。非 sqlancer/bugs 来源 {s['non_sqlancer']} 条。", "",
             "## source × found_by", "",
             "多来源的候选按优先级 sqlancer-bugs > paper > git-log 归到一行。", "",
             "| source | " + " | ".join(cols) + " | 合计 |", "|" + " --- |" * (len(cols) + 2)]
    for src, row in cross.items():
        lines.append(f"| {src} | " + " | ".join(str(row.get(c, 0)) for c in cols) + f" | {sum(row.values())} |")
    lines.append("| 合计 | " + " | ".join(str(sum(v.get(c, 0) for v in cross.values())) for c in cols)
                 + f" | {s['total']} |")
    lines += ["", "## 来源重叠", "", "| 来源组合 | 候选数 |", "| --- | --- |"]
    lines += [f"| {k} | {v} |" for k, v in s["source_combinations"].items()]
    lines += ["", "## 修复年份", "", "| 年份 | 候选数 |", "| --- | --- |"]
    lines += [f"| {k} | {v} |" for k, v in s["by_fix_year"].items()]
    lines += ["", "## 各来源输入", "", "| 来源 | 合并前条目 | 合并前丢弃 |", "| --- | --- | --- |"]
    lines += [f"| {k} | {v['entries']} | {v['dropped']} |" for k, v in inputs.items()]
    lines += ["", "## 提交历史筛选漏斗", "", "| 步骤 | 提交数 |", "| --- | --- |"]
    lines += [f"| {k} | {v} |" for k, v in funnel.items()]
    sig = s["git_log_only_signal"]
    lines += ["", "## 质量提示", "",
              f"- 仅来自提交历史的候选中，提交信息明确写了「结果错误」的有 {sig.get('explicit', 0)} 条，"
              f"其余 {sig.get('report-link', 0)} 条只是引用了报告并带查询回归测试，其中会混有非逻辑 bug，要靠 T3 的复现规则筛掉。",
              f"- 有 {s['candidates_sharing_a_report']} 条候选与别的候选引用了同一份报告"
              f"（共 {s['reports_cited_by_multiple_candidates']} 份报告），可能是同一 bug 的后续修复；"
              "按计划「同一修复提交算一个」没有合并。"]
    if dropped:
        lines += ["", "## 丢弃项", "", "| 来源 | 条目 | 原因 |", "| --- | --- | --- |"]
        lines += [f"| {d['source']} | {(d.get('title') or '#' + str(d['entry']))} | {d['reason']} |".replace("\n", " ")
                  for d in dropped]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sqlite", type=Path, default=REPO_ROOT / "third_party" / "sqlite")
    ap.add_argument("--sqlancer", type=Path, default=REPO_ROOT / "third_party" / "sqlancer-bugs")
    ap.add_argument("--index", type=Path, default=REPO_ROOT / "data" / "fossil_index.tsv")
    ap.add_argument("--papers", type=Path, default=collect_papers.ENTRIES)
    ap.add_argument("--since", default=collect_gitlog.SINCE, help="提交历史起始日期")
    ap.add_argument("--out", type=Path, default=REPO_ROOT / "corpus" / "candidates.jsonl")
    ap.add_argument("--report", type=Path, default=REPO_ROOT / "reports" / "t1_candidates")
    a = ap.parse_args(argv)

    index = fossil_index.load_index(a.index)
    sl, sl_drop = collect_sqlancer.load(a.sqlancer, a.index)
    gl, funnel = collect_gitlog.collect(a.sqlite, a.since)
    entries = collect_papers.read_entries(a.papers) if a.papers.is_file() else []
    pp, pp_drop = collect_papers.collect(entries, index, a.sqlite)
    unverified = sum(not r["cache_verified"] for r in pp)
    kept, uncorroborated = split_uncorroborated(sl + pp + gl)
    pp_drop += uncorroborated
    n_paper = len(pp) - len(uncorroborated)
    candidates, unacceptable = drop_unacceptable(dedupe(kept))
    bad = {c["candidate_id"]: p for c in candidates if (p := validate(c))}
    inputs = {"sqlancer-bugs": {"entries": len(sl), "dropped": len(sl_drop)},
              "paper": {"entries": n_paper, "dropped": len(pp_drop)},
              "git-log": {"entries": len(gl), "dropped": 0}}
    dropped = sl_drop + pp_drop + unacceptable
    summary = summarize(candidates)
    if unverified:
        print(f"warning: {unverified} paper entries not checked against cache (corpus/raw/papers missing)",
              file=sys.stderr)

    a.out.parent.mkdir(parents=True, exist_ok=True)
    with open(a.out, "w", encoding="utf-8", newline="\n") as f:
        for c in candidates:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")
    a.report.parent.mkdir(parents=True, exist_ok=True)
    full = {**summary, "inputs": inputs, "git_log_funnel": funnel, "dropped": dropped,
            "paper_entries_unverified_cache": unverified, "acceptance_failures": bad, "command": COMMAND}
    a.report.with_suffix(".json").write_text(json.dumps(full, indent=2, ensure_ascii=False) + "\n",
                                             encoding="utf-8", newline="\n")
    a.report.with_suffix(".md").write_text(render_markdown(summary, funnel, inputs, dropped),
                                           encoding="utf-8", newline="\n")
    print(f"{len(candidates)} candidates -> {a.out}")
    print(f"acceptance: {len(candidates) - len(bad)}/{len(candidates)} have source URL, fix ref and test")
    for src, row in summary["source_x_found_by"].items():
        print(f"  {src}: {row}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
