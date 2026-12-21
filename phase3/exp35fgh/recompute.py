"""Independent, read-only enumeration for OracleEvo 3.5 F/G/H (design 9.2).

All keys inside one target use (db_id, q_idx). S is a percentage, input
rates are per 100 in G and per 1000 in H. Differences retain these units.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path

import numpy as np
import pandas as pd

from phase3.exp35de import data
from phase3.exp35fgh import cohorts, common as c


def _table(name, columns=None):
    path = c.BUILD / f"{name}.parquet"
    if not path.is_file():
        raise FileNotFoundError(str(path))
    return c.read_table(path, columns)


def _shards(directory, columns):
    paths = sorted((c.BUILD / directory).glob("*.parquet"))
    if not paths:
        raise FileNotFoundError(str(c.BUILD / directory / "*.parquet"))
    for path in paths:
        yield c.read_table(path, columns)


def _need(mapping, key, source):
    if key not in mapping:
        raise FileNotFoundError(f"{source} missing {key}")
    return mapping[key]


def _original():
    # data.g122 can build a missing cache. Never take that path here.
    if not data.G122_MATS.is_file():
        raise FileNotFoundError(str(data.G122_MATS))
    return data.g122()


def _evidence(section):
    old = section == "archive"
    root = c.B35 / "score" if old else c.BUILD / section

    def read(name, fields):
        out = {}
        with (root / f"{name}.jsonl").open(encoding="utf-8") as stream:
            for line in stream:
                x = json.loads(line)
                if old and x["cohort"] != "G122":
                    continue
                key = tuple(x[k] for k in fields)
                if out.setdefault(key, x["ok"]) != x["ok"]:
                    raise ValueError(f"conflicting {name} for {key}")
        return out

    return (read("confirm_cache" if old else "confirm", c.CELL),
            read("hardcoded_cache" if old else "neutral", c.X))


def _decision(t, e, hits, alarm, evidence):
    if not hits:
        return "no_hit"
    if alarm:
        return "veto"
    confirmations, neutral = evidence
    first = sorted(hits)[:5]
    if not any(_need(confirmations, (e, t, db, q), "confirm") for db, q in first):
        return "unconfirmed"
    if _need(neutral, (t, e), "neutral"):
        return "neutral"
    return "strict"


def archive():
    """Reconstruct the C controls and the original arm counts from raw arrays."""
    evidence = _evidence("archive")
    counts = Counter(dict.fromkeys(c.LABELS, 0))
    decisions, passes = Counter(), Counter(dict.fromkeys(c.ARMS, 0))
    targets = cohorts.targets()
    ports = cohorts.portfolios()
    strict_targets = []
    for t, mat in sorted(_original().items()):
        for code, n in enumerate(np.bincount(mat.code.ravel())):
            if n:
                counts[c.LABELS[code]] += int(n)
        winners = set()
        for e, row in zip(mat.cands, mat.code, strict=True):
            hits = [(str(mat.db[i]), int(mat.q[i])) for i in np.flatnonzero(row == c.HIT)]
            reason = _decision(t, e, hits, np.any(row == c.ALARM), evidence)
            decisions[reason] += 1
            if reason == "strict":
                winners.add(e)
        if winners:
            strict_targets.append(t)
        for (fold, _, arm), ids in ports.items():
            if fold == targets.at[t, "fold"] and winners.intersection(ids):
                passes[arm] += 1
    return dict(outcomes=dict(counts), strict_targets=len(strict_targets),
                strict_pairs=decisions["strict"], veto_pairs=decisions["veto"],
                neutral_pairs=decisions["neutral"], arm_passes=dict(passes))


def _admission():
    return _table("admission").set_index("exact_id", verify_integrity=True).eligible.to_dict()


def _cells(directory, candidates=None):
    """Index only the minimal records, never a portfolio or pair score."""
    by_target = defaultdict(lambda: defaultdict(dict))
    for frame in _shards(directory, c.CELL + ["outcome"]):
        if candidates is not None:
            frame = frame[frame.exact_id.isin(candidates)]
        for e, t, db, q, label in frame.itertuples(index=False, name=None):
            row = by_target[t][e]
            if (db, q) in row:
                raise ValueError(f"duplicate cell {directory} {(e, t, db, q)}")
            row[db, q] = c.CODE[label]
    return by_target


def _old_rows(mat):
    keys = list(zip(mat.db.tolist(), mat.q.tolist(), strict=True))
    return keys, {e: dict(zip(keys, row.tolist(), strict=True))
                  for e, row in zip(mat.cands, mat.code, strict=True)}


def _details(which):
    rows = defaultdict(list)
    for x in _table(f"f/details_{which}").itertuples(index=False):
        rows[x.exact_id, x.target_id, x.db_id, x.q_idx].append(x)
    return rows


def _runs(details, key):
    runs = _need(details, key, "F details")
    if len({r.run for r in runs}) != 3 or sorted(r.order for r in runs) != ["backward", "forward", "forward"]:
        raise FileNotFoundError(f"incomplete F runs {key}")
    return runs


def _forward(runs):
    # Design 3.3 asks for two lone reruns in the original order. The reversed run is recorded, not required.
    return [r for r in runs if r.order == "forward"]


def _stable_start(runs):
    runs = _forward(runs)
    ref = {v for r in runs for v in (r.hash_ref_l, r.hash_ref_r)}
    mut = {v for r in runs for v in (r.hash_mut_l, r.hash_mut_r)}
    return (all(r.outcome == "F2" for r in runs) and len(ref) == len(mut) == 1
            and ref != mut and all(pd.notna(v) for v in ref | mut))


def _kept(start, other, side):
    # The F2 start has identical left/right outputs on each program.
    return all(r.outcome == "Hit" and getattr(r, "hash_ref_" + side) == start.hash_ref_l
               and getattr(r, "hash_mut_" + side) == start.hash_mut_l for r in _forward(other))


def f_sets():
    """Use full-scope strict decisions first, then check each anchor witness."""
    admission = _admission()
    catalog = _table("catalog")
    panel = set(catalog[catalog.in_f59].exact_id)
    expansion = set(catalog[catalog.in_expand].exact_id)
    tasks = defaultdict(set)
    for x in _table("expand_tasks").itertuples():
        if x.exact_id in expansion:
            tasks[x.target_id].add(x.exact_id)
    anchors = defaultdict(lambda: defaultdict(set))
    for x in _table("anchors").itertuples():
        anchors[x.scope, x.target_id][x.db_id, x.q_idx].add(x.exact_id)
    text = {}
    for x in _table("anchor_texts").itertuples():
        text[x.exact_id, x.db_id, x.q_idx] = (
            (x.text_l, x.text_r) if pd.isna(x.reason) or x.reason == "" else None)
    setups = json.loads((c.BUILD / "setup_hashes.json").read_text(encoding="utf-8"))
    start, other = _details("start"), _details("other")
    evidence = _evidence("f")
    mats, cards = _original(), cohorts.card_dbs()
    result = {}
    for name, scope, directory, clean in [
        ("F59", "F24", "f59", False), ("F59_Gclean", "F24", "f59", True),
        ("F_expand", "F24", "expand", False), ("F5B", "F5B", "f5b", True),
    ]:
        rescued, shared, pairs = set(), set(), set()
        libraries = defaultdict(set)
        pending = {}
        for (group, t), by_key in anchors.items():
            if scope != group:
                continue
            ids = tasks[t] if name == "F_expand" else panel
            ids = {e for e in ids if _need(admission, e, "admission")}
            keys, old = _old_rows(mats[t])
            if clean:
                keys = [k for k in keys if k[0] not in cards]
            if scope == "F5B":
                old = {}
            if ids - old.keys() and not pending:
                pending = _cells("f/cells/" + directory)
            for e in sorted(ids):
                row = old[e] if e in old else _need(_need(pending, t, directory), e, directory)
                values = {k: _need(row, k, (t, e)) for k in keys}
                hits = {k for k, v in values.items() if v == c.HIT}
                if _decision(t, e, hits, c.ALARM in values.values(), evidence) != "strict":
                    continue
                for db, q in hits.intersection(by_key):
                    new = _need(text, (e, db, q), "anchor_texts")
                    for origin in by_key[db, q] - {e}:
                        initial = _need(text, (origin, db, q), "anchor_texts")
                        if not initial or not new or sorted(initial) == sorted(new):
                            continue
                        if not _need(evidence[0], (e, t, db, q), "anchor confirm"):
                            continue
                        runs = _runs(start, (origin, t, db, q))
                        if not _stable_start(runs):
                            continue
                        rescued.add((t, db, q))
                        pairs.add((t, e))
                        common = set(initial) & set(new)
                        if len(common) == 1:
                            side = "lr"[new.index(next(iter(common)))]
                            if _kept(runs[0], _runs(other, (e, t, db, q)), side):
                                shared.add((t, db, q))
                                libraries[t, origin, e].add(_need(setups, db, "setup"))
        result[name] = dict(targets=sorted({k[0] for k in rescued}), n_k=len(rescued),
                            pairs=[list(p) for p in sorted(pairs)],
                            shared_targets=sorted({k[0] for k in shared}), shared_n_k=len(shared),
                            cross_db_targets=sorted({p[0] for p, s in libraries.items() if len(s) >= 2}))
        del pending
    return result

# G selection is deliberately separate from all mutant data.
def _population():
    for x in _table("population").itertuples():
        if pd.notna(x.g_group) and x.g_group in ("G14", "G5V", "G7T"):
            yield x, "virtual" if x.g_group == "G5V" else "ordinary"


def _selections():
    for x in _table("g/selections").itertuples():
        draw = int(x.draw) if x.strategy == "R" else None
        yield (x.env, x.db_id, x.family, x.target_id, x.strategy, draw), x


def g_selection():
    """Compare selection flags for every pool row, including omitted/extra rows."""
    catalog = _table("catalog")
    structs = {x.exact_id: x.struct_id for x in catalog.itertuples()
               if pd.notna(getattr(x, "struct_id", None)) and x.struct_id}
    pool = defaultdict(dict)
    for x in _table("g/pool").itertuples():
        if x.env != "twin" and pd.notna(x.q_idx):
            layer = pool[x.env, x.db_id, x.family]
            if x.q_idx in layer:
                raise ValueError("duplicate pool input")
            layer[int(x.q_idx)] = x.q_id
    targets = defaultdict(list)
    for x, env in _population():
        targets[env].append(x.target_id)

    scores = defaultdict(Counter)
    half = {}
    for frame in _shards("g/ref", c.CELL + ["in_e_fold", "ref_state", "tier"]):
        for x in frame.itertuples():
            if not x.in_e_fold:
                continue
            s = scores[x.target_id, x.db_id, x.q_idx]
            if x.ref_state == "holds":
                s["V"] += 1
                if pd.notna(x.tier) and x.tier in ("S", "C", "P"):
                    s["L"] += 1
                    e = x.exact_id
                    if e not in half:
                        half[e] = "H" + str(int(c.digest("G.half", structs.get(e, e)), 16) % 2)
                    s[half[e]] += 1
    actual = defaultdict(dict)
    for group, x in _selections():
        if x.q_idx in actual[group]:
            raise ValueError(f"duplicate selection {group} {x.q_idx}")
        actual[group][x.q_idx] = bool(x.selected)

    mismatches, bad_quota, checked = 0, 0, 0
    for (env, db, family), inputs in pool.items():
        k = min(4, len(inputs))
        tie = {q: c.digest("G.tie", env, db, family, qid) for q, qid in inputs.items()}
        strategies = [("*", "R", j) for j in range(20)]
        strategies += [(t, a, None) for t in targets[env] for a in ("L", "V", "H0", "H1")]
        for t, a, draw in strategies:
            if a == "R":
                order = sorted(inputs, key=lambda q: (
                    c.digest("G.random", env, db, family, draw, inputs[q]), inputs[q], q))
            else:
                # E_fold is fixed within a target, so the numerators suffice.
                order = sorted(inputs, key=lambda q: (
                    -_need(scores, (t, db, q), "g/ref")[a], tie[q], inputs[q], q))
            chosen = set(order[:k])
            rows = actual.pop((env, db, family, t, a, draw), {})
            mismatches += sum(rows.get(q) != (q in chosen) for q in inputs)
            mismatches += len(rows.keys() - inputs.keys())
            bad_quota += int(sum(rows.values()) != k or not rows.keys() <= inputs.keys())
            checked += 1
    mismatches += sum(map(len, actual.values()))
    bad_quota += len(actual)
    return dict(mismatched_rows=mismatches, quotas_equal=bad_quota == 0,
                quota_violations=bad_quota, checked=checked)


# One event set per candidate and stage. A portfolio is a union, never
# a product of independent slot probabilities.
def _copies(admission):
    result = {}
    for (f, r), batch in cohorts.copy_templates().groupby(["fold", "rep"]):
        ids = batch.sort_values("place").exact_id.tolist()
        if len(ids) < 5:
            raise ValueError(f"no five-element subset for {(f, r)}")
        result[int(f), int(r)] = [
            tuple(e for e in subset if _need(admission, e, "admission"))
            for subset in combinations(ids, 5)]
    return result


def _batches(fold, ports, copies):
    for r in sorted({rep for f, rep, _ in ports if f == fold}):
        yield {**{a: [ports[fold, r, a]] for a in ["M0", *c.HIST]},
               "Copy5": copies[fold, r]}


def _mean(rows):
    rows = list(rows)
    if not rows:
        raise ValueError("empty expectation")
    return {k: sum(row[k] for row in rows) / len(rows) for k in rows[0]}


def _minus(left, right):
    return {k: v - right[k] for k, v in left.items()}


def _evaluate(t, batches, keys, rows, reached, evidence, scale):
    counts = Counter(db for db, _ in keys)
    weights = {k: scale / len(counts) / counts[k[0]] for k in keys}
    events = {}
    strict = set()
    for e in {e for batch in batches for subsets in batch.values() for ids in subsets for e in ids}:
        row = _need(rows, e, f"cells for {t}")
        stages = events[e] = {stage: set() for stage in "DROY"}
        alarm = False
        for k in keys:
            v = _need(row, k, (t, e))
            alarm |= v == c.ALARM
            if v in (c.F1, c.F2, c.HIT):
                stages["D"].add(k)
                if reached(e, k):
                    stages["R"].add(k)
            if v in (c.F2, c.HIT):
                stages["O"].add(k)
            if v == c.HIT:
                stages["Y"].add(k)
        if _decision(t, e, stages["Y"], alarm, evidence) == "strict":
            strict.add(e)

    def portfolio(ids):
        scores = {"S": 100.0 if strict.intersection(ids) else 0.0}
        for stage in "DROY":
            union = set().union(*(events[e][stage] for e in ids))
            scores[stage] = sum(weights[k] for k in sorted(union))
        return scores

    arms = {a: _mean(_mean(portfolio(ids) for ids in batch[a]) for batch in batches)
            for a in batches[0]}
    arms["Hist"] = _mean(arms[a] for a in c.HIST)
    return arms


def g_effects():
    """Rescore each strategy from its own keys, then average draws and targets."""
    ports = cohorts.portfolios()
    copies = _copies(_admission())
    evidence = _evidence("g")
    setup = {(x.target_id, x.db_id): x.setup_state for x in _table("g/setup_state").itertuples()}
    selected = defaultdict(set)
    for (env, db, _, t, a, draw), x in _selections():
        if x.selected and a in ("L", "V", "R"):
            selected[env, t, a, draw].add((db, int(x.q_idx)))
    candidates = {e for ids in ports.values() for e in ids}
    candidates.update(e for sets in copies.values() for ids in sets for e in ids)
    rows = _cells("g/cells", candidates)
    tiers = defaultdict(dict)
    for frame in _shards("g/ref", c.CELL + ["tier"]):
        frame = frame[frame.exact_id.isin(candidates)]
        for e, t, db, q, tier in frame.itertuples(index=False, name=None):
            tiers[t][e, (db, q)] = tier
    groups = defaultdict(list)
    for x, env in _population():
        t = x.target_id
        batches = list(_batches(x.fold, ports, copies))

        def score(a, j=None):
            subset = _need(selected, (env, "*" if a == "R" else t, a, j), "selections")
            keys = sorted(k for k in subset if _need(setup, (t, k[0]), "setup_state") == "equal")
            if not keys:
                raise FileNotFoundError(f"no valid setup for {t}")
            def reached(e, k):
                tier = _need(tiers[t], (e, k), "g/ref")
                if pd.isna(tier):
                    raise FileNotFoundError(f"missing G tier {(t, e, k)}")
                return tier in ("S", "C", "P")

            return _evaluate(t, batches, keys, rows[t], reached, evidence, 100)

        location, valid = score("L"), score("V")
        random = [score("R", j) for j in range(20)]
        target = {}
        for arm in ("Hist", "M0", "Copy5"):
            r = _mean(s[arm] for s in random)
            target[arm] = {"L": location[arm], "V": valid[arm], "R": r,
                           "L-R": _minus(location[arm], r), "L-V": _minus(location[arm], valid[arm])}
        groups[x.g_group].append(target)
    return {group: {arm: {p: _mean(t[arm][p] for t in members) for p in members[0][arm]}
                    for arm in members[0]} for group, members in groups.items()}

def _trace():
    # Keep compact array rows. Resolve both axes by the recorded index.
    by_target = defaultdict(dict)
    for path in sorted((c.BUILD / "h/trace").glob("*.npz")):
        done = path.with_suffix(".done")
        if not done.exists():
            done = path.with_suffix(".npz.done")
        index = json.loads(done.read_text(encoding="utf-8"))["index"]
        with np.load(path) as arrays:
            for i, (t, ids, qs) in enumerate(index):
                m = arrays[f"m{i}"]
                if m.shape != (len(ids), len(qs)):
                    raise ValueError(f"bad trace dimensions {path} {t}")
                by_target[t][path.stem] = ({e: j for j, e in enumerate(ids)},
                                           {q: j for j, q in enumerate(qs)}, m)
    return by_target


def _bootstrap(delta, functions, a, b):
    clusters = defaultdict(list)
    for t, values in delta.items():
        clusters[functions[t]].append(values["S"])
    n = len(clusters)
    if n < 5:
        return None
    sums = np.array([sum(clusters[f]) for f in sorted(clusters)])
    sizes = np.array([len(clusters[f]) for f in sorted(clusters)])
    draws = c.rng("H.bootstrap", "G122", "all", a, b, "S").integers(0, n, (10000, n))
    sample = sums[draws].sum(axis=1) / sizes[draws].sum(axis=1)
    return np.quantile(sample, [0.025, 0.975]).tolist()


def h_effects():
    """G122, with equal batch weights even when subset counts differ."""
    copies, ports = _copies(_admission()), cohorts.portfolios()
    targets = cohorts.targets()
    traces = _trace()
    evidence = _evidence("h")
    mats = _original()
    extra = {}
    per_target = {}
    for t, target in targets.sort_index().iterrows():
        keys, rows = _old_rows(mats[t])
        batches = list(_batches(target.fold, ports, copies))
        required = {e for batch in batches for ids in batch["Copy5"] for e in ids}
        if required - rows.keys():
            if not extra:
                extra = _cells("h/cells")
            for e in required - rows.keys():
                rows[e] = _need(extra[t], e, "h/cells")

        def reached(e, k):
            if target.get("cont_logic", False):               # no reliable location: unknown, never counted as reached
                return False
            db, q = k
            ids, qs, m = _need(traces[t], db, "h/trace")
            tier = m[_need(ids, e, "trace id"), _need(qs, q, "trace query")]
            if tier == 255:
                raise FileNotFoundError(f"unmeasured decidable cell {(t, e, db, q)}")
            return tier in (c.TIER_CODE["S"], c.TIER_CODE["C"], c.TIER_CODE["P"])

        per_target[t] = _evaluate(t, batches, keys, rows, reached, evidence, 1000)

    arms = {a: _mean(v[a] for v in per_target.values()) for a in next(iter(per_target.values()))}
    contrasts = {}
    for a, b in (("Hist", "Copy5"), ("Hist", "M0"), ("M1", "Copy5")):
        delta = {t: _minus(v[a], v[b]) for t, v in per_target.items()}
        contrasts[f"{a}-{b}"] = dict(mean=_mean(delta.values()), by_target=delta,
                                     S_ci95=_bootstrap(delta, targets.function, a, b))
    return dict(subsets=sum(map(len, copies.values())), arms=arms, contrasts=contrasts)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="JSON destination")
    args = parser.parse_args(argv)
    result = {}
    for section in (archive, f_sets, g_selection, g_effects, h_effects):
        try:
            result[section.__name__] = section()
        except FileNotFoundError as exc:
            result[section.__name__] = dict(status="not_available", missing=exc.filename or str(exc))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2,
                                    allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
