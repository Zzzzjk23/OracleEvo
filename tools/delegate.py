"""Dispatch tasks to coding-agent CLIs and save their output. Git changes may
include edits made by overlapping runs in the same working tree.
"""

import argparse
import csv
from datetime import datetime
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time


REPO_ROOT = Path(__file__).resolve().parents[1]
RUNS_DIR = Path("logs/agent_runs")
TIER_NAMES = ("cheap", "std", "strong")
TIERS = {
    "codex": {
        "cheap": ("gpt-6.2-sol", "low"),
        "std": ("gpt-6.2-sol", "medium"),
        "strong": ("gpt-6.3-astra", "high"),
    },
    "grok": {
        "cheap": ("grok-4.7-build-fast", "low"),
        "std": ("grok-4.7", "medium"),
        "strong": ("grok-4.7", "high"),
    },
    "agy": {
        "cheap": ("gemini-4-hydrogen-low", "low"),
        "std": ("gemini-4-hydrogen-medium", "medium"),
        "strong": ("gemini-4-hydrogen-high", "high"),
    },
}
INDEX_FIELDS = (
    "ts", "name", "engine", "model", "effort", "mode", "status", "exit",
    "secs", "in_tokens", "out_tokens", "cost_usd", "changed_count", "run_dir",
)
OUTPUT_CONTRACT = """## 输出约定（必须遵守）
- 最终回复不超过 25 行，只写下面五项；不要复述任务，不要贴大段代码或日志：
  STATUS: done | partial | blocked
  CHANGED: 改动或新建的文件（没有写 none）
  RAN: 运行过的命令和退出码
  RESULT: 关键结果；数字必须来自脚本或命令的输出，写明出处文件或命令
  ISSUES: 没解决的问题、做过的假设（没有写 none）
- 长内容（完整日志、表格、分析）写进文件，在 RESULT 里给路径。
- 不要 git commit，不要改任务范围外的文件，不要看或运行留出集（heldout / holdout）相关的用例和结果，不要运行要 API key、会花钱的命令，除非任务明确要求。"""


def resolve_tier(engine, tier, model=None, effort=None):
    default_model, default_effort = TIERS[engine][tier]
    effort = default_effort if effort is None else effort
    if engine == "agy":
        if effort not in ("low", "medium", "high", "xhigh"):
            raise ValueError("agy effort must be low, medium, high, or xhigh")
        default_model = f"gemini-4-hydrogen-{effort}"
    return (default_model if model is None else model), effort


def compose_prompt(task, brief_text):
    task_section = f"# 任务\n\n{task}\n\n{OUTPUT_CONTRACT}"
    if brief_text is None:
        return task_section
    return f"{brief_text}\n\n---\n\n{task_section}"


def build_cmd(engine, model, effort, mode, run_dir, cwd, timeout, *, prompt=""):
    """Build argv and stdin without reading the prompt file or resolving the CLI."""
    run_dir = Path(run_dir)
    if engine == "codex":
        sandbox = {
            "ro": ["-s", "read-only"],
            "rw": ["-s", "workspace-write"],
            "full": ["--dangerously-bypass-approvals-and-sandbox"],
        }[mode]
        argv = [
            "codex", "exec", "-m", model, "-c", f"model_reasoning_effort={effort}",
            "-c", "approval_policy=never", "--ephemeral", "--skip-git-repo-check",
            "--json", "-C", str(cwd), "-o", str(run_dir / "result.md"),
        ]
        return argv + sandbox + ["-"], prompt.encode("utf-8")
    if engine == "grok":
        perm = ["--permission-mode", "plan"] if mode == "ro" else ["--always-approve"]
        argv = [
            "grok", "--prompt-file", str(run_dir / "prompt.md"), "-m", model,
            "--effort", effort, "--output-format", "json", "--no-memory",
            "--no-subagents", "--disable-web-search", "--cwd", str(cwd),
        ]
        return argv + perm, b""
    if engine == "agy":
        perm = ["--mode", "plan"] if mode == "ro" else ["--dangerously-skip-permissions"]
        pointer = (
            f"Read the file {(Path(cwd) / run_dir / 'prompt.md').absolute()} in full "
            "and carry out the task it describes. Your final reply must follow the "
            "output contract at the end of that file."
        )
        argv = [
            "agy", "-p", pointer, "--model", model, "--output-format", "json",
            "--print-timeout", f"{timeout}s",
        ]
        return argv + perm, b""
    raise ValueError(f"unknown engine: {engine}")


def _loads_object(text):
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _usage(event):
    usage = event.get("usage")
    if not isinstance(usage, dict):
        return 0, 0
    return tuple(
        value if type(value) is int else 0
        for value in (usage.get("input_tokens"), usage.get("output_tokens"))
    )


def parse_codex(stdout_text):
    in_tokens = out_tokens = 0
    for line in stdout_text.splitlines():
        used_in, used_out = _usage(_loads_object(line))
        in_tokens += used_in
        out_tokens += used_out
    return dict(in_tokens=in_tokens, out_tokens=out_tokens, cost_usd=None)


def _parse_response(stdout_text, engine):
    lines = stdout_text.splitlines()
    event = {}
    for i, line in enumerate(lines):
        if line.lstrip().startswith("{"):
            event = _loads_object("\n".join(lines[i:]))
            break
    in_tokens, out_tokens = _usage(event)
    if engine == "grok":
        response = event.get("result") or event.get("text")
        cost = event.get("total_cost_usd")
    else:
        response = event.get("response")
        cost = None
    result = dict(
        text=response if isinstance(response, str) else "",
        in_tokens=in_tokens, out_tokens=out_tokens,
        cost_usd=cost if type(cost) in (float, int) else None,
    )
    if engine == "agy":
        result["status"] = event.get("status")
    return result


def parse_grok(stdout_text):
    return _parse_response(stdout_text, "grok")


def parse_agy(stdout_text):
    return _parse_response(stdout_text, "agy")


def _decode(data):
    return (data or b"").decode("utf-8", errors="replace")


def snapshot(cwd, *, notes=None):
    try:
        result = subprocess.run(
            ["git", "status", "--porcelain=v1", "-uall", "-z"],
            cwd=cwd, input=b"", capture_output=True, check=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        if notes is not None:
            detail = _decode(getattr(exc, "stderr", None)).strip() or str(exc)
            notes.append(f"git status failed: {detail}")
        return {}

    entries = iter(_decode(result.stdout).split("\0"))
    files = {}
    for entry in entries:
        if not entry:
            continue
        paths = [entry[3:]]
        if any(flag in entry[:2] for flag in "RC"):
            paths.append(next(entries))
        for path in paths:
            if path.startswith("logs/agent_runs/"):
                continue
            file = Path(cwd) / path
            try:
                if file.is_symlink():
                    data = str(file.readlink()).encode("utf-8", errors="replace")
                elif file.is_dir():
                    files[path] = "<directory>"
                    continue
                else:
                    data = file.read_bytes()
            except FileNotFoundError:
                files[path] = "<deleted>"
            except OSError as exc:
                files[path] = "<unreadable>"
                if notes is not None:
                    notes.append(f"could not hash {path}: {exc}")
            else:
                files[path] = hashlib.sha1(data).hexdigest()
    return files


def diff_snapshots(before, after):
    return sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path))


def append_index(index_path, row):
    # Lock the index itself so concurrent attempts cannot duplicate the header.
    with Path(index_path).open("a+b", buffering=0) as index:
        if sys.platform == "win32":
            import msvcrt

            index.seek(0)
            msvcrt.locking(index.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(index.fileno(), fcntl.LOCK_EX)
        buffer = io.StringIO(newline="")
        writer = csv.DictWriter(buffer, INDEX_FIELDS, delimiter="\t", lineterminator="\n")
        if index.seek(0, io.SEEK_END) == 0:
            writer.writeheader()
        writer.writerow({field: row.get(field) for field in INDEX_FIELDS})
        index.write(buffer.getvalue().encode("utf-8"))


def _new_run_dir(cwd, name, engine):
    while True:
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        run_dir = cwd / RUNS_DIR / f"{ts}_{name}_{engine}"
        try:
            run_dir.mkdir(parents=True)
        except FileExistsError:
            time.sleep(0.1)
        else:
            return ts, run_dir


def _write_text(path, value):
    path.write_text(value, encoding="utf-8", errors="replace", newline="\n")


def _write_json(path, value):
    _write_text(path, json.dumps(value, indent=2, ensure_ascii=False) + "\n")


def _read_text(path):
    return path.read_text(encoding="utf-8", errors="replace")


def _attempt(args, cwd, prompt, engine, model, effort):
    notes = []
    before = snapshot(cwd, notes=notes)
    ts, run_dir = _new_run_dir(cwd, args.name, engine)
    argv, stdin = build_cmd(engine, model, effort, args.mode, run_dir, cwd, args.timeout, prompt=prompt)
    _write_text(run_dir / "prompt.md", prompt)
    executable = shutil.which(argv[0])
    command = [executable, *argv[1:]] if executable else argv
    _write_json(run_dir / "cmd.json", command)
    start = time.monotonic()
    exit_code = -1
    stdout = stderr = ""
    if executable:
        try:
            process = subprocess.run(
                command, cwd=cwd, timeout=args.timeout + 60, input=stdin, capture_output=True,
            )
            stdout, stderr = _decode(process.stdout), _decode(process.stderr)
            exit_code = process.returncode
        except subprocess.TimeoutExpired as exc:
            stdout, stderr = _decode(exc.stdout), _decode(exc.stderr)
            notes.append("timeout")
        except OSError as exc:
            stderr = str(exc)
            notes.append(stderr)
    else:
        stderr = f"executable not found: {argv[0]}"
        notes.append(stderr)
    secs = round(time.monotonic() - start, 2)
    _write_text(run_dir / "stdout.txt", stdout)
    _write_text(run_dir / "stderr.txt", stderr)
    result_path = run_dir / "result.md"
    if engine == "codex":
        parsed = parse_codex(stdout)
        if not result_path.exists():
            _write_text(result_path, "")
        result = _read_text(result_path)
        _write_text(result_path, result)
    else:
        parsed = {"grok": parse_grok, "agy": parse_agy}[engine](stdout)
        result = parsed["text"]
        _write_text(result_path, result)

    status = "engine_error"
    if exit_code == 0 and result.strip() and (engine != "agy" or parsed["status"] == "SUCCESS"):
        status = "ok"
    after = snapshot(cwd, notes=notes)
    changed = diff_snapshots(before, after)
    row = dict(
        ts=ts, name=args.name, engine=engine, model=model, effort=effort, mode=args.mode,
        status=status, exit=exit_code, secs=secs, in_tokens=parsed["in_tokens"],
        out_tokens=parsed["out_tokens"], cost_usd=parsed["cost_usd"],
        changed_count=len(changed), run_dir=run_dir.relative_to(cwd).as_posix(),
    )
    meta = dict(row, changed=changed, notes=notes)
    if engine == "agy":
        meta["engine_status"] = parsed["status"]
    _write_json(run_dir / "meta.json", meta)
    append_index(cwd / RUNS_DIR / "index.tsv", row)

    cost = row["cost_usd"] if row["cost_usd"] is not None else "-"
    print(
        f"[delegate] {args.name} engine={engine} model={model} effort={effort} "
        f"mode={args.mode} status={status} exit={exit_code} secs={secs:.2f} "
        f"tok={row['in_tokens']}/{row['out_tokens']} cost={cost}"
    )
    if changed:
        names = ", ".join(changed[:15])
        if len(changed) > 15:
            names += f", +{len(changed) - 15} more"
        print(f"[delegate] git-changed ({len(changed)}): {names}")
    else:
        print("[delegate] git-changed: none")
    print(f"[delegate] dir: {row['run_dir']}")
    _print_result(result, args.show)
    if status == "engine_error" and stderr:
        print("--- stderr.txt (last 8 lines) ---")
        print("\n".join(stderr.splitlines()[-8:]))
    return status


def _print_result(result, limit):
    lines = result.splitlines()
    shown = lines[:limit]
    print(f"--- result.md (first {len(shown)} of {len(lines)} lines) ---")
    if shown:
        print("\n".join(shown))


def _run(args):
    cwd = args.cwd.resolve()
    if not cwd.is_dir():
        raise ValueError(f"cwd is not a directory: {cwd}")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", args.name):
        raise ValueError("name must start with an ASCII letter or digit and contain only letters, digits, '_', '-', or '.'")
    if args.timeout <= 0 or args.show < 0:
        raise ValueError("timeout must be positive and show must be nonnegative")
    engines = [engine.strip() for engine in args.engine.split(",")]
    for engine in engines:
        if engine not in TIERS:
            raise ValueError(f"unknown engine: {engine!r}")
    configs = [(engine, *resolve_tier(engine, args.tier, args.model, args.effort)) for engine in engines]
    task = args.task if args.prompt_file is None else _read_text(args.prompt_file)
    brief_path = cwd / "docs" / "agent_brief.md"
    brief = _read_text(brief_path) if not args.no_brief and brief_path.is_file() else None
    prompt = compose_prompt(task, brief)
    if args.dry_run:
        print(f"[delegate] prompt length: {len(prompt)} characters")
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        for engine, model, effort in configs:
            run_dir = cwd / RUNS_DIR / f"{ts}_{args.name}_{engine}"
            argv, _ = build_cmd(engine, model, effort, args.mode, run_dir, cwd, args.timeout, prompt=prompt)
            print(json.dumps(argv))
        return 0
    for engine, model, effort in configs:
        if _attempt(args, cwd, prompt, engine, model, effort) == "ok":
            return 0
    return 2


def _tiers():
    print("\t".join(("engine", *TIER_NAMES)))
    for engine, tiers in TIERS.items():
        cells = [tiers[tier][0] if engine == "agy" else " / ".join(tiers[tier]) for tier in TIER_NAMES]
        print("\t".join((engine, *cells)))


def _show(name, lines):
    if lines < 0:
        raise ValueError("lines must be nonnegative")
    run_dir = Path(name)
    root = REPO_ROOT / RUNS_DIR
    if not run_dir.is_dir():
        matches = [
            path for path in root.glob("*")
            if name in path.name and (path / "result.md").is_file()
        ]
        if not matches:
            raise ValueError(f"no run found for {name!r}")
        run_dir = max(matches, key=lambda path: (path.name[:15], path.stat().st_mtime_ns, path.name))
    result = _read_text(run_dir / "result.md")
    excerpt = result.splitlines(keepends=True)[:lines]
    sys.stdout.write("".join(excerpt))


def _stats():
    totals = {}
    index_path = REPO_ROOT / RUNS_DIR / "index.tsv"
    if index_path.is_file():
        from decimal import Decimal

        with index_path.open(encoding="utf-8", errors="replace", newline="") as index:
            for row in csv.DictReader(index, delimiter="\t"):
                engine = row["engine"]
                runs, ok, in_tokens, out_tokens, cost = totals.get(engine, (0, 0, 0, 0, Decimal(0)))
                totals[engine] = (
                    runs + 1, ok + (row["status"] == "ok"),
                    in_tokens + int(row["in_tokens"] or 0), out_tokens + int(row["out_tokens"] or 0),
                    cost + Decimal(row["cost_usd"] or "0"),
                )
    print("engine\truns\tok\tin_tokens\tout_tokens\tcost_usd")
    for engine, values in sorted(totals.items()):
        print("\t".join((engine, *(str(value) for value in values))))


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(1, f"{self.prog}: error: {message}\n")


def main(argv=None):
    parser = _Parser(description="Run coding-agent CLIs and report compact results.")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run an agent with optional fallbacks")
    run.add_argument("--name", required=True, metavar="SLUG")
    source = run.add_mutually_exclusive_group(required=True)
    source.add_argument("--task")
    source.add_argument("--prompt-file", type=Path)
    run.add_argument("--engine", default="codex", help="comma-separated fallback order")
    run.add_argument("--tier", choices=TIER_NAMES, default="std")
    run.add_argument("--model")
    run.add_argument("--effort")
    run.add_argument("--mode", choices=("ro", "rw", "full"), default="ro")
    run.add_argument("--no-brief", action="store_true")
    run.add_argument("--timeout", type=int, default=1800, metavar="SEC")
    run.add_argument("--show", type=int, default=25, metavar="N")
    run.add_argument("--cwd", type=Path, default=REPO_ROOT, metavar="DIR")
    run.add_argument("--dry-run", action="store_true")
    commands.add_parser("tiers", help="print the tier table")
    show = commands.add_parser("show", help="show the latest matching result or a run directory")
    show.add_argument("name", metavar="NAME_OR_DIR")
    show.add_argument("--lines", type=int, default=25, metavar="N")
    commands.add_parser("stats", help="aggregate attempts logged by engine")
    try:
        args = parser.parse_args(argv)
        if args.command == "run":
            return _run(args)
        if args.command == "tiers":
            _tiers()
        elif args.command == "show":
            _show(args.name, args.lines)
        else:
            _stats()
    except SystemExit as exc:
        return exc.code
    except (OSError, ValueError) as exc:
        print(f"[delegate] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
