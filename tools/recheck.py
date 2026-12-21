"""从语料目录重新验收 bug：重建两个版本，跑 test.sql，对照 expected.txt、buggy.txt 和复现规则。

    python tools/recheck.py --sample 10 --seed 1 --fresh    # 清空构建缓存后重建抽中的 10 个
    python tools/recheck.py --all                           # 用现有缓存核对全部语料
    python tools/recheck.py sqlite-0001 sqlite-0042

全部结论一致时退出码为 0。只在容器里运行。
"""
from __future__ import annotations

import argparse
import os
import random
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from tools import build_corpus, build_sqlite, reproduce, run_sql, testcases  # noqa: E402

FRESH_DIR = REPO_ROOT / "builds" / "_recheck"


def recheck(bug_dir: Path, repro_record: dict, builds_dir: Path, jobs: int = 2) -> list[str]:
    """返回不一致之处；空列表表示验收结论与语料记录一致。"""
    meta = yaml.safe_load((bug_dir / "bug.yaml").read_text(encoding="utf-8"))
    binaries = []
    for side in ("git_buggy", "git_fixed"):
        built = build_sqlite.build(meta["fix"][side], meta["build"]["flags"], out_root=builds_dir, jobs=jobs)
        if built.status not in ("ok", "cached"):
            return [f"{side}: build failed: {built.error}"]
        binaries.append(built.binary)
    statements = run_sql.split_statements((bug_dir / "test.sql").read_text(encoding="utf-8"))
    if len(statements) != len(repro_record["statements"]):
        return [f"test.sql has {len(statements)} statements, record has {len(repro_record['statements'])}"]
    comments = {int(k) - 1: v for k, v in repro_record.get("source_comments", {}).items()}
    diverging = repro_record["diverging_query"] - 1
    expected_tcl = repro_record.get("expected_tcl")
    if expected_tcl is not None:
        targets, nullvalue = repro_record["targets"], repro_record["nullvalue"]
    else:
        targets, nullvalue = sorted(comments) or [diverging], ""
    variant = testcases.Variant(repro_record["test_origin"], repro_record["test_label"], statements,
                                targets, expected_tcl, nullvalue, comments)
    outcome, buggy, fixed = reproduce.run_variant(variant, (binaries[0], binaries[1]))
    problems = []
    human = meta["repro"]["expected_from"] == "human"
    want = "needs_human" if human else "reproduced"
    if outcome.status != want:
        problems.append(f"verdict is {outcome.status} ({outcome.reason}), expected {want}")
    for name, run, errors in (("expected.txt", fixed, "fixed"), ("buggy.txt", buggy, "buggy")):
        got = build_corpus.render_output(
            statements, run.per_statement, {str(i + 1): e for i, e in enumerate(run.errors) if e})
        if got != (bug_dir / name).read_text(encoding="utf-8"):
            problems.append(f"{errors} version output differs from {name}")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ids", nargs="*", help="bug id，如 sqlite-0001")
    ap.add_argument("--sample", type=int, help="随机抽 N 个")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--fresh", action="store_true",
                    help=f"从空的构建缓存开始（{FRESH_DIR.relative_to(REPO_ROOT)}，并关闭 ccache）")
    ap.add_argument("--corpus", type=Path, default=REPO_ROOT / "corpus")
    a = ap.parse_args(argv)
    every = sorted(p.name for p in (a.corpus / "bugs").glob("sqlite-*"))
    if a.all:
        ids = every
    elif a.sample:
        ids = sorted(random.Random(a.seed).sample(every, a.sample))
    else:
        ids = a.ids
    if not ids:
        ap.error("give bug ids, --sample N or --all")
    builds_dir = REPO_ROOT / "builds"
    if a.fresh:
        builds_dir = FRESH_DIR
        shutil.rmtree(builds_dir, ignore_errors=True)
        os.environ["CCACHE_DISABLE"] = "1"
    repro = build_corpus.load_jsonl(a.corpus / "repro.jsonl")

    def one(bug_id: str) -> list[str]:
        bug_dir = a.corpus / "bugs" / bug_id
        cid = yaml.safe_load((bug_dir / "bug.yaml").read_text(encoding="utf-8"))["candidate_id"]
        return recheck(bug_dir, repro[cid], builds_dir)

    with ThreadPoolExecutor(max_workers=5 if a.fresh else 12) as pool:
        results = dict(zip(ids, pool.map(one, ids)))
    bad = {k: v for k, v in results.items() if v}
    for k in ids:
        if len(ids) <= 20 or k in bad:
            print(f"{k}: {'OK' if k not in bad else '; '.join(bad[k])}")
    print(f"{len(ids) - len(bad)}/{len(ids)} match the recorded verdict")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
