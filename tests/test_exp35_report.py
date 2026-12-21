"""Report files quote analyze outputs and do not invent a second set of numbers."""
from __future__ import annotations

from tests.test_exp35_analyze import build_synth
from phase3.exp35 import analyze, common, report


def test_report_writes_four_files_and_quotes_results(tmp_path):
    results = tmp_path / "R"
    reports = tmp_path / "rep"
    build_synth(results)
    assert analyze.main(["--results-dir", str(results), "--build-dir", str(tmp_path / "build")]) == 0
    first = (results / "comparisons.csv").read_bytes()
    assert analyze.main(["--results-dir", str(results), "--build-dir", str(tmp_path / "build")]) == 0
    assert (results / "comparisons.csv").read_bytes() == first
    assert report.main([
        "--results-dir", str(results),
        "--reports-dir", str(reports),
        "--build-dir", str(tmp_path / "build"),
    ]) == 0
    names = [
        "3.5A_failure_memory.md", "3.5B_pairing.md", "3.5C_trace.md", "3.5_summary.md",
    ]
    texts = {name: (reports / name).read_text(encoding="utf-8") for name in names}
    comp = report._load(results)["comparisons"]
    prod = report._load(results)["production"]
    summary = texts["3.5_summary.md"]
    for cohort, contrast, filename in (
        ("G122", "M2-M1", "3.5A_failure_memory.md"),
        ("G122", "M3-M2", "3.5B_pairing.md"),
        ("G122", "M5-M4", "3.5C_trace.md"),
        ("G122", "M3-M2", "3.5_summary.md"),
    ):
        row = comp[(comp.cohort == cohort) & (comp.variant == "main") & (comp.eligibility == "main")
                   & (comp.contrast == contrast) & (comp.metric == "any_strict")].iloc[0]
        text = texts[filename]
        assert f"{float(row.delta_pp):.2f}" in text
        assert str(int(row.n10)) in text
        assert str(int(row.n01)) in text
        assert "第一屏" in text
        assert "sha256" in text
        assert "python -m phase3.exp35 analyze" in text
        assert common.sha256_file(results / "comparisons.csv") in text
    rate = prod[(prod.stat == "applicable_rate") & (prod.arm == "M3") & (prod.key == "main")
                & (prod.cohort == "G122") & (prod.variant == "main")].iloc[0]
    assert f"{100 * float(rate.value):.2f}" in summary
    assert str(int(round(float(rate.numerator)))) in summary
    assert "证据不足" in summary or "insufficient" in summary
    assert "修复簇" in summary
    assert "logical_sides" in summary
