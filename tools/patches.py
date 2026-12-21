"""T4：提取修复补丁（src/ 和 ext/ 下的改动，不含测试、文档、manifest）和改动的函数名。"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

_SKIP = re.compile(r"(^|/)test/|^src/test[^/]*\.[ch]$|\.(test|md|html|txt)$|(^|/)manifest")
_HUNK = re.compile(r"^@@ -\S+ \+\S+ @@ ?(.*)$")
_NOT_A_FUNCTION = {"if", "for", "while", "switch", "return", "sizeof", "defined", "do", "else"}


def is_fix_file(path: str) -> bool:
    return path.startswith(("src/", "ext/")) and not _SKIP.search(path)


def function_from_header(context: str) -> str | None:
    """从 hunk 头的上下文行里取函数名，如 'static int whereLoopAdd(' → 'whereLoopAdd'。"""
    for m in re.finditer(r"([A-Za-z_]\w*)\s*\(", context):
        if m.group(1) not in _NOT_A_FUNCTION:
            return m.group(1)
    return None


def functions_in_diff(diff: str) -> list[str]:
    """返回 'file:function' 列表（按出现顺序去重）。只看 C 源码和语法文件。"""
    out: list[str] = []
    current = None
    for line in diff.split("\n"):
        if line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else None
        elif current and current.endswith((".c", ".h", ".in", ".y")):
            m = _HUNK.match(line)
            if m:
                name = function_from_header(m.group(1))
                if name and f"{current}:{name}" not in out:
                    out.append(f"{current}:{name}")
    return out


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                          check=True).stdout.decode("utf-8", "replace")


def extract(repo: Path, buggy: str, fixed: str) -> tuple[str, list[str], list[str]]:
    """返回 (补丁文本, 改动文件, 改动函数)。"""
    files = [f for f in _git(repo, "diff", "--name-only", "--no-renames", buggy, fixed).split("\n")
             if f and is_fix_file(f)]
    if not files:
        return "", [], []
    patch = _git(repo, "diff", "--no-renames", buggy, fixed, "--", *files)
    with tempfile.NamedTemporaryFile("w", suffix=".attributes", delete=False) as attrs:
        # 让 git 用 C 的规则找函数名
        attrs.write("*.c diff=cpp\n*.h diff=cpp\n*.c.in diff=cpp\n")
    narrow = _git(repo, "-c", f"core.attributesFile={attrs.name}", "diff", "--no-renames", "-U0",
                  buggy, fixed, "--", *files)
    Path(attrs.name).unlink()
    return patch, files, functions_in_diff(narrow)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("buggy")
    ap.add_argument("fixed")
    ap.add_argument("--repo", type=Path, default=REPO_ROOT / "third_party" / "sqlite")
    a = ap.parse_args(argv)
    _, files, functions = extract(a.repo, a.buggy, a.fixed)
    print("files:", *files, sep="\n  ")
    print("functions:", *functions, sep="\n  ")
    return 0


if __name__ == "__main__":
    sys.exit(main())
