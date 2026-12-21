"""Fold-level oracle choices exported from a tiny parquet. Needs duckdb."""
from __future__ import annotations

import csv
from pathlib import Path

import pytest

duckdb = pytest.importorskip("duckdb")

from phase3 import exp32_choices


def _parquet(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute(
        """
        create table t (
            cohort varchar, split varchar, comparison varchar, setup varchar, fold integer,
            global_oracle varchar, cond_oracle varchar,
            y_global double, y_cond double, y_uniform double, y_upper double, weight double
        )
        """
    )
    con.executemany(
        "insert into t values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("H", "function", "intersection", "false", 0, "baseline/TLP", "baseline/TLP", 1, 1, 0, 1, 1),
            ("H", "function", "intersection", "false", 0, "baseline/TLP", "baseline/NoREC", 0, 0, 0, 1, 1),
            ("H", "function", "intersection", "false", 1, "baseline/EET", "baseline/EET", 1, 1, 1, 1, 2),
            ("H", "function", "availability", "false", 0, "baseline/TLP", "baseline/TLP", 1, 0, 0, 1, 1),
            ("H", "function", "availability", "false", 0, "baseline/CountWrap", "", 0, 0, 0, 0, 1),
            ("R", "db", "intersection", "true", 2, "", "baseline/TLP", 0, 1, 0, 0, 0),
        ],
    )
    dest = path.resolve().as_posix().replace("'", "''")
    con.execute(f"copy t to '{dest}' (format parquet)")
    con.close()


def test_help_exits_zero(capsys):
    with pytest.raises(SystemExit) as caught:
        exp32_choices.main(["--help"])
    assert caught.value.code == 0
    assert "oracle" in capsys.readouterr().out.lower() or "折" in capsys.readouterr().out


def test_build_choices_weights_each_fold(tmp_path):
    source = tmp_path / "32_policy_oof.parquet"
    _parquet(source)
    rows = exp32_choices.build_choices(source)
    by = {(row["cohort"], row["split"], row["comparison"], row["setup"], row["fold"]): row for row in rows}
    main = by[("H", "function", "intersection", "false", 0)]
    assert main["global_oracle"] == "baseline/TLP"
    assert main["n_cond_oracles"] == 2
    assert float(main["global_per_1000"]) == pytest.approx(500)
    assert float(main["conditional_per_1000"]) == pytest.approx(500)
    assert float(main["uniform_per_1000"]) == pytest.approx(0)
    assert float(main["upper_per_1000"]) == pytest.approx(1000)
    other = by[("H", "function", "intersection", "false", 1)]
    assert other["global_oracle"] == "baseline/EET"
    assert other["n_cond_oracles"] == 1
    assert float(other["global_per_1000"]) == pytest.approx(1000)
    mixed = by[("H", "function", "availability", "false", 0)]
    assert mixed["global_oracle"] == "baseline/CountWrap | baseline/TLP"
    assert mixed["n_cond_oracles"] == 1
    empty = by[("R", "db", "intersection", "true", 2)]
    assert empty["global_oracle"] == ""
    assert empty["global_per_1000"] == ""
    assert empty["n_cond_oracles"] == 1


def test_main_writes_the_tagged_csv(tmp_path):
    results = tmp_path / "results"
    _parquet(results / "32_policy_oof_stable.parquet")
    code = exp32_choices.main(["--results", str(results), "--tag", "stable"])
    assert code == 0
    dest = results / "32_choices_stable.csv"
    with dest.open(encoding="utf-8", newline="") as handle:
        written = list(csv.DictReader(handle))
    assert written
    assert set(written[0]) == set(exp32_choices.COLUMNS)
    missing = exp32_choices.main(["--results", str(tmp_path / "absent"), "--tag", "stable"])
    assert missing == 1
