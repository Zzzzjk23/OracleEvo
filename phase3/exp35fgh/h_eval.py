"""3.5H analysis from finished tables only: stages, paired contrasts, common support, reuse, matched slots, budget, B2 cases."""
from __future__ import annotations

from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache

import numpy as np
import pandas as pd

from . import cohorts as h
from . import common as c
from . import h as run
from . import portfolio as pf
from . import rules
from .lock import COMPARISONS

PAIR_METRICS = ["S", "slots", "any_slot", "D", "R", "R_high", "O", "Y", "sides"]
SCALE = {"S": 100, "D": 1000, "R": 1000, "R_high": 1000, "O": 1000, "Y": 1000, "slots": 1, "any_slot": 100, "sides": 1}
UNIT = {"S": "pp", "any_slot": "pp", "slots": "count", "sides": "count"}


@lru_cache(maxsize=1)
def views() -> dict:
    tier = run.tiers()
    return {t: pf.View(t, m.cands, m.db, m.q, m.code, tier[t]) for t, m in run.matrices().items()}


def view(t: str, scope: str) -> pf.View:
    v = views()[t]
    return v if scope == "G122" else v.only(~np.isin(v.db, sorted(h.card_dbs())))


@lru_cache(maxsize=2)
def decisions(scope: str) -> pd.DataFrame:
    return run.decisions(scope == "Gclean")


@lru_cache(maxsize=2)
def strict_of(scope: str) -> dict:
    out = defaultdict(dict)
    for t, e, a, b in decisions(scope)[["target_id", "exact_id", "low", "high"]].itertuples(index=False, name=None):
        out[t][e] = int(a), int(b)
    return dict(out)


@lru_cache(maxsize=1)
def admitted() -> frozenset:
    return frozenset(e for ids in run.copy_ids().values() for e in ids)


def sets_for(t: str, keep=None) -> list:
    return pf.sets_of(int(h.targets().fold[t]), admitted(), keep)


@lru_cache(maxsize=8)
def scores(scope: str, variant: str = "all") -> pd.DataFrame:
    keep = VARIANTS[variant]() if variant != "all" else None
    rows = []
    for t in views():
        rows += [dict(scope=scope, variant=variant, **r) for r in pf.measure(view(t, scope), sets_for(t, keep), strict_of(scope)[t])]
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- who already saw which template
@lru_cache(maxsize=1)
def roles() -> dict:
    """(arm, fold, rep, exact) -> (role by text, role by structure, novelty, shown in this prompt)"""
    m = c.read_table(c.BUILD / "candidate_map.parquet")
    m = m[m.exact_id.notna()]
    return {(a, int(f), int(r), e): (x, s, n, w) for a, f, r, e, x, s, n, w in
            m[["arm", "fold", "rep", "exact_id", "role_exact", "role_struct", "novelty", "shown"]].itertuples(index=False, name=None)}


def _copied(a, f, r, e, structure: bool) -> bool:
    """Same text (or same structure) as this batch's successes. The shuffled arms go by what their prompt displayed."""
    exact, struct, _, shown = roles()[a, f, r, e]
    same = shown in ("success", "both") if a in ("M3S", "M5S") else exact.startswith("success")
    return same or (structure and struct.startswith("success"))


def _no_exact():
    return lambda a, f, r, e: a == "Copy5" or not _copied(a, f, r, e, False)


def _no_struct():
    return lambda a, f, r, e: a == "Copy5" or not _copied(a, f, r, e, True)


def _new_only():
    """Unseen by the old catalog in text and structure. A template without a parsed structure cannot be called new."""
    return lambda a, f, r, e: a == "Copy5" or (roles()[a, f, r, e][2] == "new" and roles()[a, f, r, e][1] == "new")


VARIANTS = {"no_copy_exact": _no_exact, "no_copy_struct": _no_struct, "new_only": _new_only}


def info() -> tuple[dict, dict]:
    t = h.targets()
    return t.function.to_dict(), t.binary.to_dict()


# ---------------------------------------------------------------- tables
def request_level(group: str, variant: str = "all") -> dict:
    """Valid slots per request, each request once, so no target repeats it."""
    keep = VARIANTS[variant]() if variant != "all" else None
    per = defaultdict(float)
    for f in range(5):
        for arm, r, _, w, ids in pf.sets_of(f, admitted(), keep):
            if arm in pf.GROUPS[group]:
                per["slots"] += 3 * w * len(ids)
                per["any"] += 3 * w * bool(ids)
                per["requests"] += 3 * w
    n = per["requests"]
    return dict(slots=per["slots"] / n, any=per["any"] / n, requests=round(n))


def stage_rates() -> pd.DataFrame:
    """One row per scope, variant and group. Rates are per 1,000 assigned inputs, coverage in percent of targets."""
    rows = []
    for scope, variant in [("G122", "all"), ("Gclean", "all")] + [("G122", v) for v in VARIANTS]:
        p = scores(scope, variant)
        for group in pf.GROUPS:
            if variant != "all" and group in ("Copy5", "M0"):
                continue
            s = pf.side(p, group)
            m, d = s.mean(), request_level(group, variant)
            rows.append(dict(scope=scope, variant=variant, group=group, targets=len(s), valid_slots=d["slots"], requests_with_any=d["any"], requests=d["requests"],
                             **{f"{k}_per_1000": 1000 * m[k] for k in ("D", "R", "R_high", "O", "Y")}, **{f"mean_inputs_{k}": m["n_" + k] for k in pf.STAGES},
                             **{f"ever_{k}_pct": 100 * m["ever_" + k] for k in pf.STAGES}, strict_pct=100 * m.S, strict_low_pct=100 * m.S_low, strict_high_pct=100 * m.S_high,
                             strict_targets=int((s.S > 0).sum()), **pf.conditional(s), alarm_rate=rules.ratio(s.alarms.sum(), s.judged.sum()),
                             alarms=m.alarms, judged=m.judged, sides=m.sides))
    return pd.DataFrame(rows)


def paired(scope: str = "G122", variant: str = "all") -> pd.DataFrame:
    """Per-target differences first, then target-equal means with whole-function intervals."""
    function, binary = info()
    p = scores(scope, variant)
    sides = {g: pf.side(p, g) for g in pf.GROUPS}
    rows = []
    for a, b in COMPARISONS:
        bounds = rules.difference_bounds(*((sides[g].S_low.mean(), sides[g].S_high.mean()) for g in (a, b)))
        for m in PAIR_METRICS:
            d = SCALE[m] * (sides[a][m] - sides[b][m])
            got = rules.cluster_interval(d.to_dict(), function, "H.bootstrap", scope, variant, a, b, m)
            rows.append(dict(scope=scope, variant=variant, left=a, right=b, metric=m, unit=UNIT.get(m, "per 1000"), left_value=SCALE[m] * sides[a][m].mean(),
                             right_value=SCALE[m] * sides[b][m].mean(), difference=got.pop("estimate"), **got, binary_equal=rules.binary_mean(d.to_dict(), binary),
                             missing_low=100 * bounds[0] if m == "S" else np.nan, missing_high=100 * bounds[1] if m == "S" else np.nan,
                             sparse=got["n_nonzero_functions"] < c.FROZEN["stats"]["min_functions"], primary=(a, b, m, scope, variant) == ("Hist", "Copy5", "S", "G122", "all")))
    return pd.DataFrame(rows)


def _pairwise(t: str) -> tuple:
    """Common support, matched slots and budget of one target, for every frozen comparison."""
    v, sets, strict = view(t, "G122"), sets_for(t), strict_of("G122")[t]
    conf, neut = run.answers()
    ties = [c.digest("H.budget", t, *k) for k in v.keys]
    order = np.array(sorted(range(len(ties)), key=lambda j: (ties[j], v.keys[j])))
    out = []
    for a, b in COMPARISONS:
        left, right = ([(x[0], x[1], x[2], x[3] / len(pf.GROUPS[g]), x[4]) for x in sets if x[0] in pf.GROUPS[g]] for g in (a, b))
        out.append((a, b, pf.shared(v, left, right), pf.matched(v, left, right, strict), pf.budget(v, left, right, order, conf, neut, strict)))
    return t, out


def pairwise(workers: int = 8) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    with ProcessPoolExecutor(workers) as pool:
        got = dict(pool.map(_pairwise, sorted(views()), chunksize=4))
    parts = ([], [], [])
    for t, rows in got.items():
        for a, b, *tables in rows:
            for part, x in zip(parts, tables):
                if x is not None:
                    part.append(dict(left=a, right=b, target_id=t, **x))
    return tuple(pd.DataFrame(x) for x in parts)


def support_table(x: pd.DataFrame) -> pd.DataFrame:
    """Rates are means over all targets, n_ columns are expected numbers of inputs summed over targets."""
    rows = []
    for (a, b), g in x.groupby(["left", "right"], sort=False):
        s = g.drop(columns=["left", "right", "target_id"]).fillna(0).sum()
        rows.append(dict(left=a, right=b, targets=len(g), **{f"{k}_per_1000": 1000 * s[k] / len(g) for k in s.index if not k.startswith("n_")},
                         **{k: s[k] for k in s.index if k.startswith("n_")}, targets_with_common_O=int((g.O_both > 0).sum()),
                         Y_rate_left=rules.ratio(s.Y_left_in_common_O, s.O_both), Y_rate_right=rules.ratio(s.Y_right_in_common_O, s.O_both)))
    return pd.DataFrame(rows)


def coverage_sources() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Which kind of template strictly covers each target, and slot counts per role."""
    strict, fold = strict_of("G122"), h.targets().fold
    rows = []
    for t in sorted(strict):
        f = int(fold[t])
        good = {e for e, v in strict[t].items() if v[0]}
        copies = [bool(good & set(ids)) for a, _, _, _, ids in sets_for(t) if a == "Copy5"]
        sets = {(a, r): good & set(h.portfolios()[f, r, a]) for a in c.ARMS for r in range(3)}
        if not any(copies) and not any(sets.values()):
            continue
        kinds = defaultdict(set)
        new_only = 0
        for (a, r), ids in sets.items():
            if a in c.HIST:
                for e in ids:
                    x, s, n, _ = roles()[a, f, r, e]
                    kinds["copied_exact" if x.startswith("success") else "copied_structure" if s.startswith("success") else "new" if n == "new" else "other_old"].add(e)
                new_only += bool(ids) and all(roles()[a, f, r, e][2] == "new" for e in ids)
        rows.append(dict(target_id=t, function=h.targets().function[t], hist_sets=sum(bool(v) for (a, _), v in sets.items() if a in c.HIST), hist_sets_total=3 * len(c.HIST),
                         hist_sets_new_only=new_only, copy_subsets=sum(copies), copy_subsets_total=len(copies), m0_sets=sum(bool(sets["M0", r]) for r in range(3)),
                         **{f"templates_{k}": len(kinds[k]) for k in ("copied_exact", "copied_structure", "other_old", "new")},
                         source=("new_only" if set(kinds) == {"new"} else "reuse_only" if kinds and "new" not in kinds else "both" if kinds else "not_by_history"),
                         no_copy_subset=not any(copies), new_and_no_copy_subset=bool(kinds["new"]) and not any(copies)))
    slots = Counter((a, *x) for (a, *_), x in roles().items())
    table = pd.DataFrame([(*k, n) for k, n in slots.items()], columns=["arm", "role_exact", "role_struct", "novelty", "shown", "slots"])
    return pd.DataFrame(rows), table.sort_values(["arm", "role_exact", "role_struct", "novelty", "shown"], ignore_index=True)


def novelty() -> pd.DataFrame:
    """Removing copied slots is a measurement, not a world in which copying was forbidden."""
    rows = []
    function, _ = info()
    copy = pf.side(scores("G122"), "Copy5")
    for group in ["Hist", *c.HIST, "M3S", "M5S"]:
        full = pf.side(scores("G122"), group)
        for variant in ("all", *VARIANTS):
            s, d = pf.side(scores("G122", variant), group), request_level(group, variant)
            diff = rules.cluster_interval((100 * (s.S - copy.S)).to_dict(), function, "H.novelty", group, variant)
            rows.append(dict(group=group, variant=variant, valid_slots=d["slots"], empty_sets_pct=100 * (1 - d["any"]), O_per_1000=1000 * s.O.mean(), Y_per_1000=1000 * s.Y.mean(),
                             strict_pct=100 * s.S.mean(), O_kept=rules.ratio(s.O.mean(), full.O.mean()), Y_kept=rules.ratio(s.Y.mean(), full.Y.mean()),
                             strict_kept=rules.ratio(s.S.mean(), full.S.mean()), minus_copy5_pp=diff["estimate"], ci_low=diff["ci_low"], ci_high=diff["ci_high"],
                             n_nonzero_functions=diff["n_nonzero_functions"]))
    return pd.DataFrame(rows)


def cell_rates() -> pd.DataFrame:
    """Single template cells, as a contrast to the five-slot OR. A slot counts as often as its set's weight says."""
    rows = []
    for group in pf.GROUPS:
        n = Counter()
        for t in views():
            v = view(t, "G122")
            for arm, _, _, w, ids in sets_for(t):
                if arm in pf.GROUPS[group]:
                    r = v.rows(ids)
                    for name, flags in (("cells", v.code != c.NOT_MEASURED), ("D", v.D), ("R", v.reached), ("O", v.O), ("OR", v.OR), ("Y", v.Y)):
                        n[name] += w * float(flags[r].sum())
        rows.append(dict(group=group, **{k: n[k] for k in ("cells", "D", "R", "O", "OR", "Y")},
                         **{"R|D": rules.ratio(n["R"], n["D"]), "O|R": rules.ratio(n["OR"], n["R"]), "Y|O": rules.ratio(n["Y"], n["O"])}))
    return pd.DataFrame(rows)


def pair_exits() -> pd.DataFrame:
    """Of the (template, target) pairs a group uses: where each one ends in the strict rules."""
    x = decisions("G122")
    where = {(t, e): (w, n > 0) for t, e, w, n in x[["target_id", "exact_id", "exit", "n_ref_alarm"]].itertuples(index=False, name=None)}
    rows = []
    for group in pf.GROUPS:
        used = {(t, e) for t in views() for arm, _, _, _, ids in sets_for(t) if arm in pf.GROUPS[group] for e in ids}
        n = Counter(where[k][0] for k in used)
        rows.append(dict(group=group, pairs=len(used), **{k: n[k] for k in sorted(set(x.exit))}, pairs_with_alarm=sum(where[k][1] for k in used)))
    return pd.DataFrame(rows)


def unreached_changes() -> pd.DataFrame:
    """Output changed although the counts say the location was not reached. Listed, never rewritten."""
    rows = []
    for t, v in views().items():
        for i, j in zip(*np.nonzero(v.O & (v.tier == c.TIER_CODE["N"]))):
            rows.append((v.ids[i], t, *v.keys[j], c.LABELS[v.code[i, j]]))
    return pd.DataFrame(rows, columns=[*c.CELL, "outcome"])


def by_target() -> pd.DataFrame:
    """The main difference and the stages around it, target by target."""
    function, binary = info()
    sides = {g: pf.side(scores("G122"), g) for g in ("Hist", "Copy5", "M0", "M1", "M3", "M4")}
    out = []
    for t in sorted(views()):
        row = dict(target_id=t, function=function[t], binary=binary[t][:12], not_applicable=function[t] in c.OUTSIDE_FUNCTIONS)
        for g, s in sides.items():
            row.update({f"{g}_{m}": s.at[t, m] for m in ("R", "O", "Y", "S")})
        out.append(dict(row, hist_minus_copy_pp=100 * (sides["Hist"].at[t, "S"] - sides["Copy5"].at[t, "S"])))
    return pd.DataFrame(out)


def sensitivity(matched: pd.DataFrame, budget: pd.DataFrame) -> pd.DataFrame:
    function, binary = info()
    rows = []

    def add(kind, a, b, values, note=""):
        if not values:
            rows.append(dict(check=kind, left=a, right=b, estimate=np.nan, n_targets=0, note=note or "no comparable pair"))
        else:
            rows.append(dict(check=kind, left=a, right=b, **rules.cluster_interval(values, function, "H.sensitivity", kind, a, b), note=note))
    inside = [t for t in views() if function[t] not in c.OUTSIDE_FUNCTIONS]
    for a, b in COMPARISONS:
        s = {x: pf.side(scores("G122"), x).S for x in (a, b)}
        d = (100 * (s[a] - s[b])).to_dict()
        add("all_targets", a, b, d)
        blank = dict(ci_low=np.nan, ci_high=np.nan, loo_min=np.nan, loo_max=np.nan)
        rows += [dict(rows[-1], check="function_equal", estimate=rules.function_mean(d, function), **blank),
                 dict(rows[-1], check="binary_equal", estimate=rules.binary_mean(d, binary), **blank)]
        add("applicable_104_targets", a, b, {t: d[t] for t in inside})
        g = {x: pf.side(scores("Gclean"), x).S for x in (a, b)}
        add("gclean", a, b, (100 * (g[a] - g[b])).to_dict())
        m = matched[(matched.left == a) & (matched.right == b)].set_index("target_id")
        for k, unit in (("S", 100), ("O", 1000), ("Y", 1000)):
            add(f"matched_slots_{k}", a, b, (unit * (m[f"{k}_left"] - m[f"{k}_right"])).to_dict(),
                f"mean k {m.k.mean():.3f}, comparable share {m.comparable_share.mean():.3f}" if len(m) else "")
        u = budget[(budget.left == a) & (budget.right == b)].set_index("target_id")
        add("same_budget", a, b, (100 * (u.S_left - u.S_right)).to_dict(),
            f"zero budget share {u.zero_budget.mean():.3f}, mean cap {u.cap_sides.mean():.1f} sides, common inputs {u.inputs_common.mean():.1f}")
        add("same_budget_full_veto", a, b, (100 * (u.S_veto_left - u.S_veto_right)).to_dict())
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- B2 cases
def context_templates() -> dict:
    x = c.read_table(c.BDE / "cards.parquet")
    x = x[x.mutant_id == c.CONTEXT_MUTANT]
    return dict(templates=frozenset(x.exact_id), batches=sorted({(int(f), int(r)) for f, r in zip(x.fold, x.rep)}))


def b2_pairs(drop_templates=frozenset(), drop_batches=frozenset(), arms=tuple(c.HIST)) -> pd.DataFrame:
    """276 (batch, target) rows x arms. Left is the batch that saw the function, right the held-out batch of the same repeat."""
    bands = c.read_table(c.BDE / "bands.parquet")
    bands = bands[(bands.band == "B2") & bands.never_card_binary.astype(bool)]
    s = c.read_table(c.BDE / "pair_scores.parquet", ["side", "target_id", "exact_id", "n_hit", "n_F2", "covers", "hardcoded"])
    score = {(a, t, e): (bool(n + f), bool(n), bool(v), bool(n and x)) for a, t, e, n, f, v, x in s[s.side.isin(["B", "C"])].itertuples(index=False, name=None)}
    rows = []
    for x in bands.itertuples():
        if (int(x.fold), int(x.rep)) in drop_batches:
            continue
        for arm in arms:
            row = dict(origin_fold=int(x.fold), rep=int(x.rep), target_id=x.target_id, function=x.function, binary=x.binary, arm=arm)
            for name, fold, side in (("b2", int(x.fold), "B"), ("c", int(x.target_fold), "C")):
                ids = [e for e in h.portfolios()[fold, int(x.rep), arm] if e not in drop_templates]
                got = [score[side, x.target_id, e] for e in ids]
                row.update({f"{name}_{k}": any(g[i] for g in got) for i, k in enumerate("OYSN")}, **{f"{name}_slots": len(ids)})
            rows.append(row)
    return pd.DataFrame(rows)


def b2_table() -> pd.DataFrame:
    ctx = context_templates()
    single = frozenset(e for e in h.templates() if e.startswith(c.B2_TEMPLATE_PREFIX))
    if len(single) != 1:
        raise ValueError("the dominant B2 template is not unique")
    rows = []

    def add(name, p, note=""):
        if not len(p):
            rows.append(dict(view=name, comparisons=0, note=note or "cannot be estimated: no common support left"))
            return
        extra = p.groupby("target_id")[["b2_O", "c_O"]].any()
        extra = extra.index[extra.b2_O & ~extra.c_O]
        rows.append(dict(view=name, comparisons=len(p), targets=p.target_id.nunique(), binaries=p.binary.nunique(), functions=p.function.nunique(),
                         **{f"{a}_{k}": int(p[f"{a}_{k}"].sum()) for k in "OYS" for a in ("b2", "c")},
                         **{f"{a}_neutral_hit": int(p[f"{a}_N"].sum()) for a in ("b2", "c")},
                         **{f"{a}_union_{k}": int(p.groupby("target_id")[f"{a}_{k}"].any().sum()) for k in "OYS" for a in ("b2", "c")},
                         extra_targets=len(extra), extra_binaries=p[p.target_id.isin(extra)].binary.nunique(), empty_b2=int((p.b2_slots == 0).sum()),
                         empty_c=int((p.c_slots == 0).sum()), note=note))
    base = b2_pairs()
    add("history_arms", base)
    add("without_c93ada", b2_pairs(single))
    add("without_templates_of_046_cards", b2_pairs(ctx["templates"]), f"{len(ctx['templates'])} templates")
    add("without_batches_with_046_card", b2_pairs(drop_batches=frozenset(ctx["batches"])),
        f"{len(ctx['batches'])} batches removed; dropping a template does not undo its influence on what was generated")
    add("one_target_per_binary", base[base.target_id.isin(base.drop_duplicates("binary").target_id)], "first target of every binary")
    add("M0", b2_pairs(arms=("M0",)), "no card was shown to M0")
    want = rows[0]
    got = tuple(want[k] for k in ("comparisons", "targets", "binaries", "b2_O", "c_O", "b2_Y", "c_Y", "b2_S", "c_S", "b2_union_O", "c_union_O")) + (rows[1]["b2_O"], rows[1]["c_O"])
    if got != (1380, 23, 21, 123, 60, 8, 4, 8, 4, 6, 1, 68, 60):
        raise ValueError(f"archived B2 counts are not reproduced: {got}")
    return pd.DataFrame(rows)


def b2_cases() -> pd.DataFrame:
    """The 13 (template, target) pairs behind the five extra targets, with what the batch had been shown."""
    bands = c.read_table(c.BDE / "bands.parquet").drop_duplicates("target_id").set_index("target_id")
    s = c.read_table(c.BDE / "pair_scores.parquet")
    s = s[s.side == "B"].set_index(["target_id", "exact_id"])
    ctx, m = context_templates(), h.b2_members()

    def text(x):
        return ";".join(f"{k}:{v}" for k, v in sorted(Counter(x).items()))
    tier = h.f5b_anchors().groupby(c.X).trace_tier.agg(text).to_dict()
    rows = []
    for t, e in h.f5b_pairs()[c.X].itertuples(index=False, name=None):
        use = m[(m.band == "B2") & (m.target_id == t) & (m.exact_id == e) & m.arm.isin(c.HIST)]
        got = [roles()[a, int(f), int(r), e] for a, f, r in use[["arm", "origin_fold", "rep"]].itertuples(index=False, name=None)]
        batches = {(int(f), int(r)) for f, r in use[["origin_fold", "rep"]].itertuples(index=False, name=None)}
        rows.append(dict(target_id=t, binary=bands.binary[t][:12], exact_id=e[:12], n_F2=int(s.at[(t, e), "n_F2"]), n_hit=int(s.at[(t, e), "n_hit"]), tiers=tier[t, e],
                         used_in_sets=len(use), role_exact=text(x[0] for x in got), shown=text(x[3] for x in got), from_046_card=e in ctx["templates"],
                         batches=len(batches), batches_with_046=len(batches & set(ctx["batches"]))))
    return pd.DataFrame(rows)
