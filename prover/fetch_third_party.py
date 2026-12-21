"""按 prover/third_party.lock.json 拉取三个证明器的源码到 third_party/，并检出固定版本。

Git 仓库：克隆后 checkout 锁定的提交；已存在则只核对 HEAD。VeriEQL：从 Zenodo 下载 zip，
核对 md5 后解压到 third_party/verieql/src（下载目录与解压目录分开，都视为不可信数据，不在其中运行脚本）。
在宿主机上运行（需要 git 和网络），之后构建镜像：docker build -t coevodb-prover -f prover/Dockerfile .

    python prover/fetch_third_party.py
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCK = Path(__file__).resolve().parent / "third_party.lock.json"


def git_head(path: Path) -> str:
    return subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], capture_output=True,
                          text=True, check=True).stdout.strip()


def fetch_git(spec: dict) -> str:
    dest = ROOT / spec["dest"]
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "-c", "core.autocrlf=false", "clone", spec["url"], str(dest)], check=True)
    if git_head(dest) != spec["commit"]:
        subprocess.run(["git", "-C", str(dest), "-c", "advice.detachedHead=false", "checkout", spec["commit"]],
                       check=True)
    head = git_head(dest)
    return "ok" if head == spec["commit"] else f"HEAD {head} != {spec['commit']}"


def md5(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch_zenodo(spec: dict) -> str:
    ddir = ROOT / spec["download_dir"]
    ddir.mkdir(parents=True, exist_ok=True)
    zpath = ddir / spec["file"]
    if not zpath.exists():
        req = urllib.request.Request(spec["url"], headers={"User-Agent": "generic-client"})
        with urllib.request.urlopen(req, timeout=300) as r, open(zpath, "wb") as fh:
            fh.write(r.read())
    if md5(zpath) != spec["md5"]:
        return f"md5 mismatch for {zpath}"
    dest = ROOT / spec["dest"]
    if not dest.exists():
        with zipfile.ZipFile(zpath) as z:
            z.extractall(dest)
    return "ok"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--lock", type=Path, default=LOCK)
    a = ap.parse_args(argv)
    lock = json.loads(a.lock.read_text(encoding="utf-8"))
    status = {}
    for name, spec in lock.items():
        if spec.get("kind") == "git":
            status[name] = fetch_git(spec)
        elif spec.get("kind") == "zenodo":
            status[name] = fetch_zenodo(spec)
    print(json.dumps(status, indent=2))
    return 0 if all(v == "ok" for v in status.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
