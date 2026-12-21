import json

import pytest

from phase2 import experiment21 as e
from phase2 import oracle

CARDS = sorted(p.stem for p in (e.REPO_ROOT / "phase2" / "cards").glob("*.yaml"))


@pytest.mark.parametrize("card_id", CARDS)
def test_prompts_never_contain_heldout_items(card_id):
    card, patch = e.load_card(card_id)
    visible = {card["visible"][0]["query"], *card["visible"][0]["setup"]}
    for condition in e.CONDITIONS + e.EXTRA_CONDITIONS:
        prompt = e.user_prompt(condition, card, patch)
        for item in card["heldout"]:
            for stmt in [item["query"], *item["setup"]]:
                text = stmt.strip().rstrip(";")
                # 和原题共有的语句、以及原题或补丁里本来就有的子串不算泄漏
                if stmt in visible or any(text in v for v in visible) or text in patch:
                    continue
                assert text + ";" not in prompt, (condition, stmt)


def test_conditions_give_increasing_information():
    card, patch = e.load_card(CARDS[0])
    none, trigger, full = (e.user_prompt(c, card, patch) for c in ("none", "trigger", "card"))
    query = card["visible"][0]["query"].strip().rstrip(";")
    assert query not in none and query in trigger and query in full
    assert card["mechanism"]["text"] in full and card["mechanism"]["text"] not in trigger


def reply(pairs: str) -> str:
    return f"Here.\n```yaml\nname: x\npairs:\n{pairs}\n```\n"


def test_extract_oracle_accepts_a_well_formed_reply():
    o = e.extract_oracle(reply('  - lhs: "SELECT {cols} FROM {from}"\n'
                               '    rhs: "SELECT {cols} FROM (SELECT * FROM {from})"'))
    assert o.name == "x" and len(o.pairs) == 1


@pytest.mark.parametrize("pairs", [
    '  - lhs: "SELECT c0 FROM t0"\n    rhs: "SELECT c0 FROM t0"',              # 不引用被测查询
    '  - lhs: "SELECT count(*) FROM {from}"\n    rhs: "SELECT {cols} FROM {from}"',
    '  - lhs: "SELECT {cols} FROM {from}"\n    rhs: "DELETE FROM {from} -- {cols}"',
    '  - lhs: "SELECT {cols} FROM {from}"\n    rhs: "SELECT {cols}, writefile(1,2) FROM {from}"',
    '  - lhs: "SELECT {cols} FROM {from}"\n    rhs: "WITH RECURSIVE r AS (SELECT 1) SELECT {cols} FROM {from}"',
])
def test_extract_oracle_rejects(pairs):
    with pytest.raises(oracle.InvalidOracle):
        e.extract_oracle(reply(pairs))


def test_extract_oracle_without_code_block():
    with pytest.raises(oracle.InvalidOracle):
        e.extract_oracle("I cannot think of one.")


def test_cost_uses_cache_hit_price():
    usage = {"prompt_tokens": 2_000_000, "prompt_cache_hit_tokens": 1_000_000,
             "prompt_cache_miss_tokens": 1_000_000, "completion_tokens": 1_000_000}
    assert e.cost(usage) == pytest.approx(0.006 + 0.30 + 1.20)


def test_budget_never_exceeds_limit():
    b = e.Budget(1.0, spent=0.5)
    assert b.reserve(0.4)
    assert not b.reserve(0.2)
    b.settle(0.4, 0.1)
    assert b.reserve(0.4) and b.spent == pytest.approx(0.6)


def test_combine_and_summary():
    assert e.combine(["passed", "passed"]) == "passed"
    assert e.combine(["passed", "rejected"]) == "rejected"
    row = {"condition": "card", "card": "c", "verdict": "passed", "caught_heldout": 1, "caught_visible": True,
           "pairs": [["a", "b"]], "usage": {}, "cost": 0.1, "name": "n", "heldout": 2, "k": 0, "note": ""}
    rejected = {**row, "verdict": "rejected"}
    s = e.summarize([row, rejected])
    assert s["card"]["success"] == 1 and s["card"]["passed"] == 1 and s["card"]["distinct"] == 1
    assert "过且抓到留出题" in e.render("t", [row, rejected])
    json.dumps(s)


def test_request_body_sets_effort_only_when_given():
    assert "reasoning_effort" not in e.request_body([], None)
    assert e.request_body([], "low")["reasoning_effort"] == "low"

    off = e.request_body([], "off")
    assert off["thinking"] == {"type": "disabled"} and "reasoning_effort" not in off


def test_permutation_test():
    def rows(card, condition, wins, n):
        return [{"card": card, "condition": condition, "verdict": "passed", "caught_heldout": int(i < wins)}
                for i in range(n)]

    strong = rows("a", "card", 8, 10) + rows("a", "none", 0, 10) + rows("b", "card", 6, 10) + rows("b", "none", 0, 10)
    assert e.permutation_p(strong, "card", "none", rounds=5000) < 0.01
    equal = rows("a", "card", 3, 10) + rows("a", "none", 3, 10)
    assert e.permutation_p(equal, "card", "none", rounds=5000) > 0.3
    nothing = rows("a", "card", 0, 10) + rows("a", "none", 0, 10)
    assert e.permutation_p(nothing, "card", "none", rounds=100) == 1.0


def test_max_tokens_reaches_request_and_budget():
    assert e.request_body([], None, 100000)["max_tokens"] == 100000
    assert e.worst_case_cost(0, 100000) == pytest.approx(0.12)


def test_hardcoded_candidates_are_counted_separately():
    base = {"card": "c", "condition": "card", "verdict": "passed", "caught_heldout": 1}
    assert e.success_query_dependent(base)
    assert not e.success_query_dependent({**base, "caught_neutral": True})


def test_neutral_queries_can_be_split_into_slots():
    from phase2.query_parts import split_query

    assert all(split_query(q) for q in e.NEUTRAL_QUERIES)


def test_revised_prompt_differs_only_in_the_ask():
    card, patch = e.load_card(CARDS[0])
    old, new = e.user_prompt("card", card, patch), e.user_prompt("card_general", card, patch)
    assert old.endswith(e.AIM_THIS_BUG) and new.endswith(e.AIM_GENERAL)
    assert old[:-len(e.AIM_THIS_BUG)] == new[:-len(e.AIM_GENERAL)]
