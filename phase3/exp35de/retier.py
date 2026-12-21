"""Container only (needs sqlglot). Classify 2,000 hash-chosen trace units again from the stored location counts.

The tier rule is written out here a second time and shares no code with trace.py. `verify` reads the result and
accepts it only if the tier file is still the one named here.
"""
from __future__ import annotations

import argparse

from phase2.divergence import SITES_JSON
from phase3.exp35 import score

from . import common as c
from . import data as d
from . import replay

KEYS = ["exact_id", "target_id", "db_id", "q_idx"]
UNITS = 2000


def counts(text) -> dict:
    return dict(tuple(map(int, y.split(":"))) for y in text.split(",")) if text else {}


def tier(left: list, right: list) -> str:
    if not any(left) and not any(right):
        return "N"
    if not any(left) or not any(right):
        return "P"
    return "S" if left == right else "C"


def main(argv=None) -> int:
    argparse.ArgumentParser(prog="python -m phase3.exp35de retier", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args(argv)
    path = c.BUILD / "trace/trace_tiers.parquet"
    f = c.read_table(path, [*KEYS, "trace_tier"])
    x = f[f.trace_tier != "U"].drop_duplicates(KEYS)
    x = x.assign(h=[c.digest(c.SEED, "verify-trace", str(e), str(t), str(b), int(q)) for e, t, b, q in x[KEYS].itertuples(index=False, name=None)])
    x = x.sort_values("h").head(UNITS)
    sites, slots, templates = c.read_json(SITES_JSON)["mutants"], replay.load_slots(), d.templates()
    bad, seen = [], {}
    for db, g in x.groupby("db_id"):
        texts = {}
        for p in (c.BUILD / f"trace/texts/{db}.parquet", c.B3 / "shards" / str(db) / "texts.parquet"):
            if p.exists():
                t = c.read_table(p, ["sql", "cov_fwd"]).dropna()
                texts.update(zip(t.sql, t.cov_fwd))
        for e, m, b, q, want in g[[*KEYS, "trace_tier"]].itertuples(index=False, name=None):
            left, right = ([counts(texts[s]).get(k, 0) for k in sites[m]["slots"]] for s in score._instantiate(templates[e], slots[b, int(q)]))
            got = tier(left, right)
            seen[got] = seen.get(got, 0) + 1
            if got != want:
                bad.append([e, m, str(b), int(q), want, got])
    out = dict(units=len(x), by_tier=dict(sorted(seen.items())), different=len(bad), examples=bad[:5], tiers_sha256=c.sha256_file(path))
    c.write_json(c.RESULTS / "trace_retier.json", out)
    print(out)
    return 0 if not bad else 1
