import csv
import hashlib
import json
from pathlib import Path
import subprocess

import pytest

from tools import delegate


@pytest.mark.parametrize(
    ("engine", "tier", "expected"),
    [
        ("codex", "cheap", ("gpt-6.2-sol", "low")),
        ("codex", "std", ("gpt-6.2-sol", "medium")),
        ("codex", "strong", ("gpt-6.3-astra", "high")),
        ("grok", "cheap", ("grok-4.7-build-fast", "low")),
        ("grok", "std", ("grok-4.7", "medium")),
        ("grok", "strong", ("grok-4.7", "high")),
        ("agy", "cheap", ("gemini-4-hydrogen-low", "low")),
        ("agy", "std", ("gemini-4-hydrogen-medium", "medium")),
        ("agy", "strong", ("gemini-4-hydrogen-high", "high")),
    ],
)
def test_resolve_tier(engine, tier, expected):
    assert delegate.resolve_tier(engine, tier) == expected
    assert delegate.resolve_tier(engine, tier, model="custom", effort="high") == ("custom", "high")


def test_resolve_agy_effort():
    assert delegate.resolve_tier("agy", "std", effort="xhigh") == ("gemini-4-hydrogen-xhigh", "xhigh")
    assert delegate.resolve_tier("agy", "std", model="custom") == ("custom", "medium")
    with pytest.raises(ValueError, match="agy effort"):
        delegate.resolve_tier("agy", "std", effort="extreme")


@pytest.mark.parametrize("mode", ["ro", "rw", "full"])
def test_build_codex(tmp_path, mode):
    run_dir = tmp_path / "run"
    argv, stdin = delegate.build_cmd("codex", "model", "high", mode, run_dir, tmp_path, 30, prompt="任务")
    assert argv[:4] == ["codex", "exec", "-m", "model"]
    assert argv[4:8] == ["-c", "model_reasoning_effort=high", "-c", "approval_policy=never"]
    assert {"--json", "--ephemeral", "--skip-git-repo-check"} <= set(argv)
    assert argv[argv.index("-C") + 1] == str(tmp_path)
    assert argv[argv.index("-o") + 1] == str(run_dir / "result.md")
    assert argv[argv.index("-o") + 2:-1] == {
        "ro": ["-s", "read-only"],
        "rw": ["-s", "workspace-write"],
        "full": ["--dangerously-bypass-approvals-and-sandbox"],
    }[mode]
    assert argv[-1] == "-"
    assert stdin == "任务".encode("utf-8")


@pytest.mark.parametrize("mode", ["ro", "rw", "full"])
def test_build_grok(tmp_path, mode):
    run_dir = tmp_path / "run"
    argv, stdin = delegate.build_cmd("grok", "model", "high", mode, run_dir, tmp_path, 30)
    assert argv[:9] == [
        "grok", "--prompt-file", str(run_dir / "prompt.md"), "-m", "model",
        "--effort", "high", "--output-format", "json",
    ]
    assert {"--no-memory", "--no-subagents", "--disable-web-search"} <= set(argv)
    cwd_index = argv.index("--cwd")
    assert argv[cwd_index + 1] == str(tmp_path)
    assert argv[cwd_index + 2:] == (["--permission-mode", "plan"] if mode == "ro" else ["--always-approve"])
    assert stdin == b""


@pytest.mark.parametrize("mode", ["ro", "rw", "full"])
def test_build_agy(tmp_path, mode):
    run_dir = tmp_path / "run"
    argv, stdin = delegate.build_cmd("agy", "model", "high", mode, run_dir, tmp_path, 30)
    assert argv[:2] == ["agy", "-p"]
    assert argv[2] == (
        f"Read the file {run_dir / 'prompt.md'} in full and carry out the task it describes. "
        "Your final reply must follow the output contract at the end of that file."
    )
    assert argv[3:9] == ["--model", "model", "--output-format", "json", "--print-timeout", "30s"]
    assert argv[9:] == (["--mode", "plan"] if mode == "ro" else ["--dangerously-skip-permissions"])
    assert stdin == b""


@pytest.mark.parametrize("brief", [None, "repo brief\n"])
def test_compose_prompt(brief):
    prefix = "" if brief is None else "repo brief\n\n\n---\n\n"
    assert delegate.compose_prompt("do this", brief) == prefix + "# 任务\n\ndo this\n\n" + delegate.OUTPUT_CONTRACT


def test_parse_codex():
    stdout = "\n".join([
        "noise",
        '{"type":"turn.completed","usage":{"input_tokens":16468,"cached_input_tokens":11648,'
        '"cache_write_input_tokens":0,"output_tokens":5,"reasoning_output_tokens":0}}',
        '{"usage":{"input_tokens":2,"output_tokens":3}}',
        '[]',
        '{"usage":null}',
    ])
    assert delegate.parse_codex(stdout) == dict(in_tokens=16470, out_tokens=8, cost_usd=None)


def test_parse_grok():
    sample = {
        "text": "OK", "stopReason": "end_turn", "usage": {"input_tokens": 16874, "output_tokens": 33},
        "total_cost_usd": 0.02360552, "type": "result", "subtype": "success", "is_error": False,
        "duration_ms": 25232, "result": "OK",
    }
    expected = dict(text="OK", in_tokens=16874, out_tokens=33, cost_usd=0.02360552)
    assert delegate.parse_grok("Loading...\n" + json.dumps(sample, indent=2)) == expected
    sample["text"] = "fallback"
    assert delegate.parse_grok(json.dumps(sample)) == expected
    del sample["result"]
    assert delegate.parse_grok(json.dumps(sample)) == dict(expected, text="fallback")


def test_parse_agy():
    stdout = (
        'startup message\n{"conversation_id":"55ef","status":"SUCCESS","response":"OK\\n",'
        '"duration_seconds":4.26,"num_turns":1,"usage":{"input_tokens":10984,"output_tokens":23,'
        '"thinking_tokens":21,"total_tokens":11007}}'
    )
    assert delegate.parse_agy(stdout) == dict(
        text="OK\n", in_tokens=10984, out_tokens=23, cost_usd=None, status="SUCCESS",
    )


def test_snapshot(tmp_path, monkeypatch):
    (tmp_path / "new name.py").write_bytes(b"content")

    def fake_run(argv, **kwargs):
        assert argv == ["git", "status", "--porcelain=v1", "-uall", "-z"]
        assert kwargs["input"] == b""
        assert kwargs["cwd"] == tmp_path
        return subprocess.CompletedProcess(
            argv, 0, b"R  new name.py\0old name.py\0?? logs/agent_runs/prompt.md\0", b"",
        )

    monkeypatch.setattr(delegate.subprocess, "run", fake_run)
    assert delegate.snapshot(tmp_path) == {
        "new name.py": hashlib.sha1(b"content").hexdigest(), "old name.py": "<deleted>",
    }


def test_diff_snapshots():
    before = {"same": "1", "modified": "a", "removed": "b"}
    after = {"same": "1", "modified": "x", "added": "c"}
    assert delegate.diff_snapshots(before, after) == ["added", "modified", "removed"]
    assert delegate.diff_snapshots({}, {}) == []


def test_append_index(tmp_path):
    index = tmp_path / "index.tsv"
    row = dict(
        ts="20261216-120000", name="trial", engine="codex", model="a model", effort="low", mode="ro",
        status="ok", exit=0, secs=0.5, in_tokens=12, out_tokens=3, cost_usd=None, changed_count=1,
        run_dir="logs/agent_runs/trial",
    )
    delegate.append_index(index, row)
    delegate.append_index(index, dict(row, engine="grok", cost_usd=0.03))
    with index.open(encoding="utf-8", newline="") as file:
        rows = list(csv.reader(file, delimiter="\t"))
    assert rows == [
        "ts name engine model effort mode status exit secs in_tokens out_tokens cost_usd changed_count run_dir".split(),
        ["20261216-120000", "trial", "codex", "a model", "low", "ro", "ok", "0", "0.5", "12", "3", "", "1", "logs/agent_runs/trial"],
        ["20261216-120000", "trial", "grok", "a model", "low", "ro", "ok", "0", "0.5", "12", "3", "0.03", "1", "logs/agent_runs/trial"],
    ]


def test_dry_run(tmp_path, capsys):
    assert delegate.main([
        "run", "--name", "x", "--task", "hi", "--engine", "codex,grok,agy", "--cwd", str(tmp_path), "--dry-run",
    ]) == 0
    output = capsys.readouterr().out.splitlines()
    assert f"{len(delegate.compose_prompt('hi', None))} characters" in output[0]
    commands = [json.loads(line) for line in output[1:]]
    assert [argv[0] for argv in commands] == ["codex", "grok", "agy"]
    assert commands[0][-1] == "-"
    assert not list(tmp_path.iterdir())


def test_mocked_fallback(tmp_path, monkeypatch, capsys):
    invoked = []

    def fake_run(argv, **kwargs):
        assert kwargs["cwd"] == tmp_path
        assert kwargs["capture_output"] is True
        if argv[0] == "git":
            assert kwargs["input"] == b""
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        invoked.append(argv[0])
        assert kwargs["timeout"] == 67
        if argv[0] == "codex":
            assert kwargs["input"] == delegate.compose_prompt("hi", None).encode("utf-8")
            raise subprocess.TimeoutExpired(argv, 67, output=b"partial\xff", stderr=b"late")
        assert kwargs["input"] == b""
        return subprocess.CompletedProcess(argv, 0, b'{"result":"OK","total_cost_usd":0.02}', b"")

    monkeypatch.setattr(delegate.subprocess, "run", fake_run)
    monkeypatch.setattr(delegate.shutil, "which", lambda program: program)
    assert delegate.main([
        "run", "--name", "x", "--task", "hi", "--engine", "codex,grok,agy", "--cwd", str(tmp_path), "--timeout", "7",
    ]) == 0
    assert invoked == ["codex", "grok"]
    root = tmp_path / delegate.RUNS_DIR
    with (root / "index.tsv").open(encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file, delimiter="\t"))
    assert [(row["engine"], row["status"]) for row in rows] == [("codex", "engine_error"), ("grok", "ok")]
    codex, grok = (tmp_path / Path(row["run_dir"]) for row in rows)
    assert json.loads((codex / "meta.json").read_text(encoding="utf-8"))["notes"] == ["timeout"]
    assert (codex / "stdout.txt").read_text(encoding="utf-8") == "partial\ufffd"
    assert (grok / "result.md").read_text(encoding="utf-8") == "OK"
    assert "--- result.md (first 1 of 1 lines) ---\nOK\n" in capsys.readouterr().out
