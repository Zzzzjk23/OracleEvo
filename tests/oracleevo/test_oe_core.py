"""Records, preconditions, dispatch, memory and providers. No archived build is needed here."""
import ast
import json
import os
from pathlib import Path

import pytest

from oracleevo import common as c
from oracleevo import config, pre, specs
from oracleevo.fast import dispatch, execute
from oracleevo.memory import State
from oracleevo.slow import population, providers, synthesize

FIXTURE = {x["id"]: x for x in c.read_json(c.FIXTURES)["cases"]}


# ---------------------------------------------------------------- records
def test_fixture_copy_is_identical():
    given = c.REPO_ROOT / "docs" / "OracleEvo_V1_E2E_Fixtures.json"
    assert json.loads(given.read_text(encoding="utf-8")) == c.read_json(c.FIXTURES)


@pytest.mark.parametrize("sample, key", [("A", "seed_template"), ("A", "recorded_proposal"), ("B", "template")])
def test_template_ids_equal_the_archive(sample, key):
    x = FIXTURE[sample][key]
    spec = specs.make_spec("x", x["lhs"], x["rhs"])
    assert (spec["exact_id"], spec["struct_id"]) == (x["exact_id"], x["struct_id"])


def test_a_narrower_precondition_is_a_revision_not_a_structure():
    a, b = (specs.make_spec("x", "SELECT {cols} FROM {from}", "SELECT * FROM (SELECT {cols} FROM {from})", p) for p in ([], ["row_projection"]))
    assert a["exact_id"] == b["exact_id"] and a["struct_id"] == b["struct_id"] and a["revision"] != b["revision"]


def test_input_id_ignores_where_the_input_came_from():
    a, b = (specs.work_item("t", ref, "h", {"cols": "a", "from": "t"}, src, q) for ref, src, q in (("x", "archived", "q1"), ("y", "generated", None)))
    assert a["input_id"] == b["input_id"]
    assert a["input_id"] != specs.work_item("t", "x", "h", {"cols": "a", "from": "t", "p": "1"}, "archived")["input_id"]


def test_the_five_base_relations_are_separate():
    base = specs.base_specs()
    assert [s["name"] for s in base] == ["TLP", "NoREC", "EET#0", "EET#1", "EET#2"]
    assert len({s["revision"] for s in base}) == 5


# ---------------------------------------------------------------- preconditions
@pytest.mark.parametrize("slots, rules, failing", [
    ({"cols": "a", "from": "t", "p": "a=1"}, [], None),
    ({"cols": "a", "from": "t"}, ["predicate_present"], "predicate_present"),
    ({"cols": "random()", "from": "t", "p": "1"}, [], "deterministic"),
    ({"cols": "count(*)", "from": "t", "p": "1"}, ["row_projection"], "row_projection"),
])
def test_preconditions(slots, rules, failing):
    assert pre.check(pre.normalize(rules), slots) == failing


def test_unknown_precondition_is_refused():
    with pytest.raises(ValueError):
        pre.normalize(["always_true"])


# ---------------------------------------------------------------- dispatch
def small_pool(n=6, version=0):
    texts = [("SELECT {cols} FROM {from} WHERE {p}", f"SELECT {{cols}} FROM {{from}} WHERE ({{p}}) AND {i}<9") for i in range(n)]
    members = [population.member(specs.make_spec(f"r{i}", *t, ["predicate_present"]), False, version) for i, t in enumerate(texts)]
    return population.snapshot(version, None, members, "test")


def item(p="a=1"):
    return specs.work_item("t", "r", "h", {"cols": "a", "from": "t", **({"p": p} if p else {})}, "test")


def test_every_member_has_one_row_and_the_budget_holds():
    got = dispatch.plan(item(), small_pool(), 1, 3)
    assert len(got) == 6 and sum(d["decision"] == "selected" for d in got) == 3
    assert {d["reason"] for d in got if d["decision"] != "selected"} == {"budget_skip"}


def test_missing_predicate_is_not_hidden():
    assert {d["decision"] for d in dispatch.plan(item(None), small_pool(), 1, 3)} == {"missing_slot"}


def test_a_new_member_gets_the_exploration_slot():
    pool = small_pool()
    fresh = population.member(specs.make_spec("new", "SELECT {cols} FROM {from} WHERE {p}", "SELECT {cols} FROM {from} WHERE +({p})", ["predicate_present"]), False, 1)
    pool = population.snapshot(1, 0, [*pool["members"], fresh], "test")
    roles = {d["spec"]["revision"]: d["role"] for d in dispatch.plan(item(), pool, 1, 3)}
    assert roles[fresh["revision"]] is not None


@pytest.mark.parametrize("left, right, want", [
    (("ok", "a", 1), ("ok", "a", 1), "equal"), (("ok", "a", 1), ("ok", "b", 1), "alarm"), (("sql_error", "", 0), ("ok", "b", 1), "execution_error"), (("timeout", "", 0), ("ok", "b", 1), "unknown")])
def test_compare_never_calls_a_failure_equal(left, right, want):
    assert execute.compare(left, right) == want


# ---------------------------------------------------------------- memory
IDENT = dict(run_id="r", arm="x", seed=1, config_digest="c", build_digest="b")


def test_an_event_is_written_once_and_keeps_its_parents(tmp_path):
    st = State(tmp_path / "s.sqlite", IDENT)
    a = st.event("review", "k", dict(n=1))
    assert st.event("review", "k", dict(n=2), ["other"]) == a
    b = st.event("gap_open", "g", {}, [a])
    got = st.events()
    assert [e["payload"] for e in got] == [{"n": 1}, {}] and got[1]["parent_ids"] == [a] and got[1]["event_id"] == b
    assert all(e["run_id"] == "r" and e["config_digest"] == "c" for e in got)


def test_a_failed_transaction_leaves_nothing(tmp_path):
    st = State(tmp_path / "s.sqlite", IDENT)
    with pytest.raises(RuntimeError), st.tx():
        st.event("x", "1", {})
        with st.tx():
            st.put("gaps", "g", {})
        raise RuntimeError
    assert not st.events() and not st.rows("gaps")


def test_costs_are_not_billed_twice(tmp_path):
    st = State(tmp_path / "s.sqlite", IDENT)
    for _ in range(2):
        st.charge("batch-1", "fast", sql=10)
    assert st.spent("sql") == 10


def test_another_configuration_cannot_continue_a_run(tmp_path):
    State(tmp_path / "s.sqlite", IDENT).close()
    with pytest.raises(ValueError):
        State(tmp_path / "s.sqlite", {**IDENT, "config_digest": "other"})


def test_readers_cannot_write(tmp_path):
    State(tmp_path / "s.sqlite", IDENT).close()
    st = State(tmp_path / "s.sqlite", readonly=True)
    with pytest.raises(Exception, match="readonly"):
        st.event("x", "1", {})


# ---------------------------------------------------------------- answers and providers
def answer(*pairs, **extra):
    return json.dumps(dict(candidates=[dict(name="n", pairs=[dict(lhs=a, rhs=b)], relation="bag_equal", pre=[], **extra) for a, b in pairs]))


@pytest.mark.parametrize("content, want", [
    ("not json", ["unparseable"] * 3), ('{"x": 1}', ["bad_schema"] * 3), (None, ["unparseable"] * 3),
    (answer(("SELECT 1", "SELECT 1")), ["ok", "missing", "missing"]), ("```json\n" + answer(("a", "b"), ("a", "b"), ("a", "b"), ("a", "b")) + "\n```", ["ok"] * 3)])
def test_an_answer_always_fills_the_fixed_number_of_slots(content, want):
    assert [s["parse_status"] for s in synthesize.parse_answer(content, 3)] == want


@pytest.mark.parametrize("finish, want", [("length", "cut_off"), ("stop", "unparseable")])
def test_a_cut_off_answer_is_named_as_such(monkeypatch, finish, want):
    monkeypatch.setattr(synthesize, "context_for", lambda card, view: {})
    monkeypatch.setattr(synthesize, "request_for", lambda *a: dict(request_id="rq_1", visible=dict(splits=["train"])))

    class Cut:
        def ask(self, request):
            return dict(status="received", content="", finish_reason=finish)
    out, _, _ = synthesize.slots_for(dict(gap_id="g"), dict(round=0, switches=dict(llm="iterative")), dict(slots=dict(llm=3)), Cut(), set())
    assert [x["reason"] for x in out] == [want] * 3


LIVE = dict(kind="live", max_requests=2, params=dict(url="http://invalid", key_env="OE_TEST_KEY", model="m", max_tokens=10, timeout_seconds=1))


def ask(tmp_path, cfg, send, rid="rq_1"):
    return providers.Provider(cfg, tmp_path, send).ask(dict(request_id=rid, prompt="p", prompt_sha256=c.digest("prompt", "p"), match={}))


def ok_body(*_):
    return 200, dict(model="m", choices=[dict(message=dict(content="hello"), finish_reason="stop")], usage=dict(prompt_tokens=5, completion_tokens=7)), "ok"


def test_an_answer_on_disk_is_not_bought_again(tmp_path, monkeypatch):
    monkeypatch.setenv("OE_TEST_KEY", "secret-value")
    calls = []

    def send(*a):
        calls.append(a)
        return ok_body()
    first, second = ask(tmp_path, LIVE, send), ask(tmp_path, LIVE, send)
    assert first == second and len(calls) == 1 and first["usage"] == dict(input_tokens=5, output_tokens=7)
    assert all("secret-value" not in p.read_text(encoding="utf-8") for p in tmp_path.rglob("*") if p.is_file())


def test_an_unclear_delivery_is_final(tmp_path, monkeypatch):
    monkeypatch.setenv("OE_TEST_KEY", "k")
    calls = []

    def send(*a):
        calls.append(a)
        return None, None, "read_timeout"
    assert ask(tmp_path, LIVE, send)["status"] == "unknown" and ask(tmp_path, LIVE, send)["status"] == "unknown" and len(calls) == 1


def test_a_request_sent_before_a_crash_is_not_repeated(tmp_path, monkeypatch):
    monkeypatch.setenv("OE_TEST_KEY", "k")
    c.write_json(tmp_path / "requests" / "rq_1.sent", {})
    got = ask(tmp_path, LIVE, lambda *a: pytest.fail("sent again"))
    assert got["status"] == "unknown" and got["delivered"] is True


def test_the_request_limit_and_a_missing_key_block(tmp_path, monkeypatch):
    monkeypatch.delenv("OE_TEST_KEY", raising=False)
    assert ask(tmp_path, LIVE, ok_body)["status"] == "blocked_provider"
    monkeypatch.setenv("OE_TEST_KEY", "k")
    for i in (2, 3):
        assert ask(tmp_path, LIVE, ok_body, f"rq_{i}")["status"] == "received"
    assert ask(tmp_path, LIVE, ok_body, "rq_4")["status"] == "blocked_budget"


def test_import_mode_stops_and_checks_the_prompt(tmp_path):
    cfg = dict(kind="import")
    with pytest.raises(providers.AwaitingImport):
        ask(tmp_path, cfg, None)
    c.write_json(tmp_path / "imports" / "rq_1.json", dict(request_id="rq_1", prompt_sha256="wrong", content="x"))
    with pytest.raises(ValueError):
        ask(tmp_path, cfg, None)
    c.write_json(tmp_path / "imports" / "rq_1.json", dict(request_id="rq_1", prompt_sha256=c.digest("prompt", "p"), content="x"))
    assert ask(tmp_path, cfg, None)["status"] == "received"


# ---------------------------------------------------------------- configuration and isolation
def test_configuration_refuses_typos_and_recorded_answers_in_a_pilot():
    with pytest.raises(config.ConfigError):
        config.merge(config.DEFAULTS, {"fast": {"max_relation": 3}})
    with pytest.raises(config.ConfigError):
        config.check(config.merge(config.DEFAULTS, {"mode": "pilot", "provider": {"kind": "recorded", "recorded": "x"}}))
    with pytest.raises(config.ConfigError):
        config.check(config.merge(config.DEFAULTS, {"mode": "replay", "provider": {"kind": "recorded", "recorded": "x", "by_order": True}}))


@pytest.mark.parametrize("name", ["replay", "pilot", "current", "compare"])
def test_shipped_configurations_load_and_hold_no_key(name):
    cfg = config.load(c.CONFIGS / f"{name}.yaml")
    key = os.environ.get("N1N_API_KEY")
    assert cfg["mode"] == name and (not key or key not in (c.CONFIGS / f"{name}.yaml").read_text(encoding="utf-8"))


def words(path: Path) -> set:
    """Names, attributes, imports and string constants of a module, without its docstrings."""
    tree, docs = ast.parse(path.read_text(encoding="utf-8")), set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef)) and ast.get_docstring(n) is not None:
            docs.add(id(n.body[0].value))
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
            out.add(n.value)
        elif isinstance(n, ast.Name):
            out.add(n.id)
        elif isinstance(n, ast.Attribute):
            out.add(n.attr)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            out |= {a.name for a in n.names} | {getattr(n, "module", None) or ""}
    return out


def test_only_the_harness_reads_the_fixture():
    """The scheduler, the slow loop and the release code must not know the expected answers."""
    allowed = {"oracleevo/common.py", "oracleevo/__main__.py", "oracleevo/doctor.py", "oracleevo/verify.py"}
    checked = 0
    for p in c.PACKAGE.rglob("*.py"):
        name = c.rel(p)
        if not name.startswith("oracleevo/harness/") and name not in allowed:
            got = words(p)
            assert "FIXTURES" not in got and not any(w == "harness" or w.startswith("harness.") or "fixtures/" in w for w in got), name
            checked += 1
    assert checked > 20


def test_the_fast_loop_never_opens_private_files():
    for p in (c.PACKAGE / "fast").glob("*.py"):
        assert not words(p) & {"registry", "private", "reference", "registry.json", "bug_id", "family_id"}, p.name


def test_every_confirmed_error_gets_a_witness_whatever_the_limit():
    from oracleevo.audit.review import witness_rows
    rows = [dict(target_handle=t, oracle_revision=o, resolution="true_error", n=(t, o, i)) for t in "abcdefg" for o in "xyz" for i in range(2)]
    rows += [dict(target_handle="a", oracle_revision="x", resolution=k, n=k) for k in ("shared_error", "false_alarm")]
    got = witness_rows(rows, 2)
    assert [r["n"] for r in got] == [*((t, "x", 0) for t in "abcdefg"), "false_alarm", ("a", "y", 0), ("a", "z", 0)]


# ---------------------------------------------------------------- admission rules
def passed_one(name, rhs):
    s = specs.make_spec(name, "SELECT {cols} FROM {from} WHERE {p}", rhs)
    return s["revision"], dict(spec=s, validation_id="v-" + name, median_ms=1.0)


def test_only_the_reuse_baseline_enters_on_training_gain():
    from oracleevo.slow import population
    pool = dict(version=0, members=[])
    (a, pa), (b, pb), (d, pd) = (passed_one(n, f"SELECT {{cols}} FROM {{from}} WHERE ({{p}}) AND {i}") for i, n in enumerate("abd", 1))
    train, dev, fam = {a: {"t1"}, b: {"t1"}, d: {"t2"}}, {a: set(), b: set(), d: set()}, dict(t1="f", t2="g")

    def go(gate, cap=9):
        members, decisions, _ = population.choose_release(pool, [pa, pb, pd], train, dev, {}, fam, cap, gate=gate)
        return {m["revision"] for m in members}, [x["reason"] for x in decisions]
    assert go("dev") == (set(), ["no new development target"] * 3)
    assert go("train") == ({a, d}, ["adds training targets", "no new training target", "adds training targets"])
    assert go("train", cap=1) == ({a}, ["adds training targets", "no new training target", "pool is full"])


def test_one_input_counts_once_for_the_shadow_threshold(monkeypatch):
    from oracleevo.slow import validate
    spec = specs.make_spec("x", "SELECT {cols} FROM {from}", "SELECT {cols} FROM {from} WHERE 1")
    items = [dict(input_id=f"i{n}", target_handle="h") for n in range(20)]
    monkeypatch.setattr(validate.execute, "run_items", lambda xs, *a, **k: [dict(input_id=x["input_id"], setup_hash="s" + x["input_id"][-1], decision="equal", duration_ms=1.0) for x in xs])
    monkeypatch.setattr(validate.review, "review_rows", lambda *a, **k: [])
    cfg = dict(shadow_min_inputs=32, shadow_min_states=2)

    def go(xs, prior=None):
        return validate.shadow(spec, xs, {"h": dict(target={})}, None, None, cfg, 1, "b", prior)[0]
    one = go(items)
    prior = dict(inputs=one["comparable_inputs"], states=one["states"])
    assert (one["ok"], one["comparable"]) == (None, 20)
    assert (go(items, prior)["ok"], go([], prior)["ok"]) == (None, None)                    # the same inputs again, or none at all
    more = go([dict(x, input_id="n" + x["input_id"]) for x in items], prior)
    assert (more["ok"], more["comparable"]) == (True, 40)


@pytest.mark.parametrize("code, category, want", [(503, "http_retryable", "unknown"), (500, "http_retryable", "unknown"), (429, "http_retryable", "failed"), (None, "broken", "unknown"), (400, "http_fatal", "failed")])
def test_a_server_error_is_an_unclear_delivery(tmp_path, monkeypatch, code, category, want):
    monkeypatch.setenv("OE_TEST_KEY", "k")
    calls = []
    got = ask(tmp_path, LIVE, lambda *a: calls.append(1) or (code, None, category))
    again = ask(tmp_path, LIVE, lambda *a: calls.append(1) or (code, None, category))
    assert got["status"] == again["status"] == want and len(calls) == 1


# ---------------------------------------------------------------- selection over all training errors
def test_the_portfolio_takes_the_largest_increment_then_the_least_covered():
    from oracleevo.slow.tasks import portfolio_order
    cover = dict(a={"t1", "t2", "t3"}, b={"t1", "t2", "t3"}, c={"t4"}, d={"t3", "t4"}, e=set(), f={"t9"})
    cost = dict(a=3, b=2, c=1, d=1, e=1, f=1)
    every = lambda r: True  # noqa: E731
    assert portfolio_order(cover, [{"t9"}], cost, 2, every) == ["b", "d"]                 # equal increments: the cheaper one
    # Nothing new is left after two picks. Then errors that few relations catch count most.
    assert portfolio_order(cover, [{"t9"}], cost, 9, every) == ["b", "d", "a", "c", "f"]
    assert portfolio_order(cover, [{"t9"}], cost, 2, lambda r: r != "b") == ["a", "d"]     # a false relation is passed over
    assert portfolio_order({}, [], {}, 3, every) == []


def test_a_build_is_started_from_a_verified_copy(tmp_path, monkeypatch):
    if os.name != "posix":
        pytest.skip("only the container copies builds")
    tool = c.REPO_ROOT / "builds" / "_oracleevo" / "scratch" / "stage_test_tool"
    tool.parent.mkdir(parents=True, exist_ok=True)
    tool.write_text("#!/bin/sh\necho one\n")
    tool.chmod(0o755)
    build = dict(binary=c.rel(tool), sha256=c.sha256_file(tool))
    path = c.program(build)
    assert path != str(tool) and c.sha256_file(path) == build["sha256"]
    with pytest.raises(ValueError):
        c.program(dict(build, sha256="0" * 64))
    tool.unlink()


def test_a_crash_leaves_no_core_dump():
    if os.name != "posix":
        pytest.skip("core dumps are a matter of the container")
    import subprocess
    import sys
    import time
    start = time.monotonic()
    got = subprocess.run([sys.executable, "-c", "import resource,os;print(resource.getrlimit(resource.RLIMIT_CORE)[0],flush=True);os.abort()"], capture_output=True, text=True)
    assert got.stdout.strip() == "1" and got.returncode == -6 and time.monotonic() - start < 2
