"""归档打包：清单、二进制引用和打包结果。"""
import tarfile

import pytest

from tools import pack_archive as pa


def put(root, name, text="x"):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_missing_input_is_an_error(tmp_path):
    put(tmp_path, "a/one.txt")
    with pytest.raises(FileNotFoundError, match="b"):
        pa.files_under(tmp_path, ["a", "b"])


def test_files_are_expanded_once(tmp_path):
    put(tmp_path, "a/one.txt")
    put(tmp_path, "a/sub/two.txt")
    assert pa.files_under(tmp_path, ["a", "a/one.txt"]) == ["a/one.txt", "a/sub/two.txt"]


def test_only_referenced_and_present_binaries(tmp_path):
    sha, gone = "a" * 40, "b" * 40
    mutant = "builds/_mutprobe/m/mech2/f_001/sqlite3"
    put(tmp_path, f"builds/{sha}/sqlite3")
    put(tmp_path, f"builds/{sha}/build.json")
    put(tmp_path, mutant)
    put(tmp_path, "builds/_mutprobe/m/mech2/f_002/sqlite3")
    put(tmp_path, "run/a.json", f'{{"x":"builds/{sha}/sqlite3","y":"{mutant}","z":"builds/{gone}/sqlite3","c":"builds/{sha}/sqlite3.c"}}')
    assert pa.referenced_binaries(tmp_path, ["run"]) == [mutant, f"builds/{sha}/build.json", f"builds/{sha}/sqlite3"]


def test_pack_keeps_relative_paths(tmp_path):
    put(tmp_path, "a/one.txt", "hello")
    target = tmp_path / "out" / "p.tgz"
    digest = pa.pack(tmp_path, ["a/one.txt"], target)
    assert len(digest) == 64 and not target.with_suffix(".partial").exists()
    with tarfile.open(target) as tar:
        assert tar.getnames() == ["a/one.txt"]
        assert tar.extractfile("a/one.txt").read() == b"hello"
