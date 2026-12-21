"""Command line: python -m oracleevo <command>. Every command has --help."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import common as c


def _config(path, args) -> dict:
    from . import config
    over: dict = {}
    if getattr(args, "rounds", None) is not None:
        over["rounds"] = args.rounds
    if getattr(args, "schedule", None):
        over["schedule"] = args.schedule
    cfg = config.load(path, over)
    kind = getattr(args, "provider", None)
    if kind and kind != cfg["provider"]["kind"]:
        if kind == "live" and "params" not in cfg["provider"]:
            raise SystemExit("this configuration names no model; live needs provider.params")
        cfg["provider"]["kind"] = kind
    return config.check(cfg)


def cmd_doctor(args) -> int:
    from . import doctor
    return doctor.main(args)


def cmd_run(args) -> int:
    from . import report, runs
    cfg = _config(args.config, args)
    if cfg["mode"] == "compare":
        raise SystemExit("use the compare command for this configuration")
    if cfg["mode"] == "replay":
        from .harness import suite
        root = suite.start(args.run_id, cfg, args.fixtures)
    else:
        root = runs.start(args.run_id, cfg)
    report.build(root)
    print(c.read_json(root / "status.json")["status"], c.rel(root))
    return runs.exit_code(root)


def cmd_run_arm(args) -> int:
    from . import runs
    root = c.run_dir_of(args.run_id)
    runs.drive(root, args.run_id, args.arm, c.read_json(root / "arms" / args.arm / "config.json"), None)
    return 0


def cmd_resume(args) -> int:
    from . import report, runs
    mode = runs.open_run(args.run_id)[1]["mode"]
    if mode == "replay":
        from .harness import suite
        root = suite.resume(args.run_id)
    else:
        root = runs.resume(args.run_id)
    report.build(root)
    print(c.read_json(root / "status.json")["status"], c.rel(root))
    return runs.exit_code(root)


def cmd_compare(args) -> int:
    from . import evaluate, report, runs
    cfg = _config(args.config, args)
    if cfg["mode"] != "compare":
        raise SystemExit("the compare command needs a compare configuration")
    root = runs.start(args.run_id, cfg)
    frozen = evaluate.freeze(args.run_id)
    evaluate.evaluate(frozen, args.split)
    report.build(root)
    print(c.read_json(root / "status.json")["status"], c.rel(root))
    return runs.exit_code(root)


def cmd_freeze(args) -> int:
    from . import evaluate
    print(c.rel(evaluate.freeze(args.run_id)))
    return 0


def cmd_evaluate(args) -> int:
    from . import evaluate, report
    path = c.REPO_ROOT / args.frozen if not Path(args.frozen).is_absolute() else Path(args.frozen)
    try:
        out = evaluate.evaluate(path, args.split, args.data)
    except evaluate.InsufficientData as e:
        print(f"insufficient independent data: {e}", file=sys.stderr)
        return 5
    report.build(path.parent.parent)
    print(c.rel(out))
    return 0


def cmd_shelf(args) -> int:
    from . import prepare
    from .slow import panel as panels
    cfg = _config(args.config, args)
    plan, _ = prepare.development(cfg)
    setups = {h: s for h, (_, s) in plan["setups"].items()}
    todo, pool = plan["library"], panels.worker_pool(args.jobs)
    try:
        for i in range(0, len(todo), 60):
            panels.shelf(todo[i:i + 60], plan["panels"]["train"], plan["registry"], setups.__getitem__, jobs=args.jobs, pool=pool)
            print(f"{min(i + 60, len(todo))}/{len(todo)}", flush=True)
    finally:
        if pool:
            pool.shutdown()
    print(c.rel(panels.shelf_folder(plan["panels"]["train"], plan["registry"])))
    return 0


def cmd_recheck(args) -> int:
    from . import trace
    return trace.recheck(args.run_id)


def cmd_unlimited(args) -> int:
    from . import evaluate, report
    path = args.frozen if args.frozen.is_absolute() else c.REPO_ROOT / args.frozen
    print(c.rel(evaluate.unlimited(path, args.split, args.data)))
    report.build(path.parent.parent)
    return 0


def cmd_ceiling(args) -> int:
    from . import evaluate, report
    out = evaluate.ceiling(args.run_id, args.arm)
    report.build(c.run_dir_of(args.run_id))
    print(c.rel(out))
    return 0


def cmd_export(args) -> int:
    from . import runs
    print(f"{runs.export_answers(args.run_id, args.arm, args.out)} answers -> {args.out}")
    return 0


def cmd_acceptance(args) -> int:
    from . import acceptance
    runs = {k: getattr(args, k) for k in ("replay", "pilot", "compare", "current") if getattr(args, k)}
    ok = acceptance.build(args.junit, runs, args.archive_check, args.out)
    print(f"{'all cases pass' if ok else 'some cases lack evidence or fail'}: {c.rel(args.out)}")
    return int(not ok)


def cmd_verify(args) -> int:
    from . import verify
    return verify.main(args.run_id, args.require.split(",") if args.require else None)


def cmd_report(args) -> int:
    from . import report
    print(c.rel(report.build(c.run_dir_of(args.run_id))))
    return 0


def cmd_trace(args) -> int:
    from . import trace
    return trace.main(args.run_id, args.case, args.arm)


def cmd_replay(args) -> int:
    from . import trace
    return trace.replay_witness(args.run_id, args.witness)


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m oracleevo", description="OracleEvo V1: a fast loop that runs relations and a slow loop that writes them.")
    sub = p.add_subparsers(dest="command", required=True)

    def add(name: str, fn, text: str, **kw):
        s = sub.add_parser(name, help=text, description=text, **kw)
        s.set_defaults(fn=fn)
        return s
    s = add("doctor", cmd_doctor, "check builds, archived inputs, templates, packages and model credentials")
    s.add_argument("--config", type=Path, default=c.CONFIGS / "replay.yaml")
    s.add_argument("--fixtures", type=Path, default=c.FIXTURES)
    s.add_argument("--fingerprint", type=Path, help="write the SHA-256 of every archived file to this new file")
    s.add_argument("--against", type=Path, help="compare the archived files with a fingerprint written earlier")
    s.add_argument("--result", type=Path, help="write the outcome of --against to this file")
    s = add("run", cmd_run, "start a new run: replay suite, pilot or current build")
    s.add_argument("--config", type=Path, required=True)
    s.add_argument("--run-id", required=True)
    s.add_argument("--provider", choices=("recorded", "live", "import", "none"), help="override the provider of the configuration")
    s.add_argument("--rounds", type=int)
    s.add_argument("--schedule", choices=("barrier", "async"))
    s.add_argument("--fixtures", type=Path, default=c.FIXTURES)
    s = add("resume", cmd_resume, "continue an interrupted run from its files")
    s.add_argument("--run-id", required=True)
    s = add("verify", cmd_verify, "recompute the acceptance checks from raw files; non-zero when evidence is missing")
    s.add_argument("--run-id", required=True)
    s.add_argument("--require", help="comma separated: feedback,replay,negative,recovery,live,async,consumption")
    s = add("report", cmd_report, "write the Chinese report; needs no model and no SQLite build")
    s.add_argument("--run-id", required=True)
    s = add("trace", cmd_trace, "print the causal chain of one case")
    s.add_argument("--run-id", required=True)
    s.add_argument("--case", required=True, help="an arm of the replay suite (A), a case id, a gap id or a revision")
    s.add_argument("--arm", help="arm to search; default: the only arm, or the arm named like the case")
    s = add("replay", cmd_replay, "run one stored witness again")
    s.add_argument("--run-id", required=True)
    s.add_argument("--witness", required=True)
    s = add("shelf", cmd_shelf, "measure every archived relation on all training inputs once; later runs read the result")
    s.add_argument("--config", type=Path, required=True)
    s.add_argument("--jobs", type=int, default=8)
    s = add("recheck", cmd_recheck, "run the first strict success of every bug again and store the raw repeats in recheck.json")
    s.add_argument("--run-id", required=True)
    s = add("export-answers", cmd_export, "copy the answers of a finished run into a recording for rehearsals")
    s.add_argument("--run-id", required=True)
    s.add_argument("--arm", default="B5")
    s.add_argument("--out", type=Path, required=True)
    s = add("acceptance", cmd_acceptance, "judge T01 to T12 from junit and verify.json files and write the acceptance report")
    s.add_argument("--replay", required=True, help="run id of the replay suite")
    s.add_argument("--pilot", required=True, help="run id of the live pilot")
    s.add_argument("--compare", help="run id of the comparison rehearsal")
    s.add_argument("--current", help="run id on the current build")
    s.add_argument("--junit", type=Path, action="append", required=True, help="junit xml of tests/oracleevo; may be repeated")
    s.add_argument("--archive-check", type=Path, help="file written by doctor --against --result")
    s.add_argument("--out", type=Path, default=c.REPORTS / "acceptance.md")
    s = add("compare", cmd_compare, "train all arms, freeze their pools and evaluate them on the development split")
    s.add_argument("--config", type=Path, default=c.CONFIGS / "compare.yaml")
    s.add_argument("--run-id", required=True)
    s.add_argument("--split", choices=("dev",), default="dev")
    s.add_argument("--rounds", type=int)
    s = add("freeze", cmd_freeze, "freeze the pools of a finished run for evaluation")
    s.add_argument("--run-id", required=True)
    s = add("evaluate", cmd_evaluate, "score frozen pools; results never go back to training")
    s.add_argument("--frozen", required=True, help="frozen/manifest.json of a run")
    s.add_argument("--split", choices=("dev", "independent"), required=True)
    s.add_argument("--data", type=Path, help="manifest of independent targets; required for --split independent")
    s = add("unlimited", cmd_unlimited, "diagnosis after a score: what each frozen pool covers without the limit of relations per input")
    s.add_argument("--frozen", type=Path, required=True, help="frozen/manifest.json of a run")
    s.add_argument("--split", choices=("dev", "independent"), required=True)
    s.add_argument("--data", type=Path, help="manifest of independent targets; required for --split independent")
    s = add("ceiling", cmd_ceiling, "diagnosis: how many development errors any archived template or proposal of one arm can catch; about ten minutes")
    s.add_argument("--run-id", required=True)
    s.add_argument("--arm", default="B5")
    s = sub.add_parser("run-arm", description="internal: one arm of an existing run in this process")
    s.add_argument("--run-id", required=True)
    s.add_argument("--arm", required=True)
    s.set_defaults(fn=cmd_run_arm)
    return p


def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace")
    args = parser().parse_args(argv)
    try:
        return args.fn(args)
    except ValueError as e:                                  # configuration, archive and resume errors carry their reason
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
