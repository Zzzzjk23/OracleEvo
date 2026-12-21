"""按 Git 提交构建 sqlite3 CLI，并缓存到 builds/<key>/sqlite3。

流程：git worktree 检出 → ./configure → make sqlite3 → 拷出二进制、构建日志和 build.json。
已有成功的缓存就跳过。额外编译选项（如 SQLITE_ENABLE_STAT4）通过 make 的 OPTS 传入，
构建后用 PRAGMA compile_options 核对确实生效。

只在 Linux 容器里运行（见 Makefile / README）。
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REPO = REPO_ROOT / "third_party" / "sqlite"
DEFAULT_OUT = REPO_ROOT / "builds"
DEFAULT_WT_ROOT = Path(os.environ.get("SQLITE_WORKTREE_ROOT", "/tmp/sqlite-wt"))

# 依次尝试的 configure 参数。计划要求统一走 ./configure，失败再换参数。
CONFIGURE_VARIANTS: list[list[str]] = [[], ["--disable-tcl"]]


@dataclass
class BuildResult:
    sha: str
    key: str
    flags: list[str]
    status: str  # ok | cached | failed
    binary: str | None
    out_dir: str
    seconds: float = 0.0
    configure_args: list[str] = field(default_factory=list)
    sqlite_version: str | None = None
    compile_options: list[str] = field(default_factory=list)
    error: str | None = None


def configure_variants(flags: list[str]) -> list[list[str]]:
    """本次构建依次尝试的 configure 参数。

    旧版本只用 OPTS 打开 FTS5 会链接失败（缺 -lm），configure 的 --enable-fts5 会补上。
    """
    extra = [["--enable-fts5"]] if "SQLITE_ENABLE_FTS5" in flags else []
    return CONFIGURE_VARIANTS + extra


def normalize_flags(flags: list[str] | None) -> list[str]:
    """'-DSQLITE_X=1' / 'SQLITE_X' / 'X' 统一成 'SQLITE_X[=v]'，排序去重。"""
    out = set()
    for f in flags or []:
        f = f.strip()
        if f.startswith("-D"):
            f = f[2:]
        if not f:
            continue
        if not f.startswith("SQLITE_"):
            f = "SQLITE_" + f
        out.add(f)
    return sorted(out)


def build_key(sha: str, flags: list[str]) -> str:
    if not flags:
        return sha
    digest = hashlib.sha1("\n".join(flags).encode()).hexdigest()[:8]
    return f"{sha}-{digest}"


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], check=check,
                          capture_output=True, text=True)


def resolve_sha(repo: Path, rev: str) -> str:
    return git(repo, "rev-parse", "--verify", f"{rev}^{{commit}}").stdout.strip()


@contextlib.contextmanager
def repo_lock(repo: Path):
    """串行化 git worktree add/remove，允许多个构建并行。"""
    lock_path = repo / ".git" / "coevodb-worktree.lock"
    try:
        import fcntl
    except ImportError:  # Windows：不加锁
        yield
        return
    with open(lock_path, "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def add_worktree(repo: Path, wt: Path, sha: str) -> None:
    with repo_lock(repo):
        if wt.exists():
            git(repo, "worktree", "remove", "--force", str(wt), check=False)
            shutil.rmtree(wt, ignore_errors=True)
        git(repo, "worktree", "prune")
        wt.parent.mkdir(parents=True, exist_ok=True)
        git(repo, "worktree", "add", "--detach", "--force", str(wt), sha)


def remove_worktree(repo: Path, wt: Path) -> None:
    with repo_lock(repo):
        git(repo, "worktree", "remove", "--force", str(wt), check=False)
        shutil.rmtree(wt, ignore_errors=True)
        git(repo, "worktree", "prune", check=False)


def run_logged(cmd: list[str], cwd: Path, log, env: dict) -> int:
    log.write(f"\n$ {' '.join(cmd)}\n")
    log.flush()
    proc = subprocess.run(cmd, cwd=cwd, stdout=log, stderr=subprocess.STDOUT, env=env)
    log.write(f"[exit {proc.returncode}]\n")
    log.flush()
    return proc.returncode


def probe_binary(binary: Path) -> tuple[str | None, list[str]]:
    """返回 (sqlite_source_id 或版本, compile_options)。"""
    try:
        ver = subprocess.run([str(binary), "-version"], capture_output=True, text=True,
                             timeout=10).stdout.strip()
        opts = subprocess.run([str(binary), "-batch", ":memory:", "PRAGMA compile_options;"],
                              capture_output=True, text=True, timeout=10).stdout.split()
        return ver or None, opts
    except (OSError, subprocess.SubprocessError):
        return None, []


def flags_effective(flags: list[str], compile_options: list[str]) -> list[str]:
    """返回没有出现在 compile_options 里的请求选项。"""
    present = {o.split("=")[0] for o in compile_options}
    return [f for f in flags if f.removeprefix("SQLITE_").split("=")[0] not in present]


def build(rev: str, flags: list[str] | None = None, *, repo: Path = DEFAULT_REPO,
          out_root: Path = DEFAULT_OUT, wt_root: Path = DEFAULT_WT_ROOT,
          jobs: int | None = None, force: bool = False, keep_worktree: bool = False,
          quiet: bool = True) -> BuildResult:
    repo, out_root, wt_root = Path(repo), Path(out_root), Path(wt_root)
    sha = resolve_sha(repo, rev)
    flags = normalize_flags(flags)
    key = build_key(sha, flags)
    out_dir = out_root / key
    binary = out_dir / "sqlite3"
    meta_path = out_dir / "build.json"

    if not force and binary.exists() and meta_path.exists():
        meta = json.loads(meta_path.read_text())
        if meta.get("status") == "ok":
            meta["status"] = "cached"
            meta["seconds"] = 0.0
            return BuildResult(**{k: meta.get(k) for k in BuildResult.__dataclass_fields__})

    out_dir.mkdir(parents=True, exist_ok=True)
    jobs = jobs or os.cpu_count() or 4
    wt = wt_root / key
    env = dict(os.environ)
    make_args = [f"-j{jobs}", "sqlite3"]
    if flags:
        make_args.append("OPTS=" + " ".join(f"-D{f}" for f in flags))

    t0 = time.monotonic()
    result = BuildResult(sha=sha, key=key, flags=flags, status="failed", binary=None,
                         out_dir=str(out_dir))
    log_path = out_dir / "build.log"
    with open(log_path, "w") as log:
        log.write(f"sha={sha}\nflags={flags}\njobs={jobs}\n")
        try:
            add_worktree(repo, wt, sha)
            built = None
            for variant in configure_variants(flags):
                # 每个变体都从干净的源码开始
                git(wt, "clean", "-fdxq", check=False)
                git(wt, "checkout", "--force", "--quiet", sha, check=False)
                if run_logged(["./configure", *variant], wt, log, env) != 0:
                    continue
                if run_logged(["make", *make_args], wt, log, env) != 0:
                    continue
                if (wt / "sqlite3").exists():
                    built = variant
                    break
            if built is None:
                result.error = "configure/make failed for all variants; see build.log"
            else:
                shutil.copy2(wt / "sqlite3", binary)
                binary.chmod(0o755)
                result.configure_args = built
                result.sqlite_version, result.compile_options = probe_binary(binary)
                missing = flags_effective(flags, result.compile_options)
                if result.sqlite_version is None:
                    result.error = "built binary does not run"
                elif missing:
                    result.error = f"requested flags not in compile_options: {missing}"
                else:
                    result.status = "ok"
                    result.binary = str(binary)
        except subprocess.CalledProcessError as exc:
            result.error = f"{' '.join(exc.cmd)} failed: {exc.stderr.strip()[:500]}"
            log.write(result.error + "\n")
        finally:
            if not keep_worktree:
                remove_worktree(repo, wt)
    result.seconds = round(time.monotonic() - t0, 1)
    meta = asdict(result)
    meta.update(built_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                make_args=make_args, compiler=_compiler_version())
    meta_path.write_text(json.dumps(meta, indent=2))
    if result.status != "ok" and binary.exists():
        binary.unlink()
    return result


def _compiler_version() -> str | None:
    try:
        return subprocess.run(["gcc", "--version"], capture_output=True, text=True).stdout.splitlines()[0]
    except (OSError, IndexError):
        return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("rev", help="Git 提交（sha、前缀或任何 git 能解析的版本号）")
    ap.add_argument("--flags", nargs="*", default=[],
                    help="额外编译选项，如 SQLITE_ENABLE_STAT4 或 -DSQLITE_ENABLE_STAT4")
    ap.add_argument("--repo", type=Path, default=DEFAULT_REPO, help="SQLite Git 镜像路径")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT, help="构建缓存根目录")
    ap.add_argument("--worktree-root", type=Path, default=DEFAULT_WT_ROOT,
                    help="临时 worktree 的根目录（默认取 $SQLITE_WORKTREE_ROOT）")
    ap.add_argument("--jobs", type=int, default=None, help="make -j 的并行数")
    ap.add_argument("--force", action="store_true", help="忽略缓存重新构建")
    ap.add_argument("--keep-worktree", action="store_true", help="构建后保留 worktree")
    args = ap.parse_args(argv)
    res = build(args.rev, args.flags, repo=args.repo, out_root=args.out,
                wt_root=args.worktree_root, jobs=args.jobs, force=args.force,
                keep_worktree=args.keep_worktree)
    print(json.dumps(asdict(res), ensure_ascii=False))
    return 0 if res.status in ("ok", "cached") else 1


if __name__ == "__main__":
    sys.exit(main())
