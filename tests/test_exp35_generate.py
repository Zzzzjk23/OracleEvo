"""OracleEvo 3.5 generate / import / status. No network and no API key."""
import csv
import io
import json
import socket
import urllib.error
import urllib.request

import pytest

from phase3.exp35 import common as c
from phase3.exp35 import generate


class Resp:
    def __init__(self, status, raw):
        self.status, self._raw = status, raw

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class Script:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def __call__(self, payload, key, timeout):
        self.calls.append((payload, key, timeout))
        if not self.results:
            raise AssertionError("send called with no scripted result")
        return self.results.pop(0)


def candidate(name, lhs="select {cols} from {from}", rhs="select {cols} from {from}"):
    return {"name": name, "pairs": [{"lhs": lhs, "rhs": rhs}]}


def five(tag):
    return json.dumps({"candidates": [candidate(f"{tag}{i}", rhs=f"select {{cols}} from {{from}} /*{tag}{i}*/")
                                      for i in range(5)]}, ensure_ascii=False)


def make_req(fold, rep, arm, prompt, seed=11):
    params = {k: v for k, v in c.FROZEN["model"].items()
              if k not in ("key_env", "price_usd_per_mtok", "max_cost_usd")}
    params["seed"] = seed
    return {"protocol": c.PROTOCOL, "request_id": c.request_id(fold, rep, arm), "fold": fold, "rep": rep,
            "arm": arm, "order_index": 0, "plan_seed": seed, "api_seed": seed, "history": {},
            "prompt": prompt, "prompt_sha256": c.sha256_text(prompt),
            "messages": [{"role": "user", "content": prompt}], "params": params,
            "params_hash": c.digest(params)}


def stage(tmp, reqs, code_hash=None):
    results, private = tmp / "results", tmp / "build" / "private"
    (private / "requests").mkdir(parents=True)
    results.mkdir()
    todo, prompts, hashes = [], {}, {}
    index = []
    for i, req in enumerate(reqs):
        req["order_index"] = i
        rid = req["request_id"]
        index.append(rid)
        c.atomic_write_json(private / "requests" / f"{rid}.json", req)
        prompts[rid] = req["prompt_sha256"]
        hashes[rid] = req["params_hash"]
        todo.append({"order_index": i, "request_id": rid, "fold": req["fold"], "rep": req["rep"],
                     "arm": req["arm"], "prompt_sha256": req["prompt_sha256"],
                     "prompt_bytes": len(req["prompt"].encode()), "est_tokens": 8, "status": "planned"})
    c.atomic_write_json(private / "request_index.json", index)
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=list(todo[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(todo)
    (results / "todo.csv").write_text(buf.getvalue(), encoding="utf-8", newline="\n")
    rel = "phase3/exp35/common.py"
    c.atomic_write_json(results / "freeze0.json", {
        "protocol": c.PROTOCOL, "created_utc": "2026-01-01T00:00:00+00:00", "prompts": prompts,
        "params_hash": hashes, "model": c.FROZEN["model"], "budget": c.FROZEN["token_budget"],
        "code": {rel: code_hash if code_hash is not None else c.sha256_file(c.REPO_ROOT / rel)}})
    return results, private, ["--results-dir", str(results), "--build-dir", str(tmp / "build")]


def write_receipt(path, rid, content, pin=10, pout=20, model="snap-model"):
    c.atomic_write_json(path, {
        "request_id": rid, "http_status": 200, "received_utc": "2026-01-01T00:00:00+00:00",
        "latency_ms": 15, "body": {"model": model, "choices": [{"message": {"role": "assistant", "content": content}}],
                                   "usage": {"prompt_tokens": pin, "completion_tokens": pout}}})


def api_body(content, pin=10, pout=20, model="snap-model"):
    return {"model": model, "choices": [{"message": {"role": "assistant", "content": content}}],
            "usage": {"prompt_tokens": pin, "completion_tokens": pout}}


def import_content(tmp, content):
    req = make_req(0, 0, "M0", "prompt-a", seed=4)
    results, private, argv = stage(tmp, [req])
    folder = tmp / "offline"
    folder.mkdir()
    write_receipt(folder / f"{req['request_id']}.json", req["request_id"], content)
    assert generate.main_import([str(folder), *argv]) == 0
    return req, results, c.read_jsonl(results / "slots.jsonl"), c.read_jsonl(results / "requests.jsonl")


def statuses(slots):
    return [row["parse_status"] for row in slots]


def test_parse_few_and_import(tmp_path):
    content = json.dumps({"candidates": [candidate("a"), candidate("b")]})
    direct = generate.parse_slots(content)
    assert statuses(direct) == ["ok", "ok", "missing", "missing", "missing"]
    assert direct[0]["name"] == "a" and direct[1]["rhs"].startswith("select")
    _req, results, slots, ledger = import_content(tmp_path, content)
    assert statuses(slots) == ["ok", "ok", "missing", "missing", "missing"]
    assert ledger[0]["status"] == "received"
    assert not (results / "freeze1.json").exists()


def test_parse_extra(tmp_path):
    content = json.dumps({"candidates": [candidate(str(i)) for i in range(7)]})
    direct = generate.parse_slots(content)
    assert statuses(direct) == ["ok"] * 5
    assert [row["name"] for row in direct] == ["0", "1", "2", "3", "4"]
    assert all(row["flags"] == "extra=7" for row in direct)
    _req, _results, slots, _ledger = import_content(tmp_path, content)
    assert [row["name"] for row in slots] == ["0", "1", "2", "3", "4"]
    assert all("extra=7" in row["flags"].split(";") for row in slots)


def test_parse_unparseable(tmp_path):
    assert statuses(generate.parse_slots("not json")) == ["unparseable"] * 5
    assert statuses(generate.parse_slots(None)) == ["unparseable"] * 5
    _req, _results, slots, ledger = import_content(tmp_path, "this is not json")
    assert statuses(slots) == ["unparseable"] * 5
    assert ledger[0]["status"] == "received"


def test_parse_fenced(tmp_path):
    inner = json.dumps({"candidates": [candidate(str(i)) for i in range(5)]})
    content = "```json\n" + inner + "\n```"
    direct = generate.parse_slots(content)
    assert statuses(direct) == ["ok"] * 5
    assert all(row["flags"] == "fenced" for row in direct)
    _req, _results, slots, _ledger = import_content(tmp_path, content)
    assert statuses(slots) == ["ok"] * 5
    assert all(row["flags"] == "fenced" for row in slots)


def test_parse_pairs_len(tmp_path):
    item = {"name": "a", "pairs": [{"lhs": "x", "rhs": "y"}, {"lhs": "x", "rhs": "z"}]}
    content = json.dumps({"candidates": [item]})
    direct = generate.parse_slots(content)
    assert direct[0]["parse_status"] == "bad_item"
    assert "pairs_len=2" in direct[0]["flags"].split(";")
    assert statuses(direct[1:]) == ["missing"] * 4
    _req, _results, slots, _ledger = import_content(tmp_path, content)
    assert slots[0]["parse_status"] == "bad_item" and "pairs_len=2" in slots[0]["flags"].split(";")


def test_missing_name_still_ok():
    rows = generate.parse_slots(json.dumps({"candidates": [{"pairs": [{"lhs": "L", "rhs": "R"}]}]}))
    assert rows[0]["parse_status"] == "ok" and rows[0]["name"] == ""
    assert "missing_name" in rows[0]["flags"].split(";")


def test_refused_then_ok(tmp_path, monkeypatch):
    req = make_req(0, 0, "M1", "one", seed=5)
    results, private, argv = stage(tmp_path, [req])
    content = "```json\n" + five("ok") + "\n```"
    script = Script([(None, None, "refused"), (200, api_body(content), "ok")])
    monkeypatch.setattr(generate, "send", script)
    assert generate.main_generate(argv) == 0
    assert len(script.calls) == 2
    assert script.calls[0][1] == "" and script.calls[0][2] == c.FROZEN["model"]["timeout_seconds"]
    payload = script.calls[0][0]
    assert list(payload) == ["model", "messages", "temperature", "top_p", "max_tokens", "thinking", "seed"]
    assert payload["messages"] == req["messages"] and payload["seed"] == 5
    assert payload["thinking"] == {"type": "disabled"} and "provider" not in payload
    ledger = c.read_jsonl(results / "requests.jsonl")
    assert ledger[0]["status"] == "received" and ledger[0]["attempts"] == 2
    assert ledger[0]["transport_errors"] == ["refused"]
    assert statuses(c.read_jsonl(results / "slots.jsonl")) == ["ok"] * 5
    assert all(row["flags"] == "fenced" for row in c.read_jsonl(results / "slots.jsonl"))
    assert (private / "responses" / f"{req['request_id']}.json").is_file()
    with (results / "todo.csv").open(encoding="utf-8", newline="") as handle:
        assert list(csv.DictReader(handle))[0]["status"] == "received"


@pytest.mark.parametrize("first", [{}, {"choices": []}])
def test_200_without_choices_retries_and_counts_usage(tmp_path, monkeypatch, first):
    req = make_req(0, 0, "M1", "one", seed=5)
    results, _, argv = stage(tmp_path, [req])
    bodies = iter([dict(first, usage=dict(prompt_tokens=7, completion_tokens=3)), api_body(five("ok"))])
    calls = []

    def fake_open(request, timeout):
        calls.append(request.data)
        return Resp(200, json.dumps(next(bodies)).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_open)
    send = generate.send
    monkeypatch.setattr(generate, "send", lambda payload, key, timeout: send(payload, "test-key", timeout))
    assert generate.main_generate(argv) == 0
    assert len(calls) == 2 and calls[0] == calls[1]
    row, = c.read_jsonl(results / "requests.jsonl")
    assert row["request_id"] == req["request_id"] and row["status"] == "received"
    assert row["attempts"] == 2 and row["transport_errors"] == ["http_retryable"]
    assert (row["input_tokens"], row["output_tokens"]) == (17, 23)
    assert row["cost_usd"] == generate._cost(17, 23)
    assert statuses(c.read_jsonl(results / "slots.jsonl")) == ["ok"] * 5


def test_refused_twice_blocks(tmp_path, monkeypatch):
    req = make_req(0, 0, "M2", "two", seed=6)
    results, private, argv = stage(tmp_path, [req])
    script = Script([(None, None, "refused"), (None, None, "refused")])
    monkeypatch.setattr(generate, "send", script)
    assert generate.main_generate(argv) == 0
    assert len(script.calls) == 2
    ledger = c.read_jsonl(results / "requests.jsonl")
    assert ledger[0]["status"] == "blocked" and ledger[0]["attempts"] == 2
    assert ledger[0]["transport_errors"] == ["refused", "refused"]
    slots = c.read_jsonl(results / "slots.jsonl")
    assert statuses(slots) == ["not_received"] * 5
    assert not any(row["parse_status"] == "ok" for row in slots)
    assert not (private / "responses" / f"{req['request_id']}.json").exists()


def test_timeout_unknown_is_not_resent(tmp_path, monkeypatch):
    req = make_req(0, 0, "M3", "three", seed=7)
    results, _private, argv = stage(tmp_path, [req])
    script = Script([(None, None, "read_timeout")])
    monkeypatch.setattr(generate, "send", script)
    assert generate.main_generate(argv) == 0
    ledger = c.read_jsonl(results / "requests.jsonl")
    assert ledger[0]["status"] == "unknown" and ledger[0]["attempts"] == 1
    assert ledger[0]["transport_errors"] == ["read_timeout"]
    assert statuses(c.read_jsonl(results / "slots.jsonl")) == ["not_received"] * 5
    before = (results / "requests.jsonl").read_bytes()
    assert generate.main_generate(argv) == 0
    assert len(script.calls) == 1
    assert (results / "requests.jsonl").read_bytes() == before
    assert c.read_jsonl(results / "requests.jsonl")[0]["status"] == "unknown"


def test_resume_does_not_resend(tmp_path, monkeypatch):
    req = make_req(0, 0, "M4", "four", seed=8)
    results, _private, argv = stage(tmp_path, [req])
    script = Script([(200, api_body(five("r")), "ok")])
    monkeypatch.setattr(generate, "send", script)
    assert generate.main_generate(argv) == 0
    ledger_bytes = (results / "requests.jsonl").read_bytes()
    slot_bytes = (results / "slots.jsonl").read_bytes()
    assert generate.main_generate(argv) == 0
    assert len(script.calls) == 1
    assert (results / "requests.jsonl").read_bytes() == ledger_bytes
    assert (results / "slots.jsonl").read_bytes() == slot_bytes
    assert not (results / "freeze1.json").exists()


def test_code_hash_mismatch_refuses_send(tmp_path, monkeypatch, capsys):
    req = make_req(0, 0, "M0", "drift", seed=9)
    results, _private, argv = stage(tmp_path, [req], code_hash="0" * 64)
    script = Script([(200, api_body(five("x")), "ok")])
    monkeypatch.setattr(generate, "send", script)
    assert generate.main_generate(argv) == 1
    assert script.calls == []
    assert not (results / "requests.jsonl").exists()
    err = capsys.readouterr().err
    assert "code hash mismatch" in err and "phase3/exp35/common.py" in err


def test_prompt_hash_mismatch_refuses(tmp_path, monkeypatch):
    req = make_req(0, 0, "M0", "prompt", seed=10)
    results, _private, argv = stage(tmp_path, [req])
    freeze = c.read_json(results / "freeze0.json")
    freeze["prompts"][req["request_id"]] = "f" * 64
    c.atomic_write_json(results / "freeze0.json", freeze)
    script = Script([(200, api_body(five("x")), "ok")])
    monkeypatch.setattr(generate, "send", script)
    with pytest.raises(ValueError, match="prompt hash"):
        generate.main_generate(argv)
    assert script.calls == []


def test_same_prompt_m0_repeats_are_separate_calls(tmp_path, monkeypatch):
    prompt = "identical M0 prompt"
    first = make_req(0, 0, "M0", prompt, seed=12)
    second = make_req(0, 1, "M0", prompt, seed=12)
    assert first["prompt_sha256"] == second["prompt_sha256"]
    assert first["request_id"] != second["request_id"]
    results, private, argv = stage(tmp_path, [first, second])
    script = Script([(200, api_body(five("a")), "ok"), (200, api_body(five("b")), "ok")])
    monkeypatch.setattr(generate, "send", script)
    assert generate.main_generate(argv) == 0
    assert len(script.calls) == 2
    assert script.calls[0][0] == script.calls[1][0]
    files = list((private / "responses").glob("*.json"))
    assert {path.stem for path in files} == {first["request_id"], second["request_id"]}
    ledger = {row["request_id"]: row for row in c.read_jsonl(results / "requests.jsonl")}
    assert ledger[first["request_id"]]["response_hash"] != ledger[second["request_id"]]["response_hash"]
    assert ledger[first["request_id"]]["status"] == ledger[second["request_id"]]["status"] == "received"


def test_dry_run_and_max_requests(tmp_path, monkeypatch, capsys):
    # Index order is the list order, not fold/rep sort. The first id is the one that may be sent.
    first = make_req(0, 1, "M0", "later-in-list", seed=13)
    second = make_req(0, 0, "M0", "earlier-arm", seed=14)
    results, _private, argv = stage(tmp_path, [first, second])
    script = Script([(200, api_body(five("a")), "ok"), (200, api_body(five("b")), "ok")])
    monkeypatch.setattr(generate, "send", script)
    assert generate.main_generate([*argv, "--dry-run"]) == 0
    assert script.calls == [] and not (results / "requests.jsonl").exists()
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("request_id=")]
    assert [line.split()[0] for line in lines] == [f"request_id={first['request_id']}",
                                                   f"request_id={second['request_id']}"]
    assert generate.main_generate([*argv, "--dry-run", "--max-requests", "1"]) == 0
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("request_id=")]
    assert lines and lines[0].startswith(f"request_id={first['request_id']}") and len(lines) == 1
    assert script.calls == []
    assert generate.main_generate([*argv, "--max-requests", "1"]) == 0
    assert len(script.calls) == 1
    assert script.calls[0][0]["messages"][0]["content"] == "later-in-list"
    rows = {row["request_id"]: row["status"] for row in c.read_jsonl(results / "requests.jsonl")}
    assert rows[first["request_id"]] == "received" and rows[second["request_id"]] == "planned"


def test_budget_stops_before_send(tmp_path, monkeypatch, capsys):
    req = make_req(0, 0, "M5", "budget", seed=15)
    _results, _private, argv = stage(tmp_path, [req])
    script = Script([(200, api_body(five("z")), "ok")])
    monkeypatch.setattr(generate, "send", script)
    monkeypatch.setitem(c.FROZEN["model"], "max_cost_usd", 0)
    assert generate.main_generate(argv) == 0
    assert script.calls == []
    assert "stop budget" in capsys.readouterr().out


def test_import_rejects_duplicate_and_unknown(tmp_path):
    req = make_req(0, 0, "M5S", "imp", seed=16)
    _results, _private, argv = stage(tmp_path, [req])
    folder = tmp_path / "offline"
    folder.mkdir()
    write_receipt(folder / f"{req['request_id']}.json", req["request_id"], five("i"))
    assert generate.main_import([str(folder), *argv]) == 0
    with pytest.raises(ValueError, match="already received"):
        generate.main_import([str(folder), *argv])
    other = folder / "f0r0-M0.json"
    write_receipt(other, "f0r0-M0", five("n"))
    with pytest.raises(ValueError, match="not in request_index"):
        generate.main_import([str(folder), *argv])


def test_status_counts(tmp_path, capsys):
    req = make_req(0, 0, "M0", "stat", seed=17)
    results, _private, argv = stage(tmp_path, [req])
    folder = tmp_path / "offline"
    folder.mkdir()
    write_receipt(folder / f"{req['request_id']}.json", req["request_id"], five("s"), pin=10, pout=20)
    assert generate.main_import([str(folder), *argv]) == 0
    assert generate.main_status(["--results-dir", str(results), "--build-dir", str(tmp_path / "build")]) == 0
    out = capsys.readouterr().out
    assert "received 1" in out and "planned 0" in out
    assert "input_tokens 10" in out and "output_tokens 20" in out
    assert "cost_usd 0.0000540000" in out


def test_freeze1_written_once(tmp_path, monkeypatch):
    monkeypatch.setitem(c.FROZEN, "requests", 1)
    req = make_req(0, 0, "M0", "lock", seed=18)
    results, _private, argv = stage(tmp_path, [req])
    folder = tmp_path / "offline"
    folder.mkdir()
    write_receipt(folder / f"{req['request_id']}.json", req["request_id"], five("L"))
    assert generate.main_import([str(folder), *argv]) == 0
    lock = results / "freeze1.json"
    frozen = c.read_json(lock)
    assert frozen["n_requests"] == 1
    assert frozen["slots_sha256"] == c.sha256_file(results / "slots.jsonl")
    assert frozen["requests_sha256"] == c.sha256_file(results / "requests.jsonl")
    assert frozen["requests"][0]["response_hash"]
    assert [item["parse_status"] for item in frozen["requests"][0]["slots"]] == ["ok"] * 5
    blob = lock.read_bytes()
    script = Script([(200, api_body(five("no")), "ok")])
    monkeypatch.setattr(generate, "send", script)
    assert generate.main_generate(argv) == 0
    assert script.calls == [] and lock.read_bytes() == blob
    text = (results / "slots.jsonl").read_text(encoding="utf-8")
    (results / "slots.jsonl").write_text(text.replace('"ok"', '"missing"', 1), encoding="utf-8", newline="\n")
    with pytest.raises(ValueError, match="freeze1"):
        generate.main_generate(argv)


def test_send_classifies_without_network(monkeypatch):
    payload = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}

    def ok_open(req, timeout):
        assert req.get_header("Authorization") == "Bearer test-key"
        assert json.loads(req.data.decode()) == payload
        assert timeout == 3.5
        raw = json.dumps({"model": "m", "echo": "test-key",
                          "choices": [{"message": {"content": "test-key"}}]}).encode()
        return Resp(200, raw)

    monkeypatch.setattr(urllib.request, "urlopen", ok_open)
    code, body, cat = generate.send(payload, "test-key", 3.5)
    assert (code, cat) == (200, "ok")
    assert body["echo"] == "***" and body["choices"][0]["message"]["content"] == "***"

    def http(status, raw, category):
        def urlopen(req, timeout):
            raise urllib.error.HTTPError(req.full_url, status, "err", None, io.BytesIO(raw))
        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
        _code, _body, got = generate.send(payload, "k", 1)
        assert got == category and _code == status

    http(503, b'{"error":"busy"}', "http_retryable")
    http(400, b'{"error":"bad"}', "http_fatal")
    http(503, json.dumps({"choices": [{"message": {"content": "x"}}]}).encode(), "ok")

    def raise_url(reason, category):
        def urlopen(req, timeout):
            raise urllib.error.URLError(reason)
        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
        assert generate.send(payload, "k", 1)[2] == category

    raise_url(ConnectionRefusedError(111, "refused"), "refused")
    raise_url(socket.gaierror(8, "dns"), "dns")
    raise_url(ConnectionResetError("reset"), "broken")

    def timeout_open(req, timeout):
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", timeout_open)
    assert generate.send(payload, "k", 1)[2] == "read_timeout"


def test_help_returns_zero(capsys):
    assert generate.main_generate(["--help"]) == 0
    assert generate.main_import(["--help"]) == 0
    assert generate.main_status(["--help"]) == 0
    text = capsys.readouterr().out
    assert "--results-dir" in text and "--max-requests" in text and "directory" in text
