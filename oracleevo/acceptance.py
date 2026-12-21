"""Writes the acceptance report: T01 to T12 judged from test results and verify.json files, never from the program's own claims."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

from . import common as c

# number: (title, test name prefixes, [(run, check prefix)])
CASES = {
    "T01": ("双向因果", ["test_t01"], [("replay", "feedback.")]),
    "T02": ("真实回归", ["test_t02"], [("replay", "replay.")]),
    "T03": ("误报与修订", ["test_t03"], [("replay", "negative.")]),
    "T04": ("无报警且无真值", ["test_t04"], []),
    "T05": ("选择还是库存", ["test_t05"], []),
    "T06": ("停滞与故障", ["test_t06"], []),
    "T07": ("并发与回滚", ["test_t07"], [("pilot", "async.")]),
    "T08": ("断点与幂等", ["test_t08", "test_a_request_sent_before_a_crash"], [("replay", "recovery.")]),
    "T09": ("信息隔离", ["test_t09", "test_the_fast_loop_never_opens_private_files", "test_only_the_harness_reads_the_fixture", "test_readers_cannot_write"], []),
    "T10": ("真实模型与消费", ["test_an_unclear_delivery_is_final", "test_the_request_limit"], [("pilot", "live."), ("pilot", "consumption.")]),
    "T11": ("双种群更新", ["test_t11"], []),
    "T12": ("账目核对", ["test_forged_outcome", "test_missing_review", "test_shard_byte", "test_repeats"], [("replay", "accounts."), ("pilot", "accounts.")]),
}
WORD = {"pass": "通过", "fail": "未通过", "insufficient_evidence": "证据不足", "blocked": "被阻塞"}


def read_tests(paths: list[Path]) -> dict:
    """test name -> passed, failed or skipped. A name that failed in any file stays failed."""
    out: dict = {}
    for p in paths:
        for x in ET.parse(p).iter("testcase"):
            kind = "failed" if x.find("failure") is not None or x.find("error") is not None else "skipped" if x.find("skipped") is not None else "passed"
            if out.get(x.get("name")) != "failed":
                out[x.get("name")] = kind
    return out


def judge(case: str, tests: dict, checks: dict, archive: dict | None) -> dict:
    """Pass needs every named test and check to exist and to pass."""
    title, names, wanted = CASES[case]
    used_tests, used_checks, missing = {}, {}, []
    for n in names:
        hit = {k: v for k, v in tests.items() if k.startswith(n)}
        used_tests.update(hit)
        missing += [] if hit else [n]
    for run, prefix in wanted:
        hit = {f"{run}:{x['name']}": x["status"] for x in checks.get(run, []) if x["name"].startswith(prefix) and not x["informational"]}
        used_checks.update(hit)
        missing += [] if hit else [f"{run}:{prefix}"]
    states = [*({"passed": "pass", "failed": "fail"}.get(v, "insufficient_evidence") for v in used_tests.values()), *used_checks.values()]
    if case == "T12":
        if archive is None:
            missing.append("archive")
        else:
            states.append("fail" if archive["changed"] else "pass")
    worst = next((s for s in ("fail", "blocked", "insufficient_evidence") if s in states), "pass")
    return dict(case=case, title=title, status="insufficient_evidence" if missing and worst == "pass" else worst, missing=missing, tests=used_tests, checks=used_checks)


def live_outcome(run_id: str) -> dict:
    """What became of the real answers, from metrics.json of the pilot."""
    m = c.read_json(c.RUNS / run_id / "verify.json")
    full = next((x for x in m["checks"] if x["name"] == "live_relation_full_chain"), None)
    return dict(full_chain=full["status"] if full else "insufficient_evidence", message=full["message"] if full else "")


def render(rows: list, tests: dict, runs: dict, checks: dict, archive: dict | None, live: dict, code: dict, argv: str) -> str:
    n = {k: sum(v == k for v in tests.values()) for k in ("passed", "failed", "skipped")}
    done = sum(r["status"] == "pass" for r in rows)
    out = ["# OracleEvo V1 验收报告", "",
           f"T01 到 T12 共 {len(rows)} 项，{done} 项通过。测试 {n['passed']} 个通过，{n['failed']} 个失败，{n['skipped']} 个跳过。", "",
           "通过只说明工程流程按设计工作，不说明方法有收益。", ""]
    if live["full_chain"] != "pass":
        out += ["真实模型的回答都进入了正式的验证流程，但没有一条晋升。因此不能标记“真实模型全链路通过”。设计允许这种结果。", ""]
    out += ["## 验收用例", "", "| 编号 | 内容 | 结论 | 测试 | 独立核对 |", "|---|---|---|---:|---:|"]
    for r in rows:
        ok_t, ok_c = sum(v == "passed" for v in r["tests"].values()), sum(v == "pass" for v in r["checks"].values())
        extra = "，旧档案指纹" if r["case"] == "T12" else ""
        share = lambda ok, all_: f"{ok}/{len(all_)}" if all_ else "无"  # noqa: E731
        out.append(f"| {r['case']} | {r['title']}{extra} | {WORD[r['status']]} | {share(ok_t, r['tests'])} | {share(ok_c, r['checks'])} |")
    out += ["", "测试列是通过数除以用到的测试数。独立核对列来自 `verify.json`，核对程序从原始分片重新计算四侧结论和两次复跑，不读主流程写的成功标志。只有中性检查的结论取自复核记录。", ""]
    bad = [r for r in rows if r["status"] != "pass"]
    if bad:
        out += ["没有通过的项：", ""]
        for r in bad:
            why = [*(f"缺少 {m}" for m in r["missing"]), *(k for k, v in {**r["tests"], **r["checks"]}.items() if v not in ("passed", "pass"))]
            out.append(f"- {r['case']}：{'；'.join(why)}")
        out.append("")
    out += ["## 用到的运行", "", "| 用途 | 运行编号 | 提交 | 核对项 | 通过 | 未通过的项 |", "|---|---|---|---:|---:|---|"]
    for role, rid in runs.items():
        xs = checks.get(role, [])
        rest = [f"{x['name']}（{WORD[x['status']]}{'，只作说明' if x['informational'] else ''}）" for x in xs if x["status"] != "pass"]
        out.append(f"| {role} | {rid} | {code[role]['commit']} | {len(xs)} | {sum(x['status'] == 'pass' for x in xs)} | {'、'.join(rest) or '无'} |")
    old = {runs[k]: v["changed"] for k, v in code.items() if v["changed"]}
    out += ["", "所有运行用的决策代码都与现在一致。" if not old else "下面的运行之后，影响决策的代码又改过。是否影响那次运行的结论，见 `logs/decisions.md`。", ""]
    out += [f"- {rid}：{'、'.join(v)}" for rid, v in old.items()]
    out += ["", "## 旧数据", ""]
    out.append("没有提供旧档案的指纹比较。" if archive is None else
               f"动工前记录了 {archive['before']} 个旧文件的 SHA-256。现在 {len(archive['changed'])} 个改变或缺失，新增 {len(archive['added'])} 个。")
    out += ["", "## 重算", "", "在容器里执行：", "", "```sh", "python -m pytest -q tests/oracleevo --junitxml builds/_oracleevo/junit.xml",
            "python -m oracleevo doctor --against builds/_oracleevo/old_archive_before.json --result builds/_oracleevo/old_archive_check.json",
            *(f"python -m oracleevo verify --run-id {rid}" + {"replay": " --require feedback,replay,negative,recovery", "pilot": " --require live,async,consumption"}.get(role, "") for role, rid in runs.items()),
            argv, "```", ""]
    return "\n".join(out)


def build(junit: list[Path], runs: dict, archive_check: Path | None, out: Path) -> bool:
    tests = read_tests(junit)
    checks = {role: c.read_json(c.RUNS / rid / "verify.json")["checks"] for role, rid in runs.items()}
    archive = c.read_json(archive_check) if archive_check else None
    now, code = c.code_hashes(), {}
    for role, rid in runs.items():
        m = c.read_json(c.RUNS / rid / "manifest.json")
        code[role] = dict(commit=m["git"]["commit"][:7], changed=sorted(k for k in {**now, **m["code"]} if now.get(k) != m["code"].get(k)))
    rows = [judge(k, tests, checks, archive) for k in CASES]
    argv = "python -m oracleevo acceptance " + " ".join(f"--{k} {v}" for k, v in runs.items()) + " " + " ".join(f"--junit {c.rel(p)}" for p in junit) + (f" --archive-check {c.rel(archive_check)}" if archive_check else "")
    text = render(rows, tests, runs, checks, archive, live_outcome(runs["pilot"]), code, argv)
    c.write_json(out.with_suffix(".json"), dict(cases=rows, runs=runs, code=code, tests=tests, archive=archive))
    c.atomic_write_text(out, text)
    return all(r["status"] == "pass" for r in rows)
