from phase2 import generalize as g

DATA = {
    "funnel": {"开发集": 3},
    "candidates": [
        {"key": "baseline/TLP", "run": "baseline", "name": "TLP", "pairs": []},
        {"key": "full-think/a/card/0", "run": "full-think", "card": "a", "condition": "card", "name": "x",
         "pairs": [], "own_success": True, "hardcoded_own": False},
    ],
    "targets": [
        {"id": "b", "caught": {"full-think/a/card/0": {"hardcoded": False}}},
        {"id": "c", "caught": {"full-think/a/card/0": {"hardcoded": True}, "baseline/TLP": {"hardcoded": False}}},
        {"id": "d", "error": "build failed"},
    ],
}


def test_hardcoded_catches_are_excluded_by_default():
    assert g.catches(DATA)["full-think/a/card/0"] == {"b"}
    assert g.catches(DATA, include_hardcoded=True)["full-think/a/card/0"] == {"b", "c"}


def test_related_rate_splits_by_shared_function():
    funcs = {"a": {"src/x.c:f"}, "b": {"src/x.c:f"}, "c": {"src/y.c:g"}}
    rates = g.related_rate([DATA["candidates"][1]], g.catches(DATA), ["b", "c"], funcs)
    assert rates == {"related": (1, 1), "unrelated": (0, 1)}


def test_render_reports_counts():
    text = g.render(DATA, {"a": {"src/x.c:f"}, "b": {"src/x.c:f"}})
    assert "且两版都能构建 | 2" in text and "1/1 个至少抓到 1 个别的 bug" in text


def test_targets_exclude_cards_and_heldout():
    targets, funnel = g.targets()
    ids = {t["id"] for t in targets}
    assert ids and not ids & g.card_ids()
    assert ids <= set(g.bug_ids(g.REPO_ROOT / "corpus", "dev"))
    assert funnel["且分歧查询能切成模板槽位"] == len(targets)


def test_revision_section_counts_new_bugs_per_request():
    rows = [{"key": "full-think/a/card/0", "card": "a", "condition": "card", "verdict": "passed",
             "caught_heldout": 0},
            {"key": "none/0", "card": "a", "condition": "none", "verdict": "rejected", "caught_heldout": 0}]
    text = "\n".join(g.render_revision(DATA, rows))
    assert "| 给整张任务卡 | 1 | 1 | 1 | **1** | 1 | 1 |" in text
