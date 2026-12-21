"""Build a Chinese OracleEvo report and its metrics from the files of one run."""
from __future__ import annotations

import html
import json
import math
import random
import shutil
from contextlib import closing
from collections import Counter, defaultdict
from pathlib import Path

from . import common as c
from .memory import MEMORY, State

# Fixed wording for exceptional runs.
NO_PROMOTION = "没有任何晋升。"
NO_REAL_MODEL = "有晋升，但没有一条来自本次真实模型。"
RECORDED = "录制回答参与了本次运行，这些回答不是真实调用。"
BY_ORDER = "各组回答与题目不对应，不能比较组间好坏。"
BUDGET_STOP = "运行因限额停下。"
MODEL_DOWN = "模型不可用。"
NO_CONTROL = "本次运行没有对照组。"
NO_GENERALIZATION = "工程已验证，泛化未评价。"
UNCONSUMED = "运行结束前没有安排到"

DECISIONS = ("equal", "alarm", "unknown", "execution_error", "missing_slot", "ineligible", "budget_skip", "invalid_sql")
EXECUTED = ("equal", "alarm", "unknown", "execution_error")
OUTCOMES = ("F1", "F2", "Hit", "ref_alarm", "ref_unknown", "target_unknown", "null")
UNRESOLVED = {"unresolved", "suspected", "undecidable", "unstable", "reference_suspect", None}
ORIGINS = ("base", "initial", "reuse", "revision", "composition", "llm_new", "llm_existing", "llm_unknown_structure")
SOURCES = ("new", "bank_or_recheck", "archive", "other")
GAP_STATUS = ("new", "open", "assigned", "verified", "regression")
OWNED = ("summary.md", "metrics.json", "evidence_index.md", "curve.svg", "coverage.svg")

ORIGIN_ZH = {
    "base": "基础关系", "initial": "初始池中的非基础关系", "reuse": "直接复用", "revision": "同结构修订",
    "composition": "组合", "llm_new": "模型新结构", "llm_existing": "模型已有结构", "llm_unknown_structure": "未知结构", "unknown": "来源未知",
}
SOURCE_ZH = {"new": "来自新输入", "bank_or_recheck": "来自题库或复查", "archive": "来自场景指定输入", "other": "来自其他批次"}
KIND_ZH = {"new": "新输入", "bank": "题库", "recheck": "复查", "archive": "场景指定"}
ARM_ZH = {"B0": "固定基础池", "B1": "直接复用", "B2": "开局集中生成", "B3": "屏蔽快回路反馈", "B4": "不跨轮检索", "B5": "使用完整流程",
          "B6": "固定题库", "B7": "不用模型", "Copy5": "B1 的前 5 条旧模板"}
ROUTE_ZH = {
    "portfolio": "全局选取", "reuse": "直接复用", "compose": "组合", "revise": "同结构修订", "llm": "模型生成", "shadow_continue": "继续影子执行",
    "base": "基础关系", "initial": "初始池",
}
STATUS_ZH = {
    "empty": "空名额", "rejected": "拒绝", "quarantined": "隔离", "archived": "归档", "shadow": "影子执行",
    "duplicate_active": "与活跃池重复", "duplicate_round": "与本轮重复", "duplicate_archived": "与归档重复",
    "passed": "通过验证", "promoted": "晋升", "active": "在池中", "base": "基础", "retired": "退出",
}
FAIL_ZH = {
    "shared_error": "两侧一起错", "scheduling_miss": "关系在池中但没有排到这次输入", "no_applicable": "没有适用的关系",
    "no_deviation": "没有观察到两侧差异", "insufficient": "证据不足", "none": "没有特定失败模式",
}
REASON_ZH = {
    "blocked_provider": "模型不可用，请求没有发出", "switched_off": "这条路线已关闭", "no_recording": "没有匹配的录制回答",
    "counterexample": "找到反例", "unresolved_reference_alarm": "正确版本上有未裁决的报警",
    "covers no target of either panel": "训练和开发面板都没有覆盖", "already in the pool": "池里已经有这条关系",
    "adds development targets": "覆盖了新的开发目标", "initial pool": "初始池", "promotion": "验证后进入活跃池",
    "no new development target": "没有新增开发目标", "pool updates are switched off": "池更新已关闭",
    "no_archived_relation_works": "旧模板都不能分开这张卡的例子", "no_archived_relation_adds_anything": "旧模板都不带来新增覆盖",
    "no_untried_composition": "组合已经试完", "unparseable": "回答不是合法的 JSON", "cut_off": "回答被长度上限截断", "missing": "回答里没有给满候选",
    "bad_schema": "回答格式不对", "timeout": "模型超时", "unknown": "请求是否送达不明", "suspected_counterexample": "疑似反例（未裁决）",
    "nothing_comparable": "没有一次可比较的执行", "not_enough_shadow_inputs": "影子执行的可比较输入不够", "undeclared_identifier": "模板引用了没有声明的名字",
    "proposed twice in this round": "本轮重复提出", "waiting": "等待导入回答",
}
PRE_ZH = {
    "predicate_present": "查询要有 WHERE 谓词", "deterministic": "不含随机、时间或计数函数",
    "row_projection": "投影不是聚合或窗口", "no_limit": "槽位里没有会丢行的 LIMIT",
    "order_free": "聚合不依赖行顺序", "single_source": "FROM 只有一个来源", "no_outer_join": "没有外连接",
    "no_source_subquery": "FROM 里没有子查询", "no_star": "投影不用星号", "no_predicate_subquery": "谓词里没有子查询",
    "no_collate": "槽位里没有 COLLATE",
}
PURPOSE_ZH = {
    "recognise a repeat": "认出重复提案", "write a prompt": "写提示", "archive": "归档候选", "initial pool": "写入初始池",
    "replay before admission": "准入前重放反例", "admission": "记录反例", "explain a gap": "解释缺口",
    "measure the increment over the pool": "计算相对当前池的新增覆盖", "bank": "题库批次的证据", "new": "新输入批次的证据",
    "choose tasks": "选择任务", "draw questions": "抽取题库", "open or extend": "打开或补充缺口",
    "settle picked gaps": "结算选中的缺口", "compose or revise": "组合或修订", "initial relations": "写入初始原语",
    "use and success counts": "更新使用次数和成功次数", "confirmed false alarm": "确认误报", "close": "关闭缺口",
    "recheck": "复查批次的证据", "archive batch": "场景批次的证据",
    "approved relation": "登记获准的关系", "recognise a known failure": "识别已知失败", "revise a relation": "修订关系",
}
PHASE_ZH = {
    "fast": "快回路执行", "audit": "复核", "confirm": "重复确认", "cold_start": "冷启动",
    "cold_start_reference": "冷启动的参考实现", "panel_train": "训练面板", "panel_dev": "开发面板",
    "panel_train_reference": "训练面板的参考实现", "panel_dev_reference": "开发面板的参考实现",
    "shadow": "影子执行", "model": "模型", "falsify": "证伪", "diagnose": "诊断",
    "diagnose_reference": "诊断的参考实现", "bank": "题库准备", "minimize": "约简见证",
}
MODE_ZH = {"pilot": "试运行", "replay": "回放", "compare": "对照", "current": "当前构建"}
SPLIT_ZH = {"train": "训练", "dev": "开发", "independent": "独立"}
TARGET_ZH = {"real": "真实修复提交", "mutant": "变异构建", "correct build": "正确构建"}
MEMORY_ZH = {"primitives": "原语", "candidates": "候选", "evidence": "证据", "counterexamples": "反例", "gaps": "缺口"}
GAP_ZH = {"new": "新建", "open": "打开", "assigned": "已分配", "verified": "已验证", "regression": "已入回归集"}
SWITCH_ZH = {
    "feedback": "快回路反馈", "history": "跨轮历史", "expand_cases": "题库扩充", "reuse": "复用",
    "llm": "模型使用方式", "pool_updates": "池更新",
}
LLM_ZH = {"iterative": "每轮迭代", "static": "开局一次用完", "none": "关闭"}
SERIES = (
    ("#0b3a82", "#8ec5ff", "none"), ("#9a3412", "#f0b429", "7 4"), ("#065f46", "#5eead4", "2 3"),
    ("#86198f", "#f0abfc", "8 3 2 3"), ("#1e3a8a", "#93c5fd", "12 3 3 3"), ("#3f6212", "#bef264", "4 2"),
    ("#9f1239", "#fda4af", "1 3"), ("#134e4a", "#99f6e4", "10 3 2 3"),
)


def origin(x: dict, novelty: str | None) -> str:
    """Base, reused text, revision of an old one, composition, or a structure that is nowhere on the shelf."""
    if x["route"] == "base":
        return "base"
    if x["route"] == "initial":
        return "initial"
    if novelty == "reuse":
        return "reuse"
    mapped = {"revise": "revision", "compose": "composition", "llm": "llm_new" if novelty == "new" else "llm_unknown_structure"}
    return mapped.get(x["route"], x["route"])


def _collect(arm_dir: Path) -> tuple[dict, list]:
    """Read the state once and refresh only the two derived arm files."""
    with closing(State(arm_dir / "state.sqlite", readonly=True)) as st:
        events = st.events()
        metrics = arm_metrics(arm_dir, st, events)
    c.write_jsonl(arm_dir / "trace.jsonl", events)
    c.write_json(arm_dir / "metrics.json", metrics)
    return metrics, events


def arm_outputs(arm_dir) -> None:
    """Publish one arm's ordered trace and metrics at controller shutdown."""
    _collect(Path(arm_dir))


def build(root) -> Path:
    """Rebuild the report from local inputs and publish a self-contained copy."""
    root = Path(root)
    manifest = _load(root / "manifest.json") or {}
    run_id = manifest.get("run_id") or root.name
    if Path(run_id).name != run_id or run_id in (".", "..") or Path(run_id).drive:
        raise ValueError("Expected a single run directory name")
    arms, events, issues = {}, [], []
    for path in sorted((root / "arms").glob("*/state.sqlite")):
        name = path.parent.name
        if any(word in name.lower() for word in ("heldout", "holdout")):
            continue
        arm, trace = _collect(path.parent)
        arms[name] = arm
        issues.extend(f"{name} 组，{item}" for item in arm["issues"])
        events.extend(dict(row, arm=name) for row in trace)
    if not arms:
        issues.append("运行目录里没有带 state.sqlite 的组")
    events.sort(key=lambda row: (row["at"], row["arm"], row["seq"]))
    c.write_jsonl(root / "trace.jsonl", events)
    evaluation = _evaluation(root, issues)
    ceiling = _load(root / "eval" / "ceiling_dev.json")
    again = _load(root / "recheck.json")
    first = {}
    evidence = [row for arm in arms.values() for row in arm["evidence"]]
    for row in sorted(evidence, key=lambda x: (x["at"] is None, x["at"], x["arm"], x["bug_id"])):
        first.setdefault(row["bug_id"], row)
    metrics = {
        "run_id": run_id, "settings": _settings(root, manifest, list(arms)), "flags": _flags(arms, manifest, evaluation, root),
        "totals": _totals(arms), "arms": arms, "eval": evaluation, "ceiling": _slim_ceiling(ceiling),
        "recheck": {"rows": len(again["rows"]), "reproduced": sum(r["reproduced"] for r in again["rows"])} if again else None, "evidence": list(first.values()), "issues": issues,
    }
    c.write_json(root / "metrics.json", metrics)
    _publish(root, run_id, {"summary.md": render_summary(metrics), "evidence_index.md": render_evidence(metrics),
                            "curve.svg": render_curve(metrics), "coverage.svg": render_coverage(metrics)})
    return c.REPORTS / run_id / "summary.md"


def arm_metrics(arm_dir: Path, st: State, events: list) -> dict:
    """Metrics for one arm. Every later sentence in the report is formatted from this object."""
    arm_dir = Path(arm_dir)
    issues: list[str] = []
    registry = _registry(arm_dir)
    batches = _bodies(st, "batches")
    reviews = _bodies(st, "reviews")
    candidates = {row.get("revision"): row for _, row in _bodies(st, "candidates") if row.get("revision")}
    proposals = _history(st, events, "proposal")
    requests = {row.get("request_id"): row for _, row in _bodies(st, "requests") if row.get("request_id")}
    cases = {row.get("case_id"): row for _, row in _bodies(st, "cases") if row.get("case_id")}
    validations = _history(st, events, "validation")
    novelty = {row["revision"]: row.get("novelty") for row in st.rows("validations") if row.get("revision")}
    names = _relation_names(arm_dir, candidates)
    batch_of = {row.get("batch_id"): row for _, row in batches if row.get("batch_id")}
    evidence_by_review = {}
    for row in st.rows("evidence"):
        if row.get("review_id"):
            evidence_by_review[row["review_id"]] = row
    hits = _strict_hits(reviews, events, evidence_by_review, batch_of, registry, candidates, novelty, names, issues)
    cold = _cold(events, registry, issues)
    releases = _releases(events, hits, candidates, novelty, names, proposals, validations, requests, issues)
    rounds = _rounds(arm_dir, events, batches, proposals, validations, hits, releases, issues, st.rows("rounds"))
    coverage = _coverage(cold, hits, cases, events, registry, rounds, issues)
    cost = _cost(st, hits, reviews, rounds)
    curve = _curve(events, cold, hits, releases)
    pool = _pool(arm_dir, st.meta("active_version"), candidates, novelty, registry, issues)
    memory = _memory(st)
    gaps = _gaps(st, arm_dir)
    funnel = _funnel(st, {r for row in releases if row["promotion"] for r in row["added"]})
    evidence = _evidence_rows(arm_dir.name, hits, st.identity.get("run_id") or arm_dir.parent.parent.name)
    missing = sum(not row["witness_id"] for row in evidence)
    if missing:
        issues.append(f"有 {missing} 个错误的首次严格成功没有保存复现包。复核记录里有完整的建库语句和查询，可以用 recheck 命令重跑。")
    started = next((event["payload"] for event in events if event["type"] == "started"), {})
    promotions = [row for row in releases if row["promotion"]]
    real = [rev for row in promotions for rev in row["real_model"]]
    return {
        "arm": arm_dir.name, "settings": started, "rounds": rounds, "releases": releases, "coverage": coverage, "cost": cost, "curve": curve,
        "pool": pool, "memory": memory, "gaps": gaps, "funnel": funnel, "evidence": evidence,
        "totals": {"strict_bugs": coverage["strict_bugs"], "promotions": sum(len(row["added"]) for row in promotions),
                   "real_model_promotions": len(real), "wall_seconds": cost["wall_seconds"]},
        "flags": _arm_flags(events, requests, releases, real), "issues": issues,
    }


def _strict_hits(reviews, events, evidence_by_review, batch_of, registry, candidates, novelty, names, issues) -> list[dict]:
    """Confirmed hits that the reference did not contradict, in the order the controller judged them."""
    when = {e["key"]: e for e in events if e["type"] == "review"}
    veto = {(r.get("oracle_revision"), r.get("target_handle")) for _, r in reviews if r.get("outcome") == "ref_alarm"}
    found = []
    for rnd, row in reviews:
        pair = (row.get("oracle_revision"), row.get("target_handle"))
        if row.get("outcome") != "Hit" or row.get("confirmed") is not True or row.get("neutral") is not False or pair in veto:
            continue
        event = when.get(row.get("review_id"))
        hit = _hit(dict(row, _round=row.get("round", rnd)), event, evidence_by_review, batch_of, registry, candidates, novelty, names, issues)
        if hit:
            found.append(hit)
    return sorted(found, key=lambda hit: (hit["at"] is None, hit["at"], hit["seq"]))


def _hit(row, event, evidence_by_review, batch_of, registry, candidates, novelty, names, issues):
    """One strict review, or None when the error id cannot be recovered."""
    extra = evidence_by_review.get(row.get("review_id")) or {}
    handle = row.get("target_handle")
    info = registry.get(handle) or {}
    bug = extra.get("bug_id") or info.get("bug_id") or row.get("bug_id")
    if not bug:
        issues.append(f"复核 {row.get('review_id')} 没有错误编号")
        return None
    kind = (batch_of.get(row.get("batch_id")) or {}).get("kind") or extra.get("batch_kind")
    revision = row.get("oracle_revision")
    cand = candidates.get(revision) or {}
    if cand.get("route"):
        mark = novelty.get(revision, "base" if cand["route"] in ("base", "initial") else None)
        if revision not in novelty and cand.get("route") not in ("base", "initial"):
            issues.append(f"{revision} 没有验证记录，新颖性未知")
        came = origin(cand, mark)
    else:
        mark, came = None, "unknown"
        issues.append(f"复核 {row.get('review_id')} 的关系 {revision} 不在候选表里")
    return {
        "bug_id": bug, "family": info.get("family") or extra.get("family"), "kind": info.get("kind"), "split": info.get("split"),
        "target_id": info.get("target_id"), "batch_id": row.get("batch_id"), "batch_kind": kind, "source": _source(kind),
        "review_id": row.get("review_id"), "revision": revision, "name": names.get(revision) or cand.get("name") or "未命名",
        "route": cand.get("route"), "novelty": mark, "origin": came, "witness_id": row.get("witness_id"),
        "round": row.get("_round"), "at": None if event is None else event.get("at"), "seq": None if event is None else event.get("seq"),
        "handle": handle,
    }


def _rounds(arm_dir, events, batches, proposals, validations, hits, releases, issues, completed) -> list[dict]:
    """One row per round, with execution counts taken only from the batches table."""
    by_round = defaultdict(list)
    for rnd, row in batches:
        by_round[row.get("round", rnd)].append(row)
    done = {row["round"]: row for row in completed}
    done.update({event["round"]: event["payload"] for event in events if event["type"] == "round_done"})
    numbers = set(by_round) | set(done) | {row["round"] for row in proposals + validations + hits + releases}
    validation_status = {(row["round"], row.get("proposal_id")): row.get("status") for row in validations}
    batch_round = {row.get("batch_id"): row.get("round", rnd) for rnd, row in batches}
    for event in events:
        if event["type"] in ("round_planned", "round_frozen", "gap_open", "gap_picked", "case_regressed") and event.get("round") is not None:
            numbers.add(event["round"])
    if (arm_dir / "rounds").is_dir():
        for path in (arm_dir / "rounds").glob("r*_result.json"):
            try:
                numbers.add(int(path.name[1:].split("_", 1)[0]))
            except ValueError:
                issues.append(f"无法从文件名读取轮次 {path.name}")
    out = []
    for number in sorted(n for n in numbers if n is not None):
        rows = by_round.get(number, [])
        decisions = Counter()
        outcomes = Counter()
        inputs = Counter()
        for row in rows:
            for key, value in (row.get("decisions") or {}).items():
                decisions[key] += int(value)
            for key, value in (row.get("outcomes") or {}).items():
                outcomes["null" if key == "None" else key] += int(value)
            inputs[row.get("kind") or "other"] += int(row.get("inputs") or 0)
        unknown = sorted(set(decisions) - set(DECISIONS))
        if unknown:
            issues.append(f"第 {number} 轮有未列出的执行结论 {', '.join(unknown)}")
        total = sum(decisions.values())
        mine = [row for row in proposals if row.get("round") == number]
        cards = _cards(arm_dir, number, events)
        empty = Counter(row.get("reason") or "未写原因" for row in mine if row.get("status") == "empty")
        end = done.get(number, {})
        version = end.get("version")
        statuses = [validation_status.get((number, p.get("proposal_id"))) or p.get("status") or "unknown" for p in mine]
        used = sum(batch_round.get(r["first_consumption_batch"]) == number for r in releases)
        effective = sum((r["first_effective"] or {}).get("round") == number for r in releases)
        out.append({
            "round": number, "final": bool(end.get("final")), "first_consumptions": used, "first_effective": effective,
            "inputs_by_kind": {key: inputs.get(key, 0) for key in ("new", "bank", "recheck", "archive")} | {k: v for k, v in inputs.items() if k not in KIND_ZH},
            "rows": total,
            "applicable": total - decisions["missing_slot"] - decisions["ineligible"],
            "executed": sum(decisions[key] for key in EXECUTED),
            "comparable": decisions["equal"] + decisions["alarm"],
            "raw_alarms": decisions["alarm"],
            "reviewed": sum(outcomes.values()),
            "outcomes": {key: outcomes.get(key, 0) for key in OUTCOMES} | {k: v for k, v in outcomes.items() if k not in OUTCOMES},
            "decisions": dict(decisions),
            "strict_bugs": len({row["bug_id"] for row in hits if row.get("round") == number}),
            "gaps_opened": _gap_moves(events, number, "new"),
            "gaps_reopened": _gap_moves(events, number, "regression"),
            "cards": cards,
            "card_count": len(cards), "empty_count": sum(empty.values()),
            "proposal_slots": sum(p.get("route") != "shadow_continue" for p in mine),
            "empty_slots": [{"reason": key, "count": empty[key]} for key in sorted(empty)],
            "routes": dict(Counter(row.get("route") or "unknown" for row in mine)),
            "statuses": dict(Counter(statuses)),
            "falsification_passed": sum(1 for row in validations if row.get("round") == number and _falsified(row)),
            "promotions": sum(len(row["added"]) for row in releases if row["promotion"] and row.get("round") == number),
            "isolations": _isolations(validations, releases, number),
            "pool_version": version,
            "pool_size": _pool_size(arm_dir, version, issues, number),
        })
    return out


def _releases(events, hits, candidates, novelty, names, proposals, validations, requests, issues) -> list[dict]:
    """Every pool version, with first execution kept apart from the first strict success."""
    consumed = {event["key"]: event for event in events if event["type"] == "release_consumed"}
    out = []
    for event in events:
        if event["type"] != "release":
            continue
        payload = event["payload"]
        added = list(payload.get("added") or [])
        reason = payload.get("reason") or ""
        later = consumed.get(event["key"])
        delay = None
        if later is not None and event.get("at") is not None and later.get("at") is not None:
            delay = round(later["at"] - event["at"], 6)
            if delay < 0:
                issues.append(f"版本 v{payload.get('version')} 的消费时间早于发布时间")
        sources = []
        for revision in added:
            cand = candidates.get(revision) or {}
            mark = novelty.get(revision, "base" if cand.get("route") in ("base", "initial") else None)
            sources.append({"revision": revision, "name": names.get(revision) or cand.get("name"),
                            "route": cand.get("route"), "novelty": mark,
                            "origin": origin(cand, mark) if cand.get("route") else None})
        real = [revision for revision in added if _live_revision(revision, validations, proposals, requests)]
        out.append({
            "version": payload.get("version"),
            "promotion": bool((payload.get("version") or 0) > 0 and added and not str(reason).startswith("counterexample")),
            "added": added, "removed": list(payload.get("removed") or []), "reason": reason, "round": event.get("round"),
            "at": event.get("at"), "sources": sources, "seconds_to_first_consumption": delay,
            "first_consumption_batch": None if later is None else (later["payload"].get("batch_id")),
            "unconsumed_reason": None if later else payload.get("unconsumed_reason") or (UNCONSUMED if added else "没有新增关系"),
            "first_effective": _effective(added, event.get("at"), hits), "real_model": real,
        })
    return out


def _effective(added, released_at, hits) -> dict | None:
    """The earliest strict review of a revision this version introduced."""
    chosen = None
    for hit in hits:
        if hit.get("revision") not in added or hit.get("at") is None:
            continue
        if released_at is not None and hit["at"] + 1e-9 < released_at:
            continue
        if chosen is None or (hit["at"], hit.get("seq") or 0) < (chosen["at"], chosen.get("seq") or 0):
            chosen = hit
    if chosen is None:
        return None
    return {"round": chosen.get("round"), "batch_id": chosen.get("batch_id"), "review_id": chosen.get("review_id"), "bug_id": chosen.get("bug_id"),
            "seconds_after_release": None if released_at is None else round(chosen["at"] - released_at, 6), "at": chosen.get("at")}


def _live_revision(revision, validations, proposals, requests) -> bool:
    """True when a promoted validation of this revision cites a live answer that is not a recording."""
    by_id = {row.get("proposal_id"): row for row in proposals if row.get("proposal_id") and row.get("route") == "llm"}
    for row in validations:
        if row.get("revision") != revision or row.get("status") != "promoted":
            continue
        proposal = by_id.get(row.get("proposal_id")) or {}
        if proposal.get("revision") == revision and _live_request(requests.get(proposal.get("request_id")) or {}):
            return True
    return False


def _live_request(row: dict) -> bool:
    """A received live answer whose model is not marked recorded."""
    return bool(row.get("provider") == "live" and row.get("status") == "received"
                and not row.get("recording") and row.get("model") != "recorded")


def _coverage(cold, hits, cases, events, registry, rounds, issues) -> dict:
    """Cold-start coverage, then bugs whose first strict review happened during the run."""
    first = {hit["bug_id"]: hit for hit in reversed(hits)}
    cold_ids = set(cold["train_bug_ids"] or []) | set(cold["dev_bug_ids"] or [])
    added = {bug: hit for bug, hit in first.items() if bug not in cold_ids}
    by_origin = {key: 0 for key in ORIGINS}
    by_source = {key: {source: 0 for source in SOURCES} for key in ORIGINS}
    for hit in added.values():
        # Split the evaluator's reuse bucket without double-counting a model proposal.
        key = "llm_existing" if hit["route"] == "llm" and hit["origin"] == "reuse" else hit["origin"]
        by_origin[key] = by_origin.get(key, 0) + 1
        if key not in by_source:
            by_source[key] = {source: 0 for source in SOURCES}
        by_source[key][hit["source"]] += 1
    regressed = defaultdict(set)
    for event in events:
        if event["type"] != "case_regressed":
            continue
        payload = event["payload"]
        bug = payload.get("bug_id") or (cases.get(payload.get("case_id")) or {}).get("bug_id")
        if bug:
            regressed[event.get("round")].add(bug)
        else:
            issues.append(f"回退事件 {event['key']} 没有错误编号")
    populations = _populations(registry)
    decisions = Counter()
    ever = set()
    for row in rounds:
        decisions.update(row["decisions"])
        current = regressed[row["round"]]
        ever.update(current)
        row["regressed_bugs"] = len(current)
        row["cumulative_regressed_bugs"] = len(ever)
    train_hits = sum(hit["split"] == "train" for hit in first.values())
    return {
        "cold_train_bugs": cold["train_bugs"], "cold_dev_bugs": cold["dev_bugs"], "cold_train_handles": cold["train_handles"],
        "cold_dev_handles": cold["dev_handles"], "no_visible_bugs": cold["no_visible_bugs"], "unstable_records": cold["unstable_records"],
        "train_bugs": populations["train"], "dev_bugs": populations["dev"], "eligible_bugs": populations["eligible"],
        "train_strict": train_hits, "strict_rate": _ratio(train_hits, populations["train"]),
        "incomparable": decisions["unknown"] + decisions["execution_error"], "missing_slot": decisions["missing_slot"],
        "ineligible": decisions["ineligible"], "budget_skip": decisions["budget_skip"], "invalid_sql": decisions["invalid_sql"],
        "by_kind": populations["by_kind"], "strict_bugs": len(first), "solved_during_run": len(added),
        "by_origin": by_origin, "by_origin_and_source": by_source, "cold_overlap": len(first) - len(added),
        "regressed_bugs": len(ever | regressed[None]),
        "caught": _caught(first, registry),
    }


def _cost(st, hits, reviews, rounds) -> dict:
    """Ledger totals and the three alarm rates. A zero denominator is null."""
    phases = {}
    ledger = st.costs()
    for phase, metrics in ledger.items():
        phases[phase] = {"sql": metrics.get("sql", 0), "cache_hits": metrics.get("cache_hits", 0), "seconds": metrics.get("seconds", 0)}
    sql = sum(row.get("sql", 0) for row in phases.values())
    cache = sum(row.get("cache_hits", 0) for row in phases.values())
    fast = (phases.get("fast") or {}).get("seconds") or 0
    elapsed = st.meta("elapsed")
    comparable = sum(row["comparable"] for row in rounds)
    alarm_rows, false_rows, unresolved_rows, adjudicated = _alarm_counts(reviews)
    wall = None if elapsed is None else round(float(elapsed), 6)
    unique = len({row["bug_id"] for row in hits})
    totals = {metric: 0 for metric in ("requests", "live_requests", "input_tokens", "output_tokens", "cost_usd_upper")}
    for metrics in ledger.values():
        for metric in totals:
            totals[metric] = round(totals[metric] + float(metrics.get(metric, 0)), 6)
    return {
        "phases": phases, "sql": sql, "cache_hits": cache, "comparable": comparable, "wall_seconds": wall, "fast_seconds": fast,
        "comparable_per_second_fast": _ratio(comparable, fast), "comparable_per_second_wall": _ratio(comparable, wall),
        "strict_bugs_per_hour": _ratio(unique, None if wall is None else wall / 3600),
        "requests": totals["requests"], "live_requests": totals["live_requests"], "input_tokens": totals["input_tokens"],
        "output_tokens": totals["output_tokens"], "cost_usd_upper": totals["cost_usd_upper"],
        "cache_save_ratio": _ratio(cache, sql + cache), "confirmed_false_alarms": false_rows, "adjudicated_alarms": adjudicated,
        "unresolved_alarms": unresolved_rows, "alarm_reviews": alarm_rows,
        "false_alarm_share": _ratio(false_rows, adjudicated), "false_alarms_per_10k": _ratio(false_rows * 10000, comparable),
        "unresolved_alarm_share": _ratio(unresolved_rows, alarm_rows),
    }


def _alarm_counts(reviews) -> tuple[int, int, int, int]:
    """Alarm reviews, confirmed false alarms, unresolved alarms, and adjudicated alarms."""
    alarm_rows = false_rows = unresolved_rows = 0
    for _, row in reviews:
        if row.get("fast_decision") != "alarm":
            continue
        alarm_rows += 1
        if row.get("resolution") == "false_alarm":
            false_rows += 1
        if row.get("resolution") in UNRESOLVED:
            unresolved_rows += 1
    return alarm_rows, false_rows, unresolved_rows, alarm_rows - unresolved_rows


def _curve(events, cold, hits, releases) -> dict:
    """Cumulative solved bugs against seconds after the started event, plus version changes."""
    started = next((event.get("at") for event in events if event["type"] == "started"), None)
    if started is None:
        return {"points": [], "versions": [], "cold_included": 0}

    def rel(at):
        """Express an event time relative to the start of the arm."""
        return None if at is None else round(at - started, 6)
    times = {}
    for bug in set(cold["train_bug_ids"] or []):
        times[bug] = rel(cold["at"]) or 0
    for hit in hits:
        stamp = rel(hit.get("at"))
        if stamp is None:
            continue
        if hit["bug_id"] not in times or stamp < times[hit["bug_id"]]:
            times[hit["bug_id"]] = stamp
    points, running = [{"t": 0, "solved": 0}], 0
    for stamp, count in sorted(Counter(times.values()).items()):
        running += count
        points.append({"t": stamp, "solved": running})
    end = rel(max(event["at"] for event in events))
    if end is not None and end > points[-1]["t"]:
        points.append({"t": end, "solved": running})
    versions = [{"t": rel(row.get("at")), "version": row.get("version")} for row in releases if rel(row.get("at")) is not None]
    return {"points": points, "versions": versions, "cold_included": len(set(cold["train_bug_ids"] or []))}


def _panel_increments(arm_dir, members, registry):
    """Recover missing training increments from strict panel verdicts in snapshot order."""
    if all("train_cover" in (m.get("stats") or {}) for m in members):
        return {}
    panel = _load(arm_dir / "private" / "panel_train.json")
    if not panel or panel.get("split") != "train" or not panel.get("id"):
        return {}
    seen, increments = set(), {}
    for member in members:
        revision = member["revision"]
        result = _load(arm_dir / "panels" / panel["id"] / f"{revision}.json")
        if not result or result.get("split") != "train" or result.get("panel") != panel["id"] or result.get("revision") != revision:
            break
        covered = {registry[h]["bug_id"] for h, v in result["verdicts"].items() if v["covers"]}
        increments[revision] = len(covered - seen)
        seen.update(covered)
    return increments


def _pool(arm_dir, version, candidates, novelty, registry, issues) -> dict:
    """The active pool, one row per member, and the struct_id duplicate rate."""
    if version is None:
        issues.append("meta.active_version 缺失，最终池没有读取")
        return {"version": None, "members": [], "duplicate_rate": None, "members_n": 0, "distinct_struct": 0}
    path = arm_dir / "pools" / f"pool_v{version}.json"
    body = _load(path)
    if body is None:
        issues.append(f"缺少池快照 pool_v{version}.json")
        return {"version": version, "members": [], "duplicate_rate": None, "members_n": 0, "distinct_struct": 0}
    members = []
    keys = []
    increments = _panel_increments(arm_dir, body["members"], registry)
    for member in body["members"]:
        spec = member.get("spec") or {}
        revision = member.get("revision")
        cand = candidates.get(revision) or {}
        route = cand.get("route") or ("base" if member.get("base") else None)
        mark = novelty.get(revision, "base" if route in ("base", "initial") else None)
        struct = spec.get("struct_id")
        keys.append(struct)
        stats = member.get("stats") or {}
        members.append({
            "revision": revision, "name": spec.get("name") or cand.get("name"), "origin": origin({"route": route}, mark) if route else None,
            "route": route, "novelty": mark, "pre": list(spec.get("pre") or []),
            "train_cover": stats.get("train_cover", increments.get(revision)),
            "validation_id": member.get("validation_id"), "struct_id": struct, "base": bool(member.get("base")),
        })
    if any(m["train_cover"] is None for m in members):
        issues.append("最终快照和训练面板不足以计算全部成员的训练新增覆盖，缺项显示 NA。")
    distinct = len(set(keys)) if all(keys) else None
    return {"version": version, "members": members, "members_n": len(members), "distinct_struct": distinct,
            "duplicate_rate": None if distinct is None else _ratio(len(keys) - distinct, len(keys))}


def _memory(st: State) -> dict:
    """Row counts of the five memory tables, and access counts by table."""
    tables = {name: st.count(name) for name in MEMORY}
    access = {name: {"read": 0, "write": 0, "purposes": {}} for name in MEMORY}
    rows = st.accesses()
    for row in rows:
        slot = access.setdefault(row["tbl"], {"read": 0, "write": 0, "purposes": {}})
        if row["op"] in ("read", "write"):
            slot[row["op"]] += 1
        purpose = row.get("purpose") or ""
        slot["purposes"][purpose] = slot["purposes"].get(purpose, 0) + 1
    return {"tables": tables, "access": access}


def _gaps(st, arm_dir) -> dict:
    """Gap status counts, skip reasons, and whether fast feedback changed the choice."""
    status = Counter()
    for row in st.con.execute("SELECT status, body FROM gaps"):
        status[row["status"] or json.loads(row["body"]).get("status") or "unknown"] += 1
    skipped = Counter()
    compared = []
    folder = arm_dir / "rounds"
    if folder.is_dir():
        for path in sorted(folder.glob("r*_result.json")):
            body = _load(path) or {}
            selection = body.get("selection")
            blind = body.get("selection_without_fast_feedback")
            if not isinstance(selection, dict):
                continue
            for row in selection.get("skipped") or []:
                if isinstance(row, dict):
                    skipped[row.get("reason") or "未写原因"] += 1
            if not isinstance(blind, dict):
                continue
            same = set(selection.get("chosen") or []) == set(blind.get("chosen") or [])
            compared.append({"round": body.get("round", int(path.stem[1:].split("_")[0])), "same": same, "chosen": len(selection.get("chosen") or []),
                             "without_fast_feedback": len(blind.get("chosen") or [])})
    differs = None if not compared else any(not row["same"] for row in compared)
    return {"status": {key: status.get(key, 0) for key in GAP_STATUS} | {k: v for k, v in status.items() if k not in GAP_STATUS},
            "skipped_reasons": dict(skipped), "selection": compared, "fast_feedback_changes_selection": differs}


def _evaluation(root: Path, issues: list) -> dict | None:
    """Slim scoring files. Names containing heldout or holdout are not opened."""
    folder = root / "eval"
    if not folder.is_dir():
        return None
    out = {}
    for path in sorted(folder.glob("*.json")):
        lowered = path.name.lower()
        if "heldout" in lowered or "holdout" in lowered or lowered.startswith(("ceiling", "unlimited")):
            continue
        body = _load(path)
        if not isinstance(body, dict) or "arms" not in body:
            issues.append(f"{path.name} 不是评分文件")
            continue
        out[path.stem] = _slim_eval(body) | {"unlimited": _load(folder / f"unlimited_{path.stem}.json")}
    return out or None


def _slim_ceiling(body: dict | None) -> dict | None:
    """Counts of the promotion-rule diagnosis."""
    if not body:
        return None
    keys = ("relations", "clean")
    groups = {k: {**{n: g[n] for n in keys}, **{n: len(g[n]) for n in ("raw_hit_bugs", "bugs", "bugs_by_clean")}} for k, g in body["groups"].items()}
    union = lambda n: len({b for g in body["groups"].values() for b in g[n]})  # noqa: E731
    return {"targets": body["targets"], "inputs": body["inputs"], "groups": groups, "all": {n: union(n) for n in ("raw_hit_bugs", "bugs", "bugs_by_clean")}}


def _ceiling_text(body: dict | None) -> list[str]:
    """What the promotion rule could have let through at best."""
    if not body:
        return []
    names = {"base": "基础关系", "archive": "旧模板库", "proposals": "本次提案"}
    rows = [[names.get(k, k), g["relations"], g["clean"], g["raw_hit_bugs"], g["bugs"], g["bugs_by_clean"]] for k, g in body["groups"].items()]
    rows.append(["合计", "", "", body["all"]["raw_hit_bugs"], body["all"]["bugs"], body["all"]["bugs_by_clean"]])
    return ["", f"晋升要求抓到新的开发错误。下表量这个门槛够不够得着：每条关系都在全部 {num(body['inputs'])} 个开发输入上跑一遍，不限预算，开发错误共 {num(body['targets'])} 个。"
            "严格覆盖要求关系在该错误的输入上没有参考报警；全程无报警要求它在全部开发输入上都没有，这才可能晋升。", "",
            _table(["关系来源", "关系数", "全程无报警的关系", "原始命中的错误", "严格覆盖的错误", "由全程无报警的关系覆盖"], rows), "",
            "旧模板是照另外 10 张任务卡写的，那些错误不在训练集和开发集里。这是给人看的诊断，没有写回训练。"]


def merge_repeats(body: dict, draws: int = 2000) -> dict | None:
    """Arms named X-s1, X-s2 are repeats of X. A target counts with the share of repeats that cover it. B5 is compared with every
    other arm on these shares; whole families are drawn again for the interval, as for single pairs. `Copy5` is the first five
    reused templates of B1 alone. None when the run has no repeats."""
    groups = defaultdict(list)
    for name, arm in (body.get("arms") or {}).items():
        groups[name.split("-s")[0]].append(arm)
    if not groups or max(map(len, groups.values())) < 2:
        return None
    kinds, names = body["kinds"], {}
    scores = {g: [x["final"] for x in arms] for g, arms in groups.items()}
    if "B1" in groups and all(x.get("copied_only") for x in groups["B1"]):
        scores["Copy5"] = [x["copied_only"] for x in groups["B1"]]
    share = {g: {h: sum(h in x["covered"] for x in v) / len(v) for h in kinds} for g, v in scores.items()}
    for g, v in scores.items():
        names[g] = {"repeats": len(v), "strict": [x["strict"] for x in v], "mean": round(sum(x["strict"] for x in v) / len(v), 4),
                    "rate": _ratio(sum(x["strict"] for x in v) / len(v), body["targets"]),
                    "members": None if g == "Copy5" else [x["members"] for x in groups[g]],
                    "covered": sorted(kinds[h]["target_id"] for h in kinds if share[g][h])}
    pairs = []
    for other in sorted(g for g in share if g != "B5" and "B5" in share):
        diff = {h: share["B5"][h] - share[other][h] for h in kinds}
        by_family = defaultdict(list)
        for h, info in kinds.items():
            by_family[info["family"]].append(diff[h])
        families, rng, means = sorted(by_family), random.Random(body["settings"]["seed"]), []
        for _ in range(draws):
            pick = [by_family[rng.choice(families)] for _ in families]
            means.append(sum(map(sum, pick)) / sum(map(len, pick)))
        means.sort()
        pairs.append({"other": other, "net": round(sum(diff.values()), 4), "gained": sorted(kinds[h]["target_id"] for h in kinds if diff[h] > 0),
                      "lost": sorted(kinds[h]["target_id"] for h in kinds if diff[h] < 0),
                      "interval": [round(means[int(draws * 0.025)], 4), round(means[int(draws * 0.975) - 1], 4)]})
    return {"arms": names, "pairs": pairs, "draws": draws}


def _merged_text(body: dict) -> list[str]:
    """The table of merged repeats and one plain sentence for the registered main comparison."""
    both = body.get("merged")
    if not both:
        return []
    where = _label(SPLIT_ZH, body["split"])
    rows = [[g, ARM_ZH.get(g, ""), "、".join(num(x) for x in v["strict"]), v["mean"], v["rate"], "、".join(num(x) for x in v["members"] or []) or "5"] for g, v in sorted(both["arms"].items())]
    pairs = [[x["other"], ARM_ZH.get(x["other"], ""), x["net"], len(x["gained"]), len(x["lost"]), x["interval"][0], x["interval"][1]] for x in both["pairs"]]
    lines = [f"{where}数据，合并重复后的成绩。覆盖率的分母是 {num(body['targets'])} 个错误，每个错误取各次重复的平均。", "",
             _table(["组", "做法", "各次严格覆盖", "平均", "覆盖率", "关系池大小"], rows), ""]
    if pairs:
        lines += [f"B5 与各组的差，按目标成对，按家族重采样 {num(both['draws'])} 次得 95% 区间。区间表示覆盖率之差。", "",
                  _table(["对照", "做法", "B5 多覆盖（个）", "B5 更好的错误", "B5 更差的错误", "区间低", "区间高"], pairs), ""]
        lines += [_verdict(where, x) for x in both["pairs"] if x["other"] == "B1"] + [""]
    return lines


def _headline(body: dict) -> str:
    """Scores of the merged arms in one sentence, then the registered verdict and the arms whose pool equals that of B5."""
    both, where = body["merged"], _label(SPLIT_ZH, body["split"])
    out = [f"{where}评分，{num(body['targets'])} 个错误，各次重复平均：" + "，".join(f"{g}（{ARM_ZH.get(g, '未命名')}）{num(v['mean'])} 个" for g, v in sorted(both["arms"].items())) + "。"]
    out += [_verdict(where, x) for x in both["pairs"] if x["other"] == "B1"]
    free = (body.get("unlimited") or {}).get("arms") or {}
    pools = {g: [set(v["members"]) for a, v in sorted(free.items()) if a.split("-s")[0] == g] for g in both["arms"]}
    same = [g for g, v in sorted(pools.items()) if g != "B5" and v and v == pools.get("B5")]
    if same:
        out.append(f"{'、'.join(same)} 的最终关系池与 B5 完全相同，所以成绩也相同。")
    return "".join(out)


def _unlimited_text(body: dict) -> list[str]:
    """Covered errors of each pool with and without the limit, and what single relations add to the base relations."""
    free = body.get("unlimited")
    if not free:
        return []
    rows = [[a, len(v["members"]), v["scored"], v["unlimited"], v["unlimited"] - v["scored"]] for a, v in sorted(free["arms"].items())]
    adds = [[v["name"], v["covers"], len(v["beyond_base"]), "、".join(v["beyond_base"]) or "无"] for v in sorted(free["relations"].values(), key=lambda v: (-len(v["beyond_base"]), v["name"])) if not v["base"]]
    return ["评分之后的诊断，没有预先登记：同样的输入，取消每个输入的关系条数上限，各池能覆盖多少。两列之差是有用的关系没被安排到的损失。", "",
            _table(["组", "关系池大小", "评分时", "不限条数", "因上限少抓"], rows), "",
            _table(["关系", "单独覆盖", "比基础关系多覆盖", "多覆盖的错误"], adds), ""]


def _verdict(where: str, x: dict) -> str:
    """The rule was registered before the run: only an interval above zero counts as a gain."""
    low, high = x["interval"]
    found = "有提升" if low > 0 else "更差" if high < 0 else "没有证据说明两者有差别"
    return f"主要比较（运行前登记）：完整系统 B5 对照抄旧模板 B1，在{where}数据上平均多覆盖 {num(x['net'])} 个，区间 {num(low)} 到 {num(high)}，结论是{found}。"


def _slim_eval(body: dict) -> dict:
    """Keep the scores the report prints and drop the per-cell execution detail."""
    arms = {}
    for name, arm in (body.get("arms") or {}).items():
        final = arm.get("final") or {}
        without = arm.get("without_new_structures")
        seconds = arm.get("train_seconds")
        strict = final.get("strict")
        counts = final.get("counts") or {}
        registry = body.get("kinds") or {}
        bugs = {h: info["bug_id"] for h, info in registry.items()}
        covered = {bugs[h] for h in final.get("covered", {}) if h in bugs}
        exclusive = None
        copier = "-s".join(["B1", *name.split("-s")[1:]])  # the copying arm of the same repeat
        if without and "covered" in without and copier in body["arms"] and bugs:
            baseline = body["arms"][copier]["final"].get("covered", {})
            kept = set(without["covered"]) | set(baseline)
            exclusive = sorted(covered - {bugs[h] for h in kept if h in bugs})
        caught = {bugs[h]: {"handle": h} for h in final.get("covered", {}) if h in bugs}
        arms[name] = {
            "strict_rate": _ratio(strict, body.get("targets")), "exclusive": exclusive, "caught": _caught(caught, registry),
            "copied_only": (arm.get("copied_only") or {}).get("strict"),
            "budget_skip": counts.get("budget_skip", 0) if counts else None,
            "inapplicable": counts.get("missing_slot", 0) + counts.get("ineligible", 0) if counts else None,
            "unknown": counts.get("outcome ref_unknown", 0) + counts.get("outcome target_unknown", 0) if counts else None,
            "strict": strict, "covered": len(final.get("covered") or {}), "members": arm.get("members"), "kinds": arm.get("kinds") or {},
            "by_round": [{"round": row.get("round"), "version": row.get("version"), "strict": row.get("strict")} for row in arm.get("by_round") or []],
            "without_new_structures": None if without is None else without.get("strict"),
            "train_seconds": seconds, "per_hour": _ratio(strict, None if not seconds else seconds / 3600),
        }
    pairs = []
    for pair in body.get("pairs") or []:
        only_a, only_b = list(pair.get("only_a") or []), list(pair.get("only_b") or [])
        drop = pair.get("net_without_family") or {}
        pairs.append({"a": pair.get("a"), "b": pair.get("b"), "net": pair.get("net"), "only_a": only_a, "only_b": only_b,
                      "gained_by_b": len(only_b), "lost_by_b": len(only_a), "interval": pair.get("interval"), "targets": pair.get("targets"),
                      "family_drop": [{"family": key, "net": drop[key]} for key in sorted(drop)]})
    return {"split": body.get("split"), "targets": body.get("targets"), "families": body.get("families"), "inputs": body.get("inputs"),
            "arms": arms, "pairs": pairs, "baselines": _baselines(pairs), "merged": merge_repeats(body)}


# ---------------------------------------------------------------- report text
def render_summary(metrics: dict) -> str:
    """Chinese report. Every number is read from metrics and never recomputed here."""
    parts = ["# OracleEvo 运行报告 · " + str(metrics["run_id"]), "", "## 结论", "", _conclusion(metrics), "",
             "## 运行设置", "", _settings_text(metrics), "", "## 多抓到谁", "", _who(metrics), "",
             "## 谁带来的", "", _brought(metrics), "", "## 真的闭环了吗", "", _closed(metrics), "",
             "## 代价多大", "", _price(metrics), "", "## 结果能迁移吗", "", _transfer(metrics), "",
             "## 限制", "", _limits(metrics), "", "## 怎么重算", "", _recompute(metrics), ""]
    return "\n".join(parts)


def render_evidence(metrics: dict) -> str:
    """One row for each bug's first strict success, with the replay command."""
    lines = ["# 严格成功的错误", "",
             "每一行是一个错误第一次达到严格成功时的记录。严格成功指参考实现两侧结果相同、被测两侧结果不同，重复执行一致，关系不是中性模板，并且同一条关系在这个目标上没有出现参考实现自相矛盾。",
             ""]
    rows = [[row["arm"], row["bug_id"], _zh(row.get("family"), "家族未记录"), row.get("batch_id") or "NA", row.get("review_id") or "NA",
             f"{row.get('name') or '未命名'}（{_label(ORIGIN_ZH, row.get('origin'))}）",
             row.get("witness_id") or "NA", row.get("command") or "NA"] for row in metrics.get("evidence") or []]
    lines.append(_table(["组", "错误编号", "家族", "首次成功的批次", "复核编号", "关系与来源", "见证编号", "重放命令"], rows or [["无", "无", "无", "无", "无", "无", "无", "无"]]))
    lines += ["", "多组命中同一个错误时按事件时间取最早的复核。未保存首次见证的行用 NA 标出。错误编号对真实修复是修复提交，对变异构建是目标编号。见证编号指向保存下来的复现包。", ""]
    return "\n".join(lines)


def render_curve(metrics: dict) -> str | None:
    """Step chart of cumulative solved bugs. Version changes are vertical lines."""
    series = []
    for index, (name, arm) in enumerate(sorted((metrics.get("arms") or {}).items())):
        curve = arm.get("curve") or {}
        if curve.get("points"):
            series.append({"name": name, "points": curve["points"], "step": True, "marks": curve.get("versions") or [], "index": index})
    if not series:
        return _empty_svg("没有 started 事件，不能把事件时间换算成墙钟秒数。")
    return _svg(series, "墙钟（秒）", "累计已解错误（个）", marks=True)


def render_coverage(metrics: dict) -> str | None:
    """Strict coverage of each arm's frozen pool after each round, when a score file exists."""
    series = []
    index = 0
    for _stem, body in sorted((metrics.get("eval") or {}).items()):
        for name, arm in sorted((body.get("arms") or {}).items()):
            points = [{"t": row["round"], "solved": row["strict"]} for row in arm["by_round"] if None not in (row["round"], row["strict"])]
            points.sort(key=lambda point: point["t"])
            if points:
                series.append({"name": f"{name}（{_label(SPLIT_ZH, body.get('split'))}）", "points": points, "step": False, "marks": [], "index": index})
                index += 1
    if not series:
        return _empty_svg("评分文件未提供逐轮快照。") if metrics.get("eval") else None
    return _svg(series, "轮次（轮）", "严格覆盖（个）", marks=False)


def _conclusion(metrics: dict) -> str:
    """State the counts, then the fixed sentence for each special run condition."""
    flags, totals = metrics["flags"], metrics["totals"]
    if metrics["settings"]["mode"] == "current":
        rows = [row for arm in metrics["arms"].values() for row in arm["rounds"]]
        costs = [arm["cost"] for arm in metrics["arms"].values()]
        total = lambda key: sum(row[key] for row in rows)  # noqa: E731
        return (f"被测的是当前版本，没有参考版本可以对照，所以本次运行不能确认任何错误，也不能把没有报警当成没有错误。"
                f"快回路跑了 {num(sum(row['inputs_by_kind']['new'] for row in rows))} 个新输入，得到 {num(total('comparable'))} 次可比较的执行和 {num(total('raw_alarms'))} 次报警，"
                f"其中 {num(sum(x['confirmed_false_alarms'] for x in costs))} 次确认是误报，{num(sum(x['unresolved_alarms'] for x in costs))} 次未决。"
                f"模型请求 {num(sum(x['requests'] for x in costs))} 次，晋升 {num(totals['promotions'])} 条。")
    parts = [f"快回路复核中，共有 {num(totals['strict_bugs'])} 个不同错误达到严格成功。",
             "严格成功要求参考构建的两侧结果相同、被测构建的两侧结果不同，重复执行一致，排除中性模板，且同一关系在该目标上没有参考侧报警。"]
    if len(metrics["arms"]) == 1:
        (arm,) = metrics["arms"].values()
        cover, steps = arm["coverage"], arm["funnel"]
        if cover["cold_overlap"]:
            parts.append(f"其中 {num(cover['cold_overlap'])} 个在冷启动时就被初始池覆盖，运行中新增 {num(cover['solved_during_run'])} 个。")
        if steps:
            total = {k: sum(row[k] for row in steps) for k in ("slots", "filled", "falsified_ok", "no_reference_alarm", "adds_training", "adds_development")}
            parts.append(f"慢回路用了 {num(total['slots'])} 个提案名额，{num(total['filled'])} 个有内容，{num(total['falsified_ok'])} 个通过证伪，"
                         f"{num(total['no_reference_alarm'])} 个在正确版本上没有报警。这些关系里 {num(total['adds_training'])} 个在训练集上有新增，{num(total['adds_development'])} 个在开发集上有新增。")
    if totals["strict_bugs"] != totals["strict_bugs_sum"]:
        parts.append(f"按组相加是 {num(totals['strict_bugs_sum'])}，因为同一个错误可以在不同组里各算一次。")
    if flags["promotions"]:
        parts.append(f"验证后共有 {num(totals['promotions'])} 条关系晋升，进入执行时使用的关系池。")
    if flags["promotions"] == 0:
        parts.append(NO_PROMOTION)
    elif flags["real_model_promotions"] == 0:
        parts.append(NO_REAL_MODEL)
    else:
        parts.append(f"其中 {num(flags['real_model_promotions'])} 条晋升来自本次真实模型调用。")
    if flags["recorded"]:
        parts.append(RECORDED)
    if flags["by_order"]:
        parts.append("对照演练中 provider.by_order 为真（按请求顺序取录制回答，不看题目）。" + BY_ORDER)
    if flags["budget_stop"]:
        parts.append(BUDGET_STOP + "预算指墙钟、SQL、token 或磁盘上限，也包括因此跳过的慢回路。")
    if flags["model_unavailable"]:
        parts.append(MODEL_DOWN)
    for score in (metrics.get("eval") or {}).values():
        if score.get("merged"):
            parts.append("\n\n" + _headline(score))
            continue
        counts = "，".join(f"{name} 组 {num(row['strict'])} 个" for name, row in score["arms"].items())
        parts.append(f"{_label(SPLIT_ZH, score['split'])}评分中，冻结池严格覆盖的错误数为 {counts}。")
    if not flags["has_independent"]:
        parts.append(("\n\n" if any(x.get("merged") for x in (metrics.get("eval") or {}).values()) else "") + NO_GENERALIZATION)
    return "".join(parts)


def _settings_text(metrics: dict) -> str:
    """Run mode, seed, provider and budget, without secrets."""
    item = metrics["settings"]
    provider = item.get("provider") or {}
    kind = provider.get("kind")
    kind_zh = {"none": "没有配置模型", "recorded": "录制回答", "live": "真实模型", "import": "离线导入"}.get(kind, _raw(kind))
    if item.get("schedule") == "barrier":
        schedule = "整轮同步"
    elif item.get("schedule") == "async":
        schedule = "异步"
    else:
        schedule = num(item.get("schedule"))
    mode = item.get("mode")
    mode_text = f"{_label(MODE_ZH, mode)}（{mode}）" if mode else "NA"
    rows = [["运行", item.get("run_id")], ["模式", mode_text],
            ["种子", num(item.get("seed"))], ["调度", schedule],
            ["计划轮数", num(item.get("rounds"))], ["结果比较协议", item.get("protocol") or "NA"], ["清单默认模型提供方", kind_zh],
            ["配置的模型名", provider.get("model") or "NA"], ["按顺序取回答", "是" if provider.get("by_order") else "否"],
            ["提交", item.get("commit") or "NA"], ["组", "、".join(item.get("arms") or []) or "无"]]
    lines = [_table(["项", "值"], rows), ""]
    lines.append("每条关系规定如何比较两条查询。快回路执行关系并复核报警，慢回路根据任务卡提出并验证关系。表中开关取自各组启动事件。")
    lines.append("分母为零或没有记录时显示 NA。轮次从零开始，标为末次的批次用于执行最后发布的关系。预算中的 token 是模型处理文本的计量单位。")
    lines.append("")
    switches = []
    for name, arm in metrics["arms"].items():
        actual = arm["settings"].get("switches") or item.get("switches") or {}
        switches.append([name, *[_switch(key, actual.get(key)) for key in SWITCH_ZH]])
    lines += [_table(["组", *SWITCH_ZH.values()], switches), ""]
    budget = item.get("budget") or {}
    if budget:
        lines.append(_table(["预算项", "值"], [[_budget_name(key), num(budget.get(key))] for key in sorted(budget)]))
        lines.append("")
    if mode == "replay":
        lines.append("回放使用固定样例。A 检查反馈与晋升，A_nofeedback 关闭反馈，B 重放真实回归，C 在正确构建上验证提案。")
        lines.append("A_crash_ 开头的组分别在发布、回答或写分片时模拟中断。各组单独记账，清单里的默认模型配置和预算不代表实际调用。")
    groups = [f"{name} 组{ARM_ZH[name]}" for name in sorted({x.split("-s")[0] for x in _named_arms(metrics)}) if name in ARM_ZH]
    if groups:
        lines.append("，".join(groups) + "。")

    return "\n".join(lines)


def _who(metrics: dict) -> str:
    """Separate training observations from scores on frozen pools."""
    again = metrics.get("recheck")
    lines = [*([f"运行结束后，recheck 命令把 {num(again['rows'])} 个错误的首次严格成功各重跑两次，{num(again['reproduced'])} 个原样重现。", ""] if again else []),
             "[证据索引](evidence_index.md)列出每个错误的首次严格成功。真实错误按修复提交去重，变异错误按构建去重。",
             "下表只统计训练期快回路。严格覆盖率的分母是预先登记的训练错误总数。冷启动指开始迭代前用基础池检查训练集和开发集。", ""]
    coverage, skipped, caught = [], [], []
    for name, arm in metrics["arms"].items():
        cov = arm["coverage"]
        coverage.append([name, cov["train_bugs"], cov["cold_train_bugs"], cov["dev_bugs"], cov["cold_dev_bugs"], cov["train_strict"], cov["strict_rate"]])
        skipped.append([name, cov["incomparable"], cov["missing_slot"], cov["ineligible"], cov["invalid_sql"], cov["budget_skip"],
                        arm["cost"]["unresolved_alarms"], cov["no_visible_bugs"], cov["unstable_records"]])
        for row in cov["caught"]:
            caught.append([name, _label(SPLIT_ZH, row["split"]), _label(TARGET_ZH, row["kind"]), row["family"], row["count"]])
    lines += [_table(["组", "训练总数", "冷启动训练覆盖", "开发总数", "冷启动开发覆盖", "训练严格成功", "严格覆盖率"], coverage), "",
              _table(["组", "执行不可比", "缺槽位", "前置不符", "无效 SQL", "预算跳过", "未决报警", "冷启动未见错", "不稳定记录"], skipped), "",
              "执行与报警以行计，冷启动未见错按错误计。下表按家族列出严格成功的错误。", "",
              _table(["组", "划分", "种类", "家族", "错误数"], caught), ""]
    for stem, body in (metrics["eval"] or {}).items():
        lines += [f"冻结池在{_label(SPLIT_ZH, body['split'])}数据上的评分来自 eval/{stem}.json，覆盖率分母为 {num(body['targets'])} 个合格错误。", ""]
        rows = [[name, a["strict"], a["strict_rate"], a["inapplicable"], a["unknown"], a["budget_skip"]] for name, a in body["arms"].items()]
        lines += [_table(["组", "严格覆盖", "覆盖率", "不适用行", "不可判定行", "预算跳过行"], rows), ""]
        families = [[name, _label(TARGET_ZH, x["kind"]), x["family"], x["count"]] for name, a in body["arms"].items() for x in a["caught"]]
        if families and not body.get("merged"):
            lines += [_table(["组", "种类", "家族", "覆盖错误数"], families), ""]
        if any(body["baselines"].values()):
            lines += [_baseline_table(body["baselines"]), ""]
    present = {x.split("-s")[0] for x in _named_arms(metrics)}
    if any(body.get("merged") for body in (metrics["eval"] or {}).values()):
        return "\n".join(lines)
    if not present.intersection({"B1", "B2"}):
        lines.append("完整组 B5 与直接复用组 B1、静态生成组 B2 的比较均不可用。" + NO_CONTROL)
    else:
        for base in ("B1", "B2"):
            if base not in present:
                lines.append(f"本次运行没有 {base}，因此没有 B5 与 {base} 的对照。")
            elif not any(body["baselines"][base] for body in (metrics["eval"] or {}).values()):
                lines.append(f"没有 B5 与 {base} 的配对评分。")
    return "\n".join(lines)


def _brought(metrics: dict) -> str:
    """Which relation origin produced the first strict success."""
    lines = ["按首次严格成功的关系归因，排除冷启动已覆盖的错误。评分将已有文本或结构归为复用，表中把其中由模型提出的部分单列为模型已有结构。", ""]
    header = ["组", "来源", "新增错误", "来自新输入", "来自题库或复查", "来自场景指定输入", "来自其他批次"]
    rows = []
    for name, arm in sorted((metrics.get("arms") or {}).items()):
        detail = arm["coverage"]["by_origin_and_source"]
        for key, item in sorted(detail.items()):
            total = arm["coverage"]["by_origin"][key]
            if total:
                rows.append([name, _label(ORIGIN_ZH, key), total, *[item[source] for source in SOURCES]])
    if rows:
        lines.extend(["下表只列有新增覆盖的来源。", "", _table(header, rows), ""])
    else:
        lines.extend(["各来源均未新增已解错误。", ""])
    totals = []
    for name, arm in metrics["arms"].items():
        cov = arm["coverage"]
        totals.append([name, cov["solved_during_run"], cov["cold_overlap"], cov["regressed_bugs"]])
    lines += [_table(["组", "运行中新增已解错误", "与冷启动重叠", "回退过的错误"], totals), ""]
    for stem, body in sorted((metrics.get("eval") or {}).items()):
        lines += [f"下表来自 eval/{stem}.json。去掉新结构后按原预算重新调度。纯复制对照只保留复用关系。未单独评分时显示 NA。", ""]
        rows = [[name, arm["strict"], arm["without_new_structures"], arm["copied_only"]] for name, arm in body["arms"].items()]
        lines += [_table(["组", "完整池", "去掉新结构后", "只保留复用关系"], rows), ""]
        for name, arm in body["arms"].items():
            if arm["without_new_structures"] is not None:
                lines.append(f"{name} 去掉新结构后的严格覆盖是 {num(arm['without_new_structures'])}。")
            if arm["exclusive"] is not None:
                unique = "、".join(arm["exclusive"]) or "无"
                lines.append(f"{name} 去掉新结构后丢失且直接复用组 B1 未覆盖的错误为{unique}。")
        lines.append("")
    return "\n".join(lines)


def _closed(metrics: dict) -> str:
    """Trace each round from work issuance through feedback and consumption."""
    lines = ["每个输入与每条池内关系配对产生一行。适用行排除缺槽位或不满足前置条件的行。执行包括不可比较和执行错误，可比较仅含相等和报警。", ""]
    fast, outcomes, slow, cards, slots, gaps = [], [], [], [], [], []
    versions, changes = [], []
    for name, arm in metrics["arms"].items():
        for row in arm["rounds"]:
            label = str(row["round"]) + ("（末次）" if row["final"] else "")
            kinds = row["inputs_by_kind"]
            fast.append([name, label, *[kinds[k] for k in KIND_ZH], row["rows"], row["applicable"], row["executed"], row["comparable"], row["raw_alarms"]])
            outcomes.append([name, label, row["reviewed"], *[row["outcomes"][k] for k in OUTCOMES], row["strict_bugs"], row["regressed_bugs"],
                             row["cumulative_regressed_bugs"]])
            slow.append([name, label, row["gaps_opened"], row["gaps_reopened"], row["card_count"], row["proposal_slots"], row["empty_count"],
                         row["falsification_passed"], row["promotions"], row["isolations"], row["pool_version"], row["pool_size"],
                         row["first_consumptions"], row["first_effective"]])
            for card in row["cards"]:
                family = "自由探索" if card["family"] == "exploration" else card["family"]
                cards.append([name, label, family, _label(FAIL_ZH, card["failure_mode"]), _task_zh(card["task"])])
            if row["routes"]:
                empty = {e["reason"]: e["count"] for e in row["empty_slots"]}
                slots.append([name, label, _counts(row["routes"], ROUTE_ZH), _counts(row["statuses"], STATUS_ZH), _counts(empty, REASON_ZH)])
        for release in arm["releases"]:
            effect = release["first_effective"] or {}
            version = release["version"]
            versions.append([name, version, release["first_consumption_batch"], release["seconds_to_first_consumption"], effect.get("batch_id"),
                             effect.get("seconds_after_release"), release["unconsumed_reason"] or "已执行"])
            reason = release["reason"]
            cause = "确认反例后撤出" if reason.startswith("counterexample") else _label(REASON_ZH, reason)
            added = "、".join((x["name"] or x["revision"]) + "（" + _label(ORIGIN_ZH, x["origin"]) + "）" for x in release["sources"])
            changes.append([name, release["round"], version, cause, added or "无", "、".join(release["removed"]) or "无"])
        gap = arm["gaps"]
        skips = "，".join(f"{_skip_zh(k)} {v}" for k, v in sorted(gap["skipped_reasons"].items()))
        gaps.append([name, _counts(gap["status"], GAP_ZH), skips or "无", gap["fast_feedback_changes_selection"]])
    funnel = [[name, _label(ROUTE_ZH, row["route"]), row["slots"], row["filled"], row["falsified_ok"], row["no_reference_alarm"], row["adds_training"], row["adds_development"], row["promoted"]]
              for name, arm in metrics["arms"].items() for row in arm["funnel"]]
    fates = [[name, _label(ROUTE_ZH, row["route"]), _counts(row["outcomes"], {**STATUS_ZH, **REASON_ZH})] for name, arm in metrics["arms"].items() for row in arm["funnel"]]
    lines += [_table(["组", "轮", *KIND_ZH.values(), "总行", "适用", "已执行", "可比较", "原始报警"], fast), "",
              "四侧复核同时检查参考和被测构建各自的两侧。F1 表示全部相等，F2 表示被测两侧一起错。Hit 表示参考两侧相等、被测两侧不同。严格成功按错误去重。", "",
              _table(["组", "轮", "复核", "F1", "F2", "Hit", "参考报警", "参考未知", "被测未知", "无参考", "严格成功", "本轮回退", "累计回退"], outcomes), "",
              "缺口是尚未解决的测试问题。证伪通过要求小型反例库和有限随机库两步检查都通过。隔离包括验证时隔离和因确认反例撤出。", "",
              _table(["组", "轮", "新开", "重开", "入卡", "名额", "空额", "证伪通过", "晋升", "隔离", "版本", "池大小", "首次执行", "首次有效"], slow), "",
              "下表按来源合计全部轮次的提案，每一列只数通过前面各列的提案。参考无报警指这条关系在训练和开发输入的正确版本上从不报警。"
              "训练新增和开发新增都是相对当时的池。晋升要求至少新增一个开发错误，或者覆盖不变而成本更低。", "",
              _table(["组", "来源", "名额", "有内容", "通过证伪", "参考无报警", "训练新增", "开发新增", "晋升"], funnel), "",
              _table(["组", "来源", "最后的结论"], fates), "",
              "任务卡记录了本轮选择的问题。影子执行用于观察候选关系，跨轮继续观察沿用原名额。", "",
              _table(["组", "轮", "家族", "失败模式", "任务"], cards), "", _table(["组", "轮", "提案路线", "最终状态", "空名额原因"], slots), "",
              "缺口进入回归集后继续接受检查，已解题目再次失败才计为回退。", "",
              _table(["组", "缺口状态", "未选原因", "快回路反馈改变选题"], gaps), "",
              "初始池版本为零，不计入晋升。关系名和移除的修订编号来自池快照与发布记录。", "",
              "EET 代表等价表达式变换，TLP 按谓词的三种真值划分查询，NoREC 用逐行求和核对计数。",
              *(["回放中 seed 指初始关系，recorded 来自录制回答，regression relation 用于重放回归。"] if metrics["settings"]["mode"] == "replay" else []),
              "", _table(["组", "轮", "版本", "原因", "新增关系及来源", "移除"], changes), "",
              "首次执行指新成员首次产生可比较结果，首次有效消费指新成员首次获得严格成功。按发生轮次统计版本数，延迟从发布时算起。", "",
              _table(["组", "版本", "首次执行批次", "执行延迟（秒）", "首次有效消费批次", "有效延迟（秒）", "消费情况"], versions)]
    return "\n".join(lines)


def _counts(counts, labels):
    """Present nonzero counts in a stable order."""
    return "，".join(f"{_label(labels, k)} {num(v)}" for k, v in sorted(counts.items()) if v) or "无"


def _price(metrics: dict) -> str:
    """Report costs and distinct alarm denominators alongside memory usage."""
    phases, rates, requests, alarms, memory = [], [], [], [], []
    for name, arm in metrics["arms"].items():
        cost = arm["cost"]
        for phase, item in sorted(cost["phases"].items()):
            phases.append([name, _label(PHASE_ZH, phase), item["sql"], item["cache_hits"], item["seconds"]])
        rates.append([name, cost["wall_seconds"], cost["fast_seconds"], cost["comparable"], cost["comparable_per_second_fast"],
                      cost["comparable_per_second_wall"], cost["strict_bugs_per_hour"], cost["sql"], cost["cache_save_ratio"]])
        requests.append([name, cost["requests"], cost["live_requests"], cost["input_tokens"], cost["output_tokens"], cost["cost_usd_upper"]])
        alarms.append([name, cost["alarm_reviews"], cost["adjudicated_alarms"], cost["confirmed_false_alarms"], cost["unresolved_alarms"],
                       cost["false_alarm_share"], cost["false_alarms_per_10k"], cost["unresolved_alarm_share"]])
        for table in MEMORY:
            size = arm["memory"]["tables"][table]
            item = arm["memory"]["access"][table]
            labels = dict(PURPOSE_ZH)
            if table == "evidence":
                labels["archive"] = "场景指定批次的证据"
            memory.append([name, MEMORY_ZH[table], size, item["read"], item["write"], _counts(item["purposes"], labels)])
    return "\n".join([
        "墙钟是控制器记录的实际用时。吞吐量按每秒可比较关系数计，分别用快回路执行秒数和墙钟秒数作分母。缓存节省比例为缓存命中占执行与命中总和的比例。", "",
        _table(["组", "墙钟秒", "快回路秒", "可比较", "快回路吞吐", "墙钟吞吐", "每小时严格错误数", "SQL 次数", "缓存节省比例"], rates), "",
        "请求数包括受阻的请求。模型用量按 token 即文本计量单位统计。", "",
        _table(["组", "请求", "真实调用", "输入 token", "输出 token", "费用上界（美元）"], requests), "",
        "只统计快回路报警的复核。未决包括疑似、参考存疑、不稳定和无法判定的报警。误报占比以已裁决报警为分母，未决占比以全部报警复核为分母。", "",
        _table(["组", "报警复核", "已裁决", "确认误报", "未决", "误报占比", "每万次可比较执行误报数", "未决占比"], alarms), "",
        "各阶段从成本账本分别汇总，同一工作重复提交只计一次。", "",
        _table(["组", "阶段", "SQL 次数", "缓存命中", "秒"], phases), "",
        "记忆表记录原语（构造关系的基本操作）、候选关系、证据、反例和缺口。读写次数按访问记录计。", "",
        _table(["组", "记忆表", "行数", "读", "写", "用途及次数"], memory),
    ])


def _transfer(metrics: dict) -> str:
    """Present the cumulative training curve and distinguish independent evidence."""
    lines = ["横轴按事件时刻减去本组启动时刻计算，包含中断时间，可能与成本表记录的控制器用时不同。阶梯线包含冷启动覆盖的训练错误，之后只在新错误首次严格成功时上升。竖线标出版本发布时间。", "",
             "![累计已解错误随墙钟的变化](curve.svg)", ""]
    pools, members = [], []
    for name, arm in metrics["arms"].items():
        pool = arm["pool"]
        pools.append([name, pool["version"], pool["members_n"], pool["distinct_struct"], pool["duplicate_rate"], arm["coverage"]["regressed_bugs"]])
        for member in pool["members"]:
            members.append([name, member["name"], _label(ORIGIN_ZH, member["origin"]), _pre(member["pre"]), member["train_cover"], member["validation_id"]])
    lines += ["结构重复率为重复成员数除以池大小。同一结构只保留首次出现的成员，其余计为重复。", "",
              _table(["组", "最终版本", "池大小", "结构数", "重复率", "回退过的错误数"], pools), "",
              "前置条件（Pre）限定可用输入。训练新增覆盖是相对池内排在前面的成员多覆盖的训练目标数，取自最终快照，缺失时按训练面板的严格判定补算。"]
    lines += ["",
              _table(["组", "关系名", "来源", "前置条件", "训练新增覆盖", "验证编号"], members), ""]
    if metrics.get("eval"):
        lines += ["下图分别展示各组每轮冻结池的严格覆盖。", "", "![冻结池的严格覆盖](coverage.svg)", "", _eval_text(metrics["eval"])]
    lines += _ceiling_text(metrics.get("ceiling"))
    if not metrics["flags"]["has_independent"]:
        lines += ["", NO_GENERALIZATION]
    return "\n".join(lines)


def _limits(metrics: dict) -> str:
    """Fixed limits, then any place the files disagreed with the contract."""
    lines = ["SQL 计费不含进程被杀后重做的部分。", "未审计的 equal 不能当作零漏报。equal 指两侧结果相同，而且新输入只抽审一部分。",
             "G122、D25 已反复使用，只能当开发数据。G122 是按函数划分的变异集合，D25 是已经用过的真实回归。",
             "训练累计覆盖上升不等于独立收益。上面的累计曲线只描述训练集上的累计计数。"]
    if metrics["flags"]["has_independent"]:
        lines.append("独立评分的输入由每个错误的已知触发查询派生。它量的是查询已经到手时关系能不能看出错，不是系统自己找到新错误的能力。")
    if metrics.get("issues"):
        lines.append("\n以下原始记录不完整。\n")
        lines.extend(f"* {item}" for item in metrics["issues"])
    return "\n".join(lines)


def _rescore(metrics: dict) -> list[str]:
    """How to score the independent targets again. The old result has to be moved away first, because it is never overwritten."""
    if not metrics["flags"]["has_independent"]:
        return []
    frozen = f"--frozen builds/_oracleevo/v1/{metrics['run_id']}/frozen/manifest.json --split independent --data independent/manifest.json"
    return ["独立评分在容器里重算。已有结果不会被覆盖，要先把 `eval/independent.json` 和 `eval/unlimited_independent.json` 移走。第二条是评分之后的诊断。", "", "```",
            f"python -m oracleevo evaluate {frozen}", f"python -m oracleevo unlimited {frozen}", "```", ""]


def _recompute(metrics: dict) -> str:
    """Show the CLI commands for regeneration and independent verification."""
    run_id = metrics["run_id"]
    return "\n".join([
        "在仓库根目录执行第一条命令重新生成报告，执行第二条命令核对原始证据。", "", "```",
        f"python -m oracleevo report --run-id {run_id}", f"python -m oracleevo verify --run-id {run_id}", "```", "", *_rescore(metrics),
        "重算只读取本地原始记录，无需调用模型或构建 SQLite。正文数字来自同目录的 [指标文件](metrics.json)。",
    ])


def _eval_text(evaluation: dict) -> str:
    """Pairwise scores, family drops and coverage per training hour."""
    lines = []
    for stem, body in sorted(evaluation.items()):
        if body.get("merged"):
            lines += ["\n".join([*_merged_text(body), *_unlimited_text(body)])]
            continue
        lines.append(
            f"评分 {stem} 是{_label(SPLIT_ZH, body.get('split'))}数据，目标 {num(body.get('targets'))} 个，"
            f"家族 {num(body.get('families'))} 个，输入 {num(body.get('inputs'))} 条。")
        lines.append(_table(["组", "严格覆盖", "去掉新结构后", "训练秒数", "每小时严格覆盖"],
                            [[name, num(arm.get("strict")), num(arm.get("without_new_structures")), num(arm.get("train_seconds")), num(arm.get("per_hour"))]
                             for name, arm in sorted(body["arms"].items())]))
        if body["pairs"]:
            pair_rows = []
            for row in body["pairs"]:
                pair_rows.append([row["a"], row["b"], row["gained_by_b"], row["lost_by_b"], num(row["net"]),
                                  _bound(row.get("interval"), 0), _bound(row.get("interval"), 1), num(row.get("targets"))])
            lines.append(_table(["前者", "后者", "后者新增", "后者丢失", "净差", "区间低", "区间高", "目标数"], pair_rows))
            for row in body["pairs"]:
                if row["family_drop"]:
                    lines.append(f"下表列出逐家族删除后 {row['b']} 相对 {row['a']} 的净差。")
                    lines.append(_table(["家族", "删除该家族后的净差"], [[item["family"], num(item["net"])] for item in row["family_drop"]]))
            lines.append("净差等于后者覆盖的目标数减去前者。区间按家族重采样计算，表示覆盖率之差。")
        lines.append("每小时严格覆盖按冻结池的评分覆盖数和训练墙钟秒数折算。")
        lines.append("")
    return "\n\n".join(lines)


# ---------------------------------------------------------------- svg
def _svg(series: list, x_label: str, y_label: str, marks: bool) -> str:
    """One chart. Lines differ by colour and dash pattern and are named on the right."""
    right = max(165, 36 + max(_width(item["name"]) for item in series) * 9)
    width, height, left, top, bottom = 650 + right, max(420, 125 + len(series) * 20), 72, 36, 64
    xs = [point["t"] for item in series for point in item["points"]]
    ys = [point["solved"] for item in series for point in item["points"]]
    if marks:
        xs += [mark["t"] for item in series for mark in item["marks"] if mark.get("t") is not None]
    x_ticks = _ticks(max(xs or [0]), integer=not marks)
    y_ticks = _ticks(max(ys or [0]), integer=True)
    x_max, y_max = x_ticks[-1], y_ticks[-1]
    plot_w, plot_h = width - left - right, height - top - bottom

    def px(value):
        """Map a time or round to the horizontal axis."""
        return left + (0 if x_max == 0 else value / x_max) * plot_w

    def py(value):
        """Map a bug count to the vertical axis."""
        return top + plot_h - (0 if y_max == 0 else value / y_max) * plot_h

    parts = [_svg_header(width, height), f'<rect class="bg" width="{width}" height="{height}"/>']
    for tick in y_ticks:
        parts.append(f'<line class="grid" x1="{left}" y1="{py(tick):.1f}" x2="{left + plot_w}" y2="{py(tick):.1f}"/>')
        parts.append(f'<text class="tick" x="{left - 8}" y="{py(tick) + 4:.1f}" text-anchor="end">{_tick(tick)}</text>')
    for tick in x_ticks:
        parts.append(f'<line class="grid" x1="{px(tick):.1f}" y1="{top}" x2="{px(tick):.1f}" y2="{top + plot_h}"/>')
        parts.append(f'<text class="tick" x="{px(tick):.1f}" y="{top + plot_h + 20}" text-anchor="middle">{_tick(tick)}</text>')
    parts.append(f'<line class="axis" x1="{left}" y1="{top}" x2="{left}" y2="{top + plot_h}"/>')
    parts.append(f'<line class="axis" x1="{left}" y1="{top + plot_h}" x2="{left + plot_w}" y2="{top + plot_h}"/>')
    parts.append(f'<text class="tick" x="{left + plot_w / 2}" y="{height - 16}" text-anchor="middle">{html.escape(x_label)}</text>')
    parts.append(f'<text class="tick" x="18" y="{top + plot_h / 2}" transform="rotate(-90 18 {top + plot_h / 2})" text-anchor="middle">{html.escape(y_label)}</text>')
    if marks:
        for item in series:
            for mark in item["marks"]:
                if mark.get("t") is None:
                    continue
                x = px(mark["t"])
                label = html.escape(item["name"]) + " v" + num(mark["version"])
                parts.append(f'<line class="ver s{item["index"] % len(SERIES)}" x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{top + plot_h}">'
                             f'<title>{label}</title></line>')
    labels = []
    for item in series:
        colour = item["index"] % len(SERIES)
        path = _path(item["points"], px, py, item["step"])
        parts.append(f'<path class="s{colour}" d="{path}" fill="none"/>')
        last = item["points"][-1]
        x, y = px(last["t"]), py(last["solved"])
        parts.append(f'<circle class="s{colour}" cx="{x:.1f}" cy="{y:.1f}" r="3"/>')
        labels.append((y, item["name"], colour, x))
    for spot, name, colour, x, y in _stagger(labels, top + plot_h):
        edge = left + plot_w + 26
        parts.append(f'<path class="s{colour} lead" d="M{x:.1f} {y:.1f} L{edge} {spot:.1f}"/>')
        parts.append(f'<text class="s{colour} name" x="{edge + 5}" y="{spot + 4:.1f}">{html.escape(name)}</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def _empty_svg(message: str) -> str:
    """Axes with an explanation when the clock cannot be computed."""
    return _svg_header(760, 220) + f'<rect class="bg" width="760" height="220"/><text class="tick" x="40" y="110">{html.escape(message)}</text></svg>'


def _svg_header(width: int, height: int) -> str:
    """SVG open tag and the light and dark colour scheme."""
    styles = ["<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"%d\" height=\"%d\" viewBox=\"0 0 %d %d\">" % (width, height, width, height), "<style>",
              ".bg { fill: #ffffff; } .axis { stroke: #1a1a1a; fill: none; } .grid { stroke: #d5d5d5; }",
              ".tick, .name { fill: #1a1a1a; font-size: 13px; font-family: 'Segoe UI', 'Noto Sans SC', sans-serif; }",
              ".ver { stroke: #9a3412; stroke-width: 1.25; stroke-dasharray: 4 3; }",
              ".vertext { fill: #9a3412; font-size: 12px; font-family: 'Segoe UI', 'Noto Sans SC', sans-serif; }"]
    for index, (light, _dark, dash) in enumerate(SERIES):
        extra = "" if dash == "none" else f" stroke-dasharray: {dash};"
        styles.append(f".s{index} {{ stroke: {light}; stroke-width: 2.4; fill: {light};{extra} }}")
    styles.append("@media (prefers-color-scheme: dark) {")
    styles.append(".bg { fill: #121212; } .axis { stroke: #f2f2f2; } .grid { stroke: #3a3a3a; }")
    styles.append(".tick, .name { fill: #f2f2f2; } .ver { stroke: #f0b429; } .vertext { fill: #f0b429; }")
    for index, (_light, dark, dash) in enumerate(SERIES):
        extra = "" if dash == "none" else f" stroke-dasharray: {dash};"
        styles.append(f".s{index} {{ stroke: {dark}; fill: {dark};{extra} }}")
    styles.append("} path {fill:none!important} text.name {stroke:none} line.ver {stroke-width:1.2;stroke-dasharray:4 4;opacity:.75}")
    styles.append("path.lead {stroke-width:1;opacity:.7}</style>")
    return "\n".join(styles)


def _path(points, px, py, step: bool) -> str:
    """Polyline, or a step line that stays flat until the next event."""
    if not points:
        return ""
    cmds = [f"M {px(points[0]['t']):.1f} {py(points[0]['solved']):.1f}"]
    for point in points[1:]:
        if step:
            cmds.append(f"H {px(point['t']):.1f}")
        cmds.append(f"L {px(point['t']):.1f} {py(point['solved']):.1f}" if not step else f"V {py(point['solved']):.1f}")
    return " ".join(cmds)


def _ticks(hi: float, integer=False) -> list[float]:
    """About five ticks from zero through a value at or above hi."""
    if hi <= 0:
        return [0.0, 1.0]
    raw = hi / 5
    mag = 10 ** math.floor(math.log10(raw))
    step = mag
    for factor in (1, 2, 2.5, 5, 10):
        if raw <= factor * mag + 1e-12:
            step = factor * mag
            break
    if integer:
        step = max(1, math.ceil(step))
    out, value = [], 0.0
    while value < hi - 1e-9:
        out.append(round(value, 6))
        value += step
    out.append(round(value, 6))
    return out


def _stagger(labels: list, bottom: float) -> list:
    """Distribute tied labels inside the plotting area."""
    out = []
    previous = 0
    for i, (y, name, colour, x) in enumerate(sorted(labels)):
        spot = min(max(previous + 18, y), bottom - (len(labels) - i - 1) * 18)
        out.append((spot, name, colour, x, y))
        previous = spot
    return out


# ---------------------------------------------------------------- small helpers
def _flags(arms: dict, manifest: dict, evaluation, root: Path) -> dict:
    """Run-level conditions that choose the fixed sentences in the conclusion."""
    provider = {**(manifest.get("provider") or {}), **((manifest.get("config") or {}).get("provider") or {})}
    status = _load(root / "status.json") or {}
    states = [status.get("status"), *(status.get("arms") or {}).values()]
    by_order = bool(provider.get("by_order")) or any(((arm.get("flags") or {}).get("by_order")) for arm in arms.values())
    recorded = by_order or any((arm.get("flags") or {}).get("recorded") for arm in arms.values())
    names = set(arms)
    if evaluation:
        names |= {name for body in evaluation.values() for name in (body.get("arms") or {})}
    return {
        "promotions": sum(arm["totals"]["promotions"] for arm in arms.values()),
        "real_model_promotions": sum(arm["totals"]["real_model_promotions"] for arm in arms.values()),
        "recorded": recorded, "by_order": by_order,
        "budget_stop": "finished_within_limits" in states or any((arm.get("flags") or {}).get("budget_stop") for arm in arms.values()),
        "model_unavailable": "blocked_provider" in states or any((arm.get("flags") or {}).get("model_unavailable") for arm in arms.values()),
        "has_control": bool({"B1", "B2"} & {x.split("-s")[0] for x in names}),
        "has_independent": any(b["split"] == "independent" and b["targets"] and b["arms"] for b in (evaluation or {}).values()),
    }


def _named_arms(metrics: dict) -> set:
    """Arm names from the run directory and from every opened score file."""
    names = set(metrics.get("arms") or {})
    for body in (metrics.get("eval") or {}).values():
        names |= set(body.get("arms") or {})
    return names


def _arm_flags(events, requests, releases, real) -> dict:
    """Conditions visible in one arm's requests, releases and stop events."""
    recorded = any(row.get("status") == "received" and (row.get("provider") == "recorded" or row.get("recording") or row.get("model") == "recorded")
                   for row in requests.values())
    by_order = any(str(row.get("recording") or "").startswith("by order") for row in requests.values())
    blocked = any(row.get("status") == "blocked_provider" for row in requests.values())
    finished = next((event["payload"] for event in events if event["type"] == "finished"), {})
    stopped = any(event["type"] in ("budget_stop", "slow_skipped") for event in events)
    stopped = stopped or bool(finished.get("limits")) or finished.get("status") == "finished_within_limits"
    stopped = stopped or any((event["payload"].get("stopped") for event in events if event["type"] == "round_done"))
    if "blocked_provider" in (finished.get("unanswered") or {}) or finished.get("status") == "blocked_provider":
        blocked = True
    return {"recorded": recorded, "by_order": by_order, "budget_stop": bool(stopped),
            "model_unavailable": blocked, "real_model_promotions": len(real), "promotions": sum(len(row["added"]) for row in releases if row["promotion"])}


def _totals(arms: dict) -> dict:
    """Union of solved bugs across arms, plus the sum of the per-arm promotion counts."""
    bugs = {row["bug_id"] for arm in arms.values() for row in arm.get("evidence") or []}
    return {"strict_bugs": len(bugs), "strict_bugs_sum": sum(arm["totals"]["strict_bugs"] for arm in arms.values()),
            "promotions": sum(arm["totals"]["promotions"] for arm in arms.values()),
            "real_model_promotions": sum(arm["totals"]["real_model_promotions"] for arm in arms.values())}


def _settings(root: Path, manifest: dict, names: list) -> dict:
    """Public run settings. The key environment name is not a secret and the key itself is never read."""
    cfg = manifest.get("config") or {}
    budget_file = _load(root / "budget.json") or {}
    budget = {**{key: value for key, value in (cfg.get("budget") or {}).items()}, **budget_file}
    provider = manifest.get("provider") or cfg.get("provider") or {}
    params = provider.get("params") or {}
    keep = ("rounds", "wall_seconds", "reserve_seconds", "sql", "input_tokens", "output_tokens", "disk_mb",
            "max_requests", "proposal_slots", "new_inputs")
    return {"run_id": manifest.get("run_id") or root.name, "mode": manifest.get("mode") or cfg.get("mode"),
            "seed": manifest.get("seed", cfg.get("seed")), "schedule": cfg.get("schedule"), "rounds": cfg.get("rounds"),
            "protocol": manifest.get("protocol"), "provider": {"kind": provider.get("kind"), "model": provider.get("model") or params.get("model"),
                                                                "by_order": bool(provider.get("by_order") or (cfg.get("provider") or {}).get("by_order")),
                                                                "key_env": provider.get("key_env") or params.get("key_env")},
            "switches": cfg.get("switches") or {}, "budget": {key: budget.get(key) for key in keep if key in budget},
            "commit": (manifest.get("git") or {}).get("commit"), "arms": names}


def _baselines(pairs: list) -> dict:
    """Oriented B5-minus-baseline numbers, stored so the report does not recompute them."""
    out = {"B1": None, "B2": None}
    for pair in pairs:
        for base in ("B1", "B2"):
            if {pair["a"], pair["b"]} != {"B5", base}:
                continue
            if pair["b"] == "B5":
                out[base] = {"net": pair["net"], "gained": pair["gained_by_b"], "lost": pair["lost_by_b"], "interval": pair.get("interval")}
            else:
                net = None if pair["net"] is None else -pair["net"]
                bounds = pair.get("interval")
                out[base] = {"net": net, "gained": pair["lost_by_b"], "lost": pair["gained_by_b"],
                             "interval": [-bounds[1], -bounds[0]] if bounds else None}
    return out


def _baseline_table(found: dict) -> str:
    """B5 against whichever of B1 and B2 the score file contains."""
    rows = []
    notes = []
    for base in ("B1", "B2"):
        item = found.get(base)
        if not item:
            continue
        rows.append([base, num(item["gained"]), num(item["lost"]), num(item["net"]), _bound(item.get("interval"), 0), _bound(item.get("interval"), 1)])
        notes.append(f"B5 相对 {base} 的净差是 {num(item['net'])}，新增 {num(item['gained'])}，丢失 {num(item['lost'])}。")
        notes.append(f"区间低是 {_bound(item.get('interval'), 0)}，区间高是 {_bound(item.get('interval'), 1)}。")
    return "B5 相对基线的新增和丢失按目标数计，区间按覆盖率差计。\n\n" + _table(["基线", "B5 新增", "B5 丢失", "净差", "区间低", "区间高"], rows) + "\n\n" + "\n".join(notes)


def _evidence_rows(arm: str, hits: list, run_id: str) -> list[dict]:
    """First strict success of each bug in this arm."""
    first = {hit["bug_id"]: hit for hit in reversed(hits)}
    rows = []
    for bug in sorted(first):
        hit = first[bug]
        witness = hit.get("witness_id")
        command = None if not witness else f"python -m oracleevo replay --run-id {run_id} --witness {witness}"
        rows.append({"arm": arm, "at": hit["at"], "bug_id": bug, "family": hit.get("family"), "batch_id": hit.get("batch_id"), "review_id": hit.get("review_id"),
                     "name": hit.get("name"), "origin": hit.get("origin"), "witness_id": witness, "command": command})
    return rows


def _cold(events, registry, issues) -> dict:
    """Train and dev bugs covered by the base pool at cold start."""
    event = next((item for item in events if item["type"] == "cold_start"), None)
    if event is None:
        return {"at": None, "train_bugs": None, "dev_bugs": None, "train_handles": None, "dev_handles": None,
                "train_bug_ids": [], "dev_bug_ids": [], "no_visible_bugs": None, "unstable_records": None}
    payload = event["payload"]
    train_ids = _bugs_of(payload.get("base_covered") or [], registry, issues, "冷启动训练覆盖")
    dev_ids = _bugs_of(payload.get("base_covered_dev") or [], registry, issues, "冷启动开发覆盖")
    hidden = payload.get("no_visible_error") or []
    unstable = payload.get("unstable") or []
    return {"at": event.get("at"), "train_bugs": len(train_ids), "dev_bugs": len(dev_ids),
            "train_handles": len(payload.get("base_covered") or []), "dev_handles": len(payload.get("base_covered_dev") or []),
            "train_bug_ids": train_ids, "dev_bug_ids": dev_ids, "no_visible_bugs": len(_bugs_of(hidden, registry, issues, "冷启动未见错误")),
            "unstable_records": len(unstable)}


def _bugs_of(handles, registry, issues, where) -> list:
    """Map target handles to bug ids. Handles missing from the registry are reported and dropped."""
    bugs, missing = [], []
    for handle in handles:
        if isinstance(handle, (list, tuple)):
            handle = handle[0] if handle else None
        info = registry.get(handle) or {}
        if info.get("bug_id"):
            bugs.append(info["bug_id"])
        elif handle:
            missing.append(handle)
    if missing:
        issues.append(f"{where}有 {len(missing)} 个句柄不在登记表里")
    return sorted(set(bugs))


def _populations(registry: dict) -> dict:
    """Unique bug ids locked in the registry, by split and target kind."""
    bugs = defaultdict(set)
    by_kind = defaultdict(lambda: defaultdict(set))
    for info in registry.values():
        bug = info.get("bug_id")
        if not bug or info.get("kind") == "correct build":
            continue
        split = info.get("split") or "unknown"
        bugs[split].add(bug)
        by_kind[split][info.get("kind") or "unknown"].add(bug)
    return {"train": len(bugs.get("train", ())), "dev": len(bugs.get("dev", ())),
            "eligible": len(set().union(*bugs.values()) if bugs else ()),
            "by_kind": {split: {kind: len(ids) for kind, ids in sorted(kinds.items())} for split, kinds in sorted(by_kind.items())}}


def _caught(first: dict, registry: dict) -> list:
    """Strict bugs grouped by split, kind and family."""
    counts = Counter()
    for bug, hit in first.items():
        info = registry.get(hit.get("handle")) or {}
        key = (info.get("split") or hit.get("split"), info.get("kind") or hit.get("kind"), info.get("family") or hit.get("family"))
        counts[key] += 1
    ordered = sorted(counts.items(), key=lambda item: (str(item[0][0]), str(item[0][1]), str(item[0][2])))
    return [{"split": split, "kind": kind, "family": family, "count": count} for (split, kind, family), count in ordered]


def _history(st: State, events: list, kind: str) -> list:
    """Merge table details with event history, retaining shadow retries in their own round."""
    field = kind + "_id"
    rows = {}
    for rnd, row in _bodies(st, kind + "s"):
        number = row.get("round", rnd)
        rows[number, row[field]] = dict(row, round=number)
    for event in events:
        if event["type"] == kind:
            body = event["payload"]
            key = (event["round"], body.get(field, event["key"]))
            rows[key] = {**body, **rows.get(key, {}), "round": event["round"]}
    return list(rows.values())


def _cards(arm_dir, number, events) -> list:
    """Selected task cards and their failure mode for one round."""
    body = _load(arm_dir / "rounds" / f"r{number}_result.json") or {}
    cards = []
    for card in body.get("cards") or []:
        cards.append({"gap_id": card.get("gap_id"), "family": card.get("family"), "failure_mode": card.get("failure_mode"), "task": card.get("task")})
    if cards:
        return cards
    for event in events:
        if event["type"] == "gap_picked" and event.get("round") == number:
            payload = event["payload"]
            cards.append({"gap_id": payload.get("gap_id"), "family": payload.get("family"), "failure_mode": payload.get("failure_mode"), "task": payload.get("task")})
    return cards


def _gap_moves(events, number, before: str) -> int:
    """Unique gaps that entered open from the given previous status in this round."""
    found = set()
    for event in events:
        payload = event["payload"]
        if event["type"] == "gap_open" and event.get("round") == number and payload.get("before") == before:
            found.add(payload.get("gap_id"))
    return len(found)


def _isolations(validations, releases, number) -> int:
    """Revisions quarantined by validation or withdrawn after a confirmed counterexample."""
    found = {row.get("revision") for row in validations if row.get("round") == number and row.get("status") == "quarantined"}
    for row in releases:
        if row.get("round") == number and str(row.get("reason") or "").startswith("counterexample"):
            found.update(row.get("removed") or [])
    found.discard(None)
    return len(found)


def _funnel(st: State, promoted: set) -> list[dict]:
    """How far the proposals of each route got. A step counts only proposals that passed every earlier step."""
    last = {}
    for v in st.rows("validations"):
        last[v.get("proposal_id")] = v
    out, rows = [], st.rows("proposals")
    for route in sorted({x["route"] for x in rows}, key=lambda r: (list(ROUTE_ZH).index(r) if r in ROUTE_ZH else 99, r)):
        own = [x for x in rows if x["route"] == route]
        judged = [last[x["proposal_id"]] for x in own if x["proposal_id"] in last]
        true = [v for v in judged if _falsified(v)]
        clean = [v for v in true if any(k.get("step") == "panel_alarms" and k.get("ok") for k in v["checks"])]
        gains = lambda split: sum(bool((v.get(split) or {}).get("new")) for v in clean)  # noqa: E731
        out.append({"route": route, "slots": len(own), "filled": sum(x["status"] != "empty" for x in own), "falsified_ok": len(true), "no_reference_alarm": len(clean),
                    "adds_training": gains("train"), "adds_development": gains("dev"), "promoted": len({x["revision"] for x in own if x.get("revision")} & promoted),
                    "outcomes": dict(sorted(Counter(_outcome_of(x, last.get(x["proposal_id"])) for x in own).items()))})
    return out


def _outcome_of(proposal: dict, validation: dict | None) -> str:
    """The recorded reason of the last decision about one proposal."""
    return str((validation or {}).get("reason") or proposal.get("reason") or proposal["status"])


def _falsified(row: dict) -> bool:
    """True when both the small-world check and the finite check passed."""
    checks = {item.get("step"): item.get("ok") for item in row.get("checks") or [] if isinstance(item, dict)}
    return bool(checks.get("small_world")) and bool(checks.get("finite"))


def _pool_size(arm_dir, version, issues, number) -> int | None:
    """Member count of the pool version at the end of the round."""
    if version is None:
        return None
    body = _load(arm_dir / "pools" / f"pool_v{version}.json")
    if body is None:
        issues.append(f"第 {number} 轮结束时的池版本 v{version} 没有快照")
        return None
    return len(body.get("members") or [])


def _relation_names(arm_dir, candidates) -> dict:
    """revision -> display name, from pool snapshots and then the candidate row."""
    found = {}
    folder = arm_dir / "pools"
    if folder.is_dir():
        for path in sorted(folder.glob("pool_v*.json")):
            for member in (_load(path) or {}).get("members") or []:
                found[member.get("revision")] = (member.get("spec") or {}).get("name")
    for revision, row in candidates.items():
        found.setdefault(revision, row.get("name"))
    return found


def _registry(arm_dir: Path) -> dict:
    """Handle to bug, family, kind and split. Missing file yields an empty map."""
    body = _load(arm_dir / "private" / "registry.json")
    return body if isinstance(body, dict) else {}


def _bodies(st: State, table: str) -> list:
    """Read table metadata together with each stored body in creation order."""
    rows = st.con.execute(f"SELECT round, body FROM {table} ORDER BY created, id")
    return [(row[0], json.loads(row[1])) for row in rows]


def _source(kind: str | None) -> str:
    """Bucket a batch kind into new input, bank or recheck, scenario archive, or other."""
    if kind == "new":
        return "new"
    if kind in ("bank", "recheck"):
        return "bank_or_recheck"
    if kind == "archive":
        return "archive"
    return "other"


def _ratio(num_value, den) -> float | None:
    """num/den rounded to 6 places, or null when the denominator is missing or not positive."""
    if den is None or den <= 0 or num_value is None:
        return None
    return round(float(num_value) / float(den), 6)


def _load(path) -> dict | None:
    """Read JSON when the file exists."""
    path = Path(path)
    if not path.is_file():
        return None
    return c.read_json(path)


def _publish(root: Path, run_id: str, files: dict) -> None:
    """Write report files beside the run and copy them. A missing chart removes a stale copy."""
    dest = c.REPORTS / run_id
    dest.mkdir(parents=True, exist_ok=True)
    for name in OWNED:
        text = files.get(name)
        target = root / name
        if name == "metrics.json":
            if target.resolve() != (dest / name).resolve():
                shutil.copyfile(target, dest / name)
            continue
        if text is None:
            if target.exists():
                target.unlink()
            if (dest / name).exists():
                (dest / name).unlink()
            continue
        c.atomic_write_text(target, text if text.endswith("\n") else text + "\n")
        if target.resolve() != (dest / name).resolve():
            shutil.copyfile(target, dest / name)


def _table(headers: list, rows: list) -> str:
    """A pipe table padded by display width so the columns line up."""
    cells = [[_cell(item) for item in row] for row in rows]
    head = [_cell(item) for item in headers]
    widths = [max(_width(head[i]), *(_width(row[i]) for row in cells)) if cells else _width(head[i]) for i in range(len(head))]
    widths = [max(3, width) for width in widths]

    def line(row):
        """Pad cells so raw Markdown columns align."""
        return "| " + " | ".join(_pad(row[i], widths[i]) for i in range(len(head))) + " |"
    sep = "| " + " | ".join("-" * widths[i] for i in range(len(head))) + " |"
    return "\n".join([line(head), sep, *[line(row) for row in cells]])


def _cell(value) -> str:
    """Format one table cell. None becomes NA and vertical bars are removed."""
    text = value if isinstance(value, str) else num(value)
    return text.replace("|", "/").replace("\n", " ")


def _pad(text: str, width: int) -> str:
    """Pad a cell on the right using a simple East-Asian width."""
    return text + " " * max(0, width - _width(text))


def _width(text: str) -> int:
    """Display columns, counting CJK characters as two."""
    return sum(2 if ord(ch) > 0x2E80 else 1 for ch in text)


def num(value) -> str:
    """Render a metric. Null is NA. metrics.json keeps every digit, the text rounds."""
    if value is None:
        return "NA"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float):
        size = abs(value)
        text = f"{value:.{1 if size >= 100 else 2 if size >= 1 else 4}f}"
        return text.rstrip("0").rstrip(".") if "." in text else text
    return str(value)


def _tick(value: float) -> str:
    """Short tick label."""
    if abs(value - round(value)) < 1e-6:
        return str(int(round(value)))
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _label(table: dict, key) -> str:
    """Chinese label, or a marked original when the code is not in the table."""
    if key in (None, ""):
        return "NA"
    if key in table:
        return table[key]
    return f"记录原文（{_raw(key)}）"


def _raw(value) -> str:
    """A short original token that is explicitly marked as original text."""
    return num(value)


def _zh(value, fallback: str) -> str:
    """Use the stored text, or a Chinese fallback when it is missing."""
    return fallback if value in (None, "") else str(value)


def _pre(rules) -> str:
    """Comma-separated precondition meanings."""
    if not rules:
        return "无"
    return "、".join(PRE_ZH.get(rule, f"前置条件原文 {rule}") for rule in rules)


def _switch(key: str, value) -> str:
    """Chinese value of one run switch."""
    if key == "llm":
        return LLM_ZH.get(value, _raw(value))
    if isinstance(value, bool):
        return "开" if value else "关"
    return _raw(value)


def _budget_name(key: str) -> str:
    """Chinese name of one budget field."""
    return {"rounds": "轮数", "wall_seconds": "墙钟秒", "reserve_seconds": "预留秒", "sql": "SQL 上限",
            "input_tokens": "输入 token 上限", "output_tokens": "输出 token 上限", "disk_mb": "磁盘 MB",
            "max_requests": "请求上限", "proposal_slots": "提案名额", "new_inputs": "新输入名额"}.get(key, key)


def _task_zh(task) -> str:
    """Chinese name of a card task."""
    return {"gap": "补缺口", "explore": "探索"}.get(task, _label({}, task) if task else "NA")


def _skip_zh(reason: str) -> str:
    """Chinese name of a reason for not picking a gap."""
    return {"family_resting": "家族本轮休息", "family_already_chosen": "同家族已经入选", "round_limit": "达到本轮名额"}.get(reason, _label(REASON_ZH, reason))


def _bound(interval, index: int) -> str:
    """One end of a stored interval, or NA."""
    if not interval or len(interval) <= index:
        return "NA"
    return num(interval[index])


