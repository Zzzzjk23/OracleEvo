"""One-off builder for corpus/paper_entries.jsonl from the cached sources.

Usage: python -I build_entries.py <repo-root>
Every evidence / SQL string is read from (or checked against) a cached file.
"""
import json
import re
import sys
from pathlib import Path

if len(sys.argv) != 2 or sys.argv[1] in ("-h", "--help"):
    sys.exit(__doc__)
ROOT = Path(sys.argv[1])
BASE = "corpus/raw/papers/"


def lines(rel):
    return (ROOT / rel).read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").split("\n")


def find(ls, pred, what):
    hits = [i for i, l in enumerate(ls) if pred(l)]
    assert hits, "not found: " + what
    return hits[0]


def entry(paper, title, found_by, bug_type, source_url, cache_file, evidence,
          report_urls=(), fix_refs=(), test=None, expected_hint=None, **extra):
    text = "\n".join(lines(cache_file))
    assert evidence in text, evidence
    for link in list(report_urls) + list(fix_refs):
        assert link in evidence or link in text, link
    d = dict(paper=paper, title=title, found_by=found_by, bug_type=bug_type,
             report_urls=list(report_urls), fix_refs=list(fix_refs), test=test,
             expected_hint=expected_hint, source_url=source_url,
             cache_file=cache_file, evidence=evidence)
    d.update(extra)
    return d


out = []

# ---- EET: logic bugs = the SQLite links present in the authors' feature sheet
eet_file = BASE + "EET/sqlite_bugs.md"
sheet = "\n".join(lines(BASE + "EET/EET-Bug-features.csv"))
logic_links = set(re.findall(r"(https://sqlite\.org/forum/forumpost/\w+),SQLite", sheet))
md = lines(eet_file)
for i, l in enumerate(md):
    m = re.match(r"\d+\. (.*)", l)
    if not m:
        continue
    url = md[i + 1].split("Link: ")[1].strip()
    if url not in logic_links:
        print("EET skipped (not in logic-bug sheet):", m.group(1), url)
        continue
    out.append(entry(
        "EET", m.group(1), "EET", "logic",
        "https://github.com/JZuming/EET/blob/b31d2534bc1079fdeda5333c73bcb99b611efe8e/docs/bugs/sqlite_bugs.md",
        eet_file, "\n".join(md[i:i + 3]), report_urls=[url],
        type_source="authors' logic-bug feature sheet (cached EET/EET-Bug-features.csv) linked from README; paper Table 3 gives SQLite 9 logic, 0 crash, 1 error"))

# ---- CODDTest
cf = BASE + "CODDTest/2501.11252.txt"
c = lines(cf)
src = "https://arxiv.org/pdf/2501.11252"


def listing(ls, start_pred, end_pred):
    a = find(ls, start_pred, "start")
    b = next(i for i in range(a, len(ls)) if end_pred(ls[i]))
    return ls[a:b + 1]


def statements(block):
    """Split listing lines into SQL statements; drop line numbers, O/A/F labels and comments."""
    stmts, cur = [], []
    for l in block:
        l = re.sub(r"^(\d\d |[OAF] )", "", l)
        if l.startswith("--"):
            continue
        code = re.sub(r";\s*--.*$", ";", l).rstrip()
        cur.append(code)
        if code.endswith(";"):
            stmts.append("\n".join(cur))
            cur = []
    assert not cur, cur
    return stmts


l1 = listing(c, lambda l: l == "CREATE TABLE t0 (c0);", lambda l: l.startswith("F SELECT COUNT (*) FROM t0 INDEXED BY i0"))
out.append(entry(
    "CODDTest", "Listing 1: subquery-related bug in SQLite (aggregate subquery with indexed expression)",
    "CODDTest", "logic", src, cf, "2https://sqlite.org/forum/info/a68313d0545273c8",
    report_urls=["https://sqlite.org/forum/info/a68313d0545273c8"], test=statements(l1),
    expected_hint="Source: for query O (first SELECT) SQLite returned 1, while it returned 0 for query F (last SELECT); the two should agree. Listing comments: O -- 1, A -- 0, F -- 0."))

a = find(c, lambda l: l == "Listing 8. A bug found in SQLite related to JOIN.", "l8")
b = find(c, lambda l: l == "-- empty result" , "l8end") if False else next(i for i in range(a, len(c)) if c[i] == "-- empty result")
out.append(entry(
    "CODDTest", "Listing 8: A bug found in SQLite related to JOIN",
    "CODDTest", "logic", src, cf, "11https://sqlite.org/forum/forumpost/96cd4a7e9e",
    report_urls=["https://sqlite.org/forum/forumpost/96cd4a7e9e"], test=statements(c[a + 1:b]),
    expected_hint="Listing comments: O (first SELECT) -- -1, A -- empty result, F (last SELECT) -- empty result. Text: the original query generated the correct results."))

# ---- SQLRight: Table 2, SQLite rows under 'Logical Bugs'
sf = BASE + "SQLRight/sqlright_raw.txt"
s = lines(sf)
src = "https://huhong789.github.io/papers/liang:sqlright.pdf"
a = find(s, lambda l: l == "Logical Bugs", "table")
b = find(s, lambda l: l == "Crashes", "crashes")


def num_block(first, caption_prefix):
    i = find(s, lambda l: l == first, first)
    j = next(k for k in range(i, len(s)) if s[k].startswith(caption_prefix))
    return statements(s[i:j])


tests = {
    "1": (num_block("01 CREATE TABLE person (pid INT);", "Listing 1:"), "Listing 1 -- output: 10\\n10  -- expect: 10"),
    "2": (num_block("01 CREATE TABLE v0 (v1 PRIMARY KEY, v2 , v3);", "Listing 12:"), "Listing 12 -- output: 0|111|222|333  -- expect: (empty)"),
    "8": (num_block("01 CREATE TABLE v0 (v1 INTEGER PRIMARY KEY) WITHOUT ROWID;", "Listing 13:"), "Listing 13 -- output: 10|NULL  -- expect: (empty)"),
    "11": (num_block("01 CREATE TABLE v0 (v2 INT, v1 INT);", "Listing 14:"), "Listing 14 -- output: (empty)  -- expect: 10|10"),
}
basis = {
    "1": "inferred from text: 'the first bug is caused by an improper DISTINCT optimization when the table has a unique partial index' matches Listing 1 caption",
    "2": "explicit: 'Listing 12 trigger logical bug 2 in Table 2'",
    "8": "explicit: 'Listing 13 shows queries that trigger logical bug 8 in Table 2'",
    "11": "explicit: 'Listing 14 shows the query set that triggers logical bug 11 in Table 2'",
}
for l in s[a + 1:b]:
    m = re.match(r"(\d+) SQLite (.*) (INDEX|NoREC|TLP|ROWID) (\d+) (fixed|confirmed) (\S+)$", l)
    if not m:
        continue
    n, desc, oracle, _, status, fix = m.groups()
    if fix == "-":
        print("SQLRight skipped (no link):", l)
        continue
    t = tests.get(n)
    out.append(entry(
        "SQLRight", desc, "SQLRight", "Logical Bugs", src, sf, l, fix_refs=[fix],
        test=t[0] if t else None, expected_hint=t[1] if t else None,
        oracle=oracle, table_id=int(n), test_basis=basis.get(n)))

# ---- SQLaser: Table 2 'Bug Example' column (previously known bugs) + uncited references
lf = BASE + "SQLaser/2407.04294.txt"
q = lines(lf)
src = "https://arxiv.org/pdf/2407.04294"


def ref(h):
    i = find(q, lambda l: re.match(r"\[\d+\] SQLite bug %s\. " % h, l), h)
    return q[i], q[i].split()[-1].rstrip(".")


a = find(q, lambda l: l.startswith("INDEX, PRIMARY KEY, WITHOUT ROWID, NOCASE 1 "), "t2")
b = find(q, lambda l: l.startswith("Others 10 54110870"), "t2end")
seen = set()
for row in q[a:b + 1]:
    m = re.match(r"(.*) (\d+) ([0-9a-f]{7,16}) \[(\d+)\]$", row)
    assert m, row
    pattern, h = m.group(1), m.group(3)
    seen.add(h)
    ev, url = ref(h)
    urls, extra = [url], {}
    if h == "5351e920":
        extra["extra_evidence"] = q[find(q, lambda l: l.startswith("[44] "), "44")]
        urls.append("https://www.sqlite.org/src/info/5351e920f489562f")
    out.append(entry(
        "SQLaser", pattern, None, "logic", src, lf, ev, fix_refs=urls,
        context=row, note="Bug Example in Table 2: previously known logic bug analysed by the paper, not found by SQLaser", **extra))
for h in ("2363a14", "5c6146b5"):
    assert h not in seen
    ev, url = ref(h)
    out.append(entry(
        "SQLaser", None, None, None, src, lf, ev, fix_refs=[url],
        note="Appears only in the reference list as 'SQLite bug %s'; no in-text citation found, so bug type is unstated" % h))

dest = ROOT / "corpus/paper_entries.jsonl"
with dest.open("w", encoding="utf-8", newline="\n") as f:
    for e in out:
        f.write(json.dumps(e, ensure_ascii=False) + "\n")
from collections import Counter
print(Counter(e["paper"] for e in out))
print("with fix:", Counter(e["paper"] for e in out if e["fix_refs"]))
for e in out:
    if e["test"]:
        print(e["paper"], e["title"], json.dumps(e["test"]), e["expected_hint"])
