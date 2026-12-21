from phase2.divergence_case import KILLED, SAME, SAME_WRONG, UNDEFINED, outcome


def test_unchanged_pair():
    assert outcome(("1",), ("1",), ("1",), ("1",)) == SAME


def test_both_sides_wrong_the_same_way():
    assert outcome(("1",), ("1",), ("0",), ("0",)) == SAME_WRONG


def test_one_side_changed_is_killed():
    assert outcome(("1",), ("1",), ("0",), ("1",)) == KILLED


def test_error_on_mutant_is_undefined():
    assert outcome(("1",), ("1",), None, ("1",)) == UNDEFINED
    assert outcome(("1",), ("1",), ("1",), None) == UNDEFINED
