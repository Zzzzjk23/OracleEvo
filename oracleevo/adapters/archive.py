"""Read-only adapters for the archived experiments. Inputs, builds and templates come from here; results never do.

The archive's outcomes are not imported: coverage of base relations, deviations and confirmations are all measured again.
Two archived facts are used as *selection* of material, both on the training side and both named in the manifest: which
122 mutants form G122, and which 25 real bugs form D25.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from .. import common as c

G122_INPUTS = c.REPO_ROOT / "builds/_phase35/v1/private/g122_inputs.parquet"
D25_TARGETS = c.REPO_ROOT / "builds/_phase35/v1/private/d25_targets.json"
D25_EVENTS = c.REPO_ROOT / "builds/_phase35/v1/score/D25/events"
KNOWN_PAIRS = c.REPO_ROOT / "phase3/results/35v1/known_pairs.jsonl"
MUTANT_HASHES = c.REPO_ROOT / "phase3/results/v1/freeze.json"
BASE_BUILD = c.REPO_ROOT / "builds/_mutprobe/base_sqlite3"
OLD_AREAS = ("phase1", "phase2", "phase3", "reports", "corpus", "refsem", "prover", "data", "tools", "builds/_phase3", "builds/_phase35",
             "builds/_phase35de", "builds/_phase35fgh")


class ArchiveError(ValueError):
    pass


def build(path) -> dict:
    path = Path(path)
    return dict(binary=c.rel(path), sha256=c.sha256_file(path))


def setup_hash(setup: list) -> str:
    return c.digest("setup", list(setup))


@lru_cache(maxsize=1)
def databases() -> dict:
    """db_id -> archived development-set target: setup, query, commits, flags."""
    from phase2 import divergence
    return divergence._targets()


def setup_of(db_id: str, expected_text_digest: str | None = None) -> list:
    from phase3.exp35fgh.common import text_digest
    setup = list(databases()[db_id]["setup"])
    if expected_text_digest and text_digest(*setup) != expected_text_digest:
        raise ArchiveError(f"{db_id}: setup digest differs from the archive")
    return setup


@lru_cache(maxsize=1)
def mutants() -> dict:
    from phase2 import divergence
    return {m["id"]: m for m in divergence.load_mutant_records()}


def mutant_build(target_id: str) -> dict:
    frozen = c.read_json(MUTANT_HASHES)["mutants_sha256"]
    b = build(mutants()[target_id]["binary"])
    if b["sha256"] != frozen[target_id]:
        raise ArchiveError(f"{target_id}: build differs from the archive")
    return b


def _slots(cols, from_, p) -> dict:
    return {"cols": cols, "from": from_, **({"p": p} if p else {})}


def g122(only=None) -> list[dict]:
    """[{target_id, function, fold, inputs: {db_id: {q_idx: slots}}}] with every q_id checked."""
    import duckdb

    from phase3 import common as old
    rows = duckdb.execute("SELECT mutant_id, function, fold, db_id, q_idx, q_id, cols, from_, p FROM read_parquet(?) ORDER BY 1,4,5",
                          [str(G122_INPUTS)]).fetchall()
    out: dict = {}
    for mid, function, fold, db, q, q_id, cols, from_, p in rows:
        if only is not None and mid not in only:
            continue
        if old.q_id(db, cols, from_, p or None) != q_id:
            raise ArchiveError(f"q_id mismatch {db}/{q}")
        t = out.setdefault(mid, dict(target_id=mid, function=function, fold=fold, inputs={}))
        t["inputs"].setdefault(db, {})[q] = _slots(cols, from_, p)
    return list(out.values())


def d25_pool(db_id: str, expected_digest: str | None = None) -> list[dict]:
    """The archived input list of one real bug, inputs only. Results in the same file are not read."""
    from phase3.exp35.common import digest
    pool = c.read_json(D25_EVENTS / f"{db_id}.done")["pool"]
    if expected_digest and digest(pool) != expected_digest:
        raise ArchiveError(f"{db_id}: input pool digest differs from the archive")
    return [{k: s[k] for k in ("cols", "from", "p") if s.get(k)} for s in pool]


def real_builds(db_id: str) -> tuple[dict, dict]:
    """(buggy, fixed) builds of one archived bug."""
    from refsem.run_coverage import binary_for
    t = databases()[db_id]
    return build(binary_for(t["git_buggy"], t["flags"])), build(binary_for(t["git_fixed"], t["flags"]))


def d25() -> list[dict]:
    """25 development bugs missed by the six archived baselines, one per fix commit."""
    out = []
    for row in c.read_json(D25_TARGETS):
        db = row["target_id"]
        if databases()[db]["git_fixed"] != row["fix_commit"]:
            raise ArchiveError(f"{db}: fix commit differs from the archive")
        out.append(dict(target_id=db, fix_commit=row["fix_commit"], inputs={db: dict(enumerate(d25_pool(db)))}))
    return sorted(out, key=lambda x: x["target_id"])


def rebuilt_pool(db_id: str, seed: int = 20261210) -> list[dict]:
    """Inputs of one archived bug, generated again from the archived seed."""
    from phase2 import query_parts, query_pool, rescore
    t = databases()[db_id]
    fixed = str(c.REPO_ROOT / real_builds(db_id)[1]["binary"])
    pool = query_pool.build_pool(query_parts.split_query(t["query"]), t["setup"], rescore.relations_of(fixed, t["setup"]), f"{seed}/{db_id}")
    return [q.slots() for q in pool]


def other_real_bugs(n: int, seed: int) -> list[str]:
    """Development bugs outside D25, in digest order. They serve as regression candidates; whether the base pool solves
    them is measured by the run."""
    missed = {r["target_id"] for r in c.read_json(D25_TARGETS)}
    fixes = {databases()[db]["git_fixed"] for db in missed}
    rest = [db for db, t in databases().items() if db not in missed and t["git_fixed"] not in fixes]
    return sorted(rest, key=lambda db: c.digest("regression", seed, db))[:n]


def library() -> list[dict]:
    """Phase 2 templates, one entry per exact text. They were written from ten task cards that are neither in G122 nor D25.

    Templates generated in 3.5 are left out: some of their prompts showed successes of the fold used here for development.
    """
    seen: dict = {}
    for row in c.read_jsonl(KNOWN_PAIRS):
        e = seen.setdefault(row["exact_id"], dict(exact_id=row["exact_id"], struct_id=row["struct_id"], lhs=row["lhs"], rhs=row["rhs"], sources=[]))
        e["sources"].append(f"{row['source_key']}#{row['sub_idx']}")
    return [seen[k] for k in sorted(seen)]


def fingerprint(areas=OLD_AREAS) -> dict:
    """path -> SHA-256 of every old file. New OracleEvo reports and Python caches are not part of it."""
    out = {}
    for area in areas:
        root = c.REPO_ROOT / area
        for p in sorted(root.rglob("*")):
            r = c.rel(p)
            if p.is_file() and "__pycache__" not in r and not r.startswith("reports/oracleevo/"):
                out[r] = c.sha256_file(p)
    return out
