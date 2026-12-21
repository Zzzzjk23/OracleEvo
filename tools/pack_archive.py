"""打包不进 Git、但接手人需要的本地数据，输出到 builds/_handoff/。

两个包，都在仓库根目录解压（tar -xzf <包>）：
  coevodb-archive-data.tgz      逐条执行记录、模型原始回答、OracleEvo 各次运行的报告、网页和论文原文。丢了无法重建。
  coevodb-archive-binaries.tgz  OracleEvo 用到的 SQLite 和变异体二进制、变异体基线源码。可以重新构建，只是省时间。

    python tools/pack_archive.py            # 打两个包
    python tools/pack_archive.py --list     # 只列出内容和大小，不写文件
"""
from __future__ import annotations

import argparse
import hashlib
import re
import sys
import tarfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT = REPO_ROOT / "builds" / "_handoff"
RUNS = ["v1_replay", "v1_pilot", "v1_compare", "v1_current", "v2_compare"]
DATA = [
    "builds/_phase3", "builds/_phase35", "builds/_phase35de", "builds/_phase35fgh",
    "builds/_divcov", "builds/_case", "builds/_gapfill",
    "builds/_oracleevo/old_archive_before.json", "builds/_oracleevo/old_archive_check.json",
    "builds/_oracleevo/junit.xml", "builds/_oracleevo/shelf",
    *(f"builds/_oracleevo/v1/{run}" for run in RUNS),
    *(f"reports/oracleevo/{run}" for run in RUNS),   # 不进 Git，只随数据包转交
    "corpus/raw",
]
# 运行记录里按路径引用的二进制，就是重跑和核对时会用到的那些
SCANNED = ["builds/_oracleevo/shelf", *(f"builds/_oracleevo/v1/{run}" for run in RUNS)]
BINARY = re.compile(rb"builds/(?:_mutprobe/m/[^\"\\\s]+|[0-9a-f]{40}(?:-[0-9a-f]+)?)/sqlite3(?![\w.])")

# 测试会用到、但运行记录里没有提到的版本；缺了测试会现场构建，第一遍要多花约十分钟
TEST_BUILDS = [
    "01325a3f756501a8929c0642eb69734667f24289",
    "0503cd6d11211a6b549194f248b1f9fb76e080d8-7a1e74e3",
    "1cd382e3500588126a91692377254bb807276d83",
    "1d49768151a2cdbbfebe78cc2da11b717b164be8-7a1e74e3",
    "4eb4e4fe7e1e60bbcb5009a43bb6278e0a81edff",
    "50b3ea2daf855d61d3a56562d3e2bfc843e06823",
    "67b9ba1732c7ed1c561ed124b4eaaaa0b7081c2e",
    "7a231b49738d82582d9f4c31da18da90928d6f10",
    "7cd5e856e55c64ed7109595c7dd154d65861ec03",
    "8a4d2bc34fafd3a7977aba404a3f6af6590e8fd1",
    "a513e591ae72d296d68a8d84eec80d72bc2f2bd9",
    "ae144a1c9fc092e8756f66cd8d60b80dbbd1e010",
    "ae8776e09227d77655a83138861c8aab0430ee71-7a1e74e3",
    "b838a229be26ffb08bf2c221e040103438724074-7a1e74e3",
    "bc0a55cf0b4c47fbb551583bfda3ed5a1d57d453",
    "c18fc6134ef811cffbcd2a308ef6570b8d22fc55",
    "cf1747b78259462caad907eecb10750993ee7e4e",
    "efdb371a1d591f7ba4346804eb4b0f954e6c90ca",
    "f030b376820102ff6cda49565c8b8173b2d44606",
]


def files_under(root: Path, names: list[str]) -> list[str]:
    """把目录展开成文件清单（相对路径，已排序）；缺少任何一项都报错，不打残缺的包。"""
    missing = [name for name in names if not (root / name).exists()]
    if missing:
        raise FileNotFoundError("缺少：" + "、".join(missing))
    found = set()
    for name in names:
        path = root / name
        inner = [path] if path.is_file() else [p for p in path.rglob("*") if p.is_file()]
        found.update(p.relative_to(root).as_posix() for p in inner)
    return sorted(found)


def referenced_binaries(root: Path, names: list[str]) -> list[str]:
    """运行记录里提到的二进制，连同各自目录里的 build.json。"""
    found = set()
    for name in files_under(root, names):
        for match in BINARY.findall((root / name).read_bytes()):
            found.add(match.decode())
    return sorted(p for b in found for p in (b, str(Path(b).parent.as_posix()) + "/build.json") if (root / p).is_file())


def binary_files(root: Path) -> list[str]:
    base = root / "builds" / "_mutprobe"
    revision = (base / "REV").read_text(encoding="utf-8").strip()
    top = [p.relative_to(root).as_posix() for p in base.iterdir() if p.is_file()]
    return sorted({*referenced_binaries(root, SCANNED), *top, *files_under(root, [f"builds/{name}" for name in (revision, *TEST_BUILDS)])})


def pack(root: Path, names: list[str], target: Path) -> str:
    """写压缩包，返回它的 SHA-256。先写临时文件，中断时不留下看似完整的包。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".partial")
    with tarfile.open(partial, "w:gz", compresslevel=6) as tar:
        for name in names:
            tar.add(root / name, arcname=name, recursive=False)
    partial.replace(target)
    digest = hashlib.sha256()
    with target.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=OUT, help="输出目录，默认 builds/_handoff")
    parser.add_argument("--only", choices=["data", "binaries"], help="只打其中一个包")
    parser.add_argument("--list", action="store_true", help="只列出文件和大小，不写包")
    args = parser.parse_args(argv)
    packs = {"data": lambda: files_under(REPO_ROOT, DATA), "binaries": lambda: binary_files(REPO_ROOT)}
    sums = []
    for kind, collect in packs.items():
        if args.only and kind != args.only:
            continue
        names = collect()
        size = sum((REPO_ROOT / name).stat().st_size for name in names)
        print(f"{kind}: {len(names)} 个文件，解压后 {size / 1e6:.0f} MB")
        if args.list:
            print("\n".join(f"  {name}" for name in names))
            continue
        target = args.out / f"coevodb-archive-{kind}.tgz"
        digest = pack(REPO_ROOT, names, target)
        sums.append(f"{digest}  {target.name}")
        print(f"  {target}  {target.stat().st_size / 1e6:.0f} MB  sha256 {digest}")
    if sums:
        record = args.out / "SHA256SUMS"
        done = {line.split()[-1] for line in sums}
        old = record.read_text(encoding="utf-8").splitlines() if record.exists() else []
        kept = [line for line in old if line and line.split()[-1] not in done]   # --only 时保留另一个包的那行
        record.write_text("\n".join(sorted(kept + sums, key=lambda line: line.split()[-1])) + "\n", encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
