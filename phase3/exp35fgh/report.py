"""report: the four Chinese reports, written from the public tables only. Every sentence with a direction has a `need` guard."""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from . import common as c

FILES = {"f": "3.5F_oracle_rescue.md", "g": "3.5G_reach_intervention.md", "h": "3.5H_memory_attribution.md", "summary": "3.5FGH_summary.md"}


class Book:
    """The public tables of one results folder, read once."""

    def __init__(self, folder: Path):
        self.folder, self.seen = Path(folder), {}

    def csv(self, name: str) -> pd.DataFrame:
        if name not in self.seen:
            self.seen[name] = pd.read_csv(self.folder / f"{name}.csv")
        return self.seen[name].copy()

    def js(self, name: str):
        """Files that do not depend on the analysis run live in the results folder only."""
        path = self.folder / f"{name}.json"
        return c.read_json(path if path.exists() else c.RESULTS / f"{name}.json")

    def row(self, name: str, **keys):
        x = self.csv(name)
        for k, v in keys.items():
            x = x[x[k] == v]
        if len(x) != 1:
            raise ValueError(f"{name} {keys}: {len(x)} rows")
        return x.iloc[0]


def need(ok, what: str) -> None:
    """A sentence that no longer matches the tables stops the report."""
    if not ok:
        raise ValueError(f"the report text no longer holds: {what}")


def n(x, digits: int = 0) -> str:
    return "NA" if x is None or pd.isna(x) else f"{x:,.{digits}f}"


def pc(x, digits: int = 1) -> str:
    """A fraction as percent."""
    return "NA" if x is None or pd.isna(x) else f"{100 * x:.{digits}f}%"


def s(x, digits: int = 2) -> str:
    """Signed number. A rounded zero carries no sign."""
    if x is None or pd.isna(x):
        return "NA"
    return f"{0:.{digits}f}" if round(abs(x), digits) == 0 else f"{x:+.{digits}f}".replace("-", "−")


def span(a, b, digits: int = 2) -> str:
    return "不给区间" if pd.isna(a) or pd.isna(b) else f"{s(a, digits)} 到 {s(b, digits)}"


def table(head: list, rows: list, left: int = 1) -> str:
    """Markdown table, first `left` columns left-aligned, the rest right-aligned."""
    line = lambda cells: "| " + " | ".join(str(x) for x in cells) + " |"  # noqa: E731
    return "\n".join([line(head), "|" + "|".join("---" if i < left else "---:" for i in range(len(head))) + "|", *(line(r) for r in rows)])


def short(target: str) -> str:
    return f"`{target}`"


def names(targets, limit: int = 12) -> str:
    x = sorted(targets)
    return "、".join(short(t) for t in x[:limit]) + (f" 等 {len(x)} 个" if len(x) > limit else "") if x else "无"


def commands(*lines: str) -> str:
    return "```bash\n" + "\n".join(lines) + "\n```"


ENTRY = "python -B -m phase3.exp35fgh"


def build(folder: Path) -> dict:
    """file name -> text"""
    from . import report_f, report_g, report_h
    book = Book(folder)
    return {FILES["f"]: report_f.text(book), FILES["g"]: report_g.text(book), FILES["h"]: report_h.text(book), FILES["summary"]: report_h.summary(book)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog=ENTRY + " report", description=__doc__)
    ap.add_argument("--tables", default=str(c.RESULTS), help="folder with the public tables")
    ap.add_argument("--out", default=str(c.REPORTS))
    a = ap.parse_args(argv)
    for name, text in build(Path(a.tables)).items():
        path = Path(a.out) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        print(path, len(text))
    return 0
