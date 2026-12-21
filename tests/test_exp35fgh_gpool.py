"""3.5G generator and setup snapshot. Needs sqlglot, the reference build is used only where it exists."""
import ast
from pathlib import Path

import pytest

pytest.importorskip("sqlglot")

from phase3.exp35fgh import common as c, g, g_pool as gp  # noqa: E402


def all_databases():
    return [d for env in ("ordinary", "virtual") for d in gp.databases(env)]


def test_eight_databases_in_two_full_blocks():
    for env in ("ordinary", "virtual"):
        x = gp.databases(env)
        assert len(x) == 8 and {(d.block, d.scene) for d in x} == {(b, s) for b in (0, 1) for s in c.FROZEN["g"]["scenes"]}
        assert len({tuple(s.split("INSERT")[-1] for s in d.setup) for d in x}) == 8      # data differ, not only names


def test_same_seed_same_query():
    for d in all_databases()[::5]:
        for f in range(4):
            assert [gp.make(d, f, a) for a in range(20)] == [gp.make(d, f, a) for a in range(20)]


def test_generator_reads_no_outcome():
    """No import of scoring, targets or results: the generator knows only scene, block and seed."""
    tree = ast.parse(Path(gp.__file__).read_text(encoding="utf-8"))
    names = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names} | {f"{n.module}.{a.name}" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}
    assert not [n for n in names if any(x in n for x in ("exp35", "mutant", "divergence", "engine", "f_eval", "cohorts"))]


def test_quota_duplicates_and_short_layer():
    d = gp.databases("ordinary")[0]
    texts = {gp.base_query(*gp.make(d, f, a)) for f in range(4) for a in range(c.FROZEN["g"]["attempts"])}
    rows, chosen = g.family_rows(d, "h", {t: (["x"], ["x"]) for t in texts}, set())
    assert len(rows) == 4 * c.FROZEN["g"]["attempts"]
    per = [sum(r["family"] == f for r in chosen) for f in range(4)]
    assert per == [c.FROZEN["g"]["per_family"]] * 4
    assert len({(r["cols"], r["from_"], r["p"]) for r in chosen}) == len(chosen)
    none, left = g.family_rows(d, "h", {t: (None, None) for t in texts}, set())
    assert not left and {r["reason"] for r in none} <= {"base_undefined", "slot_form", "repeat_in_family", "repeat_of_earlier_family"}


def test_snapshot_sees_changed_data():
    from phase2 import mutant_probe
    ref = mutant_probe.WORK / "base_sqlite3"
    if not ref.exists():
        pytest.skip("no reference build")
    for d in all_databases():
        tables = sorted(s.split('"')[1] for s in d.setup if s.startswith("CREATE TABLE"))
        a = g.snapshot(str(ref), list(d.setup), tables)
        assert tables and a is not None and a == g.snapshot(str(ref), list(d.setup), tables)
        assert a != g.snapshot(str(ref), [*d.setup, f'DELETE FROM "{tables[0]}" WHERE rowid = (SELECT min(rowid) FROM "{tables[0]}")'], tables) or not a[1][1]
