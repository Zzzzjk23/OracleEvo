"""3.5F execution. anchors (before the lock): start cells, old preselected pairs, shared-side support, control inputs.
controls: the 31 archived raw-hit pairs re-run from scratch, and the old witness. score: F59, F_expand, F5B, re-checks.

All stages run in the container because template instantiation needs sqlglot.
"""
from __future__ import annotations

import argparse
import json
import time
from collections import Counter, defaultdict

import numpy as np
import pandas as pd

from . import cohorts as h
from . import common as c
from . import rules

ROOT = c.BUILD / "f"
OLD_CODE = {"no_slot": "missing_slot", "not_expanded": "invalid_sql", "ref_unknown": "ref_unknown", "ref_mismatch": "ref_alarm", "mut_unknown": "target_unknown"}


# ---------------------------------------------------------------- before the lock
def expand_texts(ids, keys) -> dict:
    """(exact_id, db, q) -> two full texts, or the reason string."""
    from phase3.exp35 import score
    t, s = h.templates(), h.slots()
    return {(e, b, q): score._instantiate(t[e], s[b, q]) for e in ids for b, q in keys}


def old_panel(keys: pd.DataFrame) -> pd.DataFrame:
    """32 preselected subpairs per start input. Only chosen_pair_key is used, never y_any."""
    from phase3 import common as p3
    from phase3.exp35 import score
    ids = sorted(keys.target_id.unique())
    marks = ",".join("?" * len(ids))
    old = c.sql_table(c.B3 / "tables/opp.parquet", "mutant_id target_id, db_id, q_idx::integer q_idx, oracle, chosen_pair_key, status, outcome",
                      f'in_r and not setup_flag and "group"<>\'baseline\' and mutant_id in ({marks})', ids)
    old = old.merge(keys, on=c.K, validate="many_to_one")
    if len(old) != 32 * len(keys) or old.duplicated(c.K + ["oracle"]).any():
        raise ValueError("the old panel is not 32 rows per input")
    old["old_outcome"] = np.where(old.status == "defined", old.outcome, old.status.map(OLD_CODE))
    known = {(r.source_key, r.sub_idx): r for r in h.known().itertuples()}
    parts = []
    for db in sorted(set(old.db_id)):
        a = c.sql_table(c.B3 / f"shards/{db}/attempts.parquet", "db_id, q_idx::integer q_idx, oracle, sub_idx::integer sub_idx, pair_key::integer chosen_pair_key, orientation::integer orientation",
                        "instantiated and pair_key is not null")
        ids_ = c.sql_table(c.B3 / f"shards/{db}/pairs.parquet", "pair_key::integer chosen_pair_key, pair_id")
        parts.append(a.merge(ids_, on="chosen_pair_key", validate="many_to_one"))
    a = pd.concat(parts)
    group = ["db_id", "q_idx", "oracle", "chosen_pair_key"]
    n = a.groupby(group).sub_idx.agg(["min", "size"]).rename(columns={"min": "sub_idx", "size": "n_mappings"}).reset_index()
    n = n.merge(a, on=[*group, "sub_idx"], validate="one_to_one")
    old["chosen_pair_key"] = old.chosen_pair_key.astype("Int64")
    out = old.merge(n.astype({"chosen_pair_key": "Int64"}), on=group, how="left", validate="many_to_one")
    slots, rows = h.slots(), []
    for r in out.itertuples():
        if pd.isna(r.sub_idx):
            rows.append((None, None, None, None, None))
            continue
        k = known[r.oracle, int(r.sub_idx)]
        pair = score._instantiate((k.lhs, k.rhs), slots[r.db_id, r.q_idx])
        same = isinstance(pair, tuple) and p3.pair_id(r.db_id, *pair) == r.pair_id
        rows.append((k.exact_id, k.struct_id if k.struct_status == "ok" else None, same, *(map(c.short, pair) if isinstance(pair, tuple) else (None, None))))
    for i, name in enumerate(("exact_id", "struct_id", "pair_text_equal", "text_l", "text_r")):
        out[name] = [r[i] for r in rows]
    if not out[out.sub_idx.notna()].pair_text_equal.astype(bool).all():
        raise ValueError("an archived pair maps to another text")
    return out.drop(columns=["status", "outcome", "pair_id"]).astype({"pair_text_equal": "boolean"})


def shared_table(anchors: pd.DataFrame, ids: list, scope: str) -> pd.DataFrame:
    """Every (start, other template) with exactly one common full text, before admission and before any outcome."""
    keys = sorted(set(zip(anchors.db_id, anchors.q_idx)))
    other, start = expand_texts(ids, keys), expand_texts(sorted(set(anchors.exact_id)), keys)
    rows = []
    for e0, t, b, q in anchors[c.CELL].itertuples(index=False, name=None):
        p0 = start[e0, b, q]
        for e1 in ids:
            p1 = other[e1, b, q]
            if e1 != e0 and isinstance(p1, tuple):
                side = rules.shared_side(p0, p1)
                if side is not None:
                    rows.append((scope, e0, e1, t, b, q, *side, c.short(p0[side[0]])))
    return pd.DataFrame(rows, columns=["scope", "e0", "e1", "target_id", "db_id", "q_idx", "side_e0", "side_e1", "shared_text"])


def control_inputs(anchors: pd.DataFrame) -> pd.DataFrame:
    """One F2 start per input, matched to one input of the same target, template and database that was F1 in C."""
    from phase3.exp35de import data as d
    q = c.sql_table(c.B3 / "tables/queries.parquet", "db_id, q_idx::integer q_idx, g, p is not null has_p")
    scene = {(b, i): (g, bool(p)) for b, i, g, p in q.itertuples(index=False, name=None)}
    taken = {(t, b, i) for t, b, i in anchors[c.K].itertuples(index=False, name=None)}
    start = {}
    for (t, b, i), g in anchors.groupby(c.K):
        start[t, b, int(i)] = min(g.exact_id, key=lambda e: (c.digest("F.control.e0", t, b, int(i), e), e))
    rows = []
    for t, b, i in sorted(start, key=lambda k: (c.digest("F.control.order", *k), k)):
        e0, mat = start[t, b, i], d.g122()[t]
        row = mat.code[mat.rows([e0])[0]]
        free = [int(mat.q[j]) for j in np.nonzero((mat.db == b) & (row == c.F1))[0] if (t, b, int(mat.q[j])) not in taken]
        g, p = scene[b, i]
        level, pool = None, []
        for name, ok in (("same_g_and_predicate", lambda s: s == (g, p)), ("same_predicate", lambda s: s[1] == p), ("same_database", lambda s: True)):
            pool = [k for k in free if ok(scene[b, k])]
            if pool:
                level = name
                break
        pick = min(pool, key=lambda k: (c.digest("F.control.pick", t, b, i, k), k)) if pool else None
        if pick is not None:
            taken.add((t, b, pick))
        rows.append((t, b, i, e0, pick, level or "no_match"))
    return pd.DataFrame(rows, columns=["target_id", "db_id", "q_idx", "exact_id", "control_q_idx", "match_level"]).astype({"control_q_idx": "Int64"})


def stage_anchors() -> dict:
    if (c.RESULTS / "design_lock.json").exists():
        raise SystemExit("the design lock exists, the start set can no longer change")
    cat = c.read_table(c.BUILD / "catalog.parquet")
    f59, more = sorted(cat[cat.in_f59.astype(bool)].exact_id), sorted(cat[cat.in_expand.astype(bool)].exact_id)
    a, b = h.f24_anchors(), h.f5b_anchors()
    clean = h.card_dbs()
    both = pd.concat([a.assign(scope="F24"), b.assign(scope="F5B")], ignore_index=True)
    texts = {}
    for scope, g in both.groupby("scope"):
        texts.update(expand_texts(sorted(set(g.exact_id)), sorted(set(zip(g.db_id, g.q_idx)))))
    pair = [texts[k] for k in both[["exact_id", "db_id", "q_idx"]].itertuples(index=False, name=None)]
    both = both.assign(text_l=[c.short(p[0]) for p in pair], text_r=[c.short(p[1]) for p in pair], old_outcome="F2", old_pair_alarms=0,
                       gclean=~both.db_id.isin(clean), in_f4=both.target_id.isin(h.f4_targets()))
    c.write_table(c.BUILD / "anchors.parquet", both, ["scope", *c.CELL])
    keys = a[c.K].drop_duplicates()
    panel = old_panel(keys)
    c.write_table(c.BUILD / "old_panel.parquet", panel, c.K + ["oracle"])
    hit = panel[panel.old_outcome == "Hit"]
    recheck = []
    for t, g in hit.groupby("target_id"):
        ks = sorted(zip(g.db_id, g.q_idx), key=lambda k: (c.digest("F0.recheck", t, k[0], int(k[1])), k))
        recheck += [(x, t, b_, int(q)) for b_, q in ks[:c.FROZEN["f"]["old_recheck_keys"]] for x in set(g[(g.db_id == b_) & (g.q_idx == q)].exact_id)]
    c.write_table(c.BUILD / "old_recheck.parquet", pd.DataFrame(recheck, columns=c.CELL), c.CELL)
    shared = pd.concat([shared_table(a, f59, "F24"), shared_table(a, more, "F24_expand"), shared_table(b, f59, "F5B")], ignore_index=True)
    c.write_table(c.BUILD / "shared_support.parquet", shared, ["scope", "e0", "e1", "target_id", "db_id", "q_idx"])
    size = h.inputs().groupby("target_id").size()
    tasks = shared[shared.scope == "F24_expand"][["target_id", "e1"]].drop_duplicates().rename(columns={"e1": "exact_id"})
    c.write_table(c.BUILD / "expand_tasks.parquet", tasks, c.X)
    ctl = control_inputs(a)
    c.write_table(c.BUILD / "control_inputs.parquet", ctl, c.K)
    keys_all = sorted(set(zip(both.db_id, both.q_idx)) | {(b_, int(q)) for b_, q in ctl[["db_id", "control_q_idx"]].dropna().itertuples(index=False, name=None)})
    got = expand_texts(sorted({*f59, *more, *both.exact_id}), keys_all)
    c.write_table(c.BUILD / "anchor_texts.parquet", pd.DataFrame(
        [(*k, *((None, c.short(p[0]), c.short(p[1])) if isinstance(p, tuple) else (p, None, None))) for k, p in got.items()],
        columns=["exact_id", "db_id", "q_idx", "reason", "text_l", "text_r"]), ["exact_id", "db_id", "q_idx"])
    from phase2 import divergence
    c.write_json(c.BUILD / "setup_hashes.json", {b_: c.text_digest(*divergence._targets()[b_]["setup"]) for b_ in sorted(set(both.db_id))})
    s = shared[shared.scope == "F24"]
    got = dict(anchor_events=len(a), keys=len(keys), targets=a.target_id.nunique(), pairs=len(h.f24_pairs()), start_templates=a.exact_id.nunique(),
               f5b_events=len(b), f5b_keys=len(b[c.K].drop_duplicates()), f5b_pairs=len(h.f5b_pairs()),
               clean_keys=int((~keys.db_id.isin(clean)).sum()), clean_targets=keys[~keys.db_id.isin(clean)].target_id.nunique(),
               old_hit_keys=len(hit), old_hit_keys_f4=int(hit.target_id.isin(h.f4_targets()).sum()), old_hit_targets=hit.target_id.nunique(),
               old_hit_exact=sorted(set(hit.exact_id)), old_multi_mapped=int((panel.n_mappings > 1).sum()), old_recheck=len(recheck),
               f59_shared_keys=len(s[c.K].drop_duplicates()), f59_shared_targets=s.target_id.nunique(),
               expand_shared_keys=len(shared[shared.scope == "F24_expand"][c.K].drop_duplicates()), expand_pairs=len(tasks),
               expand_targets=tasks.target_id.nunique(), expand_cells=int(size.reindex(tasks.target_id).sum()),
               control_levels=ctl.match_level.value_counts().to_dict())
    want = dict(anchor_events=4038, keys=932, targets=24, pairs=666, start_templates=108, f5b_events=917, f5b_keys=752, f5b_pairs=13,
                clean_keys=429, clean_targets=18, old_hit_keys=714, old_hit_keys_f4=558, old_hit_targets=5)
    wrong = {k: (got[k], v) for k, v in want.items() if got[k] != v}
    if wrong or len(got["old_hit_exact"]) != 1 or not got["old_hit_exact"][0].startswith(c.OLD_WITNESS_PREFIX):
        raise ValueError(f"start set differs from the design: {wrong}")
    c.write_json(c.RESULTS / "f_plan.json", got)
    return got


# ---------------------------------------------------------------- execution
def grid(targets, clean: bool = False) -> dict:
    """target -> [(db, sorted q list)] over the target's G122 (or Gclean) inputs."""
    x = h.inputs()
    x = x[x.target_id.isin(list(targets)) & ~(x.db_id.isin(h.card_dbs()) & clean)]
    out = defaultdict(list)
    for (t, b), g in x.groupby(["target_id", "db_id"]):
        out[t].append((b, sorted(int(q) for q in g.q_idx)))
    return out


def jobs_for(wanted: dict, clean: bool = False) -> dict:
    """wanted: target -> exact ids. db -> target -> [(ids, all q of that db)]."""
    out = defaultdict(dict)
    for t, dbs in grid(wanted, clean).items():
        if wanted[t]:
            for b, qs in dbs:
                out[b][t] = [(sorted(wanted[t]), qs)]
    return dict(out)


def wanted_cells() -> dict:
    """Run name -> (target -> ids not yet in the archived C matrix, clean scope?). F59 ignores admission so F0 is complete."""
    cat = c.read_table(c.BUILD / "catalog.parquet")
    from .catalog import admission
    ok = admission()
    f59 = sorted(cat[cat.in_f59.astype(bool)].exact_id)
    fold = h.targets().fold
    have = {f: set(h.fold_pool(f)) for f in range(5)}
    tasks = c.read_table(c.BUILD / "expand_tasks.parquet")
    more = {t: sorted(e for e in g.exact_id if ok[e][0] and e not in have[int(fold[t])]) for t, g in tasks.groupby("target_id")}
    five = sorted(set(h.f5b_pairs().target_id))
    return dict(f59=({t: [e for e in f59 if e not in have[int(fold[t])]] for t in sorted(h.f24_targets())}, False),
                expand=(more, False), f5b=({t: f59 for t in five}, True))


def matrix(run: str, targets, ids: dict, clean: bool) -> dict:
    """target -> Mat over the full scope: archived C cells plus this run's shards. A hole stays NOT_MEASURED."""
    from phase3.exp35de import data as d
    from . import engine
    new = engine.events(ROOT / "cells" / run, [*c.CELL, "outcome"])
    new = {t: g for t, g in new.groupby("target_id")}
    out = {}
    for t in targets:
        old = d.g122()[t]
        old = old.inputs(~np.isin(old.db, sorted(h.card_dbs()))) if clean else old
        rows = sorted(ids[t])
        code = np.full((len(rows), len(old.q)), c.NOT_MEASURED, dtype=np.uint8)
        mat = d.Mat(t, rows, old.db, old.q, code)
        if not clean:
            shared = [e for e in rows if e in set(old.cands)]
            if shared:
                code[mat.rows(shared)] = old.code[old.rows(shared)]
        if t in new:
            g = new[t]
            g = g[g.exact_id.isin(rows)]
            d.fill(mat, g.exact_id.tolist(), g.db_id.tolist(), [int(q) for q in g.q_idx], g.outcome.tolist())
        out[t] = mat
    return out


def all_matrices() -> dict:
    """scope -> target -> Mat. F24 (59 relations), F24_expand (admitted extra relations), F5B (Gclean), and both F24 scopes on Gclean."""
    cat = c.read_table(c.BUILD / "catalog.parquet")
    from .catalog import admission
    ok = admission()
    f59 = sorted(cat[cat.in_f59.astype(bool)].exact_id)
    tasks = c.read_table(c.BUILD / "expand_tasks.parquet")
    more = {t: sorted(e for e in g.exact_id if ok[e][0]) for t, g in tasks.groupby("target_id")}
    t24, t5 = sorted(h.f24_targets()), sorted(set(h.f5b_pairs().target_id))
    out = {"F24": matrix("f59", t24, {t: f59 for t in t24}, False), "F24_expand": matrix("expand", sorted(t for t in more if more[t]), more, False),
           "F5B": matrix("f5b", t5, {t: f59 for t in t5}, True)}
    old = sorted(h.card_dbs())
    for name in ("F24", "F24_expand"):
        out[f"{name}_clean"] = {t: m.inputs(~np.isin(m.db, old)) for t, m in out[name].items()}
    return out


def needed(mats: dict) -> tuple[set, set]:
    """First five raw Hits of every un-vetoed pair, the same-input Hits at starts and controls, and all pairs with a Hit."""
    a = c.read_table(c.BUILD / "anchors.parquet")
    ctl = c.read_table(c.BUILD / "control_inputs.parquet").dropna(subset=["control_q_idx"])
    here = {"F24": set(), "F5B": set()}
    for s, t, b, q in a[["scope", *c.K]].itertuples(index=False, name=None):
        here[s].add((t, b, int(q)))
    here["F24"] |= {(t, b, int(q)) for t, b, q in ctl[["target_id", "db_id", "control_q_idx"]].itertuples(index=False, name=None)}
    confirm, neutral = set(), set()
    for scope, group in mats.items():
        for t, mat in group.items():
            keys = [(str(b), int(q)) for b, q in zip(mat.db, mat.q)]
            for e, code in zip(mat.cands, mat.code):
                hits = np.nonzero(code == c.HIT)[0]
                if not len(hits):
                    continue
                neutral.add((e, t))
                first = rules.first_hits(code, keys, c.FROZEN["confirm_tries"])
                confirm.update((e, t, *k) for k in first)
                if first:
                    confirm.update((e, t, *keys[j]) for j in hits if (t, *keys[j]) in here[scope.split("_")[0]])
    return confirm, neutral


def stage_controls(workers: int) -> dict:
    """31 archived raw-hit pairs: every cell, confirmation and neutral check again, without any cached answer."""
    from phase2 import falsifier, oracle
    from phase3.exp35de import data as d
    from tools import canon
    from tools.run_sql import run_sql
    from . import engine
    x = h.pair_table()
    x = x[x.n_hit > 0]
    ex, slots, templates = engine.executor(), h.slots(), h.templates()
    wanted = {t: sorted(g.exact_id) for t, g in x.groupby("target_id")}
    log = dict(cells=engine.run_cells(ROOT / "cells/controls", jobs_for(wanted), templates, slots, workers))
    ev = engine.events(ROOT / "cells/controls", [*c.CELL, "outcome"])
    rows, confirm, neutral = [], set(), set()
    mats = {}
    for t, ids in wanted.items():
        old = d.g122()[t]
        mat = mats[t] = d.Mat(t, ids, old.db, old.q, engine.empty_codes(len(ids), len(old.q)))
        g = ev[ev.target_id == t]
        d.fill(mat, g.exact_id.tolist(), g.db_id.tolist(), [int(q) for q in g.q_idx], g.outcome.tolist())
        keys = [(str(b), int(q)) for b, q in zip(mat.db, mat.q)]
        for e, code in zip(ids, mat.code):
            confirm.update((e, t, *k) for k in rules.first_hits(code, keys))
            if (code == c.HIT).any():
                neutral.add((e, t))
    log["confirm"] = engine.decisions(ROOT / "controls_confirm.jsonl", "confirm", confirm, templates, slots, ex, workers)
    log["neutral"] = engine.decisions(ROOT / "controls_neutral.jsonl", "neutral", neutral, templates, slots, ex, workers)
    conf = {tuple(r[k] for k in c.CELL): r["ok"] for r in c.read_jsonl(ROOT / "controls_confirm.jsonl")}
    neut = {(r["exact_id"], r["target_id"]): r["ok"] for r in c.read_jsonl(ROOT / "controls_neutral.jsonl")}
    archived = x.set_index(["target_id", "exact_id"])
    for t, mat in mats.items():
        keys = [(str(b), int(q)) for b, q in zip(mat.db, mat.q)]
        old = d.g122()[t]
        for e, code in zip(mat.cands, mat.code):
            got = rules.decide(code, keys, {k: conf.get((e, t, *k)) for k in keys}, neut.get((e, t)))
            a = archived.loc[(t, e)]
            rows.append(dict(target_id=t, exact_id=e, cells=len(code), cells_different=int((code != old.code[old.rows([e])[0]]).sum()),
                             n_hit=got["n_hit"], n_ref_alarm=got["n_ref_alarm"], confirmed=got["confirmed"], neutral=got["neutral"],
                             exit=got["exit"], covers=got["covers"], archived_covers=bool(a.covers), archived_exit="ref_veto" if a.n_ref_alarm else
                             "not_confirmed" if not a.confirmed else "neutral" if a.hardcoded else "strict"))
    table = pd.DataFrame(rows).sort_values(c.X, ignore_index=True)
    c.write_table(ROOT / "controls.parquet", table, c.X)
    witness = [(e, t) for e, t in c.read_table(c.BUILD / "old_recheck.parquet")[["exact_id", "target_id"]].drop_duplicates().itertuples(index=False, name=None)]
    second = []
    for e, t in sorted(witness):                       # neutral rule written out again, without oracle.judge
        for text in falsifier.NEUTRAL_QUERIES:
            parts = {"cols": "zz1", "from": "zz", **({"p": "zz1 > 0"} if "WHERE" in text else {})}
            pair = [oracle.fill(s, parts) for s in templates[e]]
            if None in pair:
                continue
            out = []
            for binary in ex.binaries_for(t):
                r = run_sql(binary, [*falsifier.NEUTRAL_SETUP, *pair])
                out.append([None if r.errors[3 + i] or r.timed_out or (r.returncode or 0) < 0 else sorted(canon.rows(r.per_statement[3 + i])) for i in (0, 1)])
            mut, ref = out
            second.append(dict(exact_id=e, target_id=t, query=text, ref_equal=None not in ref and ref[0] == ref[1],
                               mutant_different=None not in mut and mut[0] != mut[1], mutant_rows=json.dumps(mut, ensure_ascii=False)))
    c.write_table(ROOT / "neutral_second.parquet", pd.DataFrame(second), ["exact_id", "target_id", "query"])
    keys = [tuple(k) for k in c.read_table(c.BUILD / "old_recheck.parquet")[c.CELL].itertuples(index=False, name=None)]
    keys = [(e, t, b, int(q)) for e, t, b, q in keys]
    engine.details(ROOT / "details_old.parquet", keys, templates, slots, ex, workers)
    log["summary"] = dict(pairs=len(table), cells=int(table.cells.sum()), cells_different=int(table.cells_different.sum()),
                          exits=table["exit"].value_counts().to_dict(), verdict_equal=int((table["exit"] == table.archived_exit).sum()),
                          strict_targets=sorted(set(table[table.covers].target_id)), neutral_second=len(second))
    log["summary"]["unstable_targets"] = shaky = {}
    for t in sorted(set(table[table.cells_different > 0].target_id)):
        shaky[t] = repeat_differs(t, wanted[t], templates, slots, workers)
    if not all(shaky.values()) or (table["exit"] != table.archived_exit).any():
        raise SystemExit(f"scoring control differs from the archive, fix the pipeline first: {log['summary']}")
    return log


def repeat_differs(target: str, ids: list, templates: dict, slots: dict, workers: int) -> int:
    """The same batch twice more. Cells that differ between two identical runs are the program's own instability, not the pipeline's."""
    from . import engine
    runs = []
    for k in (1, 2):
        folder = ROOT / f"repeat/{c.short(target)}_{k}"
        engine.run_cells(folder, jobs_for({target: ids}), templates, slots, workers)
        runs.append(engine.events(folder, [*c.CELL, "outcome"]))
    x = runs[0].merge(runs[1], on=c.CELL, validate="one_to_one")
    return int((x.outcome_x != x.outcome_y).sum())


def stage_score(workers: int, names) -> dict:
    from . import engine
    if not (ROOT / "controls.parquet").exists():
        raise SystemExit("run `f --stage controls` first")
    ex, slots, templates = engine.executor(), h.slots(), h.templates()
    log = {}
    for name, (wanted, clean) in wanted_cells().items():
        if name in names:
            log[name] = engine.run_cells(ROOT / "cells" / name, jobs_for(wanted, clean), templates, slots, workers)
            print(name, log[name]["observed"], "cells", log[name]["wall_seconds"], "s", flush=True)
    mats = all_matrices()
    confirm, neutral = needed(mats)
    log["confirm"] = engine.decisions(ROOT / "confirm.jsonl", "confirm", confirm, templates, slots, ex, workers, engine.old_decisions("confirm"))
    log["neutral"] = engine.decisions(ROOT / "neutral.jsonl", "neutral", neutral, templates, slots, ex, workers, engine.old_decisions("neutral"))
    print("confirm", log["confirm"], "neutral", log["neutral"], flush=True)
    a = c.read_table(c.BUILD / "anchors.parquet")
    start = sorted({(e, t, b, int(q)) for e, t, b, q in a[c.CELL].itertuples(index=False, name=None)})
    ctl = c.read_table(c.BUILD / "control_inputs.parquet").dropna(subset=["control_q_idx"])
    start_ctl = sorted({(e, t, b, int(q)) for e, t, b, q in ctl[["exact_id", "target_id", "db_id", "control_q_idx"]].itertuples(index=False, name=None)})
    now = time.time()
    engine.details(ROOT / "details_start.parquet", start, templates, slots, ex, workers)
    engine.details(ROOT / "details_control.parquet", start_ctl, templates, slots, ex, workers)
    strict = strict_hits(mats)
    engine.details(ROOT / "details_other.parquet", strict, templates, slots, ex, workers)
    log["details"] = dict(start=len(start), control=len(start_ctl), other=len(strict), wall_seconds=round(time.time() - now, 1))
    return log


def answers() -> tuple[dict, dict]:
    conf = {tuple(r[k] for k in c.CELL): r["ok"] for r in c.read_jsonl(ROOT / "confirm.jsonl")}
    neut = {(r["exact_id"], r["target_id"]): r["ok"] for r in c.read_jsonl(ROOT / "neutral.jsonl")}
    return conf, neut


def pair_decisions(mats: dict) -> pd.DataFrame:
    conf, neut = answers()
    rows = []
    for scope, group in mats.items():
        for t, mat in group.items():
            keys = [(str(b), int(q)) for b, q in zip(mat.db, mat.q)]
            for e, code in zip(mat.cands, mat.code):
                first = rules.first_hits(code, keys)
                got = rules.decide(code, keys, {k: conf.get((e, t, *k)) for k in first}, neut.get((e, t)))
                rows.append(dict(scope=scope, target_id=t, exact_id=e, **{k: v for k, v in got.items() if k != "first"},
                                 first_keys=json.dumps(got["first"])))
    return pd.DataFrame(rows)


def strict_hits(mats: dict) -> list:
    """Same-input Hits of strictly passing pairs at starts and controls: the only cells that can become a rescue."""
    table = pair_decisions(mats)
    ok = {(s, t, e) for s, t, e in table[table.covers][["scope", "target_id", "exact_id"]].itertuples(index=False, name=None)}
    conf, _ = answers()
    by = defaultdict(set)
    for e, t, b, q in conf:
        by[t, e].add((b, q))
    out = set()
    for s, t, e in ok:
        mat = mats[s][t]
        code = mat.code[mat.rows([e])[0]]
        out.update((e, t, str(mat.db[j]), int(mat.q[j])) for j in np.nonzero(code == c.HIT)[0] if (str(mat.db[j]), int(mat.q[j])) in by[t, e])
    return sorted(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m phase3.exp35fgh f", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stage", choices=["anchors", "controls", "score"], required=True)
    ap.add_argument("--resume", action="store_true", help="reuse intact shards (also the default)")
    ap.add_argument("--jobs", type=int, default=c.FROZEN["limits"]["jobs"])
    ap.add_argument("--run", nargs="+", choices=["f59", "expand", "f5b"], default=["f59", "expand", "f5b"])
    a = ap.parse_args(argv)
    if a.stage == "anchors":
        got = stage_anchors()
    else:
        c.need_lock("design")
        got = stage_controls(a.jobs) if a.stage == "controls" else stage_score(a.jobs, a.run)
        c.write_json(c.RESULTS / f"f_{a.stage}_run.json", got)
    print(json.dumps(c.plain(got), ensure_ascii=False)[:3000])
    return 0
