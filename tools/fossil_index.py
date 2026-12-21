"""Map SQLite Fossil hashes (and prefixes) to Git commits in the official mirror."""
from __future__ import annotations

import argparse
import bisect
import json
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

MIN_PREFIX = 8
# Fossil 在 2017 年前用 SHA1（40 位），之后用 SHA3-256（64 位）。
_TRAILER = re.compile(r"^FossilOrigin-Name:\s*([0-9a-fA-F]{64}|[0-9a-fA-F]{40})\s*$", re.M)
_URL_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?sqlite\.org/src/"
    r"(?:(?:info|commit|vinfo|ci)/([0-9a-fA-F]{8,64})|timeline\?(?:[^#]*&)?c=([0-9a-fA-F]{8,64}))",
    re.I,
)


@dataclass(frozen=True)
class Entry:
    fossil: str
    git: str
    date: str
    parent: str


class NoMatchError(LookupError):
    pass


class AmbiguousMatchError(LookupError):
    def __init__(self, prefix: str, candidates: list[Entry]):
        self.prefix = prefix
        self.candidates = candidates
        super().__init__(
            f"prefix {prefix!r} is ambiguous: " + ", ".join(e.fossil for e in candidates)
        )


class PrefixTooShortError(ValueError):
    pass


def build_index(repo: Path, stats: dict | None = None) -> list[Entry]:
    """Parse `git log --all`; commits lacking a FossilOrigin-Name line are skipped.

    If `stats` is given it receives 'commits' and 'skipped'.
    """
    fmt = "%x1e%H%x00%cI%x00%P%x00%B"
    out = subprocess.run(
        ["git", "-C", str(repo), "log", "--all", f"--format={fmt}"],
        capture_output=True, check=True,
    ).stdout.decode("utf-8", errors="replace")
    entries: list[Entry] = []
    commits = skipped = 0
    for rec in out.split("\x1e"):
        if not rec.strip():
            continue
        commits += 1
        parts = rec.split("\x00", 3)
        if len(parts) < 4:
            skipped += 1
            continue
        sha, date, parents, body = parts
        m = _TRAILER.findall(body)
        if not m:
            skipped += 1
            continue
        first_parent = parents.split()[0] if parents.split() else ""
        entries.append(Entry(m[-1].lower(), sha.strip(), date, first_parent))
    if stats is not None:
        stats.update(commits=commits, skipped=skipped)
    return entries


def _git_out(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                          check=True, text=True).stdout.strip()


def write_tsv(entries: list[Entry], path: Path, repo: Path | None = None,
              stats: dict | None = None) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = sorted(entries, key=lambda e: e.fossil)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("fossil\tgit\tdate\tparent\n")
        for e in rows:
            f.write(f"{e.fossil}\t{e.git}\t{e.date}\t{e.parent}\n")
    stats = stats or {}
    meta = {
        "repo_head": _git_out(repo, "rev-parse", "HEAD") if repo else None,
        "repo_head_date": _git_out(repo, "log", "-1", "--format=%cI", "HEAD") if repo else None,
        "commit_count": stats.get("commits", len(rows)),
        "entries_written": len(rows),
        "skipped": stats.get("skipped", 0),
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    path.with_suffix(".meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")


class FossilIndex:
    def __init__(self, entries: list[Entry]):
        self.entries = sorted(entries, key=lambda e: e.fossil)
        self._keys = [e.fossil for e in self.entries]

    def __len__(self) -> int:
        return len(self.entries)

    def resolve(self, prefix: str) -> Entry:
        p = prefix.strip().lower()
        if len(p) < MIN_PREFIX or not re.fullmatch(r"[0-9a-f]+", p):
            raise PrefixTooShortError(f"need >= {MIN_PREFIX} hex chars, got {prefix!r}")
        lo = bisect.bisect_left(self._keys, p)
        hits = []
        i = lo
        while i < len(self._keys) and self._keys[i].startswith(p):
            hits.append(self.entries[i])
            i += 1
        if not hits:
            raise NoMatchError(prefix)
        if len(hits) > 1:
            raise AmbiguousMatchError(prefix, hits)
        return hits[0]


def load_index(path: Path) -> FossilIndex:
    entries = []
    with open(path, encoding="utf-8") as f:
        next(f)
        for line in f:
            line = line.rstrip("\n")
            if line:
                a, b, c, d = line.split("\t")
                entries.append(Entry(a, b, c, d))
    return FossilIndex(entries)


def fossil_hash_from_url(url: str) -> str | None:
    m = _URL_RE.match(url.strip())
    if not m:
        return None
    return (m.group(1) or m.group(2)).lower()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", type=Path, help="SQLite git mirror to index")
    ap.add_argument("--out", type=Path, default=Path("data/fossil_index.tsv"))
    ap.add_argument("--lookup", help="fossil hash prefix or sqlite.org URL")
    ap.add_argument("--index", type=Path, default=Path("data/fossil_index.tsv"))
    a = ap.parse_args(argv)
    if a.lookup:
        key = fossil_hash_from_url(a.lookup) or a.lookup
        try:
            e = load_index(a.index).resolve(key)
        except (LookupError, ValueError) as ex:
            print(f"error: {ex}", file=sys.stderr)
            return 1
        print(f"fossil={e.fossil}\ngit={e.git}\ndate={e.date}\nparent={e.parent}")
        return 0
    if not a.repo:
        ap.error("--repo or --lookup required")
    t = time.time()
    stats: dict = {}
    entries = build_index(a.repo, stats)
    write_tsv(entries, a.out, a.repo, stats)
    print(f"{len(entries)} entries, {stats['skipped']} skipped of {stats['commits']} "
          f"commits in {time.time()-t:.1f}s -> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
