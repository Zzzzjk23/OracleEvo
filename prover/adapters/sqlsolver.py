"""SQLSolver 适配器（https://github.com/SJTU-IPADS/SQLSolver）。

调用方式按其 README：java -jar sqlsolver.jar -sql1=<文件> -sql2=<文件> -schema=<文件> -print，
两个查询文件各一行，标准输出最后一行是 [EQ] / [NEQ] / [UNKNOWN] / [TIMEOUT]。
判定只取这一行；SQLSolver 的 UNKNOWN 不区分原因，所以对 UNKNOWN 再用调试开关跑一次
（adapters/java/SqlSolverDiag.java），只用来归因，不改判定。

    python -m prover.adapters.sqlsolver --q1 "SELECT ..." --q2 "SELECT ..." --schema nullable
"""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from prover.adapters.base import DEFAULT_TIMEOUT, ProverResult, first_line_matching, run_cmd, tail

NAME = "sqlsolver"
HOME = Path(os.environ.get("SQLSOLVER_HOME", "/opt/sqlsolver"))
JAR = HOME / "sqlsolver.jar"
LIB = HOME / "lib"
DIAG_SRC = Path(__file__).resolve().parent / "java" / "SqlSolverDiag.java"
_RESULT_RE = re.compile(r"^\[(EQ|NEQ|UNKNOWN|TIMEOUT)\]\s*$")


def available() -> bool:
    return JAR.exists() and (LIB / "libz3.so").exists()


def version() -> str:
    p = HOME / "VERSION"
    return p.read_text().strip() if p.exists() else "unknown"


def one_line(sql: str) -> str:
    """SQLSolver 按行配对查询：查询必须在一行里，且不带结尾分号。"""
    return " ".join(sql.split()).rstrip(";").strip()


def write_inputs(workdir: Path, q1: str, q2: str, ddl: list[str]) -> tuple[Path, Path, Path]:
    f1, f2, fs = workdir / "q1.sql", workdir / "q2.sql", workdir / "schema.sql"
    f1.write_text(one_line(q1) + "\n", encoding="utf-8")
    f2.write_text(one_line(q2) + "\n", encoding="utf-8")
    fs.write_text("".join(d.rstrip(";") + ";\n" for d in ddl), encoding="utf-8")
    return f1, f2, fs


def parse_verdict(stdout: str) -> str | None:
    found = None
    for line in stdout.splitlines():
        m = _RESULT_RE.match(line.strip())
        if m:
            found = m.group(1)
    return found


def classify_unknown(diag_out: str) -> tuple[str, str]:
    """根据调试输出给 UNKNOWN 归因，返回 (类别, 依据的那一行)。

    syntax       Calcite 解析失败（SQLSolver 打印 "has unsupported query"）
    frontend     能解析，但 Calcite 校验或转成关系代数失败（打印 "has wrong query"）
    unsupported  证明过程中抛出「不支持」类异常
    timeout      SQLSolver 内部超时
    exception    其它异常
    incomplete   没有异常，证明器跑完但得不出结论
    """
    for needle, cat in (("has unsupported query", "syntax"), ("SqlParseException", "syntax"),
                        ("has wrong query", "frontend"), ("ValidationException", "frontend"),
                        ("CalciteContextException", "frontend")):
        line = first_line_matching(diag_out, (needle,))
        if line:
            cause = first_line_matching(
                "\n".join(l for l in diag_out.splitlines() if "SLF4J" not in l and needle not in l),
                ("failed", "Exception", "Error", "rror:"))
            return cat, (line + (" | " + cause if cause else ""))[:300]
    line = first_line_matching(diag_out, ("TimeoutException", "Timeout"))
    if line:
        return "timeout", line
    line = first_line_matching(diag_out, ("Unsupported", "unsupported", "not supported",
                                          "NotImplemented", "IllegalArgumentException",
                                          "IllegalStateException", "UnsupportedOperationException"))
    if line:
        return "unsupported", line
    line = first_line_matching(diag_out, ("Exception", "Error"))
    if line:
        return "exception", line
    return "incomplete", ""


def _java_cmd(main: list[str], f1: Path, f2: Path, fs: Path) -> list[str]:
    return ["java", f"-Djava.library.path={LIB}", "-Xss16m", *main,
            f"-sql1={f1}", f"-sql2={f2}", f"-schema={fs}", "-print"]


def _env() -> dict:
    env = dict(os.environ)
    env["LD_LIBRARY_PATH"] = f"{LIB}:" + env.get("LD_LIBRARY_PATH", "")
    return env


def prove(q1: str, q2: str, ddl: list[str], schema: dict | None = None,
          timeout: float = DEFAULT_TIMEOUT, diagnose: bool = True) -> ProverResult:
    with tempfile.TemporaryDirectory(prefix="sqlsolver-") as tmp:
        wd = Path(tmp)
        f1, f2, fs = write_inputs(wd, q1, q2, ddl)
        # sqlsolver.properties（z3 超时）从工作目录读取
        props = HOME / "sqlsolver.properties"
        if props.exists():
            (wd / "sqlsolver.properties").write_text(props.read_text())
        r = run_cmd(_java_cmd(["-jar", str(JAR)], f1, f2, fs), timeout, cwd=tmp, env=_env())
        secs = round(r.seconds, 3)
        if r.timed_out:
            return ProverResult("TIMEOUT", secs, note=f"killed after {timeout:.0f}s", reason="timeout")
        v = parse_verdict(r.stdout)
        if v is None:
            line = first_line_matching(r.stderr + r.stdout, ("Exception", "Error"))
            return ProverResult("ERROR", secs, note=line or f"exit {r.returncode}", reason="crash",
                                detail={"stdout": tail(r.stdout), "stderr": tail(r.stderr)})
        res = ProverResult(v, secs, reason="timeout" if v == "TIMEOUT" else "")
        if v == "UNKNOWN" and diagnose:
            d = run_cmd(_java_cmd(["-cp", str(JAR), str(DIAG_SRC)], f1, f2, fs), timeout,
                        cwd=tmp, env=_env())
            text = d.stderr + "\n" + d.stdout
            res.reason, res.note = classify_unknown(text) if not d.timed_out else ("timeout", "diag timeout")
            res.detail = {"diag_tail": tail(text, 2000)}
        return res


def main(argv: list[str] | None = None) -> int:
    import sys
    from prover.adapters.cli import adapter_main
    return adapter_main(sys.modules[__name__], argv)


if __name__ == "__main__":
    raise SystemExit(main())
