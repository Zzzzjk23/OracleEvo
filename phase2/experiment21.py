"""实验 2.1（任务卡有没有用）：让 LLM 在三种条件下提候选 oracle，用证伪器筛，在留出考题上计分。

条件：card 给整张任务卡；trigger 只给触发查询；none 什么都不给。三组的任务说明完全相同。
主指标（框架文档）：能过证伪器且抓到至少一道留出考题的候选比例。

    python phase2/experiment21.py generate --run trial --cards sqlite-0031 ... --per-condition 5 --max-cost 2
    python phase2/experiment21.py evaluate --run trial
    python phase2/experiment21.py report   --run trial

generate 需要环境变量 DEEPSEEK_API_KEY，原始回复缓存到 phase2/results/exp21/<run>/raw/，已有的不重发。
模型输出只当数据解析（YAML + SQL 模板检查），从不执行其中的代码。
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from phase2 import oracle as oracle_mod  # noqa: E402
from phase2.falsifier import NEUTRAL_QUERIES  # noqa: E402

API_URL = "https://api.deepseek.com/chat/completions"
MODEL = "deepseek-flash"
# 美元 / 百万 token，高峰价（https://api-docs.deepseek.com/quick_start/pricing ，2026-12-10 读取）。
# 费用一律按高峰价算，是实际账单的上界。
PRICE_HIT, PRICE_MISS, PRICE_OUT = 0.006, 0.30, 1.20
MAX_TOKENS = 32000
MAX_PATCH_CHARS = 12000
MAX_PAIRS = 4
CONDITIONS = ("card", "trigger", "none")
CONDITION_NAMES = {"card": "给整张任务卡", "trigger": "只给触发查询", "none": "什么都不给",
                   "card_general": "任务卡 + 要求推广"}
# 修订版任务卡提示词：信息和 card 相同，只换结尾的要求。不属于原来的三组对比
EXTRA_CONDITIONS = ("card_general",)
AIM_THIS_BUG = "Aim for an oracle that would expose this bug and others with the same mechanism."
AIM_GENERAL = """Do NOT write an oracle for this one query. Your oracle will be scored only on OTHER bugs, on \
queries you have not seen; reproducing the bug above earns nothing. Treat the card as one example of a weakness:

1. First work out the general class: which engine decision went wrong (an optimization, a rewrite, a type or \
collation rule, the handling of NULLs in joins, ...), stated without this query's tables, constants or functions.
2. Then write a rewrite that forces the engine to make that kind of decision differently for WHATEVER query \
fills the slots.
3. Do not copy the triggering SQL, its schema, its constants or a self-contained subquery that reproduces it \
into the templates. Everything that exercises the engine must depend on {cols}, {from} or {p}.
4. Prefer simple rewrites that apply to many different queries over elaborate ones that need a particular \
column type or number of columns."""
RESULTS = REPO_ROOT / "phase2" / "results" / "exp21"

SYSTEM = """You design test oracles that find logic bugs (silently wrong query results) in SQLite.

An oracle is a rewrite rule: two SQL query templates that MUST return the same multiset of rows on any \
correct SQLite, whatever the data. When they differ on some build, that build has a bug. A good oracle \
makes the two sides take different code paths inside the engine.

Templates have three slots that are filled by cutting up a query under test \
`SELECT {cols} FROM {from} [WHERE {p}]`:
  {cols}  the select list, e.g. `*` or `t0.a, b+1`
  {from}  the whole FROM clause, possibly with joins, e.g. `t0 LEFT JOIN t1 ON t0.a=t1.a`
  {p}     the WHERE predicate. Many queries under test have no WHERE clause; a pair that mentions {p} \
is skipped for them.

Rules:
- Each side is a single read-only SELECT (or WITH ... SELECT, or VALUES). No semicolons, no comments, \
no recursive CTEs.
- BOTH sides of every pair must contain {from}, and BOTH must contain {cols} or {p}.
- The relation must hold for every database and every query the slots can come from, including NULLs, \
empty tables, duplicate rows, text that looks like numbers, and joins. A checker searches for \
counterexamples on random small databases and rejects the whole oracle if it finds one.
- TLP (partitioning by p / NOT p / p IS NULL), NoREC (moving p into the select list) and trivial \
predicate rewrites such as NOT NOT p, p AND 1, CASE WHEN 1 THEN p are already in use. Propose \
something different.

Answer with exactly one YAML code block and nothing after it:

```yaml
name: short_snake_case_name
pairs:            # 1 to 4 pairs
  - lhs: "SELECT {cols} FROM {from}"
    rhs: "..."
```
"""


# ------------------------------------------------------------------ 提示词

def trigger_text(card: dict) -> str:
    test = card["visible"][0]
    statements = [s.strip().rstrip(";") + ";" for s in [*test["setup"], test["query"]]]
    return "```sql\n" + "\n".join(statements) + "\n```"


def user_prompt(condition: str, card: dict, patch: str) -> str:
    """只用卡片的 visible 部分和出错信息；heldout 绝不能进提示词。"""
    ask = "Propose one new oracle."
    if condition == "none":
        return ask
    if condition == "trigger":
        return (f"{ask}\n\nThe last query of this script returns a wrong result on a buggy build of SQLite:\n\n"
                f"{trigger_text(card)}\n\nAim for an oracle that would expose this kind of bug.")
    if condition not in ("card", "card_general"):
        raise ValueError(condition)
    aim = AIM_THIS_BUG if condition == "card" else AIM_GENERAL
    shape = card["error_shape"]
    kinds = {"extra": "the buggy build returns extra rows", "missing": "the buggy build loses rows",
             "values": "the buggy build returns the right number of rows with wrong values",
             "mixed": "the buggy build returns the wrong number of rows and wrong values"}
    missed = ", ".join(f"{name}: {verdict}" for name, verdict in card["missed_by"].items())
    if len(patch) > MAX_PATCH_CHARS:
        patch = patch[:MAX_PATCH_CHARS] + "\n... (truncated)"
    return f"""{ask} Here is a task card describing a bug that existing oracles miss.

## Bug
{card['title']}

## Where
Changed functions: {', '.join(card['location']['functions'])}

## Mechanism (message of the fixing commit)
{card['mechanism']['text']}

## Fix
```diff
{patch}
```

## Evidence
The last query of this script returns a wrong result on the buggy build:

{trigger_text(card)}

## Error shape
{kinds[shape['kind']]}. Correct result: {shape['correct']}. Buggy result: {shape['buggy']}.

## How existing oracles did on this query
{missed}
(not_applicable: the oracle cannot be applied to this query shape; no_divergence: both sides of the \
oracle were wrong or right in the same way. OptOff compares against the same build with all optimizations \
disabled.)

{aim}"""


# ------------------------------------------------------------------ 调用模型

def cost(usage: dict) -> float:
    hit = usage.get("prompt_cache_hit_tokens", 0)
    miss = usage.get("prompt_cache_miss_tokens", usage.get("prompt_tokens", 0) - hit)
    return (hit * PRICE_HIT + miss * PRICE_MISS + usage.get("completion_tokens", 0) * PRICE_OUT) / 1e6


def worst_case_cost(prompt_chars: int, max_tokens: int = MAX_TOKENS) -> float:
    """一个请求最多花多少：按每字符 1 个输入 token、输出打满估。"""
    return (prompt_chars * PRICE_MISS + max_tokens * PRICE_OUT) / 1e6


class Budget:
    """发请求前按最坏情况预留，保证总花费不超过上限。"""

    def __init__(self, limit: float, spent: float = 0.0):
        self.limit, self.spent, self.reserved = limit, spent, 0.0
        self.lock = threading.Lock()

    def reserve(self, amount: float) -> bool:
        with self.lock:
            if self.spent + self.reserved + amount > self.limit:
                return False
            self.reserved += amount
            return True

    def settle(self, amount: float, actual: float) -> None:
        with self.lock:
            self.reserved -= amount
            self.spent += actual


def request_body(messages: list[dict], effort: str | None, max_tokens: int = MAX_TOKENS) -> dict:
    """effort 为 "off" 时关闭思考模式；为 None 时用接口默认值（开启，high）。"""
    body = {"model": MODEL, "messages": messages, "max_tokens": max_tokens}
    if effort == "off":
        body["thinking"] = {"type": "disabled"}
    elif effort:
        body["reasoning_effort"] = effort
    return body


def call_model(messages: list[dict], key: str, effort: str | None = None, max_tokens: int = MAX_TOKENS) -> dict:
    body = json.dumps(request_body(messages, effort, max_tokens)).encode()
    for attempt in range(3):
        request = urllib.request.Request(API_URL, data=body, headers={
            "Content-Type": "application/json", "Authorization": f"Bearer {key}"})
        try:
            with urllib.request.urlopen(request, timeout=3600) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300].replace(key, "***")
            if e.code not in (429, 500, 502, 503) or attempt == 2:
                raise RuntimeError(f"HTTP {e.code}: {detail}") from None
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt == 2:
                raise RuntimeError(f"network error: {e}") from None
        time.sleep(10 * (attempt + 1))
    raise AssertionError("unreachable")


def reasoning_tokens(record: dict) -> int:
    return record["response"]["usage"].get("completion_tokens_details", {}).get("reasoning_tokens", 0) or 0


def load_card(card_id: str) -> tuple[dict, str]:
    card = yaml.safe_load((REPO_ROOT / "phase2" / "cards" / f"{card_id}.yaml").read_text(encoding="utf-8"))
    patch = (REPO_ROOT / card["location"]["patch"]).read_text(encoding="utf-8", errors="replace")
    return card, patch


def read_raw(run: str) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((RESULTS / run / "raw").glob("*.json"))]


def generate(run: str, card_ids: list[str], per_condition: int, max_cost: float, jobs: int,
             effort: str | None = None, max_tokens: int = MAX_TOKENS,
             conditions: tuple[str, ...] = CONDITIONS) -> int:
    key = os.environ.get("DEEPSEEK_API_KEY")
    if not key:
        print("环境变量 DEEPSEEK_API_KEY 没有设置", file=sys.stderr)
        return 2
    raw_dir = RESULTS / run / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    budget = Budget(max_cost, sum(cost(r["response"]["usage"]) for r in read_raw(run)))
    todo = []
    for k in range(per_condition):  # 按轮次排，万一超预算时三组数量仍然均衡
        for card_id in card_ids:
            for condition in conditions:
                path = raw_dir / f"{card_id}__{condition}__{k}.json"
                if not path.exists():
                    todo.append((card_id, condition, k, path))
    print(f"{len(todo)} requests to send, already spent ${budget.spent:.3f}, limit ${max_cost}", flush=True)
    failed: list[str] = []

    def one(item) -> None:
        card_id, condition, k, path = item
        card, patch = load_card(card_id)
        messages = [{"role": "system", "content": SYSTEM},
                    {"role": "user", "content": user_prompt(condition, card, patch)}]
        amount = worst_case_cost(sum(len(m["content"]) for m in messages), max_tokens)
        if not budget.reserve(amount):
            failed.append(f"{path.stem}: skipped, cost limit reached")
            return
        actual = 0.0
        try:
            response = call_model(messages, key, effort, max_tokens)
            actual = cost(response["usage"])
            path.write_text(json.dumps(
                {"card": card_id, "condition": condition, "k": k, "reasoning_effort": effort or "default",
                 "max_tokens": max_tokens,
                 "messages": messages, "response": response},
                ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
            print(f"{path.stem}: {response['usage'].get('completion_tokens')} output tokens, ${actual:.4f}",
                  flush=True)
        except RuntimeError as e:
            failed.append(f"{path.stem}: {e}")
        finally:
            budget.settle(amount, actual)

    if todo:
        one(todo[0])  # 先发一个，密钥或模型名有问题时立刻停下
        if failed:
            print("\n".join(failed), file=sys.stderr)
            return 1
        if effort == "off" and reasoning_tokens(json.loads(todo[0][3].read_text(encoding="utf-8"))) > 0:
            print("要求关闭思考，但回复里仍有思考 token，停止", file=sys.stderr)
            return 1
        with ThreadPoolExecutor(jobs) as pool:
            list(pool.map(one, todo[1:]))
    for f in failed:
        print(f, file=sys.stderr)
    print(f"total spent (peak price, upper bound): ${budget.spent:.4f}")
    return 1 if failed else 0


# ------------------------------------------------------------------ 评测

def extract_oracle(text: str) -> oracle_mod.Oracle:
    """从回复里取最后一个 YAML 代码块并检查。不合要求抛 InvalidOracle。"""
    blocks = re.findall(r"```(?:ya?ml)?\s*\n(.*?)```", text, re.S)
    if not blocks:
        raise oracle_mod.InvalidOracle("no YAML code block")
    try:
        data = yaml.safe_load(blocks[-1])
    except yaml.YAMLError as e:
        raise oracle_mod.InvalidOracle(f"bad YAML: {str(e)[:100]}") from None
    if not isinstance(data, dict):
        raise oracle_mod.InvalidOracle("YAML is not a mapping")
    o = oracle_mod.parse_oracle(data)
    if len(o.pairs) > MAX_PAIRS:
        raise oracle_mod.InvalidOracle(f"more than {MAX_PAIRS} pairs")
    for pair in o.pairs:
        for side in pair:
            if "{from}" not in side or not ("{cols}" in side or "{p}" in side):
                raise oracle_mod.InvalidOracle("each side needs {from} and one of {cols}, {p}")
            if re.search(r"\brecursive\b", side, re.I):
                raise oracle_mod.InvalidOracle("recursive CTE")
            oracle_mod.check_query(side.replace("{cols}", "c0").replace("{from}", "t0").replace("{p}", "1"))
    return o


def combine(verdicts: list[str]) -> str:
    """逐对证伪后合并：任何一对不过，整个候选不过。"""
    for v in ("invalid", "rejected", "rejected_suspected", "sqlite_bug_suspected"):
        if v in verdicts:
            return v
    return "passed"


def evaluate_one(record: dict, binary: str) -> dict:
    from phase2 import falsifier

    out = {"card": record["card"], "condition": record["condition"], "k": record["k"],
           "cost": cost(record["response"]["usage"]), "usage": record["response"]["usage"],
           "verdict": "invalid", "note": "", "pairs": [], "caught_visible": False,
           "caught_heldout": 0, "heldout": 0,
           "reasoning_effort": record.get("reasoning_effort", "default"),
           "max_tokens": record.get("max_tokens", MAX_TOKENS),
           "truncated": record["response"]["choices"][0].get("finish_reason") == "length"}
    card, _ = load_card(record["card"])
    out["heldout"] = len(card["heldout"])
    choice = record["response"]["choices"][0]
    try:
        o = extract_oracle(choice["message"].get("content") or "")
    except oracle_mod.InvalidOracle as e:
        out["note"] = f"{e}" + ("（输出被截断）" if choice.get("finish_reason") == "length" else "")
        return out
    out["name"], out["pairs"] = o.name, [list(p) for p in o.pairs]
    # 逐对证伪：否则一个在标准表结构上跑不起来的对可以躲过检查
    reports = [falsifier.falsify(oracle_mod.Oracle(o.name, (pair,)), binary) for pair in o.pairs]
    out["verdict"] = combine([r.verdict for r in reports])
    bad = next((r for r in reports if r.verdict != "passed"), None)
    if bad:
        out["note"] = "; ".join(bad.notes)
        out["witness"] = bad.witness
    from refsem.run_coverage import binary_for

    build = card["build"]
    buggy, fixed = binary_for(build["git_buggy"], build["flags"]), binary_for(build["git_fixed"], build["flags"])
    visible = card["visible"][0]
    out["caught_visible"] = oracle_mod.judge(o, visible["setup"], visible["query"], buggy, fixed) == oracle_mod.CAUGHT
    out["caught_heldout"] = falsifier.catch(o, card).count(oracle_mod.CAUGHT)
    out["caught_neutral"] = falsifier.catches_neutral(o, buggy, fixed)
    return out


def evaluate(run: str) -> int:
    from phase2 import falsifier
    from refsem.run_coverage import binary_for

    binary = binary_for(falsifier.LATEST, [])
    rows = []
    for record in read_raw(run):
        rows.append(evaluate_one(record, binary))
        r = rows[-1]
        print(f"{r['card']} {r['condition']} {r['k']}: {r['verdict']}, "
              f"heldout {r['caught_heldout']}/{r['heldout']}", flush=True)
    (RESULTS / run / "evaluation.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    return 0


# ------------------------------------------------------------------ 报告

PERMUTATIONS = 100000
ALPHA = 0.05

def success(r: dict) -> bool:
    return r["verdict"] == "passed" and r["caught_heldout"] > 0


def success_query_dependent(r: dict) -> bool:
    return success(r) and not r.get("caught_neutral", False)


def permutation_p(rows: list[dict], a: str, b: str, rounds: int = PERMUTATIONS, seed: int = 20261210,
                  metric=None) -> float:
    """按任务卡分层的单侧置换检验：a 组的成功数是否高于 b 组。

    零假设：同一张卡内，成功与否和条件无关。每轮在每张卡内部打乱两组标签。
    """
    strata, observed = [], 0
    for card in sorted({r["card"] for r in rows}):
        x = [(metric or success)(r) for r in rows if r["card"] == card and r["condition"] == a]
        y = [(metric or success)(r) for r in rows if r["card"] == card and r["condition"] == b]
        if x or y:
            strata.append((len(x), int(sum(x) + sum(y)), len(x) + len(y)))
            observed += sum(x)
    rng = np.random.default_rng(seed)
    totals = np.zeros(rounds, dtype=int)
    for size, successes, n in strata:
        if successes and size:
            totals += rng.hypergeometric(successes, n - successes, size, rounds)
    return float((1 + (totals >= observed).sum()) / (1 + rounds))


def summarize(rows: list[dict]) -> dict:
    out = {}
    for c in CONDITIONS:
        group = [r for r in rows if r["condition"] == c]
        passed = [r for r in group if r["verdict"] == "passed"]
        out[c] = {
            "requests": len(group),
            "truncated": sum(r.get("truncated", False) for r in group),
            "valid": sum(bool(r["pairs"]) for r in group),
            "passed": len(passed),
            "passed_caught_visible": sum(r["caught_visible"] for r in passed),
            "success": sum(map(success, group)),
            "distinct": len({json.dumps(r["pairs"], sort_keys=True) for r in group if r["pairs"]}),
            "input_tokens": sum(r["usage"].get("prompt_tokens", 0) for r in group),
            "output_tokens": sum(r["usage"].get("completion_tokens", 0) for r in group),
            "cost": sum(r["cost"] for r in group),
        }
    return out


def render(run: str, rows: list[dict]) -> str:
    s = summarize(rows)
    cards = sorted({r["card"] for r in rows})
    total = sum(v["cost"] for v in s.values())
    out = [f"# 实验 2.1：{run}", "",
           f"重算本报告：`mingw32-make exp21-report RUN={run}`（读缓存的模型回复和评测结果）。"
           f"模型 `{MODEL}`，reasoning_effort：{'、'.join(sorted({r.get('reasoning_effort', 'default') for r in rows}))}"
           f"，max_tokens {'、'.join(map(str, sorted({r.get('max_tokens', MAX_TOKENS) for r in rows})))}。本文件由 `phase2/experiment21.py` 生成。", "",
           f"{len(rows)} 个请求，{len(cards)} 张任务卡（{'、'.join(cards)}）。", "",
           "## 结果", "",
           "| 条件 | 请求 | 输出被截断 | 格式合格 | 过证伪器 | 过且抓到原题 | **过且抓到留出题** | 不同的候选 |",
           "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for c in CONDITIONS:
        v = s[c]
        out.append(f"| {CONDITION_NAMES[c]} | {v['requests']} | {v['truncated']} | {v['valid']} | {v['passed']} | "
                   f"{v['passed_caught_visible']} | **{v['success']}** | {v['distinct']} |")
    out += ["", "## 按任务卡", "", "每格是「过且抓到留出题 / 过证伪器 / 请求数」。", "",
            "| 任务卡 | " + " | ".join(CONDITION_NAMES[c] for c in CONDITIONS) + " |",
            "| --- |" + " --- |" * len(CONDITIONS)]
    for card in cards:
        cells = []
        for c in CONDITIONS:
            g = [r for r in rows if r["card"] == card and r["condition"] == c]
            cells.append(f"{sum(map(success, g))} / {sum(r['verdict'] == 'passed' for r in g)} / {len(g)}")
        out.append(f"| {card} | " + " | ".join(cells) + " |")
    truncated = {c: s[c]["truncated"] for c in CONDITIONS}
    if len(set(truncated.values())) > 1:
        out += ["", "**注意：各条件被截断的请求数不同。**思考没结束就撞到输出上限的请求没有任何答案，"
                "这一轮不能直接比较三种条件。"]
    p_values = {b: permutation_p(rows, "card", b) for b in ("trigger", "none")}
    better = all(p < ALPHA for p in p_values.values())
    out += ["", "## 判定", "",
            f"框架文档的通过标准：给整张任务卡的组显著更高。这里定义为：按任务卡分层的单侧置换检验，"
            f"对另外两组都 p < {ALPHA}。", "",
            "| 对比 | p 值 |", "| --- | --- |"]
    out += [f"| 整张任务卡 > {CONDITION_NAMES[b]} | {p:.4f} |" for b, p in p_values.items()]
    out += ["", f"结论：**{'通过' if better else '未通过'}**。"]
    covered = {c: len({r["card"] for r in rows if r["condition"] == c and success(r)}) for c in CONDITIONS}
    out += ["", "至少有一个成功候选的任务卡数：" +
            "，".join(f"{CONDITION_NAMES[c]} {covered[c]}/{len(cards)}" for c in CONDITIONS) + "。"]
    if any("caught_neutral" in r for r in rows):
        out += ["", "## 事后分析：去掉写死的候选", "",
                "这一节是看到结果后加的，不改变上面按预定指标得出的结论。把每个成功的候选套到一个和 bug 无关的"
                f"查询上（`{NEUTRAL_QUERIES[0]}`），仍然「抓到」的算作写死：它只是把触发 bug 的 SQL 放进了模板，"
                "换什么被测查询结果都一样。", "",
                "| 条件 | 成功 | 其中写死 | 去掉写死后 |", "| --- | --- | --- | --- |"]
        for c in CONDITIONS:
            g = [r for r in rows if r["condition"] == c]
            n, kept = sum(map(success, g)), sum(map(success_query_dependent, g))
            out.append(f"| {CONDITION_NAMES[c]} | {n} | {n - kept} | {kept} |")
        adjusted = {b: permutation_p(rows, "card", b, metric=success_query_dependent) for b in ("trigger", "none")}
        out += ["", "去掉写死后的置换检验：" +
                "，".join(f"整张任务卡 > {CONDITION_NAMES[b]} p = {p:.4f}" for b, p in adjusted.items()) + "。",
                "去掉写死后仍有成功候选的任务卡数：" + "，".join(
                    f"{CONDITION_NAMES[c]} "
                    f"{len({r['card'] for r in rows if r['condition'] == c and success_query_dependent(r)})}/{len(cards)}"
                    for c in CONDITIONS) + "。"]
    verdicts = collections.Counter(r["verdict"] for r in rows)
    out += ["", "## 证伪器结论分布", "", "| 结论 | 候选数 |", "| --- | --- |"]
    out += [f"| {k} | {n} |" for k, n in verdicts.most_common()]
    invalid = collections.Counter(r["note"] for r in rows if not r["pairs"])
    if invalid:
        out += ["", "格式不合格的原因：" + "；".join(f"{k}（{n}）" for k, n in invalid.most_common()) + "。"]
    winners = [r for r in rows if success(r)]
    if winners:
        out += ["", "## 成功的候选", ""]
        for r in winners:
            out.append(f"- {r['card']}，{CONDITION_NAMES[r['condition']]}，`{r['name']}`："
                       f"抓到 {r['caught_heldout']}/{r['heldout']}"
                       + ("（写死）" if r.get("caught_neutral") else ""))
            out += [f"  - `{a}` ⇔ `{b}`" for a, b in r["pairs"]]
    out += ["", "## 费用", "", "按高峰价计算，是实际账单的上界。", "",
            "| 条件 | 输入 token | 输出 token | 费用（美元） |", "| --- | --- | --- | --- |"]
    out += [f"| {CONDITION_NAMES[c]} | {s[c]['input_tokens']} | {s[c]['output_tokens']} | {s[c]['cost']:.3f} |"
            for c in CONDITIONS]
    out += [f"| 合计 | | | {total:.3f} |", "",
            f"平均每个请求 ${total / len(rows):.4f}。" if rows else "", ""]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=("generate", "evaluate", "report"))
    ap.add_argument("--run", default="trial", help="本次运行的名字")
    ap.add_argument("--cards", nargs="+", help="任务卡 id（generate 用）")
    ap.add_argument("--per-condition", type=int, default=5, help="每张卡每种条件几个请求")
    ap.add_argument("--max-cost", type=float, default=2.0, help="费用上限（美元，按高峰价）")
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--conditions", nargs="+", choices=CONDITIONS + EXTRA_CONDITIONS, default=list(CONDITIONS),
                    help="跑哪些条件（generate 用）；默认原来的三组")
    ap.add_argument("--max-tokens", type=int, default=MAX_TOKENS, help="每个请求的输出上限（含思考）")
    ap.add_argument("--reasoning-effort", choices=("off", "low", "high", "max"),
                    help="off 关闭思考模式；不给时用接口默认值（high）")
    a = ap.parse_args(argv)
    if not re.fullmatch(r"[\w-]+", a.run):
        ap.error("--run 只能含字母、数字、下划线和连字符")
    if a.step == "generate":
        if not a.cards:
            ap.error("generate 需要 --cards")
        return generate(a.run, a.cards, a.per_condition, a.max_cost, a.jobs, a.reasoning_effort, a.max_tokens,
                        tuple(a.conditions))
    if a.step == "evaluate":
        return evaluate(a.run)
    rows = json.loads((RESULTS / a.run / "evaluation.json").read_text(encoding="utf-8"))
    path = REPO_ROOT / "reports" / f"2.1_{a.run}.md"
    path.write_text(render(a.run, rows), encoding="utf-8", newline="\n")
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
