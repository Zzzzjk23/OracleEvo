"""audit: full preflight plus hashes of every old file. plan: D1 evaluation list, scopes, sampling rules, lock.

Nothing in `plan` opens a new measurement. Overlap units are chosen by hash order without looking at outcomes.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict

import pandas as pd

from . import common as c
from . import data as d


def main_audit(argv=None) -> int:
    argparse.ArgumentParser(prog="python -m phase3.exp35de audit", description=__doc__).parse_args(argv)
    from . import phase35_d1d2e_preflight as pre
    sha = c.sha256_file(c.PACKAGE / "phase35_d1d2e_preflight.py")
    if sha != c.PREFLIGHT_SHA256:
        raise ValueError("preflight copy differs from the delivered script")
    report = pre.run(c.REPO_ROOT, quick=False)
    if report["status"] != "OK" or report["audit_digest"] != c.PREFLIGHT_DIGEST:
        raise ValueError(f"preflight digest {report['audit_digest']}")
    files = c.locked_files()
    path = c.BUILD / "old_files_before.json"
    if path.exists():
        if c.read_json(path) != files:
            raise ValueError("a frozen v1 file changed since the first audit")
    else:
        c.write_json(path, files)
    c.write_json(c.RESULTS / "audit.json", dict(
        protocol=c.SPEC, preflight_sha256=sha, preflight=report, old_files=len(files),
        old_files_digest=c.digest(*(f"{k}:{v}" for k, v in sorted(files.items())))))
    print(report["status"], report["audit_digest"], "old files", len(files))
    return 0


def membership() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """(one row per slot and role, scope inputs, B1/B2/alias table)."""
    t = d.targets()
    binary = c.read_json(c.R3 / "freeze.json")["mutants_sha256"]
    v = d.validation().sort_values(["fold", "rep", "arm", "slot"])
    slots = {k: list(zip(g.slot, g.exact_id, g.eligible)) for k, g in v.groupby(["fold", "rep", "arm"])}
    all_card_binaries = {binary[x["mutant_id"]] for cards in d.batches().values() for x in cards}
    rows, bands, scopes = [], [], defaultdict(set)

    def add(f, r, band, target, target_fold, scope, card=-1):
        for arm in c.ARMS:
            for slot, cid, ok in slots[f, r, arm]:
                rows.append((c.SPEC, f, r, arm, slot, band, target, target_fold, scope, card,
                             cid if ok else None, bool(ok)))

    for (f, r), cards in d.batches().items():
        for x in cards:
            scope = f"A|f{f}r{r}|{x['mutant_id']}"
            scopes[scope, x["mutant_id"], "A"].add((x["db_id"], x["q_idx"]))
            add(f, r, "A", x["mutant_id"], int(t.fold.get(x["mutant_id"], -1)), scope, x["card"])
        for m, band in d.assign_bands(cards, t, binary).items():
            bands.append((f, r, m, t.function[m], int(t.fold[m]), t.binary[m], band,
                          t.binary[m] not in all_card_binaries))
            if band != "alias":
                add(f, r, band, m, int(t.fold[m]), f"Gclean|{m}")
    for m, x in t.iterrows():
        for r in range(3):
            add(int(x.fold), r, "C", m, int(x.fold), f"Gclean|{m}")
    cols = ["protocol", "origin_fold", "rep", "arm", "slot", "band", "target_id", "target_fold", "scope_id",
            "card", "exact_id", "eligible"]
    member = pd.DataFrame(rows, columns=cols)
    roles = {}
    for key, cards in d.batches().items():
        e, s = (d.exposure_tables(cards)[k] for k in ("exact_id", "struct_id"))
        for cid in d.batch_pool(*key):
            roles[(*key, cid)] = d.exposure(cid, *e), d.exposure(d.structs()[cid], *s)
    pair = [roles.get(k, (None, None)) for k in zip(member.origin_fold, member.rep, member.exact_id)]
    member["exposure_role"] = [a for a, _ in pair]
    member["exposure_role_struct"] = [b for _, b in pair]
    band = pd.DataFrame(bands, columns=["fold", "rep", "target_id", "function", "target_fold", "binary", "band",
                                        "never_card_binary"])
    return member, scope_inputs(scopes), band


def scope_inputs(scopes: dict) -> pd.DataFrame:
    q = c.read_table(c.B3 / "tables/queries.parquet", ["db_id", "q_idx", "q_id"]).set_index(["db_id", "q_idx"]).q_id
    out = [(scope, m, db, i, q[db, i], source, True)
           for (scope, m, source), keys in scopes.items() for db, i in sorted(keys)]
    x = d.g122_inputs()
    if not x.q_id.eq(q.reindex(pd.MultiIndex.from_arrays([x.db_id, x.q_idx])).to_numpy()).all():
        raise ValueError("q_id drift")
    for source, g in (("G122", x), ("Gclean", x[~x.db_id.isin(d.card_dbs())])):
        out += zip([f"{source}|{m}" for m in g.mutant_id], g.mutant_id, g.db_id, g.q_idx, g.q_id,
                   [source] * len(g), g.six_defined)
    return pd.DataFrame(out, columns=["scope_id", "target_id", "db_id", "q_idx", "q_id", "source", "six_defined"])


def units(member: pd.DataFrame, scope: pd.DataFrame) -> dict:
    """De-duplicated (exact_id, K) lists. in_v1 marks cells already present in the archived G122 events."""
    t = d.targets()
    pools = {f: set(d.fold_pool(f)) for f in range(5)}
    m = member[member.eligible]
    a = m[m.band == "A"][["scope_id", "exact_id"]].drop_duplicates().merge(scope[scope.source == "A"], on="scope_id")
    a = a[["exact_id", "target_id", "db_id", "q_idx"]].drop_duplicates()
    old_keys = set(d.g122_inputs()[c.K].itertuples(index=False, name=None))
    a["in_v1"] = [(x, y, z) in old_keys and cid in pools[t.fold[x]]
                  for cid, x, y, z in a.itertuples(index=False, name=None)]
    b = m[m.band.isin(["B1", "B2"])][["exact_id", "target_id"]].drop_duplicates()
    b["in_v1"] = [cid in pools[t.fold[x]] for cid, x in zip(b.exact_id, b.target_id)]
    clean = scope[scope.source == "Gclean"][["target_id", "db_id", "q_idx"]]
    over = pd.concat([a[a.in_v1].drop(columns="in_v1"),
                      b[b.in_v1][["exact_id", "target_id"]].merge(clean, on="target_id")])
    over["fold"] = over.target_id.map(t.fold)
    return dict(a=a.sort_values(["exact_id", "target_id", "db_id", "q_idx"], ignore_index=True),
                b=b.sort_values(["exact_id", "target_id"], ignore_index=True), overlap=over.reset_index(drop=True))


def overlap_sample(over: pd.DataFrame, n: int) -> pd.DataFrame:
    """Equal quota per target fold in hash order. Unfilled quota goes to the remaining folds in fold order."""
    key = ["exact_id", "target_id", "db_id", "q_idx"]
    over = over.assign(h=[c.digest(c.SEED, "overlap", *k) for k in over[key].itertuples(index=False, name=None)])
    over = over.sort_values(["fold", "h", *key])
    folds = sorted(over.fold.unique())
    quota = {f: n // len(folds) for f in folds}
    rank = over.groupby("fold").cumcount()
    first = over[rank < over.fold.map(quota)]
    rest = over.drop(first.index)
    return pd.concat([first, rest.head(n - len(first))]).drop(columns="h").reset_index(drop=True)


def card_table() -> pd.DataFrame:
    fields = ("oracle", "sub_idx", "exact_id", "struct_id", "lhs", "rhs", "outcome", "tier")
    return pd.DataFrame([dict(fold=f, rep=r, card=x["card"], mutant_id=x["mutant_id"], function=x["function"],
                              db_id=x["db_id"], q_idx=x["q_idx"], side=s, **{k: x[s][k] for k in fields})
                         for (f, r), cards in d.batches().items() for x in cards for s in ("hit", "miss")])


def main_plan(argv=None) -> int:
    argparse.ArgumentParser(prog="python -m phase3.exp35de plan", description=__doc__).parse_args(argv)
    lock_path = c.RESULTS / "plan_lock.json"
    if lock_path.exists():
        raise SystemExit("plan_lock.json exists; a changed plan needs a new results version")
    if c.read_json(c.RESULTS / "audit.json")["preflight"]["status"] != "OK":
        raise ValueError("run audit first")
    member, scope, band = membership()
    u = units(member, scope)
    sample = overlap_sample(u["overlap"], c.FROZEN["overlap_units"])
    sizes = scope[scope.source == "Gclean"].groupby("target_id").size()
    n_b, n_b_new = (int(sizes.reindex(x.target_id).sum()) for x in (u["b"], u["b"][~u["b"].in_v1]))
    got = dict(A_unique=len(u["a"]), A_missing=int((~u["a"].in_v1).sum()), B_unique=n_b, B_missing=n_b_new,
               bands=band.band.value_counts().to_dict(), Gclean_inputs=int(sizes.sum()), Gclean_targets=len(sizes))
    want = dict(A_unique=2655, A_missing=2316, B_unique=2061033, B_missing=1868396,
                bands=dict(B2=331, B1=74, alias=3), Gclean_inputs=38707, Gclean_targets=122)
    if got != want:
        raise ValueError(f"D1 list differs from the design: {got}")
    q = c.read_table(c.B3 / "tables/queries.parquet", ["db_id", "q_idx", "q_id", "cols", "from_", "p"])
    used = pd.concat([scope[["db_id", "q_idx"]], u["a"][["db_id", "q_idx"]]]).drop_duplicates()
    cell = ["exact_id", "target_id", "db_id", "q_idx"]
    tables = dict(
        membership=(member, ["band", "origin_fold", "rep", "arm", "slot", "target_id", "card"]),
        scope_inputs=(scope, ["scope_id", "db_id", "q_idx"]), bands=(band, ["fold", "rep", "target_id"]),
        units_a=(u["a"], cell), units_b=(u["b"], cell[:2]), overlap_sample=(sample, cell),
        cards=(card_table(), ["fold", "rep", "card", "side"]), slots=(q.merge(used), ["db_id", "q_idx"]))
    for name, (frame, keys) in tables.items():
        c.write_table(c.BUILD / f"{name}.parquet", frame, keys)
    d.g122(), d.old_mats()
    c.write_json(c.RESULTS / "config.json", c.FROZEN)
    b = band[band.band != "alias"]
    strict = ("B2_never_card_binary", b[(b.band == "B2") & b.never_card_binary])
    support = {k: dict(batch_targets=len(g), targets=g.target_id.nunique(), functions=g.function.nunique(),
                       binaries=g.binary.nunique(),
                       targets_by_function=g.groupby("function").target_id.nunique().to_dict())
               for k, g in [*b.groupby("band"), strict]}
    c.write_json(lock_path, dict(
        protocol=c.SPEC, config=c.FROZEN, code=c.code_hashes(),
        design_sha256=c.sha256_file(c.REPO_ROOT / "docs/OracleEvo_Phase35_D1_D2_E.md"),
        denominators=got, support=support, overlap_by_fold=sample.groupby("fold").size().to_dict(),
        roles=Counter(member[member.band.eq("A") & member.eligible].exposure_role),
        d2=dict(targets=122, cells=sum(m.code.size for m in d.g122().values()),
                candidates_by_fold={f: len(d.fold_pool(f)) for f in range(5)}),
        trace=dict(domains=["C", "Cclean", "A", "B1", "B2"],
                   rule="F2 and Hit all; F1 min(N,12) in hash order per (target, exact_id)",
                   order="ascending SHA256 of [seed,'trace',exact_id,target,db_id,q_idx]"),
        private={f"{n}.parquet": c.sha256_file(c.BUILD / f"{n}.parquet") for n in tables},
        matrices={p.name: c.sha256_file(p) for p in (d.G122_MATS, d.OLD_MATS)}))
    print(got, "overlap sample", len(sample))
    return 0
