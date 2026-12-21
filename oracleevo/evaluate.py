"""Freezes the pools of finished arms and scores them on one split. Nothing here is written back to an arm.

Same budget: every arm gets the same inputs in the same order and the same number of relations per input. Only relations the
dispatcher really selects are counted; a hit that the full panel would have found outside the budget is not given to anybody.
"""
from __future__ import annotations

import random
from collections import defaultdict
from pathlib import Path

from . import common as c
from . import specs
from .memory import State


class InsufficientData(ValueError):
    pass


# ---------------------------------------------------------------- freeze
def freeze(run_id: str) -> Path:
    """One file per arm with the pool of every round and where each member came from. A frozen run is never frozen twice."""
    root = c.run_dir_of(run_id)
    status = c.read_json(root / "status.json")
    if status["status"] not in ("finished", "finished_within_limits"):
        raise ValueError(f"run {run_id} is {status['status']}; only a finished run can be frozen")
    folder = root / "frozen"
    if (folder / "manifest.json").exists():
        raise ValueError(f"{c.rel(folder)} exists")
    arms = {}
    for arm in status["arms"]:
        body = _arm_pools(root / "arms" / arm)
        c.write_json(folder / f"{arm}.json", body)
        arms[arm] = c.digest("frozen", body)
    m = c.read_json(root / "manifest.json")
    c.write_json(folder / "manifest.json", dict(run_id=run_id, arms=arms, seed=m["seed"], config_digest=m["config_digest"], evaluation=_settings(m["config"]), protocol=c.PROTOCOL, code=c.code_hashes()))
    return folder / "manifest.json"


def _settings(cfg: dict) -> dict:
    f = cfg["fast"]
    return dict(max_relations=f["max_relations"], cost_mode="units", explore_slots=0, inputs_per_target=cfg["compare"].get("eval_inputs_per_target", 60), seed=cfg["seed"])


def _arm_pools(arm_dir: Path) -> dict:
    """Pools by round, the route and novelty of each member, and what training cost."""
    st = State(arm_dir / "state.sqlite", readonly=True)
    try:
        rounds = [dict(round=x["round"], version=x["version"]) for x in st.rows("rounds")]
        novelty = {v["revision"]: v["novelty"] for v in st.rows("validations")}
        routes = {x["revision"]: dict(route=x["route"], novelty=novelty.get(x["revision"], "base"), kind=origin(x, novelty.get(x["revision"]))) for x in st.rows("candidates")}
        pools = {str(v): c.read_json(arm_dir / "pools" / f"pool_v{v}.json") for v in sorted({0, *(r["version"] for r in rounds)})}
        return dict(final=st.meta("active_version"), rounds=rounds, pools=pools, routes={r: routes[r] for p in pools.values() for r in (m["revision"] for m in p["members"])},
                    train_costs=st.costs(), train_seconds=st.meta("elapsed"))
    finally:
        st.close()


def origin(x: dict, novelty: str | None) -> str:
    """Base, reused text, revision of an old one, composition, or a structure that is nowhere on the shelf."""
    if x["route"] == "base":
        return "base"
    if x["route"] == "initial":
        return "initial"
    if novelty == "reuse":
        return "reuse"
    return {"revise": "revision", "compose": "composition", "llm": "llm_new" if novelty == "new" else "llm_unknown_structure"}.get(x["route"], x["route"])


# ---------------------------------------------------------------- data
def _development(root: Path, arm: str) -> tuple[dict, dict, object]:
    from .fast.execute import setup_loader
    arm_dir = root / "arms" / arm
    registry = c.read_json(arm_dir / "private" / "registry.json")
    panel = c.read_json(arm_dir / "private" / "panel_dev.json")
    if any(registry[h]["split"] != "dev" for h in panel["cells"]):
        raise ValueError("the development panel holds a training target")
    return registry, panel, setup_loader(arm_dir)


def independent(path: Path | None, run_splits: dict) -> tuple[dict, dict, object]:
    """Loads a manifest of independent targets and refuses anything this project has already used.

    Format: {"provenance": "...", "targets": [{target_id, kind, family, fix_commit, target: {binary, sha256}, reference: {...},
    setup: [...], inputs: [slots, ...]}]}.
    """
    if path is None or not Path(path).exists():
        raise InsufficientData("no manifest was given; the development split is not a substitute")
    data = c.read_json(path)
    used, problems = used_before(run_splits), []
    if not data.get("provenance") or not data.get("targets"):
        raise InsufficientData("the manifest lacks provenance or targets")
    from .slow import panel as panels
    registry, cells, inputs, order, setups = {}, {}, {}, {}, {}
    for t in data["targets"]:
        h = c.digest("setup", list(t["setup"]))
        seen = {"target_id": t["target_id"], "family": t["family"], "fix": t.get("fix_commit"), "build": t["target"]["sha256"], "setup": h}
        problems += [f"{t['target_id']}: {k} was used before" for k, v in seen.items() if v and v in used[k]]
        for side in ("target", "reference"):
            if c.sha256_file(c.REPO_ROOT / t[side]["binary"]) != t[side]["sha256"]:
                problems.append(f"{t['target_id']}: {side} build differs from the manifest")
        handle = specs.handle_of(t["target_id"])
        registry[handle] = dict(target=t["target"], reference=t["reference"], target_id=t["target_id"], bug_id=t.get("fix_commit") or t["target_id"], family=t["family"], split="independent", kind=t["kind"])
        base = len(inputs.setdefault(h, {}))
        inputs[h].update({base + i: s for i, s in enumerate(t["inputs"])})
        cells[handle], order[h], setups[h] = {h: list(range(base, base + len(t["inputs"])))}, t["target_id"], list(t["setup"])
    if problems:
        raise InsufficientData("; ".join(problems[:10]))
    return registry, panels.make("independent", cells, inputs, order), setups.__getitem__


def used_before(run_splits: dict) -> dict:
    """Everything that shaped this project: the corpus, all archived mutants, the fixed samples and the run's own splits."""
    from .adapters import archive
    dbs, muts = archive.databases(), archive.mutants()
    corpus = sorted(p.name for p in (c.REPO_ROOT / "corpus" / "bugs").iterdir())      # names only; no case is opened
    rows = [*run_splits.get("train", []), *run_splits.get("dev", [])]
    builds = set(c.read_json(archive.MUTANT_HASHES)["mutants_sha256"].values())
    return dict(target_id={*corpus, *muts, *(x["target_id"] for x in rows)}, family={*(m["function"] for m in muts.values()), *(x["family"] for x in rows)},
                fix={t["git_fixed"] for t in dbs.values()}, build=builds, setup={archive.setup_hash(t["setup"]) for t in dbs.values()})


def choose_inputs(panel: dict, per_target: int, seed: int) -> dict:
    """handle -> [(setup_hash, q)] in one fixed order, the same for every arm."""
    return {h: sorted(((s, q) for s, qs in v.items() for q in qs), key=lambda x: c.digest("evaluate", seed, h, *x))[:per_target] for h, v in panel["cells"].items()}


# ---------------------------------------------------------------- score
def evaluate(frozen: Path, split: str, data: Path | None = None) -> Path:
    """Scores every round's pool of every arm, and each final pool without the structures that are new."""
    from .slow import panel as panels
    frozen = Path(frozen)
    m, root = c.read_json(frozen), frozen.parent.parent
    arms = {a: c.read_json(frozen.parent / f"{a}.json") for a in m["arms"]}
    for a, body in arms.items():
        if c.digest("frozen", body) != m["arms"][a]:
            raise ValueError(f"frozen/{a}.json changed after the freeze")
    cfg = m["evaluation"]
    if split == "independent":
        registry, panel, setups = independent(data, c.read_json(root / "splits.json"))
    else:
        registry, panel, setups = _development(root, next(iter(arms)))
    chosen = choose_inputs(panel, cfg["inputs_per_target"], cfg["seed"])
    small = panels.make(split, {h: _group(v) for h, v in chosen.items()}, {s: {int(q): x for q, x in v.items()} for s, v in panel["inputs"].items()}, panel["order"])
    members = {x["revision"]: x["spec"] for body in arms.values() for p in body["pools"].values() for x in p["members"]}
    pool = panels.worker_pool(6)
    try:
        cells, costs = panels.raw(list(members.values()), small, registry, setups, jobs=6, pool=pool, phase="evaluate")
    finally:
        if pool:
            pool.shutdown()
    score = Scorer(members, small, registry, setups, cells, chosen, cfg)
    out = dict(split=split, frozen=c.rel(frozen), targets=len(registry_of(registry, small)), families=len({registry[h]["family"] for h in small["cells"]}), settings=cfg,
               inputs=sum(map(len, chosen.values())), list_digest=c.digest("inputs", {h: list(map(list, v)) for h, v in chosen.items()}), arms={}, costs=costs,
               kinds={h: dict(kind=registry[h]["kind"], bug_id=registry[h]["bug_id"], family=registry[h]["family"], target_id=registry[h]["target_id"]) for h in small["cells"]})
    for a, body in arms.items():
        final = body["pools"][str(body["final"])]
        new = {r for r, x in body["routes"].items() if x["kind"] in ("llm_new", "composition", "llm_unknown_structure")}
        rest = dict(final, members=[x for x in final["members"] if x["revision"] not in new])
        # the closest counterpart of the old Copy5 arm: at most five archived texts and no base relations
        copied = dict(final, members=[x for x in final["members"] if body["routes"][x["revision"]]["kind"] == "reuse"][:5])
        out["arms"][a] = dict(final=score.pool(final), by_round=[dict(round=r["round"], version=r["version"], **score.pool(body["pools"][str(r["version"])])) for r in body["rounds"]],
                              without_new_structures=score.pool(rest) if new & {x["revision"] for x in final["members"]} else None, members=len(final["members"]),
                              copied_only=score.pool(copied) if copied["members"] else None,
                              kinds={k: sum(body["routes"][x["revision"]]["kind"] == k for x in final["members"]) for k in sorted({x["kind"] for x in body["routes"].values()})},
                              train_seconds=body["train_seconds"], train_costs=body["train_costs"])
    out["pairs"] = [compare(out["arms"], a, b, out["kinds"], cfg["seed"]) for a in arms for b in arms if a < b]
    path = root / "eval" / f"{split}.json"
    if path.exists():
        raise ValueError(f"{c.rel(path)} exists; an evaluation is not repeated over an old result")
    c.write_json(path, out)
    return path


def unlimited(frozen: Path, split: str, data: Path | None = None, jobs: int = 6) -> Path:
    """Where a difference between two scored pools comes from: every member of every final pool on the scored inputs, without the
    limit of relations per input. Runs only after the score exists. A diagnosis for people; no arm ever reads it."""
    from .slow import panel as panels
    frozen = Path(frozen)
    root = frozen.parent.parent
    path, scored = root / "eval" / f"unlimited_{split}.json", c.read_json(root / "eval" / f"{split}.json")
    if path.exists():
        raise ValueError(f"{c.rel(path)} exists")
    arms = {a: c.read_json(frozen.parent / f"{a}.json") for a in scored["arms"]}
    registry, panel, setups = independent(data, c.read_json(root / "splits.json")) if split == "independent" else _development(root, next(iter(arms)))
    chosen = choose_inputs(panel, scored["settings"]["inputs_per_target"], scored["settings"]["seed"])
    if c.digest("inputs", {h: list(map(list, v)) for h, v in chosen.items()}) != scored["list_digest"]:
        raise ValueError("the inputs are not the scored ones")
    small = panels.make(split, {h: _group(v) for h, v in chosen.items()}, {s: {int(q): x for q, x in v.items()} for s, v in panel["inputs"].items()}, panel["order"])
    pools = {a: {x["revision"]: x for x in body["pools"][str(body["final"])]["members"]} for a, body in arms.items()}
    specs_, pool = {r: x["spec"] for p in pools.values() for r, x in p.items()}, panels.worker_pool(jobs)
    try:
        verdicts = panels.evaluate(list(specs_.values()), small, registry, setups, jobs=jobs, pool=pool, phase="unlimited")["verdicts"]
    finally:
        if pool:
            pool.shutdown()
    covers = {r: panels.covered(v) for r, v in verdicts.items()}
    named = lambda hs: sorted(registry[h]["target_id"] for h in hs)  # noqa: E731
    base = {h for p in pools.values() for r in p if arms_base(arms, r) for h in covers[r]}
    c.write_json(path, dict(split=split, scored=c.rel(root / "eval" / f"{split}.json"), arms={a: dict(
        members=sorted(p), scored=scored["arms"][a]["final"]["strict"], unlimited=len(set().union(*(covers[r] for r in p)))) for a, p in pools.items()},
        relations={r: dict(name=s["name"], lhs=s["lhs"], rhs=s["rhs"], base=arms_base(arms, r), covers=len(covers[r]), beyond_base=named(covers[r] - base)) for r, s in sorted(specs_.items())}))
    return path


def arms_base(arms: dict, revision: str) -> bool:
    return any(body["routes"].get(revision, {}).get("kind") == "base" for body in arms.values())


def ceiling(run_id: str, arm: str = "B5", jobs: int = 6, size: int = 60) -> Path:
    """How many development errors can be caught at all: every archived template and every candidate of one arm, each on the
    whole development panel without a budget. A diagnosis of the promotion rule for people. No arm ever reads it."""
    from . import prepare
    from .slow import panel as panels
    root = c.run_dir_of(run_id)
    path = root / "eval" / "ceiling_dev.json"
    if path.exists():
        raise ValueError(f"{c.rel(path)} exists")
    registry, panel, setups = _development(root, arm)
    st = State(root / "arms" / arm / "state.sqlite", readonly=True)
    try:
        own = {x["revision"]: x for x in st.rows("candidates") if x.get("lhs") and x["route"] not in ("base", "initial", "archive")}
        base = {x["revision"]: x for x in st.rows("candidates") if x["route"] in ("base", "initial")}
    finally:
        st.close()
    groups = dict(base=base, archive={x["revision"]: x for x in prepare.library_specs()}, proposals=own)
    batch = list({r: x for g in groups.values() for r, x in g.items()}.values())
    verdicts, costs, pool = {}, {}, panels.worker_pool(jobs)
    try:
        for i in range(0, len(batch), size):
            got = panels.evaluate(batch[i:i + size], panel, registry, setups, jobs=jobs, pool=pool, phase="ceiling")
            verdicts.update(got["verdicts"])
            for phase, v in got["costs"].items():
                for k, n in v.items():
                    costs.setdefault(phase, {})[k] = round(costs.get(phase, {}).get(k, 0) + n, 6)
            print(f"{min(i + size, len(batch))}/{len(batch)}", flush=True)
    finally:
        if pool:
            pool.shutdown()
    bug = {h: registry[h]["bug_id"] for h in panel["cells"]}
    clean = {r for r, v in verdicts.items() if not any(x["n_ref_alarm"] for x in v.values())}
    out = dict(split="dev", run_id=run_id, arm=arm, targets=len(set(bug.values())), inputs=sum(len(q) for v in panel["cells"].values() for q in v.values()), costs=costs, groups={})
    for name, g in groups.items():
        hit = {r: sorted({bug[h] for h, v in verdicts[r].items() if v["covers"]}) for r in g}
        out["groups"][name] = dict(relations=len(g), clean=len(clean & set(g)), bugs=sorted({b for v in hit.values() for b in v}), bugs_by_clean=sorted({b for r, v in hit.items() if r in clean for b in v}),
                                   raw_hit_bugs=sorted({bug[h] for r in g for h, v in verdicts[r].items() if v["n_hit"]}), relations_that_cover={r: v for r, v in sorted(hit.items()) if v})
    c.write_json(path, out)
    return path


def registry_of(registry: dict, panel: dict) -> list:
    return sorted({registry[h]["bug_id"] for h in panel["cells"]})


def _group(rows: list) -> dict:
    out = defaultdict(list)
    for s, q in rows:
        out[s].append(q)
    return dict(out)


class Scorer:
    """Turns one pool into the rows its dispatcher would have run, then applies the strict rule to those rows alone."""

    def __init__(self, members, panel, registry, setups, cells, chosen, cfg):
        self.members, self.panel, self.registry, self.setups, self.cells, self.chosen, self.cfg = members, panel, registry, setups, cells, chosen, cfg
        self.memo: dict = {}

    def pool(self, pool: dict) -> dict:
        from .fast import dispatch
        from .slow import panel as panels
        rows, counts = defaultdict(list), defaultdict(int)
        for h, picked in sorted(self.chosen.items()):
            for s, q in picked:
                item = specs.work_item(h, "", s, self.panel["inputs"][s][str(q)], "evaluation")
                for d in dispatch.plan(item, pool, self.cfg["seed"], self.cfg["max_relations"], self.cfg["explore_slots"], self.cfg["cost_mode"]):
                    counts[d["decision"]] += 1
                    if d["decision"] == "selected":
                        cell = self.cells[d["spec"]["revision"], h][s, q]
                        counts["outcome " + cell[1]] += 1
                        rows[d["spec"]["revision"], h].append(cell)
        covered, hits, vetoed = defaultdict(list), 0, 0
        for (rev, h), v in sorted(rows.items()):
            key = (rev, h, c.digest("rows", sorted(x[0] for x in v)))
            if key not in self.memo:
                self.memo[key] = panels.verdict(self.members[rev], h, v, self.registry[h], self.setups)
            got = self.memo[key]
            hits += got["n_hit"]
            vetoed += bool(got["n_hit"] and not got["covers"])
            if got["covers"]:
                covered[h].append(rev)
        compared = sum(counts["outcome " + x] for x in ("F1", "F2", "Hit", "ref_alarm"))
        return dict(covered={h: sorted(r) for h, r in sorted(covered.items())}, strict=len({self.registry[h]["bug_id"] for h in covered}), raw_hits=hits, vetoed_pairs=vetoed, compared=compared,
                    counts=dict(sorted(counts.items())))


def compare(arms: dict, a: str, b: str, kinds: dict, seed: int, draws: int = 2000) -> dict:
    """Targets that only one arm covers, and an interval for the difference from resampling whole families."""
    one, two = (set(arms[x]["final"]["covered"]) for x in (a, b))
    by_family = defaultdict(list)
    for h, x in kinds.items():
        by_family[x["family"]].append((h in two) - (h in one))
    families, rng = sorted(by_family), random.Random(seed)
    total = sum(map(len, by_family.values()))
    means = []
    for _ in range(draws):
        pick = [by_family[rng.choice(families)] for _ in families]
        means.append(sum(map(sum, pick)) / max(1, sum(map(len, pick))))
    means.sort()
    drop = {f: (sum(sum(v) for k, v in by_family.items() if k != f)) for f in families if any(by_family[f])}
    return dict(a=a, b=b, only_a=sorted(kinds[h]["target_id"] for h in one - two), only_b=sorted(kinds[h]["target_id"] for h in two - one), net=len(two) - len(one), targets=total,
                interval=[round(means[int(draws * 0.025)], 4), round(means[int(draws * 0.975) - 1], 4)] if total else None, net_without_family=drop)
