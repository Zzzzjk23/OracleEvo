"""Render private prompt packages and audit the frozen eight-arm comparisons."""
from __future__ import annotations

from collections import Counter
import csv
from datetime import datetime, timezone
import json
import re

import pandas as pd
import pyarrow.parquet as pq

from phase3.exp35 import common as c, prepare
from phase3.phase35_preflight import K, LOCK, require

SCHEMA = {
    "success": "每行 [g, lhs, rhs, reach, tier]，第 i 行即 S{i}",
    "failure": "每行 [F1或F2, lhs, rhs, reach, tier]，第 i 行即 L{i}",
    "links": "长度 8 的数组，第 i 项为与 S{i} 关联的 L 序号；null 表示未提供",
}
TABLES = ("success", "failure")
# Match a whole quoted token before considering comments or whitespace.
_SQL = re.compile(r"""'(?:''|[^'])*'|"(?:""|[^"])*"|\x60(?:\x60\x60|[^\x60])*\x60|\[[^\]]*\]"""
                  r"""|--[^\r\n]*|/\*.*?(?:\*/|\Z)|\s+""", re.S)


def normalize_sql(text):
    clean = _SQL.sub(lambda m: m[0] if m[0][0] in "'\"[\x60" else " ", text)
    # Coalesce spaces left by adjacent comments without touching quoted literals.
    return _SQL.sub(lambda m: " " if m[0].isspace() else m[0], clean).strip()


def links(H, L, source=None):
    inv = {card: pos for pos, card in enumerate(L, 1)}
    return [inv[i if source is None else source[i]] for i in H]


def m5s_tiers_display(batch):
    return {role: [batch["m5s_tiers"][role][i] for i in batch[role + "_display"]]
            for role in ("hit", "miss")}


def history_for(plan_batch, arm, texts, g_of) -> dict:
    """texts[(oracle, sub_idx)] holds raw SQL pairs. g_of is keyed by the full input tuple."""
    require(arm in c.ARMS, "invalid arm")
    batch = plan_batch
    tiers = m5s_tiers_display(batch) if arm == "M5S" else {}

    def rows(role):
        result = []
        for j, i in enumerate(batch[role + "_display"]):
            card = batch["cards"][i]
            _, outcome, tier, oracle, sub = card[role]
            lhs, rhs = texts[oracle, sub]
            label = g_of[tuple(card["key"])] if role == "hit" else outcome
            reach = int(tier != "N") if arm in ("M4", "M5", "M5S") else None
            shown = tiers[role][j] if arm == "M5S" else tier if arm == "M5" else None
            result.append([label, normalize_sql(lhs), normalize_sql(rhs), reach, shown])
        return result

    mapping = None
    if arm not in ("M0", "M1", "M2"):
        mapping = links(batch["hit_display"], batch["miss_display"],
                        batch["m3s_source"] if arm == "M3S" else None)
    return dict(success=[] if arm == "M0" else rows("hit"),
                failure=[] if arm in ("M0", "M1") else rows("miss"),
                links=mapping, schema=SCHEMA.copy())


def compact(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def prompt_for(history) -> str:
    template = c.PROMPT_TEMPLATE_FILE.read_bytes().decode("utf-8")
    require(c.sha256_text(template) == c.FROZEN["prompt_template_sha256"]
            and template.count("HISTORY_JSON") == 1, "prompt template drift")
    return template.replace("HISTORY_JSON", compact(history))


def render_inputs(plans):
    keys = sorted({tuple(card["key"]) for b in plans for card in b["cards"]})
    wanted = pd.DataFrame(keys, columns=K)
    path = prepare.TABLES / "opp.parquet"
    require(c.sha256_file(path) == LOCK[path.name], "opportunity snapshot drift")
    opp = pq.read_table(path, columns=K + ["g"],
                        filters=[("mutant_id", "in", wanted.mutant_id.unique().tolist())]).to_pandas()
    scenes = wanted.merge(opp.drop_duplicates(), on=K, how="left")
    require(not scenes.g.isna().any() and len(scenes) == len(wanted), "missing or inconsistent g")
    return prepare.query_rows(scenes).to_dict("records")


def request_for(batch, arm, order, texts, g_of):
    history = history_for(batch, arm, texts, g_of)
    prompt = prompt_for(history)
    seed = c.api_seed(batch["seed"])
    params = {k: v for k, v in c.FROZEN["model"].items()
              if k not in ("key_env", "price_usd_per_mtok", "max_cost_usd")}
    if params["send_seed"]:
        params["seed"] = seed
    f, r = batch["fold"], batch["rep"]
    return dict(protocol=c.PROTOCOL, request_id=c.request_id(f, r, arm), fold=f, rep=r, arm=arm,
                order_index=order, plan_seed=batch["seed"], api_seed=seed, history=history,
                prompt=prompt, prompt_sha256=c.sha256_text(prompt),
                messages=[dict(role="user", content=prompt)], params=params, params_hash=c.digest(params))


def todo_row(req):
    prompt = req["prompt"]
    cjk = len(re.findall(r"[\u3400-\u9fff\uf900-\ufaff\U00020000-\U000323af]", prompt))
    estimate = (len(prompt) + cjk + 1) // 2
    require(estimate <= c.FROZEN["token_budget"]["input_per_request"], "prompt over token budget")
    fields = ("order_index", "request_id", "fold", "rep", "arm", "prompt_sha256")
    return dict(**{k: req[k] for k in fields}, prompt_bytes=len(prompt.encode()),
                est_tokens=estimate, status="planned")


def packages(plans):
    inputs = render_inputs(plans)
    g_of = {tuple(x[k] for k in K): x["g"] for x in inputs}
    texts = {(cand["key"], i): pair for cand in c.read_json(prepare.CARDS)["candidates"]
             for i, pair in enumerate(cand["pairs"])}
    by = {(b["fold"], b["rep"]): b for b in plans}
    requests = {}
    for i, (f, r, arm) in enumerate(c.request_order(plans)):
        req = request_for(by[f, r], arm, i, texts, g_of)
        requests[req["request_id"]] = req
    require(len(requests) == c.FROZEN["requests"], "incomplete request order")
    return inputs, requests


def main_render(argv: list[str]) -> int:
    r, private, path, _ = prepare.paths(prepare.parser("Render private prompt packages").parse_args(argv))
    plans = prepare.checked_plan(path)["private_training_plan"]
    require(c.sha256_file(prepare.CARDS) == LOCK["scores.json"], "template snapshot drift")
    inputs, requests = packages(plans)
    todo = [todo_row(req) for req in requests.values()]
    c.atomic_write_json(private / "render_inputs.json", inputs)
    for rid, req in requests.items():
        # Preserve history and schema key order in the private JSON as well as the prompt.
        c.atomic_write_text(private / "requests" / (rid + ".json"), compact(req) + "\n")
    c.atomic_write_json(private / "request_index.json", list(requests))
    prepare.write_csv(r / "todo.csv", todo)
    print(f"requests={len(todo)} max_est_tokens={max(x['est_tokens'] for x in todo)}")
    return 0


def leak_pattern(mutants, functions, candidates, qids):
    names = set(mutants) | set(functions) | set(candidates) | set(c.ARMS)
    names.update(["full-think", "full-nothink", "card-general", "fold", "rep", "打乱", "对照",
                  "shuffle", "control", "trace"])
    # Real q_ids are hex digests, already covered by the hex pattern.
    names.update(q for q in qids if not re.search(r"[a-fA-F0-9]{16}", q))
    # Hex digests contain at least one letter a-f; purely decimal runs are SQL literals in old templates
    # (e.g. 9223372036854775807). Labels match as whole tokens so that REPLACE( does not hit "rep".
    words = "|".join(map(re.escape, sorted(names, key=lambda s: (-len(s), s))))
    return re.compile(r"sqlite-\d+|(?P<hex>(?<![0-9a-f])(?=[0-9a-f]*[a-f])[0-9a-f]{16,}(?![0-9a-f]))|"
                      rf"(?<![A-Za-z0-9_])(?:{words})(?![A-Za-z0-9_])", re.I)


def check_leaks(history, prompt, pattern):
    require(list(history) == [*TABLES, "links", "schema"] and history["schema"] == SCHEMA,
            "unexpected history fields")
    mapping = history["links"]
    require(mapping is None or (isinstance(mapping, list) and all(type(x) is int for x in mapping)
            and sorted(mapping) == list(range(1, 9))), "unexpected links")
    for role in TABLES:
        for row in history[role]:
            require(isinstance(row, list) and len(row) == 5 and all(isinstance(x, str) for x in row[:3])
                    and row[3] in (0, 1, None) and row[4] in ("N", "S", "C", "P", None),
                    "unexpected history row")
    require(compact(history) in prompt, "history differs from prompt")
    match = pattern.search(prompt)
    if match:
        reason = "hex sequence of length >=16" if match.lastgroup == "hex" else "forbidden identifier or label"
        raise ValueError("prompt/history leakage: " + reason)


def tier_counts(history):
    return Counter((role, "Hit" if role == "success" else row[0], row[3], row[4])
                   for role in TABLES for row in history[role])


def _plan_links(batch, source=None):
    """1 + invL[H[i]], with invL[L[j]] = j. `source` is m3s_source for the shuffled arm."""
    inv = {card: j for j, card in enumerate(batch["miss_display"])}
    picked = batch["hit_display"] if source is None else (source[i] for i in batch["hit_display"])
    return [1 + inv[i] for i in picked]


def _card_tier(batch, role, j):
    return batch["cards"][batch[role + "_display"][j]][role][2]


def _absolute_checks(batch, histories, check):
    """Checks recomputed from the plan batch. They do not call history_for. arm_b is '-'."""
    m0 = histories["M0"]
    check("abs_m0", "M0", "-", m0["success"] == [] and m0["failure"] == [] and m0["links"] is None)
    check("abs_m1_failure", "M1", "-", histories["M1"]["failure"] == [])
    check("abs_m3_links", "M3", "-", histories["M3"]["links"] == _plan_links(batch))
    check("abs_m3s_links", "M3S", "-", histories["M3S"]["links"] == _plan_links(batch, batch["m3s_source"]))

    def rows_match(arm, value_at):
        for table, role in (("success", "hit"), ("failure", "miss")):
            rows = histories[arm][table]
            if len(rows) != len(batch[role + "_display"]):
                return False
            for j, row in enumerate(rows):
                if len(row) < 5 or row[4] != value_at(role, j):
                    return False
        return True

    check("abs_m5_tier", "M5", "-", rows_match("M5", lambda role, j: _card_tier(batch, role, j)))
    check("abs_m5s_tier", "M5S", "-", rows_match(
        "M5S", lambda role, j: batch["m5s_tiers"][role][batch[role + "_display"][j]]))

    def reach_ok(arm):
        for table, role in (("success", "hit"), ("failure", "miss")):
            rows = histories[arm][table]
            if len(rows) != len(batch[role + "_display"]):
                return False
            for j, row in enumerate(rows):
                if len(row) < 5 or row[3] != int(_card_tier(batch, role, j) != "N"):
                    return False
        return True

    for arm in ("M4", "M5", "M5S"):
        check("abs_reach", arm, "-", reach_ok(arm))
    for arm in ("M1", "M2", "M3", "M3S"):
        rows = [row for table in TABLES for row in histories[arm][table]]
        check("abs_null_meta", arm, "-", all(row[3] is None and row[4] is None for row in rows))


def audit_batch(batch, requests, diag):
    f, r = batch["fold"], batch["rep"]
    h = {a: req["history"] for a, req in requests.items()}
    diffs = []

    def check(name, a, b, observed, expected=True):
        diffs.append(dict(fold=f, rep=r, check=name, arm_a=a, arm_b=b,
                          expected=expected, observed=observed, ok=observed == expected))

    def tables(arm, n):
        return [[row[:n] for row in h[arm][role]] for role in TABLES]

    check("success", "M1", "M2", compact(h["M1"]["success"]) == compact(h["M2"]["success"]))
    for arm in ("M3", "M3S"):
        check("tables", "M2", arm, compact(tables("M2", 5)) == compact(tables(arm, 5)))
    true, shuffled = h["M3"]["links"], h["M3S"]["links"]
    check("only_links", "M3", "M3S", dict(h["M3"], links=shuffled) == h["M3S"])
    check("changed_links", "M3", "M3S", sum(i != j for i, j in zip(true, shuffled, strict=True)), 8)
    check("content", "M3", "M4", tables("M3", 3) == tables("M4", 3))
    for arm in ("M5", "M5S"):
        check("reach", "M4", arm, tables("M4", 4) == tables(arm, 4))
    margins = tier_counts(h["M5"]) == tier_counts(h["M5S"])
    check("tier_margins", "M5", "M5S", margins)
    pairs = [(a[4], b[4]) for role in TABLES
             for a, b in zip(h["M5"][role], h["M5S"][role], strict=True)]
    changed = sum(a != b for a, b in pairs)
    check("tier_changed", "M5", "M5S", changed, diag["changed_tiers"])
    check("N_fixed", "M5", "M5S", all((a == "N") == (b == "N") for a, b in pairs))
    check("only_tier", "M5", "M5S", tables("M5", 4) == tables("M5S", 4)
          and all(h["M5"][k] == h["M5S"][k] for k in ("links", "schema")) and changed > 0)
    outer = {a: req["prompt"].replace(compact(h[a]), "HISTORY_JSON") for a, req in requests.items()}
    for arm in c.ARMS[1:]:
        check("template", "M0", arm, outer["M0"] == outer[arm])
    _absolute_checks(batch, h, check)

    signatures = [(sorted(map(normalize_sql, row[1:3])), row[0]) for row in h["M3"]["failure"]]
    same = sum(signatures[i-1] == signatures[j-1] for i, j in zip(true, shuffled))
    fraction = 1 - same / len(true)
    shuffle = dict(fold=f, rep=r, **{k: diag[k] for k in ("unchanged", "supported", "same_function", "redraws")},
                   visible_unchanged=same, visible_changed_fraction=fraction, tier_changed=changed,
                   tier_variable_cells=diag["variable_cells"], margins_equal=margins, mechanism_ok=fraction >= .5)
    require(all(x["ok"] for x in diffs), f"arm differences failed in fold {f} rep {r}")
    return diffs, shuffle


def code_hashes():
    files = [*c.PROMPT_TEMPLATE_FILE.parent.glob("*.py"), c.PROMPT_TEMPLATE_FILE]
    files.extend(c.REPO_ROOT / name for name in (
        "phase3/phase35_preflight.py", "phase3/common.py", "phase3/replay.py", "phase3/replay_capped.py",
        "phase2/oracle.py", "phase2/falsifier.py", "phase2/rescore.py", "phase2/query_pool.py",
        "phase2/query_parts.py", "tools/run_sql.py", "tools/canon.py"))
    return {p.relative_to(c.REPO_ROOT).as_posix(): c.sha256_file(p) for p in sorted(files)}


def freeze0(r, plan, catalog, requests, no_freeze):
    path = r / "freeze0.json"
    model = c.FROZEN["model"]
    lock = dict(protocol=c.PROTOCOL, plan_digest=c.FROZEN["plan_digest"], plan_json_sha256=c.sha256_file(plan),
                prompt_template_sha256=c.sha256_file(c.PROMPT_TEMPLATE_FILE),
                known_pairs_sha256=c.sha256_file(catalog),
                prompts={k: v["prompt_sha256"] for k, v in requests.items()},
                params_hash={k: v["params_hash"] for k, v in requests.items()},
                model=model, budget=c.FROZEN["token_budget"], code=code_hashes())
    for name in ("config.json", "manifest.json", "eligibility.csv", "folds.csv"):
        lock[name.split(".")[0] + "_sha256"] = c.sha256_file(r / name)
    if path.exists():
        saved = c.read_json(path)
        require(saved.pop("created_utc", None) and saved == lock, "freeze0 mismatch")
    elif not no_freeze:
        lock["created_utc"] = datetime.now(timezone.utc).isoformat()
        c.atomic_write_json(path, lock)


def main_audit(argv: list[str]) -> int:
    parser = prepare.parser("Audit private requests and verify or create lock 0")
    parser.add_argument("--no-freeze", action="store_true", help="check without creating lock 0")
    args = parser.parse_args(argv)
    r, private, path, catalog = prepare.paths(args)
    plan = prepare.checked_plan(path)
    plans = plan["private_training_plan"]
    manifest = c.read_json(r / "manifest.json")
    require(c.read_json(r / "config.json") == c.FROZEN and manifest["hashes"] == prepare.hashes(path, catalog)
            and manifest["prepared"] == prepare.prepared_hashes(r, private),
            "prepared configuration or input drift")
    require(c.sha256_file(c.REPO_ROOT / "phase3/phase35_preflight.py") == c.FROZEN["preflight_sha256"],
            "preflight drift")
    _, blocked, _, _ = prepare.provenance()
    with (r / "folds.csv").open(encoding="utf-8", newline="") as stream:
        folds = {int(x["fold"]): x for x in csv.DictReader(stream)}
    for batch in plans:
        fold = folds[batch["fold"]]
        prepare.check_cards(batch, json.loads(fold["train_functions"]), json.loads(fold["eval_functions"]), blocked)

    inputs, expected = packages(plans)
    require(c.read_json(private / "render_inputs.json") == inputs, "render inputs drift")
    directory = private / "requests"
    require(c.read_json(private / "request_index.json") == list(expected)
            and {p.stem for p in directory.glob("*.json")} == set(expected), "request index drift")
    mutants = prepare.TABLES / "mutants.parquet"
    require(c.sha256_file(mutants) == LOCK[mutants.name], "mutant snapshot drift")
    requests = {}
    for rid, wanted in expected.items():
        req = c.read_json(directory / (rid + ".json"))
        require(req == wanted and compact(req["history"]) == compact(wanted["history"]),
                "request differs from frozen plan: " + rid)
        requests[rid] = req
    with (r / "todo.csv").open(encoding="utf-8", newline="") as stream:
        todo = list(csv.DictReader(stream))
    require(todo == [{k: str(v) for k, v in todo_row(req).items()} for req in requests.values()],
            "todo differs from planned requests")
    diag = {(x["fold"], x["rep"]): x for x in plan["checks"]}
    diffs, shuffles = [], []
    for batch in plans:
        f, rep = batch["fold"], batch["rep"]
        group = {arm: requests[c.request_id(f, rep, arm)] for arm in c.ARMS}
        checks, shuffle = audit_batch(batch, group, diag[f, rep])
        diffs.extend(checks)
        shuffles.append(shuffle)
    prepare.write_csv(r / "arm_diff.csv", sorted(diffs, key=lambda x: (x["fold"], x["rep"], x["check"], x["arm_b"])))
    prepare.write_csv(r / "shuffle_checks.csv", sorted(shuffles, key=lambda x: (x["fold"], x["rep"])))
    mu = pd.read_parquet(mutants, columns=["mutant_id", "function"])
    qids = pd.read_parquet(private / "g122_inputs.parquet", columns=["q_id"]).q_id.unique()
    candidates = c.read_json(prepare.RESCORE)["candidates"]
    pattern = leak_pattern(mu.mutant_id, mu.function, (x["key"] for x in candidates), qids)
    for req in requests.values():
        check_leaks(req["history"], req["prompt"], pattern)
    freeze0(r, path, catalog, requests, args.no_freeze)
    print(f"requests={len(requests)} min_visible_changed_fraction={min(x['visible_changed_fraction'] for x in shuffles)}")
    return 0
