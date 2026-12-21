"""适配器的公共部分：统一的六类判定、带进程组超时的命令执行、输入数据结构。"""
from __future__ import annotations

import os
import signal
import subprocess
import time
from dataclasses import asdict, dataclass, field

VERDICTS = ("EQ", "NEQ", "UNKNOWN", "TIMEOUT", "UNSUPPORTED", "ERROR")
DEFAULT_TIMEOUT = 60.0
MAX_LOG = 4000


@dataclass
class ProverResult:
    verdict: str
    seconds: float
    note: str = ""
    reason: str = ""            # UNKNOWN/UNSUPPORTED/ERROR 的原因类别（见各适配器）
    detail: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.verdict not in VERDICTS:
            raise ValueError(f"bad verdict {self.verdict!r}")

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class CmdResult:
    returncode: int | None
    stdout: str
    stderr: str
    seconds: float
    timed_out: bool


def run_cmd(cmd: list[str], timeout: float, cwd: str | None = None,
            env: dict | None = None, stdin: str | None = None) -> CmdResult:
    """执行命令；超时则杀掉整个进程组（证明器会派生 z3/cvc5 子进程）。"""
    t0 = time.monotonic()
    p = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    try:
        out, err = p.communicate(stdin.encode() if stdin is not None else None, timeout=max(timeout, 0.1))
        timed_out = False
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            p.kill()
        out, err = p.communicate()
    secs = time.monotonic() - t0
    return CmdResult(p.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"),
                     secs, timed_out)


def tail(s: str, n: int = MAX_LOG) -> str:
    return s if len(s) <= n else "..." + s[-n:]


def first_line_matching(text: str, needles: tuple[str, ...]) -> str:
    for line in text.splitlines():
        if any(k in line for k in needles):
            return line.strip()[:300]
    return ""
