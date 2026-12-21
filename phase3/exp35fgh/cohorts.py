"""Frozen groups: population table, F24 / F4 / F5B starting points, G14 / G5V / G7T, and the exact-template catalog.

Reads archived results only. Nothing here looks at a new F, G or H outcome.
"""
from __future__ import annotations

from functools import lru_cache

import numpy as np
import pandas as pd

from . import common as c

ANCHOR_COLS = "exact_id, target_id, db_id, q_idx::integer q_idx, trace_tier"


@lru_cache(maxsize=1)
def targets() -> pd.DataFrame:
    from phase3.exp35de import data as d
    return d.targets()


@lru_cache(maxsize=1)
def pair_table() -> pd.DataFrame:
    x = c.read_table(c.R35 / "candidate_target.parquet")
    return x[(x.cohort == "G122") & (x.variant == "main")].reset_index(drop=True)


@lru_cache(maxsize=1)
def population() -> pd.DataFrame:
    """One row per target: highest archived stage, location mapping, applicability and the F/G/H groups."""
    t = targets()
    f1 = pd.read_csv(c.RDE / "e_f1_targets.csv").set_index("target_id")
    back = pd.read_csv(c.RDE / "e_background_reach.csv").set_index("target_id")
    total = pair_table().groupby("target_id")[["n_hit", "n_F2", "covers"]].sum().reindex(t.index)
    stage = pd.Series(np.select([total.covers > 0, total.n_hit > 0, total.n_F2 > 0], ["strict", "raw_hit_rejected", "F2"], "F1"), t.index)
    never = f1.state.eq("never_reached_full_scan") & f1.scan_N.eq(f1.defined_cells) & f1.scan_U.eq(0)
    outside = t.function.isin(c.OUTSIDE_FUNCTIONS)
    rows = []
    for m, x in t.iterrows():
        group, why = None, None
        if outside[m]:
            why = "only executed by DELETE, INSERT/UPDATE or CREATE TABLE"
        elif m in f1.index and never[m]:
            if back.old_reached[m]:
                group, why = "G7T", "never reached by this round's candidates, reached by an archived old text"
            elif x.function == "allocateIndexInfo":
                group, why = "G5V", "never reached, only used for virtual table planning"
            else:
                group, why = "G14", "never reached by either, ordinary read-only queries apply"
        elif m in f1.index:
            why = "location mapping unknown" if f1.state[m] == "unknown_mapping" else "reached, output never changed"
        else:
            why = "archived stage " + stage[m]
        rows.append(dict(target_id=m, function=x.function, fold=int(x.fold), binary_sha=x.binary, archived_stage=stage[m],
                         location_mapping="unreliable" if x.cont_logic else "reliable", n_count_slots=int(x.n_slots),
                         applicable=not outside[m], f_group="F24" if m in f24_targets() else None, g_group=group, g_reason=why))
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- F
@lru_cache(maxsize=1)
def f24_pairs() -> pd.DataFrame:
    x = pair_table()
    x = x[x.target_id.map(targets().function).isin(c.F24_FUNCTIONS) & x.n_ref_alarm.eq(0) & x.n_F2.gt(0)]
    return x[c.X].reset_index(drop=True)


@lru_cache(maxsize=1)
def f24_targets() -> frozenset:
    return frozenset(f24_anchors().target_id)


@lru_cache(maxsize=1)
def f24_anchors() -> pd.DataFrame:
    """All archived F2 cells (fully recorded, so no F1 sampling weight) of the 666 start pairs."""
    ev = c.sql_table(c.BDE / "trace/trace_sample.parquet", ANCHOR_COLS, "domain='C' and outcome='F2'") if not _arrow() else _trace("C")
    ev = ev.merge(f24_pairs(), on=c.X, validate="many_to_one")
    return ev.sort_values(c.CELL, ignore_index=True)


def _arrow() -> bool:
    from phase3.exp35 import score
    return score.USE_ARROW


def _trace(domain: str) -> pd.DataFrame:
    x = c.read_table(c.BDE / "trace/trace_sample.parquet", [*c.CELL, "trace_tier", "domain", "outcome"])
    return x[(x.domain == domain) & (x.outcome == "F2")].drop(columns=["domain", "outcome"]).astype({"q_idx": int})


@lru_cache(maxsize=1)
def f4_targets() -> tuple:
    x = pd.read_csv(c.RDE / "d2_old_panel_by_target.csv")
    return tuple(sorted(x[(x.group == "F2_no_hit") & (x.rule == "exact") & (x.inputs_with_difference > 0)].target_id))


@lru_cache(maxsize=1)
def b2_members() -> pd.DataFrame:
    """Five history arms on targets that were never on any card, both as B2 and as held-out C, with pair scores."""
    b = c.read_table(c.BDE / "bands.parquet")
    b = b[(b.band == "B2") & b.never_card_binary.astype(bool)]
    m = c.read_table(c.BDE / "membership.parquet", ["origin_fold", "rep", "arm", "slot", "band", "target_id", "exact_id", "eligible"])
    m = m[m.eligible.astype(bool) & m.band.isin(["B2", "C"]) & m.target_id.isin(b.target_id)].copy()
    m["side"] = m.band.str[0]
    s = c.read_table(c.BDE / "pair_scores.parquet")
    return m.merge(s[s.side.isin(["B", "C"])].drop(columns=["scope_id", "protocol"]), on=["side", *c.X], how="left", validate="many_to_one")


@lru_cache(maxsize=1)
def f5b_pairs() -> pd.DataFrame:
    m = b2_members()
    m = m[m.arm.isin(c.HIST) & ((m.n_hit + m.n_F2) > 0)]
    ids = set(m[m.band == "B2"].target_id) - set(m[m.band == "C"].target_id)
    return m[(m.band == "B2") & m.target_id.isin(ids)][c.X].drop_duplicates().sort_values(c.X, ignore_index=True)


@lru_cache(maxsize=1)
def f5b_anchors() -> pd.DataFrame:
    ev = c.sql_table(c.BDE / "trace/trace_sample.parquet", ANCHOR_COLS, "domain='B2' and outcome='F2'") if not _arrow() else _trace("B2")
    return ev.merge(f5b_pairs(), on=c.X, validate="many_to_one").sort_values(c.CELL, ignore_index=True)


# ---------------------------------------------------------------- inputs
@lru_cache(maxsize=1)
def inputs() -> pd.DataFrame:
    x = c.read_table(c.B35 / "private/g122_inputs.parquet").rename(columns={"mutant_id": "target_id"})
    return x.sort_values(c.K, ignore_index=True)


@lru_cache(maxsize=1)
def card_dbs() -> frozenset:
    return frozenset(c.read_table(c.BDE / "cards.parquet", ["db_id"]).db_id)


@lru_cache(maxsize=1)
def slots() -> dict:
    """(db_id, q_idx) -> slot strings for every G122 input, with the q_id check of 3.5."""
    from phase3.exp35 import score
    x = inputs().drop_duplicates(["db_id", "q_idx"])
    return {(str(r.db_id), int(r.q_idx)): score._slots(r) for r in x.itertuples()}


# ---------------------------------------------------------------- templates
@lru_cache(maxsize=1)
def known() -> pd.DataFrame:
    x = pd.DataFrame(c.read_jsonl(c.R35 / "known_pairs.jsonl"))
    return x.sort_values(["source_key", "sub_idx"], ignore_index=True)


@lru_cache(maxsize=1)
def validation() -> pd.DataFrame:
    return c.read_table(c.R35 / "validation.parquet")


@lru_cache(maxsize=1)
def portfolios() -> dict:
    """(fold, rep, arm) -> eligible exact ids in slot order. Empty slots are not refilled."""
    from phase3.exp35de import data as d
    return {tuple(map(_plain, k)): list(v) for k, v in d.portfolios().items()}


def _plain(x):
    return int(x) if isinstance(x, (int, np.integer)) else str(x)


def fold_pool(fold: int) -> list:
    return sorted({e for (f, _, _), ids in portfolios().items() if f == fold for e in ids})


@lru_cache(maxsize=1)
def success_cards() -> pd.DataFrame:
    x = c.read_table(c.BDE / "cards.parquet")
    return x[x.side == "hit"].sort_values(["fold", "rep", "card"], ignore_index=True)


@lru_cache(maxsize=1)
def copy_templates() -> pd.DataFrame:
    """Design 5.1: card order, first template of each structure, chosen before validation and without the target."""
    x = success_cards()
    key = x.struct_id.where(x.struct_id.notna(), x.exact_id)
    y = x.assign(structure=key).drop_duplicates(["fold", "rep", "structure"])
    return y.assign(place=y.groupby(["fold", "rep"]).cumcount())[["fold", "rep", "place", "card", "exact_id", "struct_id", "lhs", "rhs"]].reset_index(drop=True)


def copy_subsets() -> list:
    """[(fold, rep, index, five exact ids, weight)], all unordered five-subsets without replacement."""
    from itertools import combinations
    out = []
    for (f, r), g in copy_templates().groupby(["fold", "rep"]):
        sets = list(combinations(g.exact_id.tolist(), c.FROZEN["h"]["copy_slots"]))
        out += [(int(f), int(r), i, s, 1 / len(sets)) for i, s in enumerate(sets)]
    return out


@lru_cache(maxsize=1)
def catalog() -> pd.DataFrame:
    """Every exact template of this round with its text, structure, roles and where the admission evidence comes from."""
    k = known()
    v = validation()
    ok = v[v.eligible.astype(bool)].drop_duplicates("exact_id").set_index("exact_id")
    panel, card = set(k[k.in_panel32].exact_id), set(k[k.in_card187].exact_id)
    copies = copy_templates().drop_duplicates("exact_id").set_index("exact_id")
    first = k.drop_duplicates("exact_id").set_index("exact_id")
    rows = []
    for e in sorted(set(ok.index) | panel | card | set(copies.index)):
        src = ok.loc[e] if e in ok.index else first.loc[e]
        struct = src.struct_id if src.struct_status == "ok" else None
        rows.append(dict(exact_id=e, lhs=src.lhs, rhs=src.rhs, struct_id=struct, in_f59=e in panel, in_expand=e in card - panel,
                         in_copy=e in copies.index, in_generated=e in ok.index,
                         sources=";".join(f"{a}#{int(b)}" for a, b in k[k.exact_id == e][["source_key", "sub_idx"]].itertuples(index=False)),
                         evidence="slot_validation" if e in ok.index else "to_validate"))
    return pd.DataFrame(rows)


@lru_cache(maxsize=1)
def templates() -> dict:
    x = c.read_table(c.BUILD / "catalog.parquet") if (c.BUILD / "catalog.parquet").exists() else catalog()
    return {e: (a, b) for e, a, b in zip(x.exact_id, x.lhs, x.rhs)}


@lru_cache(maxsize=1)
def structs() -> dict:
    x = c.read_table(c.BUILD / "catalog.parquet") if (c.BUILD / "catalog.parquet").exists() else catalog()
    return {e: (None if pd.isna(s) else s) for e, s in zip(x.exact_id, x.struct_id)}
