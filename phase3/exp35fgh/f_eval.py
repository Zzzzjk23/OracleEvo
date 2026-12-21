"""3.5F analysis from finished tables only: opportunities, same-input rescues, shared sides, the old witness, controls."""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from functools import lru_cache

import numpy as np
import pandas as pd

from . import cohorts as h
from . import common as c
from . import f as run
from . import rules

CATALOGS = {"F59": "F24", "F_expand": "F24_expand"}
DECIDED = (c.F1, c.F2, c.HIT)


@lru_cache(maxsize=1)
def mats() -> dict:
    return run.all_matrices()


@lru_cache(maxsize=1)
def decisions() -> pd.DataFrame:
    return run.pair_decisions(mats())


@lru_cache(maxsize=1)
def anchors() -> pd.DataFrame:
    return c.read_table(c.BUILD / "anchors.parquet").astype({"q_idx": int})


@lru_cache(maxsize=1)
def texts() -> dict:
    x = c.read_table(c.BUILD / "anchor_texts.parquet")
    return {(e, b, int(q)): (l, r) if isinstance(l, str) else why for e, b, q, why, l, r in
            x[["exact_id", "db_id", "q_idx", "reason", "text_l", "text_r"]].itertuples(index=False, name=None)}


@lru_cache(maxsize=1)
def admitted() -> dict:
    from .catalog import admission
    return {e: ok for e, (ok, _) in admission().items()}


# ---------------------------------------------------------------- single-run evidence
@lru_cache(maxsize=4)
def detail(name: str) -> dict:
    """cell -> its three runs, in run order"""
    x = c.read_table(run.ROOT / f"details_{name}.parquet").sort_values([*c.CELL, "run"])
    return {k: g.to_dict("records") for k, g in x.astype({"q_idx": int}).groupby(c.CELL)}


def stable(runs: list, want: str) -> bool:
    """Both forward runs give `want`, and every side returns the same rows both times."""
    a, b = [r for r in runs if r["order"] == "forward"]
    return a["outcome"] == b["outcome"] == want and all(a[f"hash_{s}"] == b[f"hash_{s}"] and a[f"hash_{s}"] is not None for s in ("ref_l", "ref_r", "mut_l", "mut_r"))


def backward_same(runs: list, want: str) -> bool:
    return all(r["outcome"] == want for r in runs if r["order"] == "backward")


def fixed_side(e0_runs: list, side0: int, e1_runs: list, side1: int) -> dict:
    """The shared text on both programs, in both forward runs of both pairs. It must deviate and stay the same everywhere."""
    s = "lr"
    ref = {r[f"hash_ref_{s[i]}"] for runs, i in ((e0_runs, side0), (e1_runs, side1)) for r in runs if r["order"] == "forward"}
    mut = {r[f"hash_mut_{s[i]}"] for runs, i in ((e0_runs, side0), (e1_runs, side1)) for r in runs if r["order"] == "forward"}
    ok = len(ref) == 1 and len(mut) == 1 and None not in ref | mut
    return dict(shared_stable=ok, shared_deviates=ok and ref != mut)


# ---------------------------------------------------------------- every (start, other relation)
@lru_cache(maxsize=8)
def rescue(catalog: str, scope: str) -> pd.DataFrame:
    """One row per start cell and other template of the catalog. `scope` names the matrices the strict rule runs on."""
    group = mats()[scope]
    base = "F5B" if scope == "F5B" else "F24"
    cat = c.read_table(c.BUILD / "catalog.parquet")
    struct = {e: s for e, s in zip(cat.exact_id, cat.struct_id)}
    struct.update(h.structs())
    everything = sorted(cat[cat.in_f59.astype(bool)].exact_id) if catalog == "F59" else None
    d = decisions()
    d = d[d.scope == scope]
    verdict = {(t, e): x for t, e, x in d[["target_id", "exact_id", "exit"]].itertuples(index=False, name=None)}
    conf, _ = run.answers()
    side = c.read_table(c.BUILD / "shared_support.parquet")
    side = side[side.scope == {"F24": "F24" if catalog == "F59" else "F24_expand", "F5B": "F5B"}[base]]
    sides = {(a, b, t, db, int(q)): (int(x), int(y)) for a, b, t, db, q, x, y in
             side[["e0", "e1", "target_id", "db_id", "q_idx", "side_e0", "side_e1"]].itertuples(index=False, name=None)}
    start, other, text, ok = detail("start"), detail("other"), texts(), admitted()
    a = anchors()
    a = a[(a.scope == base) & (a.gclean | (not scope.endswith("_clean")))]
    rows = []
    for t, g in a.groupby("target_id"):
        if t not in group:
            continue
        mat = group[t]
        col = {(str(b), int(q)): j for j, (b, q) in enumerate(zip(mat.db, mat.q))}
        for e0, b, q in g[["exact_id", "db_id", "q_idx"]].itertuples(index=False, name=None):
            runs0 = start[e0, t, b, q]
            steady, back = stable(runs0, "F2"), backward_same(runs0, "F2")
            p0, code = text[e0, b, q], mat.code[:, col[b, q]]
            for e1, k in zip(mat.cands, code):
                if e1 == e0:
                    continue
                p1 = text[e1, b, q]
                why = "not_admitted" if not ok[e1] else p1 if isinstance(p1, str) else "same_expanded_pair" if rules.same_pair(p0, p1) else None
                here = conf.get((e1, t, b, q)) if k == c.HIT else None
                status = rules.rescue_status(int(k), verdict[t, e1], here, steady, why is None)
                s = sides.get((e0, e1, t, b, q))
                row = dict(target_id=t, db_id=b, q_idx=q, e0=e0, e1=e1, reason=why, outcome=None if k == c.NOT_MEASURED else c.LABELS[int(k)], pair_exit=verdict[t, e1],
                           confirmed_here=here, start_stable=steady, start_backward=back, status=status, side_e0=None if s is None else s[0], side_e1=None if s is None else s[1],
                           same_struct=None if not isinstance(struct.get(e0), str) or not isinstance(struct.get(e1), str) else struct[e0] == struct[e1],
                           shared_stable=None, shared_deviates=None)
                if status == "rescued" and s is not None:
                    row.update(fixed_side(runs0, s[0], other[e1, t, b, q], s[1]))
                rows.append(row)
    if everything is not None and any(mats()[scope][t].cands != everything for t in group):
        raise ValueError("the F59 matrix does not hold all 59 relations")
    out = pd.DataFrame(rows).assign(catalog=catalog, scope=scope)
    return out.astype({"side_e0": "Int64", "side_e1": "Int64", "same_struct": "boolean", "confirmed_here": "boolean", "shared_stable": "boolean", "shared_deviates": "boolean"})


def all_rescue() -> pd.DataFrame:
    return pd.concat([rescue("F59", "F24"), rescue("F_expand", "F24_expand"), rescue("F59", "F5B"), rescue("F59", "F24_clean"), rescue("F_expand", "F24_expand_clean")], ignore_index=True)


def cross(x: pd.DataFrame) -> set:
    """(target, e0, e1) whose shared side holds on two different setups."""
    s = c.read_json(c.BUILD / "setup_hashes.json")
    y = x[(x.status == "rescued") & x.shared_deviates.fillna(False).astype(bool)]
    n = y.assign(setup=y.db_id.map(s)).groupby(["target_id", "e0", "e1"]).setup.nunique()
    return set(n[n >= 2].index)


@lru_cache(maxsize=1)
def alarms() -> dict:
    """relation -> (databases it was measured on, inputs where the reference itself breaks it), over every F target and the archived C cells.

    The reference side does not depend on the target, so a misfire seen for one target is a misfire for all.
    """
    from phase3.exp35de import data as d
    seen, bad = defaultdict(set), defaultdict(set)
    for group in (d.g122(), *(mats()[k] for k in ("F24", "F24_expand", "F5B"))):
        for m in group.values():
            dbs = sorted(set(m.db))
            for e, code in zip(m.cands, m.code):
                seen[e].update(dbs)
                bad[e].update((str(m.db[j]), int(m.q[j])) for j in np.nonzero(code == c.ALARM)[0])
    return {e: (len(seen[e]), bad[e]) for e in seen}


# ---------------------------------------------------------------- tables
def population() -> pd.DataFrame:
    return h.population().set_index("target_id")


def views() -> dict:
    """Named subsets of the main queue. The old witness is dropped only as a replacement, never as a start."""
    f4 = set(h.f4_targets())
    main, more, clean = rescue("F59", "F24"), rescue("F_expand", "F24_expand"), rescue("F59", "F24_clean")
    old = main.e1.str.startswith(c.OLD_WITNESS_PREFIX)
    return {"F24": (main, h.f24_targets()), "F4": (main[main.target_id.isin(f4)], f4), "other_20": (main[~main.target_id.isin(f4)], h.f24_targets() - f4),
            "without_old_witness": (main[~old], h.f24_targets()), "Gclean": (clean, set(clean.target_id)),
            "other_structure": (main[main.same_struct.eq(False).fillna(False)], h.f24_targets()), "F_expand": (more, h.f24_targets()),
            "F_expand_never_misfires": (more[~more.e1.map(lambda e: bool(alarms()[e][1]))], h.f24_targets()), "F_expand_Gclean": (rescue("F_expand", "F24_expand_clean"), h.f24_targets()),
            "F5B": (rescue("F59", "F5B"), set(h.f5b_pairs().target_id)),
            "F5B_without_c93ada_starts": (rescue("F59", "F5B").query("not e0.str.startswith(@c.B2_TEMPLATE_PREFIX)", engine="python"), set(h.f5b_pairs().target_id))}


def headline(x: pd.DataFrame, targets: set) -> dict:
    """Opportunities first, then successes. Every key and every target counts once."""
    p = population()
    n = lambda y, k=c.K: int(len(y[k].drop_duplicates()))  # noqa: E731
    comparable = x[x.status != "no_comparable"]
    decided = comparable[comparable.outcome.isin([c.LABELS[k] for k in DECIDED])]
    side, win, raw = comparable[comparable.side_e0.notna()], x[x.status == "rescued"], comparable[comparable.outcome == "Hit"]
    fixed = win[win.shared_deviates.fillna(False).astype(bool)]
    repeated = cross(x)
    both = win[win.side_e0.isna()]
    got = sorted(set(win.target_id))
    return dict(targets=len(targets), start_cells=n(x, ["e0", *c.K]), keys=n(x), comparable_keys=n(comparable), comparable_targets=comparable.target_id.nunique(),
                decided_keys=n(decided), shared_keys=n(side), shared_targets=side.target_id.nunique(), raw_hit_keys=n(raw), raw_hit_targets=raw.target_id.nunique(),
                rescued_targets=len(got), rescued_targets_high=x[x.status.isin(["rescued", "undecided"])].target_id.nunique(), rescued_binaries=p.binary_sha.reindex(got).nunique(), rescued_functions=p.function.reindex(got).nunique(), rescued_keys=n(win),
                rescued_relations=win.e1.nunique(), rescued_keys_backward_same=n(win[win.start_backward]), fixed_side_targets=fixed.target_id.nunique(),
                fixed_side_functions=p.function.reindex(sorted(set(fixed.target_id))).nunique(), fixed_side_keys=n(fixed), both_sides_changed_keys=n(both),
                cross_database_targets=len({t for t, _, _ in repeated}), cross_database_pairs=len(repeated))


def support() -> pd.DataFrame:
    """Opportunity counts with the reasons that leave a (start, other relation) without a comparison."""
    rows = []
    for name, (x, targets) in views().items():
        rows.append(dict(view=name, **headline(x, targets), triples=len(x), **{f"triples_{k}": int((x.reason == k).sum()) for k in
                                                                               ("not_admitted", "missing_slot", "invalid_sql", "same_expanded_pair")}))
    return pd.DataFrame(rows)


def by_target() -> pd.DataFrame:
    """Why each target is or is not rescued: the best status over its keys, and the key counts of every status."""
    p, rows = population(), []
    for name in ("F24", "F_expand", "F5B"):
        x, targets = views()[name]
        repeated = cross(x)
        for t in sorted(targets):
            g = x[x.target_id == t]
            best = g.groupby(c.K).status.agg(rules.best_status).value_counts() if len(g) else Counter()
            win = g[g.status == "rescued"]
            fixed = win[win.shared_deviates.fillna(False).astype(bool)]
            rows.append(dict(view=name, target_id=t, function=p.function[t], binary=p.binary_sha[t][:12], fold=int(p.fold[t]), in_f4=t in h.f4_targets(),
                             keys=len(g[c.K].drop_duplicates()), databases=g.db_id.nunique(), best=rules.best_status(g.status) if len(g) else "no_comparable",
                             **{f"keys_{s}": int(best.get(s, 0)) for s in rules.RESCUE_ORDER}, relations=";".join(sorted({e[:12] for e in win.e1})),
                             fixed_side_keys=len(fixed[c.K].drop_duplicates()), fixed_side_relations=";".join(sorted({e[:12] for e in fixed.e1})),
                             cross_database_pairs=sum(k[0] == t for k in repeated)))
    return pd.DataFrame(rows)


def shared() -> pd.DataFrame:
    """Shared-side support before successes, per target and catalog."""
    rows = []
    for name in ("F24", "F_expand", "F5B", "Gclean"):
        x, _ = views()[name]
        repeated = cross(x)
        for t, g in x[x.side_e0.notna() & x.status.ne("no_comparable")].groupby("target_id"):
            hit = g[g.outcome == "Hit"]
            win = g[g.status == "rescued"]
            fixed = win[win.shared_deviates.fillna(False).astype(bool)]
            rows.append(dict(view=name, target_id=t, shared_keys=len(g[c.K].drop_duplicates()), shared_triples=len(g), relations=g.e1.nunique(),
                             **{f"triples_{k}": int((g.outcome == k).sum()) for k in c.LABELS[2:]}, raw_hit_keys=len(hit[c.K].drop_duplicates()),
                             rescued_keys=len(win[c.K].drop_duplicates()), side_not_fixed=len(win) - len(fixed), fixed_side_keys=len(fixed[c.K].drop_duplicates()),
                             fixed_side_databases=fixed.db_id.nunique(), cross_database_pairs=sum(k[0] == t for k in repeated)))
    return pd.DataFrame(rows, columns=["view", "target_id", "shared_keys", "shared_triples", "relations", *(f"triples_{k}" for k in c.LABELS[2:]), "raw_hit_keys", "rescued_keys",
                                       "side_not_fixed", "fixed_side_keys", "fixed_side_databases", "cross_database_pairs"])


def relations() -> pd.DataFrame:
    """Which targets each successful relation rescues, so one relation's hundreds of keys stay one relation."""
    rows = []
    cat = c.read_table(c.BUILD / "catalog.parquet").set_index("exact_id")
    shown = c.read_table(c.BDE / "cards.parquet").exact_id.value_counts()
    for name in ("F24", "F_expand", "F5B"):
        x, _ = views()[name]
        for e, g in x[x.outcome.eq("Hit") & x.status.ne("no_comparable")].groupby("e1"):
            win = g[g.status == "rescued"]
            rows.append(dict(view=name, relation=e, raw_hit_targets=g.target_id.nunique(), raw_hit_keys=len(g[c.K].drop_duplicates()), rescued_targets=win.target_id.nunique(),
                             rescued_keys=len(win[c.K].drop_duplicates()), rescued_functions=";".join(sorted(set(population().function.reindex(win.target_id)))),
                             start_templates=win.e0.nunique(), databases_measured=alarms()[e][0], reference_misfires=len(alarms()[e][1]),
                             misfire_databases=";".join(sorted({b for b, _ in alarms()[e][1]})), cards_showing_it=int(shown.get(e, 0)), source=cat.sources[e], lhs=cat.lhs[e], rhs=cat.rhs[e], exits=json.dumps({t: x_ for t, x_ in sorted(set(zip(g.target_id, g.pair_exit)))})))
    return pd.DataFrame(rows, columns=["view", "relation", "raw_hit_targets", "raw_hit_keys", "rescued_targets", "rescued_keys", "rescued_functions", "start_templates", "databases_measured",
                                       "reference_misfires", "misfire_databases", "cards_showing_it", "source", "lhs", "rhs", "exits"])


def replay() -> pd.DataFrame:
    """F0: from the old preselected Hit through every strict rule, for the targets that had one."""
    panel = c.read_table(c.BUILD / "old_panel.parquet")
    panel["q_idx"] = panel.q_idx.astype(int)
    hit = panel[panel.old_outcome == "Hit"]
    d = decisions()
    d = d[d.scope == "F24"].set_index(["target_id", "exact_id"])
    bde = c.read_table(c.BDE / "pair_scores.parquet")
    bde = bde[bde.side == "B"].set_index(["target_id", "exact_id"])
    second = c.read_table(run.ROOT / "neutral_second.parquet")
    alone, conf = detail("old"), run.answers()[0]
    x = rescue("F59", "F24")
    start = anchors()
    start = start[start.scope == "F24"].groupby(c.K).exact_id.agg(set)
    rows = []
    for t, g in hit.groupby("target_id"):
        for e, k in g.groupby("exact_id"):
            s, b = d.loc[(t, e)], bde.loc[(t, e)]
            b = b.iloc[0] if isinstance(b, pd.DataFrame) else b
            keys = {(t, db, int(q)) for db, q in zip(k.db_id, k.q_idx)}
            one = {key: runs for key, runs in alone.items() if key[0] == e and key[1] == t}
            mat = mats()["F24"][t]
            row = mat.code[mat.rows([e])[0]]
            now = {(t, str(db), int(q)) for db, q, v in zip(mat.db, mat.q, row) if v == c.HIT}
            y = x[(x.target_id == t) & (x.e1 == e)]
            n = second[(second.target_id == t) & (second.exact_id == e)]
            rows.append(dict(target_id=t, in_f4=t in h.f4_targets(), relation=e, old_hit_keys=len(keys), start_is_same_relation=sum(e in start[i] for i in keys), still_hit_now=len(keys & now),
                             admitted=admitted()[e], hits_full_scope=int(s.n_hit), reference_alarms=int(s.n_ref_alarm), confirm_tried=int(s.n_confirm_tried), confirmed=bool(s.confirmed),
                             neutral=bool(s.neutral), neutral_queries_caught=int((n.ref_equal & n.mutant_different).sum()), exit=s["exit"], strict=bool(s.covers),
                             rescued_keys=int((y.status == "rescued").sum()), archive_confirmed=bool(b.confirmed), archive_neutral=bool(b.hardcoded), archive_covers=bool(b.covers),
                             alone_keys=len(one), alone_hit_twice=sum(stable(r, "Hit") for r in one.values()), alone_backward_hit=sum(backward_same(r, "Hit") for r in one.values()),
                             confirmed_at_key=sum(bool(conf.get((e, t, db, q))) for _, db, q in keys)))
    return pd.DataFrame(rows)


def panel_funnel() -> dict:
    """The 932 starts in the old preselected panel: what the 32 chosen relations gave on exactly these inputs."""
    panel = c.read_table(c.BUILD / "old_panel.parquet")
    by = panel.old_outcome.value_counts()
    return dict(keys=len(panel[c.K].drop_duplicates()), rows=len(panel), outcomes={str(k): int(v) for k, v in by.items()},
                keys_with_hit=len(panel[panel.old_outcome == "Hit"][c.K].drop_duplicates()), multi_mapped=int((panel.n_mappings > 1).sum()))


def background() -> tuple[pd.DataFrame, dict]:
    """Is an F2 input a better place to look than a matched F1 input of the same target, start template and database?"""
    ctl = c.read_table(c.BUILD / "control_inputs.parquet")
    d = decisions()
    d = d[d.scope == "F24"]
    strict = {(t, e) for t, e in d[d.covers][["target_id", "exact_id"]].itertuples(index=False, name=None)}
    conf, ok, text = run.answers()[0], admitted(), texts()
    start, control = detail("start"), detail("control")
    rows = []
    for t, b, q, e0, q1, level in ctl[["target_id", "db_id", "q_idx", "exact_id", "control_q_idx", "match_level"]].itertuples(index=False, name=None):
        row = dict(target_id=t, db_id=b, q_idx=int(q), match_level=level)
        mat = mats()["F24"][t]
        for name, k in (("f2", q), ("f1", q1)):
            if pd.isna(k):
                continue
            k = int(k)
            col = np.nonzero((mat.db == b) & (mat.q == k))[0][0]
            p0 = text[e0, b, k]
            use = [i for i, e in enumerate(mat.cands) if e != e0 and ok[e] and isinstance(text[e, b, k], tuple) and not rules.same_pair(p0, text[e, b, k])]
            hits = [mat.cands[i] for i in use if mat.code[i, col] == c.HIT]
            row.update({f"{name}_comparable": len(use), f"{name}_decided": sum(int(mat.code[i, col]) in DECIDED for i in use), f"{name}_raw": bool(hits),
                        f"{name}_strict": any((t, e) in strict and conf[e, t, b, k] for e in hits),
                        f"{name}_label_stable": stable((start if name == "f2" else control)[e0, t, b, k], name.upper())})
        rows.append(row)
    x = pd.DataFrame(rows)
    both = x[x.match_level != "no_match"]
    get = lambda k: both[k].astype(bool)  # noqa: E731
    out = dict(pairs=len(both), unmatched=int((x.match_level == "no_match").sum()), targets=both.target_id.nunique(), levels=x.match_level.value_counts().to_dict(),
               **{f"{n}_{k}": int(get(f"{n}_{k}").sum()) for n in ("f2", "f1") for k in ("raw", "strict", "label_stable")},
               f2_only_strict=int((get("f2_strict") & ~get("f1_strict")).sum()), f1_only_strict=int((~get("f2_strict") & get("f1_strict")).sum()),
               f2_targets_strict=both[get("f2_strict")].target_id.nunique(), f1_targets_strict=both[get("f1_strict")].target_id.nunique(),
               f2_comparable_mean=float(both.f2_comparable.mean()), f1_comparable_mean=float(both.f1_comparable.mean()))
    return x, out


def controls() -> pd.DataFrame:
    """Scoring controls on the 31 archived raw-hit pairs, and the F2 against F1 comparison."""
    t = c.read_table(run.ROOT / "controls.parquet")
    rows = []
    for name in ("strict", "ref_veto", "neutral"):
        g = t[t.archived_exit == name]
        rows.append(dict(check=f"archived_{name}_pairs", n=len(g), same_verdict=int((g["exit"] == name).sum()), cells=int(g.cells.sum()), cells_different=int(g.cells_different.sum()),
                         targets=g.target_id.nunique()))
    _, b = background()
    for k in ("raw", "strict", "label_stable"):
        rows.append(dict(check=f"f2_against_f1_{k}", n=b["pairs"], f2=b[f"f2_{k}"], f1=b[f"f1_{k}"], targets=b["targets"]))
    rows.append(dict(check="f2_against_f1_discordant_strict", n=b["pairs"], f2=b["f2_only_strict"], f1=b["f1_only_strict"], targets=b["targets"]))
    rows.append(dict(check="f2_without_f1_match", n=b["unmatched"]))
    s = detail("start")
    rows.append(dict(check="start_cells_f2_twice", n=len(s), same_verdict=sum(stable(v, "F2") for v in s.values())))
    rows.append(dict(check="start_cells_f2_backward", n=len(s), same_verdict=sum(backward_same(v, "F2") for v in s.values())))
    return pd.DataFrame(rows)


def expansion() -> pd.DataFrame:
    """What the extra relations and the B2 queue add, next to F59."""
    tasks = c.read_table(c.BUILD / "expand_tasks.parquet")
    s = support().set_index("view")
    rows = []
    for name in ("F24", "F_expand", "F5B", "F5B_without_c93ada_starts"):
        rows.append(dict(view=name, **{k: s.at[name, k] for k in ("targets", "keys", "comparable_keys", "shared_keys", "shared_targets", "raw_hit_keys", "raw_hit_targets",
                                                                 "rescued_targets", "rescued_functions", "rescued_keys", "fixed_side_targets", "fixed_side_keys", "cross_database_targets")}))
    ok = admitted()
    rows[1].update(planned_pairs=len(tasks), admitted_pairs=int(tasks.exact_id.map(ok).sum()), planned_targets=tasks.target_id.nunique())
    first, more = (set(views()[n][0].query("status == 'rescued'").target_id) for n in ("F24", "F_expand"))
    rows[1]["targets_only_here"] = len(more - first)
    return pd.DataFrame(rows)


def exits() -> pd.DataFrame:
    """Where the (relation, target) pairs of each scope end in the strict rules."""
    d = decisions()
    x = d.groupby(["scope", "exit"]).agg(pairs=("target_id", "size"), targets=("target_id", "nunique")).reset_index()
    return x


def result() -> dict:
    """The primary number and the facts the decision table reads."""
    x, targets = views()["F24"]
    n = headline(x, targets)
    more = headline(*views()["F_expand"])
    return dict(F=n["rescued_targets"] / n["targets"], main=n, expand=more, expand_never_misfires=headline(*views()["F_expand_never_misfires"]), f4=headline(*views()["F4"]), gclean=headline(*views()["Gclean"]), f5b=headline(*views()["F5B"]),
                old_panel=panel_funnel(), background=background()[1],
                raw_hit_pair_exits=decisions().query("scope == 'F24' and n_hit > 0")["exit"].value_counts().to_dict())
