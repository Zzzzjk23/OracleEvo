"""T4：为复现成功的 bug 建目录，划分开发集/留出集，写 corpus/index.csv 和 reports/0.1_corpus.md。

输入：corpus/{candidates,builds,repro}.jsonl，以及可选的 corpus/human_confirmed.txt
（C2 上由人确认的 candidate_id，每行一个，# 开头为注释）。
bug 按修复日期编号；日期较早的一半是开发集，较晚的一半是留出集。
同时写 reports/needs_human.md 供人审阅。只在容器里运行。
"""
from __future__ import annotations

import argparse
import collections
import csv
import json
import shutil
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from tools import canon, collect_candidates, features, patches, run_sql  # noqa: E402

COMMAND = "make corpus"
PASS_LINE = 50
NON_SQLANCER_TARGET = 15
HUMAN_LIMIT = 0.10


def load_jsonl(path: Path) -> dict[str, dict]:
    with open(path, encoding="utf-8") as f:
        return {r["candidate_id"]: r for r in (json.loads(line) for line in f if line.strip())}


def read_confirmed(path: Path) -> list[str]:
    if not path.is_file():
        return []
    lines = (line.split("#")[0].strip() for line in path.read_text(encoding="utf-8").splitlines())
    return [x for x in lines if x]


def select(candidates: dict, repro: dict, confirmed: list[str]) -> list[str]:
    """进语料的候选，按修复日期排序。人工确认的只能来自 needs_human，且不超过语料的 10%。"""
    chosen = [cid for cid, r in repro.items() if r["status"] == "reproduced"]
    bad = [c for c in confirmed if repro.get(c, {}).get("status") != "needs_human"]
    if bad:
        raise ValueError(f"not in the needs_human list: {bad}")
    if confirmed and len(confirmed) > HUMAN_LIMIT * (len(chosen) + len(confirmed)):
        raise ValueError(f"{len(confirmed)} human-confirmed bugs exceed {HUMAN_LIMIT:.0%} of the corpus")
    return sorted(chosen + confirmed, key=lambda c: (candidates[c]["fix"]["date"], c))


def split_of(position: int, total: int) -> str:
    """按日期排好序后前一半是开发集；总数为奇数时开发集多一个。"""
    return "dev" if position < (total + 1) // 2 else "heldout"


def render_test_sql(statements: list[str]) -> str:
    return "".join(run_sql._terminated(s) + "\n" for s in statements)


def render_output(statements: list[str], outputs: list[str], errors: dict) -> str:
    """规范化输出：每条语句一节；没有顶层 ORDER BY 的结果行排序。"""
    parts = []
    for i, (stmt, out) in enumerate(zip(statements, outputs), 1):
        parts.append(f"## statement {i}")
        if str(i) in errors:
            parts.append(f"error: {errors[str(i)]}")
        parts += canon.canonicalize(stmt, out).rows
    return "\n".join(parts) + "\n"


def build_log(build: dict, builds_dir: Path) -> str:
    parts = []
    for side in ("buggy", "fixed"):
        meta = json.loads((builds_dir / build[f"build_key_{side}"] / "build.json").read_text(encoding="utf-8"))
        parts.append(f"[{side}]\nsha: {meta['sha']}\nflags: {' '.join(meta['flags']) or '(none)'}\n"
                     f"configure: ./configure {' '.join(meta['configure_args'])}".rstrip()
                     + f"\nmake: {' '.join(a for a in meta['make_args'] if not a.startswith('-j'))}\n"
                     f"compiler: {meta['compiler']}\nversion: {meta['sqlite_version']}\nstatus: ok\n")
    return "\n".join(parts)


def bug_yaml(bug_id: str, split: str, cand: dict, build: dict, rep: dict, patch_files: list[str],
             functions: list[str], tags: list[str], human: bool) -> dict:
    notes = list(build.get("notes", []))
    notes.append(f"test case from {rep['test_origin']} ({rep['test_label']})")
    if rep["original_statements"] > len(rep["statements"]):
        notes.append(f"reduced from {rep['original_statements']} to {len(rep['statements'])} statements")
    return {
        "id": bug_id,
        "candidate_id": cand["candidate_id"],
        "title": cand["title"],
        "source": [{k: v for k, v in s.items() if k in ("kind", "url", "paper", "entry")} for s in cand["source"]],
        "found_by": cand["found_by"],
        "report_url": cand["report_url"],
        "fix": {"fossil": cand["fix"]["fossil"], "git_fixed": build["git_fixed"],
                "git_buggy": build["git_buggy"], "date": cand["fix"]["date"]},
        "build": {"flags": build["flags"]},
        "repro": {"status": "reproduced", "diverging_query": rep["diverging_query"],
                  "expected_from": "human" if human else rep["expected_from"],
                  "stable_runs": rep["stable_runs"]},
        "patch": {"files": patch_files, "functions": functions},
        "features": tags,
        "split": split,
        "notes": "; ".join(notes),
    }


def extension_only(bug: dict) -> bool:
    """修复只改了 ext/ 下的代码（FTS、R-Tree 等扩展模块的 bug）。"""
    files = bug.get("patch", {}).get("files", [])
    return bool(files) and all(f.startswith("ext/") for f in files)


def shared_reports(refs_by_bug: dict[str, list[dict]]) -> tuple[int, int]:
    """返回 (引用了别的 bug 也引用的报告的 bug 数, 这样的报告数)。"""
    keys = {bug: {collect_candidates.report_key(r) for r in refs} for bug, refs in refs_by_bug.items()}
    count = collections.Counter(k for ks in keys.values() for k in ks)
    shared = {k for k, n in count.items() if n > 1}
    return sum(bool(ks & shared) for ks in keys.values()), len(shared)


def distribution(bugs: list[dict]) -> dict:
    def has(b: dict, kind: str) -> bool:
        return any(s["kind"] == kind for s in b["source"])

    def primary(b: dict) -> str:
        return next(k for k in ("sqlancer-bugs", "paper", "git-log") if has(b, k))

    cross: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for b in bugs:
        cross[primary(b)][b["found_by"]] += 1
    splits = {name: [b for b in bugs if b["split"] == name] for name in ("dev", "heldout")}
    return {
        "bugs": len(bugs),
        "by_source": dict(collections.Counter(primary(b) for b in bugs)),
        "source_x_found_by": {k: dict(v) for k, v in cross.items()},
        "by_found_by": dict(collections.Counter(b["found_by"] for b in bugs).most_common()),
        "by_year": dict(sorted(collections.Counter(b["fix"]["date"][:4] for b in bugs).items())),
        "non_sqlancer": sum(not has(b, "sqlancer-bugs") for b in bugs),
        "extension_only": sum(extension_only(b) for b in bugs),
        "expected_from": dict(collections.Counter(b["repro"]["expected_from"] for b in bugs).most_common()),
        "split": {name: {"bugs": len(v), "from": v[0]["fix"]["date"][:10] if v else None,
                         "to": v[-1]["fix"]["date"][:10] if v else None,
                         "non_sqlancer": sum(not has(b, "sqlancer-bugs") for b in v),
                         "extension_only": sum(extension_only(b) for b in v)}
                  for name, v in splits.items()},
    }


def render_report(d: dict, t2: dict, t3: dict, parse_failures: dict, top_features: list, no_patch: list) -> str:
    def table(header: list[str], rows: list[list]) -> list[str]:
        return ["| " + " | ".join(header) + " |", "|" + " --- |" * len(header)] + \
               ["| " + " | ".join(str(x) for x in r) + " |" for r in rows]

    status = t3["status"]
    cols = sorted({k for v in d["source_x_found_by"].values() for k in v},
                  key=lambda k: -d["by_found_by"].get(k, 0))
    lines = ["# 0.1 真实 bug 语料", "", f"重算命令：`{COMMAND}`（依赖 `make candidates`、`make build-candidates`、"
             "`make reproduce` 的结果）。本文件由 `tools/build_corpus.py` 生成。", "",
             f"**复现成功的 bug：{d['bugs']} 个**；通过线 ≥ {PASS_LINE}，"
             f"{'通过' if d['bugs'] >= PASS_LINE else '未通过'}。"
             f"非 sqlancer/bugs 来源 {d['non_sqlancer']} 个（建议至少 {NON_SQLANCER_TARGET}）。", "",
             "## 漏斗", ""]
    lines += table(["步骤", "数量"], [["候选", t2["candidates"]], ["两个版本构建成功", t2["candidates_ok"]],
                                   ["复现成功", status.get("reproduced", 0)],
                                   ["待人工确认", status.get("needs_human", 0)],
                                   ["排除（只是报错、崩溃或超时）", status.get("excluded", 0)],
                                   ["未复现", status.get("not_reproduced", 0)]])
    lines += ["", "未计入的原因见 [t3_repro.md](t3_repro.md)。", "", "## 来源 × 发现方式", ""]
    rows = [[src, *[v.get(c, 0) for c in cols], sum(v.values())] for src, v in d["source_x_found_by"].items()]
    lines += table(["来源", *cols, "合计"], rows)
    lines += ["", "多来源的 bug 按 sqlancer-bugs > paper > git-log 归到一行。", "", "## 修复年份", ""]
    lines += table(["年份", "bug 数"], [[k, v] for k, v in d["by_year"].items()])
    lines += ["", "## 预期结果的依据", ""]
    lines += table(["依据", "bug 数"], [[k, v] for k, v in d["expected_from"].items()])
    lines += ["", "## 开发集与留出集", ""]
    lines += table(["集合", "bug 数", "最早修复", "最晚修复", "非 sqlancer/bugs", "只改扩展模块"],
                   [[k, v["bugs"], v["from"], v["to"], v["non_sqlancer"], v["extension_only"]]
                    for k, v in d["split"].items()])
    lines += ["", "## 解读时要注意", "",
              f"- {d['extension_only']} 个 bug 的修复只改了 `ext/`（FTS、R-Tree 等扩展模块）。",
              f"- {d['sharing_a_report']} 个 bug 与别的 bug 引用了同一份报告（共 {d['shared_reports']} 份），可能是同一问题的多次修复，"
              "按「一个修复提交算一个 bug」分开计数。"]
    lines += ["", "## SQL 特征（仅开发集，出现最多的 30 个）", "",
              "留出集的特征不列出，避免影响 0.2 的开发。", ""]
    lines += table(["特征", "开发集 bug 数"], top_features)
    lines += ["", f"sqlglot 解析不了、改用正则判断的语句：{parse_failures['statements']} / "
              f"{parse_failures['total']} 条，涉及 {parse_failures['bugs']} 个 bug。"]
    if no_patch:
        lines += ["", "## 没有 src/ext 补丁的 bug", "", "、".join(no_patch)]
    return "\n".join(lines) + "\n"


def render_needs_human(candidates: dict, repro: dict, limit: int) -> str:
    items = [r for r in repro.values() if r["status"] == "needs_human"]
    lines = ["# 待人工确认", "", f"重算命令：`{COMMAND}`。共 {len(items)} 条；按「不超过语料 10%」最多可计入 {limit} 条。",
             "", "这些用例两个版本的输出稳定不同，但脚本无法判定修复版是否符合来源的预期。",
             "确认哪一条的修复版结果正确，就把它的编号写进 `corpus/human_confirmed.txt`（每行一个）。"]
    for r in items:
        c = candidates[r["candidate_id"]]
        i = r["diverging_query"] - 1
        lines += ["", f"## {r['candidate_id']}", "", c["title"], "", f"- 原因：{r['reason']}",
                  f"- 报告：{c['report_url'] or '(无)'}", f"- 来源：{c['source'][0]['url']}"]
        if r.get("source_comments"):
            lines.append("- 来源注释：" + "；".join(f"语句 {k}：{v}" for k, v in r["source_comments"].items()))
        if r.get("expected_tcl") is not None:
            lines.append(f"- 回归测试预期：`{' '.join(r['expected_tcl'].split())[:200]}`")
        lines += ["", "```sql", render_test_sql(r["statements"]).rstrip(), "```", "",
                  f"分歧在第 {i + 1} 条语句。", "", "```text", "出错版：", r["buggy_output"][i] or "(无输出)",
                  "修复版：", r["fixed_output"][i] or "(无输出)", "```"]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--corpus", type=Path, default=REPO_ROOT / "corpus")
    ap.add_argument("--reports", type=Path, default=REPO_ROOT / "reports")
    ap.add_argument("--builds", type=Path, default=REPO_ROOT / "builds")
    ap.add_argument("--repo", type=Path, default=REPO_ROOT / "third_party" / "sqlite")
    a = ap.parse_args(argv)

    candidates = load_jsonl(a.corpus / "candidates.jsonl")
    builds = load_jsonl(a.corpus / "builds.jsonl")
    repro = load_jsonl(a.corpus / "repro.jsonl")
    confirmed = read_confirmed(a.corpus / "human_confirmed.txt")
    chosen = select(candidates, repro, confirmed)

    bugs_dir = a.corpus / "bugs"
    for old in bugs_dir.glob("sqlite-*"):
        shutil.rmtree(old)
    bugs, no_patch = [], []
    dev_features: collections.Counter = collections.Counter()
    failures = {"statements": 0, "total": 0, "bugs": 0}
    for n, cid in enumerate(chosen):
        bug_id = f"sqlite-{n + 1:04d}"
        cand, build, rep = candidates[cid], builds[cid], repro[cid]
        patch, files, functions = patches.extract(a.repo, build["git_buggy"], build["git_fixed"])
        if not files:
            no_patch.append(bug_id)
        tags, failed = features.case_features(rep["statements"])
        failures["statements"] += failed
        failures["total"] += len(rep["statements"])
        failures["bugs"] += bool(failed)
        split = split_of(n, len(chosen))
        if split == "dev":
            dev_features.update(tags)
        meta = bug_yaml(bug_id, split, cand, build, rep, files, functions, tags, cid in confirmed)
        out = bugs_dir / bug_id
        out.mkdir(parents=True)

        def write(name: str, text: str) -> None:
            (out / name).write_text(text, encoding="utf-8", newline="\n")

        write("bug.yaml", yaml.safe_dump(meta, allow_unicode=True, sort_keys=False, width=100))
        write("test.sql", render_test_sql(rep["statements"]))
        write("expected.txt", render_output(rep["statements"], rep["fixed_output"], rep["errors"]["fixed"]))
        write("buggy.txt", render_output(rep["statements"], rep["buggy_output"], rep["errors"]["buggy"]))
        write("fix.patch", patch)
        write("build.log", build_log(build, a.builds))
        bugs.append(meta)

    with open(a.corpus / "index.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["id", "candidate_id", "split", "fix_date", "found_by", "sources", "expected_from",
                    "git_fixed", "git_buggy", "report_url", "title"])
        for b in bugs:
            w.writerow([b["id"], b["candidate_id"], b["split"], b["fix"]["date"][:10], b["found_by"],
                        "+".join(sorted({s["kind"] for s in b["source"]})), b["repro"]["expected_from"],
                        b["fix"]["git_fixed"], b["fix"]["git_buggy"], b["report_url"] or "", b["title"]])
    d = distribution(bugs)
    d["sharing_a_report"], d["shared_reports"] = shared_reports(
        {b["id"]: candidates[b["candidate_id"]].get("report_refs", []) for b in bugs})
    t2 = json.loads((a.reports / "t2_builds.json").read_text(encoding="utf-8"))
    t3 = json.loads((a.reports / "t3_repro.json").read_text(encoding="utf-8"))
    top = [[k, v] for k, v in sorted(dev_features.items(), key=lambda kv: (-kv[1], kv[0]))[:30]]
    (a.reports / "0.1_corpus.md").write_text(render_report(d, t2, t3, failures, top, no_patch),
                                              encoding="utf-8", newline="\n")
    (a.reports / "0.1_corpus.json").write_text(
        json.dumps({**d, "parse_failures": failures, "no_patch": no_patch, "command": COMMAND},
                   indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    (a.reports / "needs_human.md").write_text(render_needs_human(candidates, repro, t3["human_limit"]),
                                              encoding="utf-8", newline="\n")
    print(f"{len(bugs)} bugs -> {bugs_dir}; dev {d['split']['dev']['bugs']}, heldout {d['split']['heldout']['bugs']}; "
          f"non-sqlancer {d['non_sqlancer']}; no patch {len(no_patch)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
