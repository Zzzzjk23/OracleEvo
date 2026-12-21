"""T1 来源 1：从 sqlancer/bugs 的 bugs.json 采集 SQLite 逻辑 bug 候选。"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from tools import fossil_index  # noqa: E402

REPO_URL = "https://github.com/sqlancer/bugs"
_FIX_KEY = re.compile(r"fix\d*|commit")
_REPORT_KEYS = ("bugtracker", "bugreport", "bugreports", "email")
_EXPECT = re.compile(r"--.*\b(expect|actual|unexpected|should|returns?|fetch)", re.I)


def is_eligible(b: dict) -> bool:
    """计划 T1：SQLite；PQS/NoREC/TLP*；status 以 fixed 开头但非 in documentation；有修复链接。"""
    if str(b.get("dbms", "")).lower() != "sqlite":
        return False
    oracle = b.get("oracle", "")
    if not (oracle in ("PQS", "NoREC") or oracle.startswith("TLP")):
        return False
    status = b.get("status", "")
    if not status.startswith("fixed") or status == "fixed (in documentation)":
        return False
    return any(_FIX_KEY.fullmatch(k) for k in b.get("links") or {})


def fix_links(b: dict) -> list[str]:
    """按 fix、fix1、fix2… 的顺序返回修复链接。"""
    links = b.get("links") or {}
    return [links[k] for k in sorted(links) if _FIX_KEY.fullmatch(k)]


def expected_hint(b: dict) -> str | None:
    """来源里写的预期：用例里带 expected/actual 等字样的注释行，加 comment 字段。"""
    lines = [s.strip() for s in b.get("test") or [] if _EXPECT.search(s)]
    if b.get("comment"):
        lines.append(f"comment: {b['comment']}")
    return "\n".join(lines) or None


def collect(bugs: list[dict], index: fossil_index.FossilIndex, source_url: str) -> tuple[list[dict], list[dict]]:
    """返回 (候选, 丢弃项)。修复链接无法解析到 Git 提交的条目进丢弃项。"""
    records, dropped = [], []
    for pos, b in enumerate(bugs):
        if not is_eligible(b):
            continue
        fixes, errors = [], []
        for url in fix_links(b):
            key = fossil_index.fossil_hash_from_url(url)
            try:
                if not key:
                    raise ValueError("not a sqlite.org check-in URL")
                fixes.append(index.resolve(key))
            except (LookupError, ValueError) as ex:
                errors.append(f"{url}: {ex}")
        title = b.get("title", "").strip()
        if errors or not fixes:
            dropped.append({"source": "sqlancer-bugs", "entry": pos, "title": title, "reason": "; ".join(errors)})
            continue
        links = b.get("links") or {}
        reports = [links[k] for k in _REPORT_KEYS if k in links]
        oracle = b["oracle"]
        records.append({
            "title": title,
            "source": [{"kind": "sqlancer-bugs", "url": source_url, "entry": pos}],
            "found_by": "TLP" if oracle.startswith("TLP") else oracle,
            "report_url": reports[0] if reports else None,
            "fix": {"fossil": [e.fossil for e in fixes], "git": [e.git for e in fixes],
                    "dates": [e.date for e in fixes]},
            "test": [{"origin": "sqlancer-bugs", "entry": pos, "statements": b.get("test") or []}],
            "expected_hint": expected_hint(b),
        })
    return records, dropped


def load(sqlancer_dir: Path, index_path: Path) -> tuple[list[dict], list[dict]]:
    sha = subprocess.run(["git", "-C", str(sqlancer_dir), "rev-parse", "HEAD"],
                         capture_output=True, text=True, check=True).stdout.strip()
    bugs = json.loads((sqlancer_dir / "bugs.json").read_text(encoding="utf-8"))
    return collect(bugs, fossil_index.load_index(index_path), f"{REPO_URL}/blob/{sha}/bugs.json")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sqlancer", type=Path, default=REPO_ROOT / "third_party" / "sqlancer-bugs")
    ap.add_argument("--index", type=Path, default=REPO_ROOT / "data" / "fossil_index.tsv")
    a = ap.parse_args(argv)
    records, dropped = load(a.sqlancer, a.index)
    print(f"{len(records)} candidate entries, {len(dropped)} dropped")
    for d in dropped:
        print(f"  dropped #{d['entry']} {d['title']}: {d['reason']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
