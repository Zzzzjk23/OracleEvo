"""Turns one task card into a fixed number of proposal slots: reuse, composition or revision, and model candidates."""
from __future__ import annotations

import json
import re

from phase3.exp35.generate import _unfence

from .. import common as c
from .. import pre, specs
from . import primitives

MAX_TEXT = 1600
RULES = """You write metamorphic test relations ("oracles") for SQLite. An oracle is a pair of read-only query templates whose
results must be equal as multisets of rows on every database, for every value of the slots.

Slots: {cols} is a projection list, {from} is a FROM source, {p} is a WHERE predicate taken from a base query
SELECT {cols} FROM {from} WHERE {p}. Every side must use {from}. Columns of {from} are unknown, so never name one.
Each side is one SELECT (or WITH ... SELECT) statement. No side effects, no random or time functions, no file functions.

State the preconditions you need in "pre", using only the names listed under "preconditions". If the relation is false for
some input, either fix the templates or add a precondition. Duplicates count. NULL predicates count.

The task card shows an error that the current relations miss because both of their sides go wrong in the same way, or
because they do not apply. Propose relations whose two sides are likely to be evaluated differently by the engine on inputs
like these, so that the error shows on one side only. Do not write constants from the example into a template.
Reply with a JSON object only: {"candidates": [{"name": "...", "pairs": [{"lhs": "...", "rhs": "..."}], "relation": "bag_equal",
"pre": ["..."], "intent": "one sentence"}]}. Give exactly N candidates with different structures."""


def clip(text: str, limit: int = MAX_TEXT) -> str:
    return text if len(text) <= limit else text[:limit] + " ...[cut]"


def training_example(e: dict) -> dict:
    """The part of a training case the model may read: data, query, both results. No function name, no commit, no id."""
    return dict(setup=clip("\n".join(e["setup"])), slots={k: clip(v, 400) for k, v in e["slots"].items()}, query_with_error=clip(e["query"], 600),
                rows_only_in_wrong_result=e["wrong"][:6], rows_only_in_right_result=e["right"][:6], rows_in_both=e["same"],
                relations_tried={k: v for k, v in list(e.get("tried", {}).items())[:8]})


def build_prompt(card: dict, context: dict, n: int) -> str:
    """Deterministic text. `context` holds only records the arm's switches allow."""
    body = dict(task=dict(failure_mode=card["failure_mode"], missing_property=card["missing_property"]),
                training_examples=[training_example(e) for e in card["examples"]],
                valid_relations=context["positive"], counterexamples=context["negative"], failed_structures=context["failed"],
                transformations=context["primitives"], preconditions=pre.describe())
    return RULES.replace("exactly N", f"exactly {n}") + "\n\nTASK CARD\n" + json.dumps(body, ensure_ascii=False, indent=1, sort_keys=True)


def request_for(card: dict, context: dict, n: int, round_no: int) -> dict:
    prompt = build_prompt(card, context, n)
    return dict(request_id=c.short("rq", card["gap_id"], round_no, card.get("attempt", 0), n=16), gap_id=card["gap_id"], round=round_no, slots=n, prompt=prompt,
                prompt_sha256=c.digest("prompt", prompt), match=dict(task=card["task"], failure_mode=card["failure_mode"], q_id=[e["q_id"] for e in card["examples"]]),
                visible=dict(cases=sorted(e["case_id"] for e in card["examples"]), candidates=sorted(x["id"] for x in context["positive_ids"]),
                             counterexamples=sorted(context["negative_ids"]), failed=sorted(context["failed_ids"]), primitives=sorted(context["primitive_ids"]),
                             splits=sorted({e["split"] for e in card["examples"]})))


# ---------------------------------------------------------------- answers
def parse_answer(content: str | None, n: int) -> list[dict]:
    """Exactly n slots in order. A missing, broken or surplus item is recorded, not repaired."""
    blank = [dict(slot=i + 1, parse_status="unparseable", candidate=None) for i in range(n)]
    if not isinstance(content, str):
        return blank
    text, _ = _unfence(content.strip())
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return blank
    items = data.get("candidates") if isinstance(data, dict) else data if isinstance(data, list) else None
    if not isinstance(items, list):
        return [dict(b, parse_status="bad_schema") for b in blank]
    return [dict(slot=i + 1, **(_parse_item(items[i]) if i < len(items) else dict(parse_status="missing", candidate=None))) for i in range(n)]


def _parse_item(x) -> dict:
    """Separates metadata from the template pair. The pair goes to the old checker later, on its own."""
    bad = dict(parse_status="bad_item", candidate=None)
    if not isinstance(x, dict) or not isinstance(x.get("pairs"), list) or len(x["pairs"]) != 1 or not isinstance(x["pairs"][0], dict):
        return bad
    lhs, rhs = x["pairs"][0].get("lhs"), x["pairs"][0].get("rhs")
    if not isinstance(lhs, str) or not isinstance(rhs, str):
        return bad
    if x.get("relation", specs.RELATION) != specs.RELATION:
        return dict(parse_status="unsupported_relation", candidate=None)
    return dict(parse_status="ok", candidate=dict(name=str(x.get("name") or "unnamed")[:80], lhs=lhs, rhs=rhs, pre=x.get("pre") or [], intent=str(x.get("intent") or "")[:300]))


# ---------------------------------------------------------------- the five slots
def compose_slot(card: dict, view: dict, taken: set) -> dict | None:
    """A revision when a visible counterexample explains a failed parent, else an untried composition. `taken` holds what
    other cards of this round already use. Compositions that work on the card's inputs come first."""
    prims = [p for p in view["primitives"] if p["status"] == "active"]
    by_rev = {x["revision"]: x for x in view["candidates"]}
    used_parents = {p for x in view["candidates"] for p in x.get("parents", [])} | taken
    for cx in view["counterexamples"]:
        parent = by_rev.get(cx["revision"])
        if not parent or parent["revision"] in used_parents or cx["status"] != "confirmed":
            continue
        fixed = primitives.repair_partition(parent, prims) or tighten(parent, [x for x in view["counterexamples"] if x["revision"] == parent["revision"]])
        if fixed:
            taken.add(parent["revision"])
            return dict(fixed, route="revise", counterexample_id=cx["cx_id"])
    for x in card["compositions"]:
        if x["name"] not in taken:
            taken.add(x["name"])
            return dict(x, route="compose")
    return None


def tighten(parent: dict, cxs: list) -> dict | None:
    """A single added rule that excludes every known counterexample. None when no rule does."""
    slots = [x["slots"] for x in cxs if x.get("slots")]
    if not slots or len(slots) != len(cxs):
        return None
    for rule in pre.RULES:
        if rule not in parent["pre"] and rule not in pre.MANDATORY and all(not pre.RULES[rule][0](s) for s in slots):
            return dict(name=parent["name"][:60] + "_narrow", lhs=parent["lhs"], rhs=parent["rhs"], pre=sorted({*parent["pre"], rule}),
                        intent=f"same relation, restricted by {rule}", primitives=parent.get("primitives", []), parents=[parent["revision"]])
    return None


def context_for(card: dict, view: dict, limit: int = 2) -> dict:
    """At most two positives, two counterexamples and two failed structures from the same family of failure."""
    history = view["switches"]["history"]
    good = [x for x in view["candidates"] if x["status"] in ("active", "base") or x.get("train_cover")] if history else []
    good = sorted(good, key=lambda x: (-(x.get("train_cover") or 0), x["revision"]))[:limit]
    failed = [x for x in view["candidates"] if x["status"] in ("rejected", "archived")] if history else []
    failed = sorted(failed, key=lambda x: (card["gap_id"] not in x.get("gap_ids", []), -x["first_round"], x["revision"]))[:limit]
    bad = [x for x in view["counterexamples"] if x["status"] == "confirmed"][-limit:] if history else []
    prims = [p for p in view["primitives"] if p["status"] == "active"][:20]
    show = lambda x: dict(lhs=x["lhs"], rhs=x["rhs"], pre=x["pre"])  # noqa: E731
    return dict(positive=[show(x) for x in good], positive_ids=[dict(id=x["revision"]) for x in good],
                negative=[dict(lhs=x["lhs"], rhs=x["rhs"], data=clip("\n".join(x["setup"]), 500), why="the two sides return different rows on a correct database") for x in bad],
                negative_ids=[x["cx_id"] for x in bad], failed=[dict(show(x), reason=clip(str(x.get("reason")), 160)) for x in failed], failed_ids=[x["revision"] for x in failed],
                primitives={p["name"]: re.sub(r"\s+", " ", p["text"]) for p in prims if p["kind"] != "repair"}, primitive_ids=[p["primitive_id"] for p in prims])


def slots_for(card: dict, view: dict, cfg: dict, provider, taken: set) -> tuple[list[dict], dict | None, dict | None]:
    """(proposals, request, response). Empty slots stay in the list with their reason, so the denominator never shrinks."""
    out, quota = [], cfg["slots"]

    def add(route: str, candidate: dict | None, reason: str | None = None, **extra):
        out.append(dict(proposal_id=c.short("pp", card["gap_id"], view["round"], len(out) + 1, n=16), gap_id=card["gap_id"], round=view["round"], slot=len(out) + 1,
                        route=route, candidate=candidate, reason=reason, **extra))
    for i in range(quota.get("reuse", 0)):
        hits = card.get("reuse") or []
        if i < len(hits):
            add("reuse", dict(hits[i], intent=hits[i].get("intent") or "archived relation that separated the two programs on this card's inputs"))
        else:
            add("reuse", None, "switched_off" if not view["switches"]["reuse"] else "no_archived_relation_works")
    for _ in range(quota.get("compose", 0)):
        x = compose_slot(card, view, taken)
        add(x["route"] if x else "compose", x, None if x else "no_untried_composition")
    n = quota.get("llm", 0)
    if not n:
        return out, None, None
    if view["switches"]["llm"] == "none":
        for _ in range(n):
            add("llm", None, "switched_off")
        return out, None, None
    request = request_for(card, context_for(card, view), n, view["round"])
    if request["visible"]["splits"] not in (["train"], []):
        raise ValueError("a prompt may only contain training cases")
    response = provider.ask(request)
    if response["status"] != "received":
        for _ in range(n):
            add("llm", None, response["status"], request_id=request["request_id"])
        return out, request, response
    for s in parse_answer(response["content"], n):
        why = "cut_off" if s["parse_status"] == "unparseable" and response.get("finish_reason") == "length" else s["parse_status"]
        add("llm", s["candidate"], None if s["candidate"] else why, request_id=request["request_id"], answer_slot=s["slot"])
    return out, request, response
