"""Export the oracle chosen in each fold of experiment 3.2.

Reads ``32_policy_oof.parquet`` with duckdb and writes one row per
cohort, split, comparison, setup and fold. Does not refit a model and
does not change any other result file.

    python phase3/exp32_choices.py
    python phase3/exp32_choices.py --tag stable
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from phase3 import common

COLUMNS = (
    "cohort",
    "split",
    "comparison",
    "setup",
    "fold",
    "global_oracle",
    "n_cond_oracles",
    "global_per_1000",
    "conditional_per_1000",
    "uniform_per_1000",
    "upper_per_1000",
)


def tagged(stem: str, tag: str | None) -> str:
    if not tag:
        return stem
    path = Path(stem)
    return f"{path.stem}_{tag}{path.suffix}"


def sql_path(path: Path) -> str:
    return Path(path).resolve().as_posix().replace("'", "''")


def _number(value):
    if value is None:
        return ""
    number = float(value)
    return f"{number:.10g}"


def build_choices(parquet: Path) -> list[dict]:
    """Aggregate one parquet. The global oracle is every distinct non-empty choice, sorted."""
    import duckdb

    source = sql_path(parquet)
    query = f"""
        with base as (
            select cohort, split, comparison, setup, fold,
                   nullif(global_oracle, '') as global_oracle,
                   nullif(cond_oracle, '') as cond_oracle,
                   y_global, y_cond, y_uniform, y_upper, weight
            from read_parquet('{source}')
        ),
        agg as (
            select cohort, split, comparison, setup, fold,
                   count(distinct cond_oracle) as n_cond_oracles,
                   1000.0 * sum(weight * y_global) / nullif(sum(weight), 0) as global_per_1000,
                   1000.0 * sum(weight * y_cond) / nullif(sum(weight), 0) as conditional_per_1000,
                   1000.0 * sum(weight * y_uniform) / nullif(sum(weight), 0) as uniform_per_1000,
                   1000.0 * sum(weight * y_upper) / nullif(sum(weight), 0) as upper_per_1000
            from base
            group by cohort, split, comparison, setup, fold
        ),
        globals as (
            select cohort, split, comparison, setup, fold,
                   string_agg(global_oracle, ' | ' order by global_oracle) as global_oracle
            from (
                select distinct cohort, split, comparison, setup, fold, global_oracle
                from base
                where global_oracle is not null
            )
            group by cohort, split, comparison, setup, fold
        )
        select agg.cohort, agg.split, agg.comparison, agg.setup, agg.fold,
               coalesce(globals.global_oracle, '') as global_oracle,
               agg.n_cond_oracles,
               agg.global_per_1000, agg.conditional_per_1000,
               agg.uniform_per_1000, agg.upper_per_1000
        from agg
        left join globals using (cohort, split, comparison, setup, fold)
        order by agg.cohort, agg.split, agg.comparison, agg.setup, agg.fold
    """
    with duckdb.connect() as con:
        table = con.execute(query).fetchall()
    rows = []
    for item in table:
        record = dict(zip(COLUMNS, item))
        record["fold"] = int(record["fold"])
        record["n_cond_oracles"] = int(record["n_cond_oracles"])
        for key in ("global_per_1000", "conditional_per_1000", "uniform_per_1000", "upper_per_1000"):
            record[key] = _number(record[key])
        rows.append(record)
    return rows


def write_choices(rows: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(COLUMNS))
        writer.writeheader()
        writer.writerows(rows)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="从 32_policy_oof.parquet 导出每个 cohort×split×comparison×setup×fold 的选中 oracle 和加权每千次命中。不重新拟合。"
    )
    parser.add_argument("--results", type=Path, default=common.RESULTS, help="结果目录，默认 phase3/results/v1")
    parser.add_argument("--tag", default=None, help="读 32_policy_oof_<tag>.parquet，写 32_choices_<tag>.csv")
    parser.add_argument("--out", type=Path, default=None, help="输出 CSV。默认写到结果目录的 32_choices.csv")
    args = parser.parse_args(argv)
    source = args.results / tagged("32_policy_oof.parquet", args.tag)
    dest = args.out or (args.results / tagged("32_choices.csv", args.tag))
    if not source.is_file():
        print(f"缺少输入：{source}", file=sys.stderr)
        return 1
    rows = build_choices(source)
    write_choices(rows, dest)
    print(f"rows={len(rows)} out={dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
