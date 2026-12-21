import subprocess

import pytest

from tools import fossil_index as fi

H = ["aaaaaaaa11" + "0" * 54, "aaaaaaaa22" + "0" * 54, "bbbbbbbb33" + "0" * 54,
     "dddddddd44" + "0" * 30]  # 最后一个是 2017 年前的 40 位 SHA1 哈希


def _git(repo, *a):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@e.x",
                    "-C", str(repo), *a], check=True, capture_output=True)


@pytest.fixture
def idx(tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q")
    msgs = [f"one\n\nFossilOrigin-Name: {H[0]}", f"two\n\nbody\nFossilOrigin-Name: {H[1].upper()}",
            "no trailer", f"four\n\nFossilOrigin-Name: {H[2]}",
            f"five\n\nFossilOrigin-Name: {H[3]}"]
    for i, m in enumerate(msgs):
        _git(r, "commit", "-q", "--allow-empty", "-m", m)
    stats = {}
    entries = fi.build_index(r, stats)
    out = tmp_path / "d" / "i.tsv"
    fi.write_tsv(entries, out, r, stats)
    return entries, stats, out


def test_parse(idx):
    entries, stats, _ = idx
    assert len(entries) == 4 and stats == {"commits": 5, "skipped": 1}
    assert {e.fossil for e in entries} == set(H)
    assert sum(1 for e in entries if e.parent == "") == 1


def test_roundtrip_and_meta(idx):
    _, _, out = idx
    import json
    meta = json.loads(out.with_suffix(".meta.json").read_text())
    assert meta["entries_written"] == 4 and meta["skipped"] == 1
    assert len(fi.load_index(out)) == 4


def test_resolve(idx):
    ix = fi.load_index(idx[2])
    assert ix.resolve("BBBBBBBB33").fossil == H[2]
    assert ix.resolve(H[1][:12]).fossil == H[1]


def test_ambiguous(idx):
    with pytest.raises(fi.AmbiguousMatchError) as ei:
        fi.load_index(idx[2]).resolve("aaaaaaaa")
    assert len(ei.value.candidates) == 2


def test_nomatch_and_short(idx):
    ix = fi.load_index(idx[2])
    with pytest.raises(fi.NoMatchError):
        ix.resolve("cccccccc")
    with pytest.raises(fi.PrefixTooShortError):
        ix.resolve("aaaaaaa")


@pytest.mark.parametrize("url", [
    "https://www.sqlite.org/src/info/1b1dd4d48cd79a58",
    "http://sqlite.org/src/info/1B1DD4D48CD79A58",
    "https://www.sqlite.org/src/commit/1b1dd4d48cd79a58",
    "https://www.sqlite.org/src/timeline?c=1b1dd4d48cd79a58",
    "https://sqlite.org/src/timeline?y=ci&c=1b1dd4d48cd79a58",
])
def test_url(url):
    assert fi.fossil_hash_from_url(url) == "1b1dd4d48cd79a58"


@pytest.mark.parametrize("url", [
    "https://github.com/sqlite/sqlite/commit/abcdef1234567890",
    "https://www.mail-archive.com/sqlite-users@mailinglists.sqlite.org/msg1.html",
    "https://sqlite.org/forum/forumpost/abcdef1234",
])
def test_url_none(url):
    assert fi.fossil_hash_from_url(url) is None


def test_sha1_hash(idx):
    _, _, out = idx
    assert fi.load_index(out).resolve("dddddddd44").fossil == H[3]
