"""Collect pre-2019 SQLite fixes and prepare an independent OracleEvo manifest."""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

from tools import collect_candidates as candidates, collect_gitlog as gitlog, tcltest
from . import common as c
from .adapters import archive

REPO = c.REPO_ROOT / "third_party/sqlite"
BUILDS = c.REPO_ROOT / "builds"
OLD_CLI = BUILDS / "_oldcli"
SINCE = "2004-09-01"
UNTIL = "2019-01-01"
_SPACE = r"(?:[ \t]|\\\r?\n)+"
_TEST = re.compile(r"^([ \t]*)do_test[ \t]+([^\s;]+)" + _SPACE + r"(?=\{)", re.M)
_COMMAND = re.compile(r"(execsql|db[ \t]+eval)" + _SPACE + r"(?=\{)")
_SKIP = re.compile(r"(?:[ \t\r\n;]|#[^\n]*(?:\n|$))*")
_EXPECTED = re.compile(_SPACE + r"(?=\{)")
_END = re.compile(r"[ \t\r]*(?=[;\n]|$)")
_RESERVED = re.compile("heldout|holdout", re.I)


def _commands(body: str) -> list[tuple[str, str]]:
    """Accept only complete commands with one literal braced SQL argument."""
    i, commands = 0, []
    while (i := _SKIP.match(body, i).end()) < len(body):
        m = _COMMAND.match(body, i)
        if not m:
            return []
        sql, i = tcltest._read_word(body, m.end())
        if sql is None or "$" in sql or "[" in sql or not _END.match(body, i):
            return []
        commands.append(("execsql" if m[1] == "execsql" else "db eval", sql))
    return commands


def normalize(text: str, forms: dict | None = None) -> str:
    """Rewrite simple do_test blocks, optionally recording each new case's source form."""
    chunks, start, skip = [], 0, 0
    for m in _TEST.finditer(text):
        indent, name = m.groups()
        if m.start() < skip or _RESERVED.search(name):
            continue
        body, skip = tcltest._read_word(text, m.end())
        arg = _EXPECTED.match(text, skip)
        if body is None or not arg:
            continue
        expected, skip = tcltest._read_word(text, arg.end())
        if expected is None or not _END.match(text, skip):
            continue
        commands = _commands(body)
        if not commands:
            continue
        kind, sql = commands[-1]
        chunks.append(text[start:m.start()])
        for _, setup in commands[:-1]:
            chunks.append(f"{indent}execsql {{{setup}}}\n")
        chunks.append(f"{indent}do_execsql_test {name} {{{sql}}} {{{expected}}}")
        start = skip
        if forms is not None:
            case = tcltest.Case(name, sql.strip(), expected.strip())
            forms[case] = "do_test multiple" if len(commands) > 1 else f"do_test {kind}"
    return "".join([*chunks, text[start:]])


def regression_cases(repo: Path, sha: str, files: list[str], read=gitlog._git) -> list[dict]:
    """Compare normalized files on both sides, keeping only new query cases."""
    found = []
    for path in files:
        if _RESERVED.search(path) or not re.fullmatch(r"test/[^/]+\.test|ext/.+\.test", path):
            continue
        try:
            after = read(repo, "show", f"{sha}:{path}")
        except RuntimeError as exc:
            if "does not exist in" in str(exc) or "exists on disk, but not in" in str(exc):
                continue  # deleted file
            raise
        try:
            before = read(repo, "show", f"{sha}^1:{path}")
        except RuntimeError as exc:
            if "does not exist in" not in str(exc) and "exists on disk, but not in" not in str(exc):
                raise
            before = ""
        forms = {}
        new = tcltest.new_cases(normalize(before), normalize(after, forms))
        cases = [dict(asdict(x), form=forms.get(x, "do_execsql_test")) for x in new
                 if not _RESERVED.search(x.name) and tcltest.is_query(x.sql)]
        if cases:
            found.append(dict(origin="regression-test", commit=sha, file=path, cases=cases))
    return found


def collect(since: str, until: str, commits=gitlog.iter_commits, read=gitlog._git) -> tuple[list, dict]:
    """Use the calendar date of Git's committer timestamp, inclusive start and exclusive end."""
    # Git's --since can inherit the time of day. Filter the exact dates ourselves.
    lower = date.fromisoformat(since) - timedelta(days=1)
    steps = dict.fromkeys(("commits", "with_signal", "touches_engine", "after_exclusions",
                           "with_query", "with_fossil"), 0)
    excluded, records = Counter(), []
    for sha, stamp, message, fossil, files in commits(REPO, f"{lower}T00:00:00Z"):
        if not since <= stamp[:10] < until:
            continue
        steps["commits"] += 1
        signal = gitlog.message_signal(message)
        if not signal:
            continue
        steps["with_signal"] += 1
        if not gitlog.touches_engine(files):
            continue
        steps["touches_engine"] += 1
        reason = gitlog.exclusion_reason(message)
        if reason:
            excluded[reason] += 1
            continue
        steps["after_exclusions"] += 1
        tests = regression_cases(REPO, sha, files, read)
        if not tests:
            continue
        steps["with_query"] += 1
        if not fossil:
            continue
        steps["with_fossil"] += 1
        records.append(dict(gitlog.make_record(sha, stamp, message, fossil, tests), signal=signal))
    merged = candidates.dedupe(records)
    kept, dropped = candidates.drop_unacceptable(merged)
    for n, row in enumerate(kept, 1):
        row["candidate_id"] = f"old-{n:04d}"
        if problems := candidates.validate(row):
            raise ValueError(problems)
    steps.update(deduplicated=len(merged), candidates=len(kept))
    return kept, dict(since=since, until_exclusive=until, steps=steps, excluded=excluded,
                      dropped=len(dropped), by_year=Counter(r["fix"]["date"][:4] for r in kept),
                      by_signal=Counter(r["signal"] for r in kept),
                      query_cases_by_form=Counter(x["form"] for r in kept for t in r["test"] for x in t["cases"]))


def build(out: Path, workers: int) -> int:
    """Delegate both version selection and compilation to the existing builder."""
    from tools import build_candidates, build_sqlite
    # 2009 to 2016 sources link the shell against a shared library that is not copied, so ask for a static one first.
    build_sqlite.CONFIGURE_VARIANTS = [["--disable-shared"], ["--disable-shared", "--disable-tcl"], []]
    code = build_candidates.main(["--candidates", str(out / "candidates.jsonl"),
                                  "--out", str(out / "builds.jsonl"), "--report", str(out / "builds"),
                                  "--workers", str(workers), "--builds", str(BUILDS)])
    if code == 0:
        # T2 hardcodes a rerun command that would overwrite the original corpus.
        command = f"python -m oracleevo.newbugs build --out {shlex.quote(str(out))} --workers {workers} --force"
        report = c.read_json(out / "builds.json")
        c.write_json(out / "builds.json", dict(report, command=command))
        md = out / "builds.md"
        md.write_text(md.read_text(encoding="utf-8").replace(build_candidates.COMMAND, command, 1),
                      encoding="utf-8")
    return code


PROBE = ".mode quote\n.headers off\n.print ##STMT 0\nSELECT 'a', NULL;\n"


def speaks(binary: Path) -> bool:
    """Whether a version's own shell understands the script format of tools/run_sql.py."""
    got = subprocess.run([str(binary), "-batch", ":memory:"], input=PROBE, capture_output=True, text=True)
    return got.stdout.split() == ["##STMT", "0", "'a',NULL"]


def own_shell(sha: str, flags: tuple) -> str | None:
    """Link oldshell.c with the library of one version. Returns the reason when that fails."""
    from tools import build_sqlite as b
    key = b.build_key(sha, b.normalize_flags(list(flags)))
    out, wt = OLD_CLI / key, b.DEFAULT_WT_ROOT / f"cli-{key}"
    if (out / "sqlite3").exists():
        return None
    out.mkdir(parents=True, exist_ok=True)
    try:
        b.add_worktree(REPO, wt, sha)
        with open(out / "build.log", "w", encoding="utf-8") as log:
            if b.run_logged(["./configure", "--disable-shared"], wt, log, dict(os.environ)):
                return f"configure failed, see {c.rel(out / 'build.log')}"
            # The version's own shell is compiled with extensions such as JSON. The library gets the same ones.
            given = re.findall(r"^SHELL_OPT\s*\+?=(.*)$", (wt / "Makefile").read_text(encoding="utf-8", errors="replace"), re.M)
            opts = sorted({o for line in given for o in re.findall(r"-DSQLITE_[A-Z0-9_]+(?:=\w+)?", line)} | {f"-D{f}" for f in flags})
            for step in (["make", "-j2", "libsqlite3.la", *(["OPTS=" + " ".join(opts)] if opts else [])],
                         ["gcc", "-O2", "-o", str(out / "part"), str(c.PACKAGE / "oldshell.c"), "-I.", ".libs/libsqlite3.a", "-lpthread", "-ldl", "-lm", "-lz"]):
                if b.run_logged(step, wt, log, dict(os.environ)):
                    return f"{step[0]} failed, see {c.rel(out / 'build.log')}"
        if not speaks(out / "part"):
            return "the linked shell does not answer the probe"
        os.replace(out / "part", out / "sqlite3")
        return None
    finally:
        b.remove_worktree(REPO, wt)


def shells(builds: dict, workers: int, check=speaks, link=own_shell) -> list[dict]:
    """Decide per candidate which shell runs both sides. One side without the needed commands moves both to oldshell.c."""
    ok = {cid: b for cid, b in builds.items() if b["build_status"] == "ok"}
    keys = sorted({b[k] for b in ok.values() for k in ("build_key_buggy", "build_key_fixed")})
    with ThreadPoolExecutor(max_workers=workers) as pool:
        speaking = dict(zip(keys, pool.map(lambda k: check(BUILDS / k / "sqlite3"), keys)))
        old = {cid for cid, b in ok.items() if not (speaking[b["build_key_buggy"]] and speaking[b["build_key_fixed"]])}
        todo = sorted({(ok[cid][s], tuple(ok[cid]["flags"])) for cid in old for s in ("git_buggy", "git_fixed")})
        failed = dict(zip(todo, pool.map(lambda x: link(*x), todo)))
    rows = []
    for cid, b in builds.items():
        why = [failed[b[s], tuple(b["flags"])] for s in ("git_buggy", "git_fixed")] if cid in old else []
        rows.append(dict(candidate_id=cid, shell="none" if cid not in ok or any(why) else "oldshell" if cid in old else "own",
                         reason=next((w for w in why if w), None if cid in ok else "build_failed")))
    return rows


def check_shell(rows: dict, builds: dict, shell: dict, versions: int = 12) -> dict:
    """Compare oldshell.c with the own shell of versions that have the needed commands, on every statement of their test cases."""
    from tools import canon, reproduce as t3, run_sql, testcases
    reader, counts, differ = t3.make_reader(REPO), Counter(), []
    own = [cid for cid, r in shell.items() if r["shell"] == "own"]
    picked = own[::max(1, len(own) // versions)][:versions]
    for cid in picked:
        b = builds[cid]
        if why := own_shell(b["git_fixed"], tuple(b["flags"])):
            raise ValueError(f"{cid}: {why}")
        for v in testcases.variants_of(rows[cid], lambda sha, path: normalize(reader(sha, path))):
            one, two = (run_sql.run_sql(str(d / b["build_key_fixed"] / "sqlite3"), v.statements) for d in (BUILDS, OLD_CLI))
            for sql, x, y, ex, ey in zip(v.statements, one.per_statement, two.per_statement, one.errors, two.errors):
                same = canon.equal(sql, x, y) and bool(ex) == bool(ey)
                counts["same" if same else "different"] += 1
                counts["with_rows"] += bool(x)
                if not same:
                    differ.append(sql)
    return dict(versions=picked, counts=counts, different_statements=Counter(differ))


def root_of(shell: str) -> Path:
    """The folder that holds the builds of a candidate."""
    return OLD_CLI if shell == "oldshell" else BUILDS


def reproduce(rows: dict, builds: dict, workers: int, reader, runner, shell: dict) -> list[dict]:
    """Use T3's failure handling and runner, feeding it the same text used for collection."""
    @lru_cache(maxsize=64)
    def read_file(commit, path):
        """Normalize once even when T3 retries with a longer prefix."""
        return normalize(reader(commit, path))

    def one(cid):
        """Preserve T3's explicit build failures and per-candidate exceptions."""
        if shell[cid]["shell"] == "none":
            return dict(candidate_id=cid, status="not_reproduced", reason="build_failed")
        try:
            return runner(rows[cid], builds[cid], read_file, root_of(shell[cid]["shell"]))
        except Exception as exc:
            return dict(candidate_id=cid, status="not_reproduced",
                        reason=f"script error: {type(exc).__name__}: {exc}")

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(one, rows))


def families(rows: dict) -> dict:
    """Join fixes transitively via shared ticket keys, including multi-ticket commits."""
    parent = {}

    def root(key):
        """Follow merged fix and ticket keys to their shared label."""
        while key != parent.setdefault(key, key):
            key = parent[key]
        return key

    for row in rows.values():
        fix = row["fix"]["git"][-1]
        for ref in row.get("report_refs", []):
            if ref["kind"] == "ticket":
                a, b = root(fix), root(candidates.report_key(ref))
                parent[a] = parent[b] = max(a, b)  # ticket: sorts after hex commits
    return {cid: root(r["fix"]["git"][-1]) for cid, r in rows.items()}


def pool_inputs(parts, setup: list, fixed: Path, seed: str) -> list:
    """Generate the archive-style input pool on the fixed binary."""
    from phase2 import query_pool, rescore
    relations = rescore.relations_of(str(fixed), setup)
    return [q.slots() for q in query_pool.build_pool(parts, setup, relations, seed)]


def manifest(rows: dict, builds: dict, results: list, used: dict, seed: int, shell: dict,
             inputs=pool_inputs, binaries=root_of) -> tuple[dict, dict]:
    """Select T3 reproductions and apply the same five independence checks as evaluate."""
    from phase2.query_parts import split_query
    groups, targets, seen = families(rows), [], set()
    counts = dict(candidates=len(rows), build_ok=sum(b["build_status"] == "ok" for b in builds.values()),
                  reproduced=0, unsplittable=0, splittable=0, used_before=0, duplicate_fix=0)
    for r in results:
        if r["status"] != "reproduced":
            continue
        counts["reproduced"] += 1
        cid = r["candidate_id"]
        row, b = rows[cid], builds[cid]
        d = r["diverging_query"] - 1
        setup, query = r["statements"][:d], r["statements"][d]
        parts = split_query(query)
        if not parts:
            counts["unsplittable"] += 1
            continue
        counts["splittable"] += 1
        fix = b["git_fixed"]
        if fix in seen:
            counts["duplicate_fix"] += 1
            continue
        root = binaries(shell[cid]["shell"])
        target = archive.build(root / b["build_key_buggy"] / "sqlite3")
        keys = dict(target_id=cid, family=groups[cid], fix=fix, build=target["sha256"],
                    setup=archive.setup_hash(setup))
        if any(v in used[k] for k, v in keys.items()):
            counts["used_before"] += 1
            continue
        fixed = root / b["build_key_fixed"] / "sqlite3"
        targets.append(dict(target_id=cid, kind="real", family=groups[cid], fix_commit=fix,
                            title=row["title"], source_url=row["source"][0]["url"],
                            report_url=row["report_url"], fix_date=row["fix"]["date"], flags=b["flags"], shell=shell[cid]["shell"],
                            target=target, reference=archive.build(fixed), setup=setup, query=query,
                            inputs=inputs(parts, setup, fixed, f"{seed}/{cid}")))
        seen.add(fix)
    counts.update(by_shell=Counter(t["shell"] for t in targets), targets=len(targets), families=len({t["family"] for t in targets}),
                  by_year=Counter(t["fix_date"][:4] for t in targets))
    data = dict(provenance="Local SQLite master Git history, pre-2019 fixes and regression tests",
                rule="T3 reproduced, splittable divergence, unused by evaluate.used_before, one per fix",
                seed=seed, targets=targets)
    return data, counts


OUTPUTS = {"collect": ("candidates.jsonl", "funnel.json"),
           "build": ("builds.jsonl", "builds.json", "builds.md"),
           "shells": ("shells.jsonl",), "check-shell": ("shell_check.json",),
           "reproduce": ("repro.jsonl", "repro_summary.json"),
           "manifest": ("manifest.json", "summary.json")}


def main(argv=None) -> int:
    """Check every output of a stage before doing work."""
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="stage", required=True)
    for stage in OUTPUTS:
        sub = subs.add_parser(stage)
        sub.add_argument("--out", type=Path, default=Path("independent"), help="stage directory")
        sub.add_argument("--force", action="store_true", help="replace this stage's outputs")
        if stage == "collect":
            sub.add_argument("--since", default=SINCE, help=f"inclusive, default {SINCE}")
            sub.add_argument("--until", default=UNTIL, help=f"exclusive, default {UNTIL}")
        elif stage == "manifest":
            sub.add_argument("--seed", type=int, default=20261220)
        else:
            sub.add_argument("--workers", type=int, default=12 if stage == "reproduce" else 10)
    args = parser.parse_args(argv)
    out = args.out
    for name in OUTPUTS[args.stage]:
        if (out / name).exists() and not args.force:
            parser.error(f"{out / name} exists, use --force to replace")
    if args.stage == "collect":
        try:
            since, until = (date.fromisoformat(x).isoformat() for x in (args.since, args.until))
        except ValueError as exc:
            parser.error(str(exc))
        if not since < until <= UNTIL:
            parser.error(f"require since < until <= {UNTIL}")
        kept, summary = collect(since, until)
        c.write_jsonl(out / "candidates.jsonl", kept)
        c.write_json(out / "funnel.json", summary)
    elif args.stage == "build":
        return build(out, args.workers)
    else:
        rows = {r["candidate_id"]: r for r in c.read_jsonl(out / "candidates.jsonl")}
        builds = {r["candidate_id"]: r for r in c.read_jsonl(out / "builds.jsonl")}
        if rows.keys() != builds.keys() or any(builds[k]["git_fixed"] != r["fix"]["git"][-1]
                                               for k, r in rows.items()):
            parser.error("builds.jsonl does not match candidates.jsonl")
        if args.stage == "shells":
            made = shells(builds, args.workers)
            c.write_jsonl(out / "shells.jsonl", made)
            print(json.dumps(Counter(r["shell"] for r in made)), json.dumps(Counter(r["reason"] for r in made if r["reason"])))
            return 0
        shell = {r["candidate_id"]: r for r in c.read_jsonl(out / "shells.jsonl")}
        if args.stage == "check-shell":
            summary = check_shell(rows, builds, shell)
            c.write_json(out / "shell_check.json", summary)
        elif args.stage == "reproduce":
            from tools import reproduce as t3
            results = reproduce(rows, builds, args.workers, t3.make_reader(REPO), t3.reproduce_candidate, shell)
            summary = t3.summarize(results, rows)
            c.write_jsonl(out / "repro.jsonl", results)
            c.write_json(out / "repro_summary.json", summary)
        else:
            from . import evaluate
            results = c.read_jsonl(out / "repro.jsonl")
            if Counter(r["candidate_id"] for r in results) != Counter(rows.keys()):
                parser.error("repro.jsonl does not match candidates.jsonl")
            data, summary = manifest(rows, builds, results, evaluate.used_before({}), args.seed, shell)
            c.write_json(out / "manifest.json", data)
            c.write_json(out / "summary.json", summary)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
