"""QED 适配器（https://github.com/qed-solver/prover 与 https://github.com/qed-solver/parser）。

两步：qed-parser 把「建表语句 + 两条查询」的 .sql 文件转成 JSON；qed-prover 读 JSON，
打印 "Equivalence is provable for ..." 或 "Equivalence is not provable for ..."。
QED 只做证明，不判不等价，所以「not provable」记 UNKNOWN（原因 incomplete）。
解析器拒绝的查询记 UNSUPPORTED（原因 parser），证明器崩溃记 ERROR。两步合计受同一个超时约束。

    python -m prover.adapters.qed --q1 "SELECT ..." --q2 "SELECT ..." --schema nullable
"""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from prover.adapters.base import DEFAULT_TIMEOUT, ProverResult, run_cmd, tail

NAME = "qed"
HOME = Path(os.environ.get("QED_HOME", "/opt/qed"))
PROVER = HOME / "qed-prover"
PARSER = HOME / "qed-parser.jar"
JAVA = os.environ.get("QED_JAVA", "/opt/jdk19/bin/java")
# qed-prover 动态链接 z3 4.12.4 的 libz3.so（构建时用的那份），运行时 PATH 里还要有 z3 和 cvc5 可执行文件。
Z3_LIB = os.environ.get("QED_Z3_LIB", "/opt/z3/bin")
_PROVABLE_RE = re.compile(r"^Equivalence is (not )?provable for ")


def available() -> bool:
    return PROVER.exists() and PARSER.exists() and Path(JAVA).exists()


def case_sql(q1: str, q2: str, ddl: list[str]) -> str:
    """qed-parser 的输入：建表语句和两条查询，每条以分号结尾。"""
    stmts = [d.rstrip(";") for d in ddl] + [" ".join(q1.split()).rstrip(";"), " ".join(q2.split()).rstrip(";")]
    return "".join(s + ";\n" for s in stmts)


def parse_prover_output(stdout: str) -> str | None:
    """返回 'EQ'（provable）、'UNKNOWN'（not provable）或 None（没有结论行）。"""
    for line in stdout.splitlines():
        m = _PROVABLE_RE.match(line.strip())
        if m:
            return "UNKNOWN" if m.group(1) else "EQ"
    return None


def parser_error(stderr: str) -> str:
    """qed-parser 出错时在 stderr 打印 "In file:" / "In statement:" 和异常信息，取异常那一行。"""
    lines = [l.strip() for l in stderr.splitlines() if l.strip() and not l.startswith("SLF4J")]
    for l in lines:
        if not l.startswith("In ") and ("Exception" in l or "Error" in l or "rror:" in l):
            return l[:300]
    return (lines[-1] if lines else "")[:300]


def prove(q1: str, q2: str, ddl: list[str], schema: dict | None = None,
          timeout: float = DEFAULT_TIMEOUT) -> ProverResult:
    with tempfile.TemporaryDirectory(prefix="qed-") as tmp:
        sql = Path(tmp) / "case.sql"
        sql.write_text(case_sql(q1, q2, ddl), encoding="utf-8")
        p = run_cmd([JAVA, "--enable-preview", "--add-opens=java.base/java.lang.reflect=ALL-UNNAMED",
                     "-jar", str(PARSER), str(sql)], timeout, cwd=tmp)
        spent = p.seconds
        if p.timed_out:
            return ProverResult("TIMEOUT", round(spent, 3), note="parser timeout", reason="timeout")
        js = Path(tmp) / "case.json"
        if not js.exists():
            return ProverResult("UNSUPPORTED", round(spent, 3), note=parser_error(p.stderr), reason="parser",
                                detail={"parser_stderr": tail(p.stderr, 2000)})
        env = dict(os.environ)
        env["LD_LIBRARY_PATH"] = Z3_LIB + (":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
        r = run_cmd([str(PROVER), str(js)], timeout - spent, cwd=tmp, env=env)
        secs = round(spent + r.seconds, 3)
        if r.timed_out:
            return ProverResult("TIMEOUT", secs, note=f"killed after {timeout:.0f}s", reason="timeout")
        v = parse_prover_output(r.stdout)
        if v is None:
            msg = next((l.strip() for l in r.stderr.splitlines() if "panicked" in l or "rror" in l), "")
            return ProverResult("ERROR", secs, note=(msg or f"exit {r.returncode}")[:300], reason="crash",
                                detail={"stdout": tail(r.stdout, 2000), "stderr": tail(r.stderr, 2000)})
        return ProverResult(v, secs, reason="" if v == "EQ" else "incomplete",
                            note="" if v == "EQ" else "not provable")


def main(argv: list[str] | None = None) -> int:
    import sys
    from prover.adapters.cli import adapter_main
    return adapter_main(sys.modules[__name__], argv)


if __name__ == "__main__":
    raise SystemExit(main())
