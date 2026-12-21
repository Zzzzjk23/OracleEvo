"""Preconditions of a relation as executable rules over the input slots.

A rule looks at the slot texts only. It never sees a build, a result or a label. An unknown rule is refused at
admission, and at run time it makes the relation inapplicable with a reason, so it can never pass silently.
"""
from __future__ import annotations

import re

from phase2.query_parts import _AGGREGATES, mask, top_level_words

_NONDET = re.compile(r"\b(?:random|randomblob|changes|total_changes|last_insert_rowid)\s*\(|\bcurrent_(?:date|time|timestamp)\b"
                     r"|\b(?:date|time|datetime|julianday|strftime|unixepoch)\s*\(\s*\)", re.I)
_AGG = re.compile(r"\b(?:%s)\s*\(|\bover\b" % "|".join(_AGGREGATES), re.I)
_ORDERED = re.compile(r"\b(?:group_concat|string_agg|json_group_array|json_group_object)\s*\(", re.I)
_OUTER = re.compile(r"\b(?:LEFT|RIGHT|FULL|OUTER)\b", re.I)


def _text(slots: dict, *names: str) -> str:
    return " ".join(mask(slots.get(n) or "") for n in names)


def _limited(slots: dict) -> bool:
    """A LIMIT that can drop rows. LIMIT -1 keeps every row."""
    return any(not re.match(r"\s*-\s*1\b", m.group(1)) for m in re.finditer(r"\bLIMIT\b(.{0,12})", _text(slots, "cols", "from", "p"), re.I))


def _outer_aggregate(text: str) -> bool:
    from phase2.query_parts import without_subqueries
    return bool(_AGG.search(without_subqueries(text.lower())))


# rule -> (holds, what it means). The meaning is shown to the model.
RULES = {
    "predicate_present": (lambda s: bool(s.get("p")), "the base query has a WHERE predicate {p}"),
    "deterministic": (lambda s: not _NONDET.search(_text(s, "cols", "from", "p")), "no random, time or counter functions"),
    "row_projection": (lambda s: not _outer_aggregate(_text(s, "cols")), "{cols} has no aggregate and no window function"),
    "no_limit": (lambda s: not _limited(s), "no LIMIT that can drop rows inside the slots"),
    "order_free": (lambda s: not _ORDERED.search(_text(s, "cols", "from", "p")), "no aggregate whose value depends on row order"),
    "single_source": (lambda s: not re.search(r",|\bJOIN\b", _text(s, "from"), re.I), "{from} names one table, view or subquery"),
    "no_outer_join": (lambda s: not _OUTER.search(_text(s, "from")), "{from} has no outer join"),
    "no_source_subquery": (lambda s: "(" not in _text(s, "from"), "{from} has no subquery and no function call"),
    "no_star": (lambda s: not re.search(r"(?:^|[,.\s])\*(?:$|[,\s])", _text(s, "cols").strip()), "{cols} does not use *"),
    "no_predicate_subquery": (lambda s: not re.search(r"\bselect\b", _text(s, "p"), re.I), "{p} has no subquery"),
    "no_collate": (lambda s: not re.search(r"\bCOLLATE\b", _text(s, "cols", "from", "p"), re.I), "no COLLATE operator in the slots"),
}
# Every relation carries these two. Without them a difference proves nothing.
MANDATORY = ("deterministic", "order_free")


class UnsupportedPre(ValueError):
    pass


def normalize(rules) -> list[str]:
    """Sorted, unique, mandatory rules added. Raises on anything outside the whitelist."""
    if rules is None:
        rules = []
    if not isinstance(rules, (list, tuple)) or any(not isinstance(r, str) for r in rules):
        raise UnsupportedPre("pre must be a list of rule names")
    unknown = sorted(set(rules) - set(RULES))
    if unknown:
        raise UnsupportedPre("unsupported precondition: " + ", ".join(unknown[:5]))
    return sorted({*rules, *MANDATORY})


def check(rules, slots: dict) -> str | None:
    """None when every rule holds, else the first failing rule."""
    for r in rules:
        if r not in RULES:
            return "unsupported:" + r
        if not RULES[r][0](slots):
            return r
    return None


def describe() -> dict:
    return {k: v[1] for k, v in RULES.items()}


def is_tighter(new, old) -> bool:
    return set(new) > set(old)


def features(slots: dict) -> list[str]:
    """Visible shape tags of one input, for reports and for choosing training examples. Derived from the text alone."""
    frm, p, cols = (_text(slots, k) for k in ("from", "p", "cols"))
    words = {w for w, _, _ in top_level_words(frm)}
    tags = [("join", bool(words & {"JOIN"}) or "," in re.sub(r"\(.*?\)", "", frm)), ("outer_join", bool(_OUTER.search(frm))),
            ("subquery_source", "(" in frm), ("predicate", bool(p)), ("collate", "COLLATE" in (frm + p + cols).upper()),
            ("is_null", bool(re.search(r"\bIS\b", p, re.I))), ("in_or_between", bool(re.search(r"\b(?:IN|BETWEEN)\b", p, re.I))),
            ("like", bool(re.search(r"\b(?:LIKE|GLOB)\b", p, re.I))), ("star", cols.strip() == "*"), ("function", bool(re.search(r"\w\(", cols)))]
    return [k for k, v in tags if v]
