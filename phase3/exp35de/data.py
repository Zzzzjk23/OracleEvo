"""Frozen inputs as small in-memory objects, and candidate x input outcome matrices per target."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
import pandas as pd

from . import common as c


@dataclass
class Mat:
    """Rows are sorted exact_ids, columns are inputs sorted by (db_id, q_idx). Values are outcome codes."""
    target: str
    cands: list
    db: np.ndarray
    q: np.ndarray
    code: np.ndarray

    def rows(self, ids) -> np.ndarray:
        pos = {cid: i for i, cid in enumerate(self.cands)}
        return np.array([pos[i] for i in ids], dtype=int)

    def inputs(self, mask) -> "Mat":
        return Mat(self.target, self.cands, self.db[mask], self.q[mask], self.code[:, mask])


@lru_cache(maxsize=1)
def targets() -> pd.DataFrame:
    e = pd.read_csv(c.R35 / "eligibility.csv")
    t = e[e.status.eq("G122")].set_index("target_id").sort_index()
    binary = c.read_json(c.R3 / "freeze.json")["mutants_sha256"]
    meta = c.read_table(c.B3 / "tables/mutants.parquet").set_index("mutant_id")
    return pd.DataFrame(dict(function=t.function, fold=t.fold.astype(int), binary=[binary[m] for m in t.index],
                             cont_logic=meta.loc[t.index].cont_logic.astype(bool), n_slots=meta.loc[t.index].n_slots))


@lru_cache(maxsize=1)
def batches() -> dict:
    """(fold, rep) -> list of eight cards: function, key, and the archived success and failure subpair."""
    known = {(r["source_key"], r["sub_idx"]): r for r in known_pairs()}
    out = {}
    for p in c.read_json(c.B35 / "private/plan.json")["private_training_plan"]:
        cards = []
        for j, x in enumerate(p["cards"]):
            card = dict(card=j, function=x["fn"], mutant_id=x["key"][0], db_id=x["key"][1], q_idx=int(x["key"][2]))
            for side in ("hit", "miss"):
                _, outcome, tier, oracle, sub = x[side]
                pair = known[oracle, sub]
                card[side] = dict(outcome=outcome, tier=tier, oracle=oracle, sub_idx=int(sub),
                                  exact_id=pair["exact_id"], struct_id=pair["struct_id"], lhs=pair["lhs"], rhs=pair["rhs"])
            cards.append(card)
        out[int(p["fold"]), int(p["rep"])] = cards
    return dict(sorted(out.items()))


@lru_cache(maxsize=1)
def known_pairs() -> list:
    return c.read_jsonl(c.R35 / "known_pairs.jsonl")


@lru_cache(maxsize=1)
def validation() -> pd.DataFrame:
    return c.read_table(c.R35 / "validation.parquet")


@lru_cache(maxsize=1)
def portfolios() -> dict:
    """(fold, rep, arm) -> eligible exact_ids in slot order. Invalid slots stay empty, nothing is filled in."""
    v = validation()
    out = {key: [] for key in v[["fold", "rep", "arm"]].drop_duplicates().itertuples(index=False, name=None)}
    for r in v[v.eligible].sort_values("slot").itertuples():
        out[r.fold, r.rep, r.arm].append(r.exact_id)
    if len(out) != 120 or any(len(set(x)) != len(x) for x in out.values()):
        raise ValueError("portfolio lattice")
    return out


@lru_cache(maxsize=1)
def structs() -> dict:
    """exact_id -> struct_id for generated candidates, None where the structure is unknown."""
    v = validation()
    v = v[v.eligible].drop_duplicates("exact_id")
    return {e: (s if st == "ok" else None) for e, s, st in zip(v.exact_id, v.struct_id, v.struct_status)}


def fold_pool(fold: int) -> list:
    return sorted({e for (f, _, _), ids in portfolios().items() if f == fold for e in ids})


def batch_pool(fold: int, rep: int) -> list:
    return sorted({e for (f, r, _), ids in portfolios().items() if (f, r) == (fold, rep) for e in ids})


def templates() -> dict:
    return {r["exact_id"]: (r["lhs"], r["rhs"]) for r in c.read_jsonl(c.R35 / "candidates.jsonl")}


@lru_cache(maxsize=1)
def card_dbs() -> frozenset:
    return frozenset(x["db_id"] for cards in batches().values() for x in cards)


@lru_cache(maxsize=1)
def g122_inputs() -> pd.DataFrame:
    x = c.read_table(c.B35 / "private/g122_inputs.parquet")
    return x.sort_values(c.K, ignore_index=True)


# ---------------------------------------------------------------- exposure labels
def assign_bands(cards: list, table: pd.DataFrame, binary: dict) -> dict:
    """Target -> B1, B2 or alias for one batch. Only functions on this batch's own cards count."""
    seen = {x["mutant_id"] for x in cards}
    functions = {x["function"] for x in cards}
    code = {binary[m] for m in seen}
    out = {}
    for m, r in table.iterrows():
        if r.function in functions:
            out[m] = "B1" if m in seen else "alias" if r.binary in code else "B2"
    return out


def exposure(identity, success: set, failure: set, old: set) -> str:
    """Where a candidate's template (exact or structural ID) was already visible to this batch."""
    if identity is None:
        return "unknown"
    if identity in success:
        return "success_and_failure" if identity in failure else "success_only"
    return "failure_only" if identity in failure else "other_old" if identity in old else "new"


def exposure_tables(cards: list) -> dict:
    """(success, failure, old) ID sets for one batch, by exact_id and by struct_id."""
    out = {}
    for field in ("exact_id", "struct_id"):
        old = {r[field] for r in known_pairs() if field == "exact_id" or r["struct_status"] == "ok"}
        out[field] = ({x["hit"][field] for x in cards}, {x["miss"][field] for x in cards}, old)
    return out


# ---------------------------------------------------------------- matrices
def _store(path, mats: dict) -> None:
    import io
    index = {t: dict(cands=m.cands, dbs=[str(x) for x in m.db], q=[int(x) for x in m.q]) for t, m in sorted(mats.items())}
    buf = io.BytesIO()
    np.savez_compressed(buf, **{f"m{i}": mats[t].code for i, t in enumerate(sorted(mats))})
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(buf.getvalue())
    tmp.replace(path)
    c.write_json(path.with_suffix(".json"), dict(sha256=c.sha256_file(path), index=index))


def load_mats(path) -> dict:
    meta = c.read_json(path.with_suffix(".json"))
    if c.sha256_file(path) != meta["sha256"]:
        raise ValueError(f"matrix hash mismatch: {path}")
    with np.load(path) as z:
        return {t: Mat(t, x["cands"], np.array(x["dbs"]), np.array(x["q"], dtype=int), z[f"m{i}"])
                for i, (t, x) in enumerate(sorted(meta["index"].items()))}


G122_MATS = c.BUILD / "matrices/g122.npz"
BRIDGE_MATS = c.BUILD / "matrices/bridge_gclean.npz"
OLD_MATS = c.BUILD / "matrices/old32.npz"


def empty_mat(target: str, cands: list, keys: pd.DataFrame) -> Mat:
    keys = keys.sort_values(["db_id", "q_idx"])
    return Mat(target, sorted(cands), keys.db_id.to_numpy(dtype=str), keys.q_idx.to_numpy(dtype=int),
               np.full((len(cands), len(keys)), 255, dtype=np.uint8))


def fill(mat: Mat, exact_ids, dbs, qs, outcomes) -> None:
    """Write cells by key. A cell that is written twice, or unknown to the grid, is an error."""
    col = {k: j for j, k in enumerate(zip(mat.db.tolist(), mat.q.tolist()))}
    row = {e: i for i, e in enumerate(mat.cands)}
    i = np.fromiter((row[e] for e in exact_ids), dtype=int, count=len(exact_ids))
    j = np.fromiter((col[k] for k in zip(dbs, qs)), dtype=int, count=len(dbs))
    flat = i * mat.code.shape[1] + j
    if len(np.unique(flat)) != len(flat) or (mat.code[i, j] != 255).any():
        raise ValueError(f"cell written twice: {mat.target}")
    mat.code[i, j] = np.fromiter((c.CODE[o] for o in outcomes), dtype=np.uint8, count=len(outcomes))


def complete(mat: Mat) -> Mat:
    """Missing cells stay missing: refuse to hand out a matrix with holes."""
    n = int((mat.code == 255).sum())
    if n:
        raise ValueError(f"{mat.target}: {n} unmeasured cells, locate the shard first")
    return mat


def build_g122() -> dict:
    """The 4,403,573 archived cells, checked against candidate_target.parquet pair by pair."""
    x, t = g122_inputs(), targets()
    mats, keys = {}, {m: g for m, g in x.groupby("mutant_id")}
    parts = defaultdict(list)
    for fold in range(5):
        ids = c.read_json(c.B35 / f"score/G122/candidates_fold{fold}.json")
        if ids != fold_pool(fold):
            raise ValueError("candidate dictionary order")
        for path in sorted((c.B35 / f"score/G122/events/fold={fold}").glob("*.parquet")):
            if c.sha256_file(path) != c.read_json(path.with_suffix(".done"))["sha256"]:
                raise ValueError(f"shard hash: {path}")
            e = c.read_table(path, ["cand", *c.K, "outcome"])
            for m, g in e.groupby("mutant_id"):
                parts[m].append((fold, g))
    for m, chunks in parts.items():
        ids = fold_pool(chunks[0][0])
        mat = mats[m] = empty_mat(m, ids, keys[m])
        for fold, g in chunks:
            if fold != t.fold[m]:
                raise ValueError("target crosses folds")
            fill(mat, [ids[i] for i in g.cand], g.db_id.tolist(), g.q_idx.tolist(), g.outcome.tolist())
        complete(mat)
    if set(mats) != set(t.index):
        raise ValueError("missing target matrix")
    old = c.read_table(c.R35 / "candidate_target.parquet")
    old = old[(old.cohort == "G122") & (old.variant == "main")].set_index(["target_id", "exact_id"])
    names = ["n_" + ("hit" if a == "Hit" else a) for a in c.LABELS]
    for m, mat in mats.items():
        if not np.array_equal(old.loc[m].loc[mat.cands][names].to_numpy(), counts(mat)):
            raise ValueError(f"archived pair counts differ: {m}")
    return mats


def counts(mat: Mat) -> np.ndarray:
    return np.stack([(mat.code == k).sum(1) for k in range(len(c.LABELS))], axis=1)


@lru_cache(maxsize=1)
def g122() -> dict:
    if not G122_MATS.exists():
        _store(G122_MATS, build_g122())
    return load_mats(G122_MATS)


def clean_mask(mat: Mat) -> np.ndarray:
    return ~np.isin(mat.db, sorted(card_dbs()))


@lru_cache(maxsize=1)
def six_defined() -> dict:
    x = g122_inputs()
    return {m: g.sort_values(["db_id", "q_idx"]).six_defined.to_numpy(dtype=bool) for m, g in x.groupby("mutant_id")}


# ---------------------------------------------------------------- old 32-oracle panel on the same inputs
OLD_STATUS = dict(no_slot=0, not_expanded=1, ref_unknown=c.REF_UNKNOWN, ref_mismatch=c.ALARM, mut_unknown=c.TARGET_UNKNOWN)


@lru_cache(maxsize=1)
def panel() -> list:
    return sorted(o for arm in c.read_json(c.R3 / "manifest.json")["assignments"]["panel"].values() for o in arm)


def opp_rows(mutants, in_h=None, in_r=None) -> pd.DataFrame:
    """Preselected subpair rows of the 32 archived oracles. y_any is deliberately not read."""
    import pyarrow.parquet as pq
    flt = [("mutant_id", "in", sorted(mutants)), ("setup_flag", "=", False), ("group", "!=", "baseline")]
    flt += [("in_h", "=", in_h)] if in_h is not None else []
    flt += [("in_r", "=", in_r)] if in_r is not None else []
    q = pq.read_table(c.B3 / "tables/opp.parquet", filters=flt, use_threads=True,
                      columns=[*c.K, "oracle", "chosen_pair_key", "status", "outcome"]).to_pandas()
    code = q.status.map(OLD_STATUS)
    done = q.status.eq("defined")
    q["code"] = code.where(~done, q.outcome.map(c.CODE)).astype("uint8")
    return q.drop(columns=["status", "outcome"])


@lru_cache(maxsize=1)
def old_mats() -> dict:
    if not OLD_MATS.exists():
        _store(OLD_MATS, build_old())
    return load_mats(OLD_MATS)


def build_old() -> dict:
    """Target -> Mat whose rows are the 32 oracles (preselected subpair), on exactly the G122 inputs."""
    q = opp_rows(targets().index, in_r=True)
    names = panel()
    row = {o: i for i, o in enumerate(names)}
    out = {}
    for m, mat in g122().items():
        g = q[q.mutant_id == m]
        new = Mat(m, names, mat.db, mat.q, np.full((32, len(mat.q)), 255, dtype=np.uint8))
        col = pd.Series(range(len(mat.q)), index=pd.MultiIndex.from_arrays([mat.db, mat.q]))
        j = col.reindex(pd.MultiIndex.from_arrays([g.db_id, g.q_idx])).to_numpy()
        keep = ~np.isnan(j)
        new.code[g.oracle.map(row).to_numpy()[keep], j[keep].astype(int)] = g.code.to_numpy()[keep]
        out[m] = complete(new)
    return out


@lru_cache(maxsize=1)
def old_templates() -> dict:
    """(db_id, q_idx, oracle) -> (exact_id, struct_id) of the preselected subpair: the smallest valid sub_idx
    whose pair_key is the chosen one. Unresolvable rows are absent, callers count them as unknown."""
    import pyarrow.parquet as pq
    chosen = pq.read_table(c.B3 / "tables/opp.parquet", filters=[("in_r", "=", True), ("group", "!=", "baseline"),
                           ("mutant_id", "in", sorted(targets().index))],
                           columns=["db_id", "q_idx", "oracle", "chosen_pair_key"]).to_pandas().drop_duplicates()
    chosen = chosen.dropna(subset=["chosen_pair_key"])
    parts = []
    for db in sorted(set(chosen.db_id)):
        a = c.read_table(c.B3 / f"shards/{db}/attempts.parquet", ["db_id", "q_idx", "oracle", "sub_idx", "pair_key", "instantiated"])
        parts.append(a[a.instantiated].groupby(["db_id", "q_idx", "oracle", "pair_key"], as_index=False).sub_idx.min())
    sub = pd.concat(parts).rename(columns={"pair_key": "chosen_pair_key"})
    j = chosen.merge(sub, on=["db_id", "q_idx", "oracle", "chosen_pair_key"], how="left")
    known = {(r["source_key"], r["sub_idx"]): (r["exact_id"], r["struct_id"] if r["struct_status"] == "ok" else None)
             for r in known_pairs()}
    return {(d, int(q), o): known[o, int(s)] for d, q, o, s in
            zip(j.db_id, j.q_idx, j.oracle, j.sub_idx) if not pd.isna(s) and (o, int(s)) in known}
