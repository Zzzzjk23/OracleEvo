"""R2 能否算对任务卡里的每道考题（和修复版 SQLite 的结果比）。用来决定 R2 还要补什么。

    python phase2/r2_on_cards.py
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from refsem.common import canon_rows, parse_cli_rows  # noqa: E402
from refsem.engine import Database  # noqa: E402
from refsem.run_coverage import binary_for  # noqa: E402
from tools.run_sql import run_sql  # noqa: E402


def check(binary: str, setup: list[str], query: str) -> tuple[str, str]:
    """返回 (covered | wrong | unsupported, 说明)。"""
    r = run_sql(binary, [*setup, query])
    expected = parse_cli_rows(r.per_statement[-1])
    if r.errors[-1] or expected is None:
        return "unsupported", "修复版结果无法解析"
    try:
        db = Database()
        for i, s in enumerate(setup):
            try:
                db.execute(s)
            except Exception:
                if not r.errors[i]:  # 修复版本来就报错的语句不算
                    raise
        got = db.execute(query)
    except Exception as e:  # noqa: BLE001
        return "unsupported", f"{type(e).__name__}: {str(e)[:120]}"
    same = canon_rows(query, got) == canon_rows(query, expected)
    return ("covered", "") if same else ("wrong", query)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.parse_args(argv)
    total = covered = 0
    for path in sorted((REPO_ROOT / "phase2" / "cards").glob("*.yaml")):
        card = yaml.safe_load(path.read_text(encoding="utf-8"))
        binary = binary_for(card["build"]["git_fixed"], card["build"]["flags"])
        for k, item in enumerate(card["visible"] + card["heldout"]):
            status, note = check(binary, item["setup"], item["query"])
            total += 1
            covered += status == "covered"
            if status != "covered":
                print(f"{card['id']} 考题 {k}: {status} {note}")
    print(f"R2 算对 {covered}/{total} 道考题")
    return 0


if __name__ == "__main__":
    sys.exit(main())
