import hashlib
import json

import pytest

pytest.importorskip("sqlglot")

from phase3 import common as archive
from phase3.exp35 import common, structid as s


BASE = "SELECT {cols} FROM {from}"


def test_aliases_direction_and_digest():
    lhs = ("WITH q(val) AS (SELECT {cols} FROM {from} AS t) "
           "SELECT a.v FROM (SELECT Q.val AS v FROM q) AS A")
    renamed = ('with Foo(bar) as (select {cols} from {from} AS "z") '
               'select B.col from (select foo.BAR as "col" from Foo) b')
    assert s.normalize_side(lhs) == s.normalize_side(renamed)
    assert s.normalize_side(BASE) == "SELECT __slot_cols__ FROM __slot_from__"
    expected = json.dumps(sorted(map(s.normalize_side, [lhs, BASE]))).encode()
    assert s.struct_id(lhs, BASE) == s.struct_id(BASE, renamed) == hashlib.sha256(expected).hexdigest()
    assert s.exact_id(lhs, BASE) == s.exact_id(BASE, lhs) == archive.template([(lhs, BASE)])
    assert s.exact_id(lhs, BASE) != s.exact_id(renamed, BASE)
    assert s.is_trivial(lhs, renamed)


@pytest.mark.parametrize("a,b", [
    ("1", "2"),
    ("'Ab'", "'ab'"),
    ("{p} IS NULL", "{p} = NULL"),
    ("{cols} COLLATE NOCASE", "{cols}"),
    ("DISTINCT {cols}", "ALL {cols}"),
    ("CAST({cols} AS REAL)", "CAST({cols} AS NUMERIC)"),
    ("{p} - 1", "1 - {p}"),
    ("{cols} FROM {from} UNION SELECT {cols}", "{cols} FROM {from} UNION ALL SELECT {cols}"),
])
def test_preserves_semantics(a, b):
    left, right = (s.struct_id(BASE, "SELECT " + x + " FROM {from}") for x in (a, b))
    assert left and right and left != right


def test_alias_namespaces():
    bare_x = "SELECT x FROM {from} AS x"
    bare_y = "SELECT y FROM {from} AS y"
    assert s.normalize_side(bare_x) == "SELECT x FROM __slot_from__ AS _t1"
    assert s.normalize_side(bare_y) == "SELECT y FROM __slot_from__ AS _t1"
    assert s.struct_id(bare_x, BASE) != s.struct_id(bare_y, BASE)
    assert not s.is_trivial(bare_x, bare_y)

    qualified_a = "SELECT a.c FROM {from} AS a"
    qualified_b = "SELECT b.c FROM {from} AS b"
    assert s.normalize_side(qualified_a) == s.normalize_side(qualified_b)
    assert s.struct_id(qualified_a, BASE) == s.struct_id(qualified_b, BASE)

    order_u = "SELECT {cols} AS u FROM {from} ORDER BY u"
    order_w = "SELECT {cols} AS w FROM {from} ORDER BY w"
    assert s.normalize_side(order_u) == s.normalize_side(order_w)
    assert s.is_trivial(order_u, order_w)


def test_parse_failure():
    bad = "SELECT {cols} FROM {from} WHERE ("
    assert s.normalize_side("not valid SQL") is None
    assert s.normalize_side("SELECT 1; SELECT 2") is None
    assert s.normalize_side(bad) is None
    assert s.struct_id(bad, BASE) is None
    assert s.is_trivial(bad, bad)
    assert not s.is_trivial(bad, bad + " ")


def test_catalog_checks_every_subpair_and_panel_key(tmp_path, monkeypatch):
    root = tmp_path / "phase2/results"
    monkeypatch.setattr(common, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(common, "PHASE3_RESULTS", tmp_path)
    known = [BASE, BASE + " WHERE {p}"]
    other = [BASE, BASE + " LIMIT 2"]
    common.atomic_write_json(root / "rescore/scores.json",
                             {"candidates": [{"key": "x", "pairs": [known, other]}]})
    common.atomic_write_json(root / "card_mutants/scores.json",
                             {"candidates": [{"key": "x", "pairs": [known[::-1], [BASE, "SELECT 0"]]}]})
    common.atomic_write_json(tmp_path / "manifest.json", {"assignments": {"panel": {"a": ["x", "y"]}}})
    args = ["--results-dir", str(tmp_path), "--build-dir", str(tmp_path / "B")]
    assert s.main_catalog(args) == 0
    summary = common.read_json(tmp_path / "known_pairs_summary.json")
    assert not summary["card187_in_322"] and not summary["panel32_in_187"]
    assert summary["issues"] and summary["pairs"] == 2
    pairs = common.read_jsonl(tmp_path / "known_pairs.jsonl")
    assert [p["sub_idx"] for p in pairs] == [0, 1]
    assert all(p["in_card187"] and p["in_panel32"] for p in pairs)
