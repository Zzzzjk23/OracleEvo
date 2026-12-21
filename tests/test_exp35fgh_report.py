"""Report helpers, and the rule that a sentence stops when its table changes."""
from __future__ import annotations

import shutil

import pandas as pd
import pytest

from phase3.exp35fgh import common as c
from phase3.exp35fgh import report as r

HAVE = (c.RESULTS / "decision.json").exists()


def test_numbers():
    assert r.s(-1.716) == "−1.72" and r.s(0.273) == "+0.27" and r.s(-0.001) == "0.00" and r.s(None) == "NA"
    assert r.pc(0.2222, 0) == "22%" and r.n(1234567) == "1,234,567" and r.n(float("nan")) == "NA"
    assert r.span(-5.118, -0.147) == "−5.12 到 −0.15" and r.span(float("nan"), 1) == "不给区间"


def test_table_alignment():
    got = r.table(["a", "b", "c"], [[1, 2, 3]], left=2).splitlines()
    assert got == ["| a | b | c |", "|---|---|---:|", "| 1 | 2 | 3 |"]


def test_need_stops():
    r.need(True, "fine")
    with pytest.raises(ValueError, match="no longer holds"):
        r.need(False, "x")


@pytest.mark.skipif(not HAVE, reason="needs the published tables")
def test_reports_come_from_tables_only(tmp_path):
    made = r.build(c.RESULTS)
    assert sorted(made) == sorted(r.FILES.values())
    for name, text in made.items():
        assert "一句话回答" in text.split("\n\n")[1] and "python -B -m phase3.exp35fgh analyze" in text
        assert "nan" not in text.lower().replace("finance", "") and "None" not in text
    for p in c.RESULTS.glob("*.*"):
        shutil.copy(p, tmp_path / p.name)
    x = pd.read_csv(tmp_path / "h_paired.csv")                     # a changed sign must stop the report, not slip into the text
    row = (x.left == "Hist") & (x.right == "Copy5") & (x.metric == "S") & (x.variant == "all") & (x.scope == "G122")
    x.loc[row, ["difference", "ci_low", "ci_high", "loo_max"]] = [1.0, 0.5, 2.0, 1.5]
    x.to_csv(tmp_path / "h_paired.csv", index=False)
    with pytest.raises(ValueError, match="no longer holds"):
        r.build(tmp_path)
