"""T1 来源 2：从 SQLite 提交历史采集修复结果错误的提交。

入选条件（全部由本脚本判定）：
1. master 上 --since 之后的非合并提交；
2. 提交信息里引用了论坛帖、bug 报告或工单，或明确写了「结果错误」一类措辞；
3. 改动了引擎源码（src/ 或 ext/ 下影响查询结果的部分）；
4. 在 test/*.test 里新增或修改了含查询的 do_execsql_test（既有 SQL 又有预期结果）；
5. 提交信息里没有崩溃、断言、内存错误、数据库损坏、性能等非逻辑 bug 的措辞。
"""
from __future__ import annotations

import argparse
import collections
import re
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from tools import tcltest  # noqa: E402

COMMIT_URL = "https://github.com/sqlite/sqlite/commit/"
SINCE = "2019-01-01"

_FORUM_LINK = re.compile(r"\[\s*forum(?:/forumpost/|:\s*(?:/forumpost/|/info/)?)\s*([^\]|\s]+)", re.I)
_BUGS_LINK = re.compile(r"\[\s*bugs?:\s*(?:/forumpost/|/info/)?\s*([^\]|\s]+)", re.I)
_FORUM_URL = re.compile(r"https?://(?:www\.)?sqlite\.org/forum/(?:forumpost|info)/([0-9a-f]{6,64})", re.I)
_TICKET = re.compile(r"\btickets?\b[\s:#]*\[([0-9a-f]{6,64})", re.I)
_TICKET_WORD = re.compile(r"\bticket\b", re.I)
_FORUM_WORD = re.compile(r"\bforum\s+(post|thread)\b", re.I)

_WRONG = re.compile(
    r"\b(incorrect|wrong|invalid|inaccurate)\s+(query\s+)?(result|answer|output|row|value|column)s?\b"
    r"|\b(result|answer|output)s?\s+(is|are|was|were|being|to be)\s+(incorrect|wrong)\b"
    r"|\b(return|returns|returned|returning|give|gives|giving|yield|yields|produce|produces|compute|computes)\s+"
    r"(an?\s+|the\s+)?(incorrect|wrong)\b"
    r"|\b(missing|extra|duplicate|spurious)\s+(output\s+|result\s+)?rows?\b",
    re.I)

# 非逻辑 bug 的措辞。命中任一即排除，原因记入漏斗统计。
_EXCLUDE = {
    "crash/memory": re.compile(
        r"\b(segfault|seg-fault|segmentation|crash\w*|assert(ion)?s?\b(?!\s*that the result)|"
        r"null[- ]pointer|null\s+deref\w*|deref\w*|use[- ]after[- ]free|memory\s+leak|leak\w*|"
        r"buffer\s+(over|under)\w*|over-?read|out[- ]of[- ]bounds|array\s+bounds|uninitiali[sz]ed|"
        r"stack\s+overflow|OOM|out[- ]of[- ]memory|double[- ]free|undefined[- ]behaviou?r|"
        r"ubsan|asan|valgrind|msan)", re.I),
    "corrupt-database": re.compile(
        r"\b(corrupt(ed)?\s+(database|schema|db\b|file|record|b-?tree|index|page|shadow)|"
        r"(database|schema)\s+(file\s+)?(is\s+)?corrupt|SQLITE_CORRUPT)", re.I),
    "hang/performance": re.compile(
        r"\b(infinite\s+loop|hangs?\b|performance|faster|speed\s*up|slow(er|ness)?)\b", re.I),
}

# 这些路径下的改动不影响 `make sqlite3` 得到的 CLI 的查询结果。
_NOT_ENGINE = re.compile(r"^(src/(shell\.c\.in|test[^/]*\.[ch]|tclsqlite\.c)|ext/(wasm|jni)/)")


def report_refs(message: str) -> list[dict]:
    """提取提交信息引用的报告。url 只在能确定公开链接格式时填写，其余只保留原始引用。"""
    refs: dict[tuple[str, str], dict] = {}

    def add(kind: str, ref: str) -> None:
        ref = ref.rstrip(".,;)")
        url = None
        if re.fullmatch(r"[0-9a-fA-F]{6,64}", ref):
            ref = ref.lower()
            if kind == "forum":
                url = f"https://sqlite.org/forum/forumpost/{ref}"
            elif kind == "ticket":
                url = f"https://www.sqlite.org/src/tktview?name={ref}"
        refs.setdefault((kind, ref[:10]), {"kind": kind, "ref": ref, "url": url})

    for m in _FORUM_LINK.finditer(message):
        add("forum", m.group(1))
    for m in _FORUM_URL.finditer(message):
        add("forum", m.group(1))
    for m in _BUGS_LINK.finditer(message):
        add("bugs", m.group(1))
    for m in _TICKET.finditer(message):
        add("ticket", m.group(1))
    return list(refs.values())


def message_signal(message: str) -> str | None:
    """'explicit'：明确写了结果错误；'report-link'：只是引用了报告；None：两者都没有。"""
    if _WRONG.search(message):
        return "explicit"
    if report_refs(message) or _TICKET_WORD.search(message) or _FORUM_WORD.search(message):
        return "report-link"
    return None


def exclusion_reason(message: str) -> str | None:
    for reason, pat in _EXCLUDE.items():
        if pat.search(message):
            return reason
    return None


def touches_engine(files: list[str]) -> bool:
    return any(f.startswith(("src/", "ext/")) and not _NOT_ENGINE.match(f)
               and not re.search(r"/test/|\.(test|tcl|md|txt|html)$", f) for f in files)


def strip_trailer(body: str) -> str:
    return re.split(r"^FossilOrigin-Name:", body, flags=re.M)[0].strip()


def title_of(message: str, limit: int = 200) -> str:
    """提交信息第一段压成一行。"""
    first = " ".join(message.split("\n\n")[0].split())
    return first if len(first) <= limit else first[: limit - 1] + "…"


def _git(repo: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True)
    if r.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.decode(errors='replace')}")
    return r.stdout.decode("utf-8", errors="replace")


def iter_commits(repo: Path, since: str = SINCE, rev: str = "master"):
    """逐个产出 (sha, date, message, fossil, files)。"""
    out = _git(repo, "log", rev, "--no-merges", f"--since={since}", "--name-only",
               "--format=%x1e%H%x00%cI%x00%B%x00")
    for rec in out.split("\x1e"):
        if not rec.strip():
            continue
        sha, date, body, files = rec.split("\x00", 3)
        m = re.search(r"^FossilOrigin-Name:\s*([0-9a-f]{40,64})", body, re.M)
        yield sha, date, strip_trailer(body), m.group(1) if m else None, files.split()


def regression_cases(repo: Path, sha: str, files: list[str]) -> list[dict]:
    """该提交在 test/*.test 里新增或修改的、含查询的 do_execsql_test。"""
    found = []
    for f in files:
        if not re.fullmatch(r"(test|ext/[^ ]+/test)/[^/]+\.test|ext/[^ ]+\.test", f):
            continue
        try:
            after = _git(repo, "show", f"{sha}:{f}")
        except RuntimeError:
            continue  # 文件在该提交中被删除
        try:
            before = _git(repo, "show", f"{sha}^1:{f}")
        except RuntimeError:
            before = ""  # 新文件
        cases = tcltest.new_cases(before, after)
        if any(tcltest.is_query(c.sql) for c in cases):
            found.append({"origin": "regression-test", "commit": sha, "file": f,
                          "cases": [asdict(c) for c in cases]})
    return found


def make_record(sha: str, date: str, message: str, fossil: str, tests: list[dict]) -> dict:
    refs = report_refs(message)
    url = next((r["url"] for r in refs if r["url"]), None)
    hints = [f"{t['file']} {c['name']}: {c['expected']}"
             for t in tests for c in t.get("cases", []) if tcltest.is_query(c["sql"])]
    return {
        "title": title_of(message),
        "source": [{"kind": "git-log", "url": COMMIT_URL + sha}],
        "found_by": "unknown",
        "report_url": url,
        "report_refs": refs,
        "fix": {"fossil": [fossil], "git": [sha], "dates": [date]},
        "test": tests,
        "expected_hint": "\n".join(hints) or None,
    }


def collect(repo: Path, since: str = SINCE) -> tuple[list[dict], dict]:
    """返回 (候选, 漏斗统计)。"""
    funnel: collections.Counter = collections.Counter()
    records = []
    for sha, date, message, fossil, files in iter_commits(repo, since):
        funnel["commits"] += 1
        signal = message_signal(message)
        if not signal:
            continue
        funnel["with_signal"] += 1
        if not touches_engine(files):
            continue
        funnel["touches_engine"] += 1
        reason = exclusion_reason(message)
        if reason:
            funnel[f"excluded: {reason}"] += 1
            continue
        tests = regression_cases(repo, sha, files)
        if not tests:
            funnel["excluded: no new execsql query test"] += 1
            continue
        if not fossil:
            funnel["excluded: no fossil hash"] += 1
            continue
        rec = make_record(sha, date, message, fossil, tests)
        rec["signal"] = signal
        records.append(rec)
        funnel["candidates"] += 1
        funnel[f"candidates ({signal})"] += 1
    return records, dict(funnel)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", type=Path, default=REPO_ROOT / "third_party" / "sqlite")
    ap.add_argument("--since", default=SINCE)
    a = ap.parse_args(argv)
    _, funnel = collect(a.repo, a.since)
    for k, v in funnel.items():
        print(f"{v:6d}  {k}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
