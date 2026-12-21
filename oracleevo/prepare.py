"""Data plans for the pilot, the comparison and the current build. Read-only towards the archive.

A plan holds everything an arm needs: databases, builds behind opaque handles, the two panels, the initial pool and the
shelf of archived relations. No archived result is part of it. `splits` is the readable list for splits.json.
"""
from __future__ import annotations

from collections import defaultdict

from . import common as c
from . import specs
from .adapters import archive
from .slow import panel as panels

EMPTY = dict(setups={}, registry={}, panels={}, library=[], pool0=[], base_revisions=[], cold_start=False, fixed_batches={}, fixed_audit="all", shadow_items=None,
             train_handles=[], dev_handles=[], relations={})


def library_specs() -> list[dict]:
    """Archived templates as specifications. Their text is checked again before use, like any other proposal."""
    rows = archive.library()
    return [specs.make_spec("archived_" + x["exact_id"][:10], x["lhs"], x["rhs"], ["predicate_present"] if "{p}" in x["lhs"] + x["rhs"] else [],
                            provenance=dict(kind="archive", sources=x["sources"][:5])) for x in rows]


def _mutant(t: dict, split: str) -> dict:
    return dict(target=archive.mutant_build(t["target_id"]), reference=archive.build(archive.BASE_BUILD), target_id=t["target_id"], bug_id=t["target_id"], family=t["function"],
                split=split, kind="mutant", inputs=t["inputs"], fold=t["fold"])


REAL_OFFSET = 10_000        # mutants and real bugs number the inputs of one database on their own; the order inside a target stays


def _real(db: str, inputs: dict, split: str) -> dict:
    buggy, fixed = archive.real_builds(db)
    fix = archive.databases()[db]["git_fixed"]
    return dict(target=buggy, reference=fixed, target_id=db, bug_id=fix, family=fix, split=split, kind="real", fold=None,
                inputs={k: {q + REAL_OFFSET: x for q, x in v.items()} for k, v in inputs.items()})


def development_targets(d: dict, seed: int) -> tuple[list, list]:
    """(targets, left out with reason). Mutants split by function fold, real bugs by fix commit."""
    skip, functions, out, left = set(d["exclude_targets"]), set(d["exclude_functions"]), [], []
    for t in archive.g122():
        split = "train" if t["fold"] in d["train_folds"] else "dev" if t["fold"] in d["dev_folds"] else None
        if t["target_id"] in skip or t["function"] in functions or split is None:
            left.append([t["target_id"], "fixed sample" if t["target_id"] in skip else "same function as a fixed sample" if split else "fold not used"])
        else:
            out.append(_mutant(t, split))
    if d["use_d25_for_dev"]:
        for t in archive.d25():
            if t["target_id"] in skip:
                left.append([t["target_id"], "fixed sample"])
            else:
                out.append(_real(t["target_id"], t["inputs"], "dev"))
    for db in archive.other_real_bugs(d["regression_bugs"], seed):
        out.append(_real(db, {db: dict(enumerate(archive.rebuilt_pool(db)))}, "train"))
    if d["max_targets"]:                                     # a rehearsal uses a fixed digest-ordered subset of each split
        keep = []
        for split in ("train", "dev"):
            rows = sorted((x for x in out if x["split"] == split), key=lambda x: c.digest("subset", seed, x["target_id"]))
            keep += rows[:d["max_targets"]]
            left += [[x["target_id"], "over max_targets"] for x in rows[d["max_targets"]:]]
        out = keep
    overlap = {x["bug_id"] for x in out if x["split"] == "train"} & {x["bug_id"] for x in out if x["split"] == "dev"} | \
              {x["family"] for x in out if x["split"] == "train"} & {x["family"] for x in out if x["split"] == "dev"}
    if overlap:
        raise archive.ArchiveError(f"train and dev share {sorted(overlap)}")
    return out, left


def development(cfg: dict) -> tuple[dict, dict]:
    """(plan, splits) of the pilot and of every comparison arm."""
    from phase2 import rescore
    targets, left = development_targets(cfg["data"], cfg["seed"])
    dbs = sorted({db for t in targets for db in t["inputs"]})
    setups = {db: archive.setup_of(db) for db in dbs}
    hashes = {db: archive.setup_hash(s) for db, s in setups.items()}
    registry, cells, inputs, order = {}, dict(train={}, dev={}), dict(train=defaultdict(dict), dev=defaultdict(dict)), {h: db for db, h in hashes.items()}
    for t in targets:
        handle = specs.handle_of(t["target_id"])
        registry[handle] = {k: t[k] for k in ("target", "reference", "target_id", "bug_id", "family", "split", "kind")}
        cells[t["split"]][handle] = {hashes[db]: list(v) for db, v in t["inputs"].items()}
        for db, v in t["inputs"].items():
            for q, slots in v.items():
                if inputs[t["split"]][hashes[db]].setdefault(q, slots) != slots:
                    raise archive.ArchiveError(f"{db}/{q}: two targets carry different inputs under one index")
    reader = str(c.REPO_ROOT / archive.BASE_BUILD)
    base = specs.base_specs()
    plan = {**EMPTY, "setups": {h: [f"arch:{db}", setups[db]] for db, h in hashes.items()}, "registry": registry, "library": library_specs(), "pool0": base,
            "base_revisions": [s["revision"] for s in base], "cold_start": True, "panels": {s: panels.make(s, cells[s], inputs[s], order) for s in ("train", "dev")},
            "relations": {hashes[db]: rescore.relations_of(reader, setups[db]) for db in dbs}}
    for split in ("train", "dev"):
        plan[f"{split}_handles"] = sorted(h for h, x in registry.items() if x["split"] == split)
    splits = dict(rule="mutants by archived function fold, real bugs by fix commit; no function and no fix is on both sides", left_out=sorted(left),
                  **{s: [dict(target_id=t["target_id"], handle=specs.handle_of(t["target_id"]), kind=t["kind"], family=t["family"], fold=t["fold"], inputs=sum(map(len, t["inputs"].values())))
                         for t in sorted(targets, key=lambda t: t["target_id"]) if t["split"] == s] for s in ("train", "dev")},
                  shared_databases=sorted({db for t in targets if t["split"] == "train" for db in t["inputs"]} & {db for t in targets if t["split"] == "dev" for db in t["inputs"]}),
                  library=dict(templates=len(plan["library"]), source="phase3/results/35v1/known_pairs.jsonl, phase 2 templates only"), independent=[])
    return plan, splits


def current(cfg: dict) -> tuple[dict, dict]:
    """One build without a reference. No archived target, input, label or template result is read."""
    want = cfg["current"]
    build = archive.build(c.REPO_ROOT / want["binary"])
    if want.get("sha256") and want["sha256"] != build["sha256"]:
        raise archive.ArchiveError("the named build has another SHA-256 than the configuration says")
    handle = specs.handle_of("current:" + build["sha256"])
    base = specs.base_specs()
    extra = []
    if want.get("pool_from"):                                # relations of a frozen pool; only their text is taken over
        frozen = c.read_json(c.REPO_ROOT / want["pool_from"])
        rows = [m["spec"] for m in frozen["pools"][str(frozen["final"])]["members"] if not m["base"]]
        extra = [specs.make_spec(x["name"], x["lhs"], x["rhs"], x["pre"], provenance=dict(kind="frozen pool", source=want["pool_from"])) for x in rows]
    registry = {handle: dict(target=build, reference=None, target_id="current build", bug_id="unknown", family="unknown", split="train", kind="current")}
    plan = {**EMPTY, "registry": registry, "pool0": base + extra, "base_revisions": [s["revision"] for s in base], "train_handles": [handle], "slow": False, "shadow_items": [],
            "panels": {s: panels.make(s, {}, {}, {}) for s in ("train", "dev")}}
    return plan, dict(rule="one build without reference; nothing is scored", current=dict(build, version=want.get("version"), handle=handle), pool_from=want.get("pool_from"),
                      extra_relations=len(extra), independent=[])
