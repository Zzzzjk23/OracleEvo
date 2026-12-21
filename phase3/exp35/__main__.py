"""OracleEvo 3.5 v1 command dispatcher. See docs/exp35_impl.md for the stage order and file formats.

    python -m phase3.exp35 <command> [--help]

Commands (in order): catalog (container), prepare, render, audit, generate | import, validate (container),
freeze (container), score (container), analyze, report, status.
"""
from __future__ import annotations

import importlib
import sys

COMMANDS = {
    # command: (module, function, where it runs)
    "catalog": ("phase3.exp35.structid", "main_catalog", "container"),
    "prepare": ("phase3.exp35.prepare", "main", "host"),
    "render": ("phase3.exp35.render", "main_render", "host"),
    "audit": ("phase3.exp35.render", "main_audit", "host"),
    "generate": ("phase3.exp35.generate", "main_generate", "host"),
    "import": ("phase3.exp35.generate", "main_import", "host"),
    "status": ("phase3.exp35.generate", "main_status", "host"),
    "validate": ("phase3.exp35.validate", "main_validate", "container"),
    "freeze": ("phase3.exp35.validate", "main_freeze", "container"),
    "score": ("phase3.exp35.score", "main", "container"),
    "analyze": ("phase3.exp35.analyze", "main", "host"),
    "report": ("phase3.exp35.report", "main", "host"),
}


def usage() -> str:
    lines = [__doc__.strip(), "", "commands:"]
    lines += [f"  {name:<9} {where:<9} {mod}.{fn}" for name, (mod, fn, where) in COMMANDS.items()]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(usage())
        return 0
    cmd, rest = argv[0], argv[1:]
    if cmd not in COMMANDS:
        print(f"unknown command {cmd!r}\n\n{usage()}", file=sys.stderr)
        return 2
    mod, fn, _ = COMMANDS[cmd]
    result = getattr(importlib.import_module(mod), fn)(rest)
    return int(result or 0)


if __name__ == "__main__":
    raise SystemExit(main())
