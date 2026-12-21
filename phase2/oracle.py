"""oracle 模板的格式、实例化和在一道考题上的判定。

一个 oracle 是若干对 (lhs, rhs) 查询模板，要求两边结果的多重集相同。
一道考题是 (建库语句, 一条查询)。判定一律靠执行比较：

    caught          修复版上关系成立，出错版上不成立
    no_divergence   出错版上关系也成立（看不出这个 bug）
    false_alarm     修复版上关系就不成立（oracle 的说法在这里不对）
    not_applicable  查询切不出模板需要的槽位，或实例化后的查询执行报错
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from phase2.query_parts import mask, split_query
from tools import canon
from tools.run_sql import run_sql, split_statements

HERE = Path(__file__).resolve().parent
SLOTS = ("cols", "from", "p")
# CLI 里能读写文件或加载代码的函数。候选可能来自模型输出，一律不许出现。
_FORBIDDEN = re.compile(r"\b(load_extension|writefile|readfile|edit|zipfile|fsdir|sqlar_\w+)\b", re.I)
CAUGHT, NO_DIVERGENCE, FALSE_ALARM, NOT_APPLICABLE = "caught", "no_divergence", "false_alarm", "not_applicable"


@dataclass(frozen=True)
class Oracle:
    name: str
    pairs: tuple[tuple[str, str], ...]


class InvalidOracle(ValueError):
    pass


def check_query(sql: str) -> str:
    """要求是单条只读查询；返回压成一行的文本。"""
    one_line = " ".join(line.strip() for line in sql.strip().rstrip(";").split("\n"))
    masked = mask(one_line)
    if "--" in one_line and "--" not in masked:
        raise InvalidOracle("line comments are not allowed")
    if not re.match(r"(SELECT|WITH|VALUES)\b", one_line, re.I):
        raise InvalidOracle("each side must be a SELECT query")
    if ";" in masked or len(split_statements(one_line + ";")) != 1:
        raise InvalidOracle("each side must be a single statement")
    if _FORBIDDEN.search(one_line):
        raise InvalidOracle("query uses a function that touches files or loads code")
    return one_line


def parse_oracle(data: dict) -> Oracle:
    try:
        pairs = tuple((str(p["lhs"]), str(p["rhs"])) for p in data["pairs"])
        name = str(data["name"])
    except (KeyError, TypeError) as e:
        raise InvalidOracle(f"missing field: {e}") from None
    if not pairs:
        raise InvalidOracle("no query pairs")
    for side in (s for pair in pairs for s in pair):
        unknown = set(re.findall(r"\{(\w+)\}", side)) - set(SLOTS)
        if unknown:
            raise InvalidOracle(f"unknown slot: {sorted(unknown)}")
    return Oracle(name, pairs)


def load_oracles(path: Path = HERE / "oracles.yaml") -> list[Oracle]:
    return [parse_oracle(o) for o in yaml.safe_load(path.read_text(encoding="utf-8"))["oracles"]]


def fill(template: str, slots: dict[str, str]) -> str | None:
    """缺槽位时返回 None。"""
    needed = set(re.findall(r"\{(\w+)\}", template))
    if not needed <= set(slots):
        return None
    return re.sub(r"\{(\w+)\}", lambda m: slots[m.group(1)], template)


def instantiate(oracle: Oracle, slots: dict[str, str]) -> list[tuple[str, str]]:
    out = []
    for lhs, rhs in oracle.pairs:
        a, b = fill(lhs, slots), fill(rhs, slots)
        if a is not None and b is not None:
            try:
                out.append((check_query(a), check_query(b)))
            except InvalidOracle:
                continue
    return out


def holds(binary: str, setup: list[str], pair: tuple[str, str]) -> bool | None:
    """关系在这个二进制上是否成立；任一边报错、超时或崩溃时返回 None。"""
    r = run_sql(binary, [*setup, *pair])
    n = len(setup)
    if r.timed_out or (r.returncode or 0) < 0 or r.errors[n] or r.errors[n + 1]:
        return None
    return sorted(canon.rows(r.per_statement[n])) == sorted(canon.rows(r.per_statement[n + 1]))


def judge(oracle: Oracle, setup: list[str], query: str, buggy: str, fixed: str) -> str:
    parts = split_query(query)
    if parts is None:
        return NOT_APPLICABLE
    outcomes = []
    for pair in instantiate(oracle, parts.slots()):
        on_fixed = holds(fixed, setup, pair)
        if on_fixed is None:
            continue
        if not on_fixed:
            outcomes.append(FALSE_ALARM)
            continue
        on_buggy = holds(buggy, setup, pair)
        if on_buggy is None:
            continue
        outcomes.append(NO_DIVERGENCE if on_buggy else CAUGHT)
    for verdict in (CAUGHT, FALSE_ALARM, NO_DIVERGENCE):
        if verdict in outcomes:
            return verdict
    return NOT_APPLICABLE
