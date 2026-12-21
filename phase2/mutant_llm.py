"""让模型按已修复 bug 的补丁，在 SQLite 最新版的热点函数里造一个同类缺陷（变异体探针的模型版）。

两种条件：
    patch  给任务卡的补丁和机制说明 + 目标函数源码，要求按同一类错误在目标函数里造一个新缺陷
    free   只给目标函数源码，要求造一个有代表性的逻辑缺陷（对照：补丁到底有没有用）

模型只写「把哪段原文改成什么」；能否编译、是否可观察、现有 oracle 能否抓到，都由 mutant_probe.py 的脚本判定。
补丁自己改过的函数不会被选作目标（否则只是把修复撤回）。留出集和任务卡的留出考题不进提示词。

    python phase2/mutant_llm.py generate --max-cost 5     # 调用接口，需要环境变量 N1N_API_KEY
    python phase2/mutant_llm.py extract                   # 从缓存的回复里取出改动，写 llm/mutants.json
    之后：python phase2/mutant_probe.py --set llm build | run | gap | report
"""
from __future__ import annotations

import argparse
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

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import yaml  # noqa: E402

from phase2 import mutant_probe as mp  # noqa: E402

API_URL = "https://api.n1n.ai/v1/chat/completions"
MODEL = "deepseek-v4.1-flash"
KEY_ENV = "N1N_API_KEY"
# 美元 / 百万 token。该网关的价格没有核实：取 deepseek-flash 高峰价（0.30 / 1.20）的 2 倍当作上界。
PRICE_IN, PRICE_OUT = 0.60, 2.40
MAX_TOKENS = 16000
MAX_PATCH_CHARS = 12000
SAMPLES_PATCH = 2     # 每（补丁，目标函数）几次
SAMPLES_FREE = 6      # 每个目标函数几次
RAW = mp.RESULT_ROOT / "llm" / "raw"
# 第二轮：再加 4 个函数（来自任务卡的「出错最密」函数和比较函数），温度调高，并把已有的改动列给模型要求别重复
EXTRA_FUNCTIONS = ["sqlite3ExprAnd", "sqlite3GenerateIndexKey", "resolveExprStep", "sqlite3ExprCompare"]
ROUND2_TEMPERATURE = 1.0
ROUND2_SAMPLES_PATCH = 1
ROUND2_SAMPLES_FREE = 4
MAX_EXCLUDED = 12
# 第三轮：专门补「现有 oracle 抓不到」的变异体。前两轮里这类变异体集中在算值的代码（表达式取值、排序输出列），
# 不在连接顺序里，所以只对算值相关的函数、只做「只给函数」的生成；关闭思考（省钱），温度 1.0，把已有改动列给模型。
ROUND3_FUNCTIONS = ["sqlite3ExprCodeTarget", "generateSortTail", "sqlite3ExprAffinity", "sqlite3ExprCodeIN",
                    "sqlite3ExprCollSeq", "selectInnerLoop", "sqlite3AtoF", "roundFunc", "sqlite3IndexAffinityStr",
                    "substExpr", "exprImpliesNotNull", "sqlite3CodeSubselect"]
ROUND3_SAMPLES = 8
ROUND3_HINT = ("Prefer a bug in how a VALUE is computed or converted (type conversion, affinity, collation, NULL "
               "handling, comparison, column selection, result ordering) over a bug in which tables are joined or "
               "which index is chosen.")
CALL3_EXTRA = {"thinking": {"type": "disabled"}}
CALL3_MAX_TOKENS = 4000

SYSTEM = ("You help evaluate database testing tools. You are given a local research copy of SQLite and you seed "
          "ONE small, realistic logic bug into it so that testing oracles can be evaluated against it. "
          "Answer only with the requested JSON block.")

FORMAT = """Reply with exactly one ```json block containing an object with these fields:
  "old": text copied verbatim from the function above (contiguous, at most 6 lines, must occur exactly once in the function),
  "new": the replacement text,
  "explanation": one or two sentences saying what is now wrong.
Constraints: the code must still compile; do not make it crash, hang or raise an error; the bug must make some SELECT
return wrong rows or wrong values. Do not touch comments, assert() or testcase() lines. Make exactly one change."""


def cost(usage: dict) -> float:
    return (usage.get("prompt_tokens", 0) * PRICE_IN + usage.get("completion_tokens", 0) * PRICE_OUT) / 1e6


def worst_case(prompt_chars: int, max_tokens: int = MAX_TOKENS) -> float:
    return (prompt_chars / 2 * PRICE_IN + max_tokens * PRICE_OUT) / 1e6   # 按每 2 个字符 1 个输入 token 估


class Budget:
    def __init__(self, limit: float, spent: float):
        self.limit, self.spent, self.reserved, self.lock = limit, spent, 0.0, threading.Lock()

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


def call_model(messages: list[dict], key: str, temperature: float | None = None, max_tokens: int = MAX_TOKENS,
               extra: dict | None = None, timeout: float = 900) -> dict:
    payload = {"model": MODEL, "messages": messages, "max_tokens": max_tokens, **(extra or {})}
    if temperature is not None:
        payload["temperature"] = temperature
    body = json.dumps(payload).encode()
    for attempt in range(3):
        req = urllib.request.Request(API_URL, data=body, headers={
            "Content-Type": "application/json", "Authorization": f"Bearer {key}"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300].replace(key, "***")
            if e.code not in (429, 500, 502, 503, 504) or attempt == 2:
                raise RuntimeError(f"HTTP {e.code}: {detail}") from None
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt == 2:
                raise RuntimeError(f"network error: {e}") from None
        time.sleep(10 * (attempt + 1))
    raise AssertionError("unreachable")


# ---------------------------------------------------------------- 材料

def load_cards() -> list[dict]:
    out = []
    for p in sorted((REPO_ROOT / "phase2" / "cards").glob("*.yaml")):
        card = yaml.safe_load(p.read_text(encoding="utf-8"))
        patch = (REPO_ROOT / card["location"]["patch"]).read_text(encoding="utf-8", errors="replace")
        out.append({"id": card["id"], "title": card["title"], "mechanism": card["mechanism"]["text"],
                    "functions": {f.split(":")[-1] for f in card["location"]["functions"]}, "patch": patch})
    return out


def function_text(src: str, masked: str, name: str) -> tuple[str, int, int]:
    lo, hi = mp.function_span(src, masked, name)
    head = src.rfind("\n\n", 0, lo) + 2           # 带上函数头（返回类型和参数）
    return src[head:hi], lo, hi


def user_prompt(condition: str, card: dict | None, fn_name: str, fn_src: str, used: list[str] | None = None,
                hint: str = "") -> str:
    target = f"## Target function `{fn_name}` (current SQLite)\n```c\n{fn_src}\n```"
    if used:
        target += ("\n\n## Edits already produced for this function (do NOT repeat them or make trivial variations; "
                   "pick a different place or a different kind of mistake)\n" + "\n".join(f"- {u}" for u in used))
    if condition == "free":
        return (f"{target}\n\nSeed one realistic logic bug in this function: a small change of the kind a "
                f"programmer could plausibly make by mistake. {hint}\n\n{FORMAT}")
    patch = card["patch"]
    if len(patch) > MAX_PATCH_CHARS:
        patch = patch[:MAX_PATCH_CHARS] + "\n... (truncated)"
    return (f"## A historical SQLite bug that was fixed\nTitle: {card['title']}\n\nMessage of the fixing commit:\n"
            f"{card['mechanism']}\n\nFix:\n```diff\n{patch}\n```\n\n{target}\n\n"
            f"Study the kind of mistake the fix removes. Then, in the target function, introduce ONE new bug of the "
            f"same kind (same mechanism, different place). Do not simply re-create the original bug.\n\n{FORMAT}")


def used_edits() -> dict[str, list[str]]:
    """第一轮得到的变异体里每个函数已经用过的改动，单行摘要。"""
    path = mp.RESULT_ROOT / "llm" / "mutants.json"
    out: dict[str, list[str]] = {}
    if path.exists():
        for m in json.loads(path.read_text(encoding="utf-8"))["mutants"]:
            one = lambda t: re.sub(r"\s+", " ", t).strip()[:110]  # noqa: E731
            out.setdefault(m["function"], []).append(f"`{one(m['old'])}` -> `{one(m['new'])}`")
    return {k: list(dict.fromkeys(v))[:MAX_EXCLUDED] for k, v in out.items()}


def plan(cards: list[dict], src: str, masked: str, round_no: int = 1) -> list[dict]:
    items = []
    used = used_edits() if round_no >= 2 else {}
    funcs = ROUND3_FUNCTIONS if round_no == 3 else (mp.FUNCTIONS + EXTRA_FUNCTIONS if round_no == 2 else mp.FUNCTIONS)
    n_free = {1: SAMPLES_FREE, 2: ROUND2_SAMPLES_FREE, 3: ROUND3_SAMPLES}[round_no]
    n_patch = 0 if round_no == 3 else (ROUND2_SAMPLES_PATCH if round_no == 2 else SAMPLES_PATCH)
    prefix = {1: "", 2: "r2__", 3: "r3__"}[round_no]
    for fn in funcs:
        fn_src, _, _ = function_text(src, masked, fn)
        for k in range(n_free):
            items.append({"stem": f"{prefix}free__{fn}__{k}", "condition": "free", "card": None, "fn": fn, "k": k,
                          "prompt": user_prompt("free", None, fn, fn_src, used.get(fn), ROUND3_HINT if round_no == 3 else "")})
        for c in cards:
            if fn in c["functions"]:
                continue                        # 补丁自己改过的函数不当目标
            for k in range(n_patch):
                items.append({"stem": f"{prefix}patch__{c['id']}__{fn}__{k}", "condition": "patch", "card": c["id"],
                              "fn": fn, "k": k, "prompt": user_prompt("patch", c, fn, fn_src, used.get(fn))})
    # 按轮次排序，万一预算不够时两组都有
    return sorted(items, key=lambda i: (i["k"], i["stem"]))


def generate(max_cost: float, jobs: int, limit: int | None, round_no: int = 1) -> int:
    key = os.environ.get(KEY_ENV)
    if not key:
        print(f"环境变量 {KEY_ENV} 没有设置", file=sys.stderr)
        return 2
    src = (mp.WORK / "sqlite3.c").read_text(encoding="utf-8", errors="surrogateescape")
    items = plan(load_cards(), src, mp.mask(src), round_no)
    RAW.mkdir(parents=True, exist_ok=True)
    spent = sum(cost(json.loads(p.read_text(encoding="utf-8"))["response"]["usage"]) for p in RAW.glob("*.json"))
    budget = Budget(max_cost, spent)
    todo = [i for i in items if not (RAW / f"{i['stem']}.json").exists()]
    if limit:
        todo = todo[:limit]
    print(f"计划 {len(items)} 个请求，待发 {len(todo)}，已花 ${spent:.3f}，上限 ${max_cost}", flush=True)
    failed: list[str] = []

    def one(item: dict) -> None:
        messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": item["prompt"]}]
        amount = worst_case(sum(len(m["content"]) for m in messages), CALL3_MAX_TOKENS if round_no == 3 else MAX_TOKENS)
        if not budget.reserve(amount):
            failed.append(f"{item['stem']}: 费用上限，跳过")
            return
        actual = 0.0
        try:
            resp = call_model(messages, key, ROUND2_TEMPERATURE if round_no >= 2 else None,
                              CALL3_MAX_TOKENS if round_no == 3 else MAX_TOKENS, CALL3_EXTRA if round_no == 3 else None)
            actual = cost(resp["usage"])
            (RAW / f"{item['stem']}.json").write_text(json.dumps(
                {"stem": item["stem"], "condition": item["condition"], "card": item["card"], "fn": item["fn"],
                 "k": item["k"], "round": round_no, "messages": messages, "response": resp}, ensure_ascii=False, indent=1) + "\n",
                encoding="utf-8", newline="\n")
            print(f"{item['stem']}: 输出 {resp['usage'].get('completion_tokens')} token, ${actual:.4f}", flush=True)
        except RuntimeError as e:
            failed.append(f"{item['stem']}: {e}")
        finally:
            budget.settle(amount, actual)

    if todo:
        one(todo[0])                            # 先发一个：密钥或模型名有问题时立刻停
        if failed:
            print("\n".join(failed), file=sys.stderr)
            return 1
        with ThreadPoolExecutor(jobs) as pool:
            list(pool.map(one, todo[1:]))
    for f in failed:
        print(f, file=sys.stderr)
    print(f"累计花费（按假定价格的上界）：${budget.spent:.4f}")
    return 1 if failed else 0


# ---------------------------------------------------------------- 取出改动

def parse_edit(text: str) -> dict | None:
    blocks = re.findall(r"```(?:json)?\s*\n(.*?)```", text or "", re.S)
    for b in reversed(blocks):
        try:
            d = json.loads(b)
        except ValueError:
            continue
        if isinstance(d, dict) and isinstance(d.get("old"), str) and isinstance(d.get("new"), str):
            return d
    return None


def locate(src: str, lo: int, hi: int, old: str, new: str) -> tuple[int, int] | str:
    """old 在函数体内必须恰好出现一次；返回 (起, 止) 或拒绝原因。"""
    if not old.strip() or old == new:
        return "空改动或没有改动"
    if old.count("\n") > 8:
        return "改动超过 8 行"
    n = src.count(old, lo, hi)
    if n != 1:
        return "原文在函数里出现 %d 次" % n
    start = src.index(old, lo, hi)
    return start, start + len(old)


def extract() -> int:
    src = (mp.WORK / "sqlite3.c").read_text(encoding="utf-8", errors="surrogateescape")
    masked = mp.mask(src)
    mutants, rejected, seen = [], [], set()
    stats = {"replies": 0, "truncated": 0}
    for path in sorted(RAW.glob("*.json")):
        rec = json.loads(path.read_text(encoding="utf-8"))
        stats["replies"] += 1
        choice = rec["response"]["choices"][0]
        if choice.get("finish_reason") == "length":
            stats["truncated"] += 1
        edit = parse_edit(choice["message"].get("content"))
        if edit is None:
            rejected.append({"stem": rec["stem"], "why": "回复里没有可解析的改动"})
            continue
        lo, hi = mp.function_span(src, masked, rec["fn"])
        loc = locate(src, lo, hi, edit["old"], edit["new"])
        if isinstance(loc, str):
            rejected.append({"stem": rec["stem"], "why": loc})
            continue
        key = (loc, edit["new"])
        if key in seen:
            rejected.append({"stem": rec["stem"], "why": "和已有变异体重复"})
            continue
        seen.add(key)
        mutants.append({"id": rec["stem"], "function": rec["fn"], "op": rec["condition"], "card": rec["card"],
                        "line": src.count("\n", 0, loc[0]) + 1, "start": loc[0], "end": loc[1], "new": edit["new"],
                        "old": edit["old"], "context": edit.get("explanation", "")[:200]})
    out = mp.RESULT_ROOT / "llm"
    out.mkdir(parents=True, exist_ok=True)
    (out / "mutants.json").write_text(json.dumps({"summary": {"extract": stats, "rejected": rejected},
                                                  "mutants": mutants}, ensure_ascii=False, indent=1), encoding="utf-8")
    from collections import Counter
    print(f"回复 {stats['replies']} 条（截断 {stats['truncated']}），取出变异体 {len(mutants)} 个，"
          f"拒收 {len(rejected)} 个：{dict(Counter(r['why'].split('出现')[0] for r in rejected))}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="stage", required=True)
    g = sub.add_parser("generate", help="调用接口（回复缓存，已有的不重发）")
    g.add_argument("--max-cost", type=float, default=5.0, help="费用上限（美元，按假定价格）")
    g.add_argument("--jobs", type=int, default=8)
    g.add_argument("--limit", type=int, help="只发前 N 个请求（冒烟用）")
    g.add_argument("--round", type=int, choices=[1, 2, 3], default=1,
                   help="2 = 第二轮：多 4 个函数、温度 1.0、把第一轮已有的改动列给模型要求别重复；"
                        "3 = 第三轮：只做算值相关的 12 个函数、只给函数、关闭思考，专补现有 oracle 抓不到的变异体")
    sub.add_parser("extract", help="从缓存的回复里取出改动")
    a = ap.parse_args(argv)
    mp.use_set("llm")
    return generate(a.max_cost, a.jobs, a.limit, a.round) if a.stage == "generate" else extract()


if __name__ == "__main__":
    sys.exit(main())
