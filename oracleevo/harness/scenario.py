"""Builds the A, B and C acceptance scenarios from the fixture file.

The fixture is split here: inputs go to the arm's plan, the recorded answer goes to the provider's file, expected values
stay in this package and are read again only by the checks. No production module imports this package.
"""
from __future__ import annotations

import copy
from pathlib import Path

from .. import common as c
from .. import specs
from ..adapters import archive
from ..slow import panel as panels

CRASHES = {"A_crash_response": "response_received:1", "A_crash_shard": "shard_written:1", "A_crash_publish": "published:2"}


def load(path=c.FIXTURES) -> dict:
    data = c.read_json(path)
    return {x["id"]: x for x in data["cases"]} | {"rules": data["archive_rules"], "fingerprint_file": data["fingerprint_file"]}


def _build(x: dict) -> dict:
    got = archive.build(c.REPO_ROOT / x["path"])
    if got["sha256"] != x["sha256"]:
        raise archive.ArchiveError(f"{x['path']}: SHA-256 differs from the fixture")
    return got


def _template(x: dict, name: str, pre=()) -> dict:
    spec = specs.make_spec(name, x["lhs"], x["rhs"], pre, provenance=dict(kind="fixture"))
    if (spec["exact_id"], spec["struct_id"]) != (x["exact_id"], x["struct_id"]):
        raise archive.ArchiveError(f"{name}: template ids differ from the fixture")
    return spec


def _empty_panel(split: str) -> dict:
    return panels.make(split, {}, {}, {})


def _plan(**kw) -> dict:
    base = dict(setups={}, registry={}, panels=dict(train=_empty_panel("train"), dev=_empty_panel("dev")), library=[], pool0=[], base_revisions=[], cold_start=False,
                fixed_batches={}, fixed_audit="all", shadow_items=[], train_handles=[], dev_handles=[], relations={})
    return {**base, **kw}


def sample_a(fx: dict, shadow: int = 128) -> dict:
    """One input of sqlite-0061 for training, all of sqlite-0037 for development, the rest for shadow runs."""
    a = fx["A"]
    target = archive.g122({a["target_id"]})[0]
    if target["inputs"][a["db_id"]][a["q_idx"]] != a["slots"]:
        raise archive.ArchiveError("sample A slots differ from the archive")
    handle = specs.handle_of(a["target_id"])
    setups = {db: archive.setup_of(db, a["setup_digest_archive"] if db == a["db_id"] else None) for db in target["inputs"]}
    hashes = {db: archive.setup_hash(s) for db, s in setups.items()}
    inputs, order = {hashes[db]: q for db, q in target["inputs"].items()}, {h: db for db, h in hashes.items()}
    home, dev = hashes[a["db_id"]], hashes["sqlite-0037"]

    def item(db, q):
        return specs.work_item(handle, f"arch:{db}", hashes[db], target["inputs"][db][q], "archived", a["q_id"] if (db, q) == (a["db_id"], a["q_idx"]) else None)
    rest = [item(db, q) for db, v in target["inputs"].items() for q in v if db != "sqlite-0037" and (db, q) != (a["db_id"], a["q_idx"])]
    rest = sorted(rest, key=lambda i: c.digest("shadow", i["input_id"]))[:shadow]
    seed = _template(a["seed_template"], "seed")
    reg = dict(target=_build(a["builds"]["target"]), reference=_build(a["builds"]["reference"]), target_id=a["target_id"], bug_id=a["target_id"], family=target["function"], split="train", kind="mutant")
    return _plan(setups={h: [f"arch:{order[h]}", setups[order[h]]] for h in order}, registry={handle: reg}, pool0=[seed], base_revisions=[seed["revision"]], shadow_items=rest,
                 fixed_batches={"0": [[item(a["db_id"], a["q_idx"])]]},
                 panels=dict(train=panels.make("train", {handle: {home: [a["q_idx"]]}}, inputs, order), dev=panels.make("dev", {handle: {dev: list(inputs[dev])}}, inputs, order)))


def recorded_a(fx: dict) -> dict:
    """The answer is bound to the card of this very input. There is no round number in the match."""
    a, p = fx["A"], fx["A"]["recorded_proposal"]
    content = c.canon(dict(candidates=[dict(name="recorded", pairs=[dict(lhs=p["lhs"], rhs=p["rhs"])], relation="bag_equal", pre=["predicate_present"], intent="recorded proposal")]))
    return dict(entries=[dict(label="sample A", match=dict(task="gap", failure_mode="shared_error", q_id=a["q_id"]), content=content)])


def sample_b(fx: dict) -> dict:
    """The 61 archived inputs of one real regression, in their archived order."""
    from phase3.exp35.common import digest
    b = fx["B"]
    db, pool = b["db_id"], archive.d25_pool(b["db_id"])
    if digest(pool) != b["input_pool"]["slots_digest_archive"] or archive.databases()[db]["git_fixed"] != b["fix"]["git_fixed"]:
        raise archive.ArchiveError("sample B inputs or fix commit differ from the fixture")
    for x in b["input_pool"]["spot_checks"]:
        if pool[x["q_idx"]] != x["slots"]:
            raise archive.ArchiveError(f"sample B input {x['q_idx']} differs from the fixture")
    setup, handle = archive.setup_of(db), specs.handle_of(b["target_id"])
    h, spec = archive.setup_hash(setup), _template(b["template"], "regression relation")
    items = [specs.work_item(handle, f"arch:{db}", h, s, "archived") for s in pool]
    reg = dict(target=_build(b["builds"]["target"]), reference=_build(b["builds"]["reference"]), target_id=db, bug_id=b["fix"]["git_fixed"], family=b["fix"]["git_fixed"], split="train", kind="real")
    return _plan(setups={h: [f"arch:{db}", setup]}, registry={handle: reg}, pool0=[spec], base_revisions=[spec["revision"]], fixed_batches={"0": [items]}, slow=False,
                 panels=dict(train=panels.make("train", {handle: {h: list(range(len(pool)))}}, {h: dict(enumerate(pool))}, {h: db}), dev=_empty_panel("dev")))


def sample_c(fx: dict) -> dict:
    """The NULL example on a correct build. TLP is left out of the pool, so the repaired relation must earn its own verdict."""
    x = fx["C"]
    setup = [s + ";" for s in x["setup"]]
    h, handle = archive.setup_hash(setup), specs.handle_of("sample-C")
    good = archive.build(archive.BASE_BUILD)
    pool = [s for s in specs.base_specs() if s["name"] != "TLP"]
    item = specs.work_item(handle, "fixture:C", h, x["slots"], "fixture")
    grid = {h: {0: x["slots"]}}
    reg = dict(target=good, reference=good, target_id="sample-C", bug_id="none", family="none", split="train", kind="correct build")
    return _plan(setups={h: ["fixture:C", setup]}, registry={handle: reg}, pool0=pool, base_revisions=[s["revision"] for s in pool], fixed_batches={"0": [[item]]},
                 panels=dict(train=panels.make("train", {handle: {h: [0]}}, grid, {h: "C"}), dev=_empty_panel("dev")))


def recorded_c(fx: dict) -> dict:
    p = fx["C"]["invalid_proposal"]
    content = c.canon(dict(candidates=[dict(name="two_way_partition", pairs=[dict(lhs=p["lhs"], rhs=p["rhs"])], relation="bag_equal", pre=["predicate_present"], intent="recorded wrong proposal")]))
    return dict(entries=[dict(label="sample C", match=dict(task="explore"), content=content)])


SETTINGS = {
    "A": dict(rounds=2, fast=dict(max_relations=2, new_inputs_per_round=0, final_new_inputs=0), bank=dict(gap=0, regression=5, new=0, fill=False),
              slow=dict(slots=dict(reuse=1, compose=0, llm=1), explore_when_idle=False, jobs=1, new_cases_per_round=0), switches=dict(reuse=False, expand_cases=True)),
    "B": dict(rounds=1, fast=dict(max_relations=1, new_inputs_per_round=0, final_new_inputs=0), bank=dict(gap=0, regression=5, new=0, fill=False), slow=dict(jobs=1),
              switches=dict(reuse=False, expand_cases=True, llm="none")),
    "C": dict(rounds=2, fast=dict(max_relations=5, new_inputs_per_round=0, final_new_inputs=0), bank=dict(gap=0, regression=0, new=0, fill=False),
              slow=dict(slots=dict(reuse=0, compose=1, llm=1), explore_when_idle=True, jobs=1, new_cases_per_round=0), switches=dict(reuse=False, expand_cases=True)),
}


def arms(cfg: dict, fixtures, run_dir: Path) -> dict:
    """arm -> (configuration, plan). Also writes the recorded answers the arms' providers are pointed at."""
    from ..config import check, merge
    fx, out = load(fixtures), {}
    folder = Path(run_dir) / "harness"
    for name, data in (("A", recorded_a(fx)), ("C", recorded_c(fx))):
        c.write_json(folder / f"recorded_{name}.json", data)
    a = sample_a(fx)
    plans = {"A": a, "A_nofeedback": a, **{k: a for k in CRASHES}, "B": sample_b(fx), "C": sample_c(fx)}
    for arm, plan in plans.items():
        kind = arm[0]
        own = copy.deepcopy(SETTINGS[kind])
        if arm == "A_nofeedback":
            own["switches"]["feedback"] = False
        own["provider"] = dict(kind="none") if kind == "B" else dict(kind="recorded", recorded=c.rel(folder / f"recorded_{kind}.json"))
        out[arm] = (check(merge(cfg, own)), plan)
    return out
