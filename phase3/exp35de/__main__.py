"""OracleEvo 3.5D1/D2/E command dispatcher (docs/OracleEvo_Phase35_D1_D2_E.md).

    python -m phase3.exp35de <command> [--help]

Order: audit, plan, d2, outcomes, replay and label_probe (container), d1, trace and retier (container), analyze, report, verify.
"""
from __future__ import annotations

import importlib
import sys

COMMANDS = {
    "audit": ("plan", "main_audit", "host"), "plan": ("plan", "main_plan", "host"), "d2": ("d2", "main", "host"),
    "outcomes": ("outcomes", "main", "host"), "replay": ("replay", "main", "container"), "d1": ("d1", "main", "host"),
    "trace": ("trace", "main", "container"), "analyze": ("analyze", "main", "host"), "report": ("report", "main", "host"),
    "label_probe": ("label_probe", "main", "container"), "retier": ("retier", "main", "container"),
    "verify": ("verify", "main", "host"),
}


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__.strip() + "\n\n" + "\n".join(f"  {k:<11} {where}" for k, (_, _, where) in COMMANDS.items()))
        return 0
    if argv[0] not in COMMANDS:
        print(f"unknown command {argv[0]!r}; choose from {', '.join(COMMANDS)}", file=sys.stderr)
        return 2
    module, function, _ = COMMANDS[argv[0]]
    return int(getattr(importlib.import_module(f"phase3.exp35de.{module}"), function)(argv[1:]) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
