"""T1 来源 3：论文公开的 bug 列表。

输入是 corpus/paper_entries.jsonl（每行一条，从论文仓库/正文摘录，带原文缓存路径）。
本脚本核对每个链接确实出现在缓存原文里，再把修复引用解析为 Git 提交；
来源只给了报告链接时，用「提交信息引用了同一报告」来匹配修复提交。
核对或解析失败的条目进丢弃项，不猜。缓存目录不进 Git：缓存缺失时条目照常处理，
但计为未核对。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from tools import collect_gitlog, fossil_index  # noqa: E402

ENTRIES = REPO_ROOT / "corpus" / "paper_entries.jsonl"
# 这些论文只给出提交链接、没说是修复提交：须由别的来源确认同一提交才收。
NEEDS_CORROBORATION = {"SQLaser"}
# 计划规定的 found_by 取值（user 在论文来源里用不到）。
_ORACLES = ("PQS", "NoREC", "TLP", "EET", "CODDTest")
_GITHUB = re.compile(r"github\.com/sqlite/sqlite/commit/([0-9a-f]{7,40})", re.I)
_FOSSIL = re.compile(r"(?:^|sqlite\.org/src/(?:info|ci|commit|vinfo)/)([0-9a-fA-F]{7,64})$")
_REPORT_ID = re.compile(r"(?:forumpost/|forum/info/|tktview\?name=|tktview/|/info/)([0-9a-f]{6,64})", re.I)


def read_entries(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def missing_from_cache(entry: dict, root: Path) -> list[str] | None:
    """返回缓存原文里找不到的链接；缓存文件不存在时返回 None。"""
    cache = root / entry["cache_file"]
    if not cache.is_file():
        return None
    text = cache.read_text(encoding="utf-8", errors="replace")
    links = list(entry.get("report_urls") or []) + list(entry.get("fix_refs") or [])
    return [x for x in links if x not in text]


def found_by(entry: dict) -> str:
    """论文表格标了具体 oracle 时用它，否则用发现工具名；不在计划取值内的记 unknown。"""
    label = entry.get("oracle") or entry.get("found_by")
    return label if label in _ORACLES else "unknown"


def resolve_fix(ref: str, index: fossil_index.FossilIndex, by_git: dict[str, fossil_index.Entry]):
    m = _GITHUB.search(ref)
    if m:
        hits = [e for g, e in by_git.items() if g.startswith(m.group(1).lower())]
        if len(hits) != 1:
            raise LookupError(f"git commit {m.group(1)} matched {len(hits)} entries")
        return hits[0]
    m = _FOSSIL.search(ref.strip())
    if not m:
        raise ValueError(f"unrecognised fix reference {ref!r}")
    prefix = m.group(1).lower()
    # 部分论文只给 7 位哈希，比 FossilIndex.resolve 的下限短，这里要求唯一匹配。
    hits = [e for e in index.entries if e.fossil.startswith(prefix)]
    if len(hits) != 1:
        raise LookupError(f"fossil prefix {prefix} matched {len(hits)} entries")
    return hits[0]


def report_ids(urls: list[str]) -> set[str]:
    return {m.group(1).lower()[:10] for u in urls for m in _REPORT_ID.finditer(u)}


def commits_citing(ids: set[str], commit_refs: dict[str, set[str]]) -> list[str]:
    """提交信息引用了任一给定报告的提交。ids 与 commit_refs 的元素都是哈希前缀（≥6 位）。"""
    return [sha for sha, refs in commit_refs.items()
            if any(a.startswith(b) or b.startswith(a) for a in ids for b in refs)]


def fix_commit_test_locations(shas: list[str], repo: Path) -> list[dict]:
    """修复提交里改动的测试文件（相对第一父提交），作为用例位置。"""
    out = []
    for sha in shas:
        files = collect_gitlog._git(repo, "diff", "--name-only", f"{sha}^1", sha).split()
        out += [{"origin": "fix-commit", "location": f"{collect_gitlog.COMMIT_URL}{sha} {f}"}
                for f in files if f.startswith("test/")]
    return out


def collect(entries: list[dict], index: fossil_index.FossilIndex, repo: Path,
            root: Path = REPO_ROOT) -> tuple[list[dict], list[dict]]:
    by_git = {e.git: e for e in index.entries}
    commits = {sha: (date, msg, files) for sha, date, msg, _, files in collect_gitlog.iter_commits(repo)} \
        if entries else {}
    commit_refs = {sha: {r["ref"][:10] for r in collect_gitlog.report_refs(msg)
                         if re.fullmatch(r"[0-9a-f]{6,64}", r["ref"])}
                   for sha, (_, msg, _) in commits.items()}
    records, dropped = [], []
    for n, e in enumerate(entries):
        def drop(reason: str) -> None:
            dropped.append({"source": f"paper:{e['paper']}", "entry": n, "title": e.get("title"),
                            "report_urls": e.get("report_urls"), "reason": reason})

        bug_type = (e.get("bug_type") or "").lower()
        if bug_type and not re.search(r"logic|wrong|incorrect|correctness", bug_type):
            drop(f"bug type is {e['bug_type']!r}")
            continue
        missing = missing_from_cache(e, root)
        if missing:
            drop(f"links not found in cached source: {missing}")
            continue

        matched_by = "source"
        fixes, errors = [], []
        for ref in e.get("fix_refs") or []:
            try:
                fixes.append(resolve_fix(ref, index, by_git))
            except (LookupError, ValueError) as ex:
                errors.append(str(ex))
        if not e.get("fix_refs"):
            matched_by = "commit message cites report"
            for sha in commits_citing(report_ids(e.get("report_urls") or []), commit_refs):
                if sha in by_git and collect_gitlog.touches_engine(commits[sha][2]):
                    fixes.append(by_git[sha])
        if errors:
            drop("; ".join(errors))
            continue
        if not fixes:
            drop("no fix commit: source gives none and no commit message cites the report")
            continue
        fixes.sort(key=lambda x: x.date)

        reports = e.get("report_urls") or []
        # 用例与条目的对应关系只是推断出来的，不用。
        if e.get("test") and not str(e.get("test_basis") or "").startswith("inferred"):
            tests = [{"origin": f"paper:{e['paper']}", "entry": n, "statements": e["test"]}]
        else:
            tests = [t for f in fixes if f.git in commits
                     for t in collect_gitlog.regression_cases(repo, f.git, commits[f.git][2])]
        if not tests:
            tests = fix_commit_test_locations([f.git for f in fixes], repo)
        if not tests and reports:
            tests = [{"origin": "report", "location": reports[0]}]
        # 仍然没有用例的记录照样交出去：合并后可能由别的来源提供，最后统一验收。
        title = e.get("title") or collect_gitlog.title_of(commits[fixes[0].git][1] if fixes[0].git in commits else "")
        records.append({
            "title": title,
            "source": [{"kind": "paper", "paper": e["paper"], "url": e["source_url"], "entry": n}],
            "found_by": found_by(e),
            "report_url": reports[0] if reports else None,
            "fix": {"fossil": [f.fossil for f in fixes], "git": [f.git for f in fixes],
                    "dates": [f.date for f in fixes], "matched_by": matched_by},
            "test": tests,
            "expected_hint": e.get("expected_hint") if tests and tests[0]["origin"].startswith("paper:") else None,
            "cache_verified": missing is not None,
            "needs_corroboration": e["paper"] in NEEDS_CORROBORATION,
        })
    return records, dropped


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--entries", type=Path, default=ENTRIES)
    ap.add_argument("--repo", type=Path, default=REPO_ROOT / "third_party" / "sqlite")
    ap.add_argument("--index", type=Path, default=REPO_ROOT / "data" / "fossil_index.tsv")
    a = ap.parse_args(argv)
    records, dropped = collect(read_entries(a.entries), fossil_index.load_index(a.index), a.repo)
    print(f"{len(records)} candidate entries, {len(dropped)} dropped")
    for d in dropped:
        print(f"  dropped #{d['entry']} {d['source']} {d['title']}: {d['reason']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
