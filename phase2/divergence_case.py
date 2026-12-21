"""分歧信号的单例分析：一个现有 oracle 漏掉、但有「两边不对称」改写对的变异体，逐对看两边的输出。

不是预定检验，只用来解释第 0 步检验二为什么不通过。复用 `phase2/divergence.py` 的查询池、插桩构建和分级，
只看六个现有 oracle。需要先跑过 `make divergence`（插桩版和 sites.json 在 builds/_divcov/）。

    pairs  对每个能观察到该变异体的库，把现有 oracle 的成立改写对分级（N/S/C/P），
           对不对称的（P 或 C）再看变异体上两边的结果：两边都没变 / 两边变成同一个错答案 / 抓到 / 变异体上报错。
           每级计数应与 builds/_divcov/db/*.json 里存下的汇总一致（脚本会核对并报告）。
    probe  在某个库的建库语句上，用基线和变异体各跑几条 SQL，打印结果。

例：
    python phase2/divergence_case.py pairs r3__free__sqlite3ExprCollSeq__0
    python phase2/divergence_case.py probe r3__free__sqlite3ExprCollSeq__0 --db sqlite-0061 \\
        "SELECT count(*) FROM t0 WHERE t0.c0 = 'A'" "SELECT count(*) FROM t0 WHERE t0.c0 COLLATE NOCASE = 'A'"
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

OUT_DIR = REPO_ROOT / "builds" / "_case"
SAME = "两边都没变"
SAME_WRONG = "两边变成同一个错答案"
KILLED = "抓到"
UNDEFINED = "变异体上报错"
EXAMPLES_PER_KIND = 4


def outcome(base_a, base_b, mut_a, mut_b) -> str:
    """一个在基线上成立（base_a == base_b）的改写对，在变异体上的结局。None 表示报错或无结果。"""
    if mut_a is None or mut_b is None:
        return UNDEFINED
    if mut_a != mut_b:
        return KILLED
    if mut_a == base_a and mut_b == base_b:
        return SAME
    return SAME_WRONG


def _mutant(mid: str) -> dict:
    from phase2 import divergence as dv
    for m in dv.load_mutant_records():
        if m["id"] == mid:
            return m
    raise SystemExit(f"没有这个变异体：{mid}")


def stored_tiers(mid: str) -> collections.Counter:
    """第 0 步存下的、六个现有 oracle 在该变异体上的分级计数（按 oracle 累加）。"""
    from phase2 import divergence as dv
    out: collections.Counter = collections.Counter()
    for p in sorted(dv.DB_DIR.glob("*.json")):
        for key, m, tier, n, _defined, _killed in json.loads(p.read_text(encoding="utf-8"))["base"]:
            if m == mid:
                out[tier] += n
    return out


def analyze_db(tid: str, m: dict, slots: list[int], oracles: list) -> dict:
    from phase2 import divergence as dv
    from phase2 import mutant_probe as mp
    from phase2 import oracle as om
    from phase2.query_parts import split_query
    from phase2.query_pool import build_pool
    from phase2.rescore import relations_of, run_queries
    tgt = dv._targets()[tid]
    setup = tgt["setup"]
    base = str(mp.WORK / "base_sqlite3")
    pool = build_pool(split_query(tgt["query"]), setup, relations_of(base, setup), f"{mp.SEED}/{tid}")
    pairs = {k: list(dict.fromkeys(p for q in pool for p in om.instantiate(o, q.slots()))) for k, o in oracles}
    texts = list(dict.fromkeys(s for ps in pairs.values() for p in ps for s in p))
    on_base = run_queries(base, setup, texts)
    owners: dict[tuple[str, str], set[str]] = collections.defaultdict(set)
    for k, ps in pairs.items():
        for a, b in ps:
            if on_base[a] is not None and on_base[b] is not None and on_base[a] == on_base[b]:
                owners[tuple(sorted((a, b)))].add(k)
    need = list(dict.fromkeys(s for p in owners for s in p))
    fwd, _ = dv.coverage(need, setup, on_base)
    bwd, _ = dv.coverage(need[::-1], setup, on_base)
    got = run_queries(m["binary"], setup, need)

    def vec(t, cov):
        return tuple(cov[t].get(s, 0) for s in slots) if t in cov else None

    tiers: collections.Counter = collections.Counter()
    kinds: collections.Counter = collections.Counter()
    examples: dict[str, list] = collections.defaultdict(list)
    for (a, b), keys in owners.items():
        va, vb = vec(a, fwd), vec(b, fwd)
        if va is None or vb is None or va != vec(a, bwd) or vb != vec(b, bwd):
            continue
        tier = dv.classify(va, vb)
        for k in keys:
            tiers[tier] += 1
        if tier not in dv.ASYM:
            continue
        kind = outcome(on_base[a], on_base[b], got[a], got[b])
        kinds[f"{tier}|{kind}"] += 1
        if len(examples[kind]) < EXAMPLES_PER_KIND:
            examples[kind].append({"tier": tier, "oracles": sorted(k.split("/", 1)[1] for k in keys),
                                   "counts": [list(va), list(vb)], "a": a, "b": b,
                                   "base": [list(on_base[a]), list(on_base[b])],
                                   "mutant": [list(got[a] or []), list(got[b] or [])]})
    return {"setup": setup, "setup_runs_site": bool(dv.setup_slots(setup) & set(slots)),
            "sound_pairs": len(owners), "tiers_per_oracle": dict(tiers), "asym_outcomes": dict(sorted(kinds.items())),
            "examples": examples}


def cmd_pairs(args) -> int:
    from phase2 import divergence as dv
    m = _mutant(args.mutant)
    slots = json.loads(dv.SITES_JSON.read_text(encoding="utf-8"))["mutants"][args.mutant]["slots"]
    oracles = [o for o in dv.all_oracles() if o[0].startswith(dv.BASELINE_PREFIX)]
    dbs = {tid: analyze_db(tid, m, slots, oracles) for tid in m["databases"]}
    tiers = collections.Counter()
    totals = collections.Counter()
    for d in dbs.values():
        tiers.update(d["tiers_per_oracle"])
        for k, v in d["asym_outcomes"].items():
            totals[k.split("|", 1)[1]] += v
    stored = stored_tiers(args.mutant)
    result = {"mutant": args.mutant, "existing_oracles_catching": m["existing"], "databases": dbs,
              "asym_outcomes_total": dict(totals), "tiers_recomputed": dict(tiers), "tiers_stored": dict(stored),
              "tiers_match_stored": dict(tiers) == dict(stored)}
    out = Path(args.out) if args.out else OUT_DIR / f"{args.mutant.replace(':', '_')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"不对称改写对的结局：{dict(totals)}")
    print(f"分级计数 重算 {dict(tiers)}，存档 {dict(stored)}，一致：{result['tiers_match_stored']}")
    print(f"明细：{out}")
    return 0 if result["tiers_match_stored"] else 1


def cmd_probe(args) -> int:
    from phase2 import divergence as dv
    from phase2 import mutant_probe as mp
    from tools.run_sql import run_sql
    m = _mutant(args.mutant)
    setup = dv._targets()[args.db]["setup"]
    for name, binary in (("基线", str(mp.WORK / "base_sqlite3")), ("变异体", m["binary"])):
        r = run_sql(binary, setup + list(args.sql), timeout=30)
        print(f"== {name}")
        for i, q in enumerate(args.sql):
            k = len(setup) + i
            print(f"  {r.errors[k] or r.per_statement[k]}  <-  {q}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pairs", help="逐对分析一个变异体在现有 oracle 改写对上的结局")
    p.add_argument("mutant")
    p.add_argument("--out", help=f"明细 JSON 的路径（默认 {OUT_DIR.relative_to(REPO_ROOT)}/<变异体>.json）")
    p.set_defaults(func=cmd_pairs)
    q = sub.add_parser("probe", help="在某个库上用基线和变异体各跑几条 SQL")
    q.add_argument("mutant")
    q.add_argument("--db", required=True, help="开发集库，如 sqlite-0061")
    q.add_argument("sql", nargs="+")
    q.set_defaults(func=cmd_probe)
    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
