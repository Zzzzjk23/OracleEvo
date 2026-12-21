"""OracleEvo 3.5F/G/H command dispatcher (docs/OracleEvo_Phase35_FGH.md section 8).

    python -B -m phase3.exp35fgh <command> [--help]
"""
from __future__ import annotations

import importlib
import sys

COMMANDS = {
    "audit": ("plan", "main_audit", "host"), "plan": ("plan", "main_plan", "host or container"), "catalog": ("catalog", "main", "list: any, validate: container"),
    "f": ("f", "main", "container"), "g": ("g", "main", "select: host, others: container"), "h": ("h", "main", "portfolios: host, others: container"),
    "lock": ("lock", "main", "host"), "replay": ("pilot", "main", "container"), "analyze": ("analyze", "main", "host"),
    "report": ("report", "main", "host"), "verify": ("verify", "main", "host"),
}


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__.strip() + "\n\n" + "\n".join(f"  {k:<9} {where}" for k, (_, _, where) in COMMANDS.items()))
        return 0
    if argv[0] not in COMMANDS:
        print(f"unknown command {argv[0]!r}; choose from {', '.join(COMMANDS)}", file=sys.stderr)
        return 2
    module, function, _ = COMMANDS[argv[0]]
    return int(getattr(importlib.import_module(f"phase3.exp35fgh.{module}"), function)(argv[1:]) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
