"""Generate, import and parse OracleEvo 3.5 responses (docs/exp35_impl.md section 5).

    python -m phase3.exp35 generate [--dry-run] [--max-requests N] [--retry-unknown]
    python -m phase3.exp35 import <dir>
    python -m phase3.exp35 status

Responses are stored per request id. The same prompt in another repeat is a new call.
A transport failure with no content is retried once; a read timeout or a broken connection
is unknown and is not resent unless --retry-unknown is given before lock 1.
"""
from __future__ import annotations

import argparse
import csv
import http.client
import io
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from phase3.exp35 import common as c

_TERMINAL = frozenset({"received", "blocked", "unknown"})
_RETRYABLE = frozenset({"refused", "dns", "http_retryable"})
_UNKNOWN = frozenset({"read_timeout", "broken"})
_STATUSES = ("planned", "submitted", "received", "blocked", "unknown")
_FENCE = re.compile(r"^```([A-Za-z0-9_+-]*)\s*(.*?)\s*```$", re.DOTALL)
_PARAM_KEYS = ("provider", "url", "model", "temperature", "top_p", "max_tokens", "extra",
               "send_seed", "timeout_seconds")
_TODO_FIELDS = ("order_index", "request_id", "fold", "rep", "arm", "prompt_sha256",
                "prompt_bytes", "est_tokens", "status")


def _slots_n() -> int:
    return int(c.FROZEN["slots_per_request"])


def _join(parts: list[str]) -> str:
    return ";".join(p for p in parts if p)


def _blank_slot(slot: int, status: str, flags: str) -> dict:
    return {"slot": slot, "parse_status": status, "name": "", "lhs": "", "rhs": "", "flags": flags}


def _unfence(text: str) -> tuple[str, bool]:
    match = _FENCE.fullmatch(text)
    if not match or match.group(1).lower() not in ("", "json"):
        return text, False
    return match.group(2).strip(), True


def _item(value) -> tuple[dict, list[str]]:
    if not isinstance(value, dict):
        return {"parse_status": "bad_item", "name": "", "lhs": "", "rhs": ""}, []
    flags: list[str] = []
    name = value.get("name")
    if not isinstance(name, str):
        flags.append("missing_name")
        name = ""
    extra = sorted(k for k in value if k not in ("name", "pairs"))
    if extra:
        flags.append("extra_keys=" + ",".join(extra))
    pairs = value.get("pairs")
    if not isinstance(pairs, list):
        return {"parse_status": "bad_item", "name": name, "lhs": "", "rhs": ""}, flags
    if len(pairs) != 1:
        flags.append(f"pairs_len={len(pairs)}")
        return {"parse_status": "bad_item", "name": name, "lhs": "", "rhs": ""}, flags
    pair = pairs[0]
    if not isinstance(pair, dict) or not isinstance(pair.get("lhs"), str) or not isinstance(pair.get("rhs"), str):
        return {"parse_status": "bad_item", "name": name, "lhs": "", "rhs": ""}, flags
    return {"parse_status": "ok", "name": name, "lhs": pair["lhs"], "rhs": pair["rhs"]}, flags


def parse_slots(content: str | None) -> list[dict]:
    """Parse one response into exactly slots_per_request rows (1..N).

    `extra=n` is the full candidate-array length, written only when n is greater than N.
    """
    n = _slots_n()
    if content is None:
        return [_blank_slot(i, "unparseable", "") for i in range(1, n + 1)]
    if not isinstance(content, str):
        raise ValueError("message content is not a string")
    text, fenced = _unfence(content.strip())
    base = ["fenced"] if fenced else []
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        flags = _join(base)
        return [_blank_slot(i, "unparseable", flags) for i in range(1, n + 1)]
    if not isinstance(data, dict) or not isinstance(data.get("candidates"), list):
        flags = _join(base)
        return [_blank_slot(i, "bad_schema", flags) for i in range(1, n + 1)]
    candidates = data["candidates"]
    shared = base + ([f"extra={len(candidates)}"] if len(candidates) > n else [])
    rows = []
    for slot in range(1, n + 1):
        if slot > len(candidates):
            rows.append(_blank_slot(slot, "missing", _join(shared)))
            continue
        parsed, item_flags = _item(candidates[slot - 1])
        parsed["slot"] = slot
        parsed["flags"] = _join(shared + item_flags)
        rows.append(parsed)
    return rows


def _json_object(raw: bytes, key: str) -> dict | None:
    if not raw or not raw.strip():
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if key and key in text:
        text = text.replace(key, "***")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _has_choices(body: dict | None) -> bool:
    return isinstance(body, dict) and isinstance(body.get("choices"), list) and len(body["choices"]) > 0


def _url_category(err: urllib.error.URLError) -> str:
    reason = err.reason
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return "read_timeout"
    if isinstance(reason, ConnectionRefusedError):
        return "refused"
    if isinstance(reason, socket.gaierror):
        return "dns"
    if isinstance(reason, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError,
                           http.client.IncompleteRead, http.client.RemoteDisconnected)):
        return "broken"
    text = str(reason).lower()
    if "timed out" in text or "timeout" in text:
        return "read_timeout"
    if "refused" in text:
        return "refused"
    if any(s in text for s in ("getaddrinfo", "name or service not known", "nodename nor servname",
                               "temporary failure in name resolution")):
        return "dns"
    return "broken"


def send(payload: dict, key: str, timeout: float) -> tuple[int | None, dict | None, str]:
    """POST one chat payload. Returns (http_status, json_object, category).

    Category is ok, refused, dns, http_retryable, http_fatal, read_timeout or broken.
    The API key is read from the environment only when `key` is empty.
    """
    if not key:
        key = os.environ[c.FROZEN["model"]["key_env"]]
    req = urllib.request.Request(
        c.FROZEN["model"]["url"],
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            code = int(resp.status)
        body = _json_object(raw, key)
        return code, body, "ok" if _has_choices(body) else "http_retryable"
    except urllib.error.HTTPError as err:
        raw = err.read() if err.fp is not None else b""
        body = _json_object(raw, key)
        code = int(err.code)
        if _has_choices(body):
            return code, body, "ok"
        if code in (429, 500, 502, 503, 504):
            return code, body, "http_retryable"
        return code, body, "http_fatal"
    except TimeoutError:
        return None, None, "read_timeout"
    except ConnectionRefusedError:
        return None, None, "refused"
    except socket.gaierror:
        return None, None, "dns"
    except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError,
            http.client.IncompleteRead, http.client.RemoteDisconnected):
        return None, None, "broken"
    except urllib.error.URLError as err:
        return None, None, _url_category(err)


def message_content(body) -> str | None:
    if not isinstance(body, dict):
        return None
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return None
    message = choices[0].get("message")
    if not isinstance(message, dict) or "content" not in message or message["content"] is None:
        return None
    content = message["content"]
    if not isinstance(content, str):
        raise ValueError("message content is not a string")
    return content


def _usage(body) -> tuple[int, int]:
    if not isinstance(body, dict) or body.get("usage") is None:
        return 0, 0
    usage = body["usage"]
    if not isinstance(usage, dict):
        raise ValueError("usage must be an object")
    out = []
    for key in ("prompt_tokens", "completion_tokens"):
        value = usage.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError(f"usage.{key} must be a non-negative integer")
        out.append(value)
    return out[0], out[1]


def _cost(n_in: int, n_out: int) -> float:
    price = c.FROZEN["model"]["price_usd_per_mtok"]
    # Cents per million tokens, so the sum is exact for the frozen two-decimal prices.
    num = n_in * int(round(price["input"] * 100)) + n_out * int(round(price["output"] * 100))
    return num / 1e8


def _model_name(body) -> str:
    if not isinstance(body, dict) or "model" not in body or body["model"] is None:
        return ""
    if not isinstance(body["model"], str):
        raise ValueError("response model is not a string")
    return body["model"]


def _hash_body(body) -> str:
    return c.sha256_text(json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def build_payload(req: dict) -> dict:
    params = req["params"]
    extra = params["extra"]
    if not isinstance(extra, dict):
        raise ValueError(f"{req['request_id']}: params.extra must be an object")
    payload = {"model": params["model"], "messages": req["messages"], "temperature": params["temperature"],
               "top_p": params["top_p"], "max_tokens": params["max_tokens"]}
    overlap = sorted(set(extra) & (set(payload) | {"seed"}))
    if overlap:
        raise ValueError(f"{req['request_id']}: params.extra overrides {','.join(overlap)}")
    payload.update(extra)
    if params.get("send_seed"):
        if "seed" not in params:
            raise ValueError(f"{req['request_id']}: params.seed missing")
        payload["seed"] = params["seed"]
    return payload


def _payload_sha256(payload: dict) -> str:
    return c.sha256_text(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def _check_params(rid: str, params: dict) -> None:
    if not isinstance(params, dict):
        raise ValueError(f"{rid}: params must be an object")
    frozen = c.FROZEN["model"]
    for key in _PARAM_KEYS:
        if params.get(key) != frozen[key]:
            raise ValueError(f"{rid}: params.{key} differs from the frozen model")
    for key in ("key_env", "price_usd_per_mtok", "max_cost_usd"):
        if key in params:
            raise ValueError(f"{rid}: params must not include {key}")


def _check_request(req: dict) -> None:
    rid = req["request_id"]
    if req.get("protocol") != c.PROTOCOL:
        raise ValueError(f"{rid}: protocol mismatch")
    if req.get("arm") not in c.ARMS:
        raise ValueError(f"{rid}: unknown arm")
    if c.request_id(int(req["fold"]), int(req["rep"]), req["arm"]) != rid:
        raise ValueError(f"{rid}: fold/rep/arm mismatch")
    prompt = req.get("prompt")
    if not isinstance(prompt, str):
        raise ValueError(f"{rid}: prompt must be a string")
    if req.get("messages") != [{"role": "user", "content": prompt}]:
        raise ValueError(f"{rid}: messages are not the single user prompt")
    _check_params(rid, req.get("params"))
    if req.get("params_hash") != c.digest(req["params"]):
        raise ValueError(f"{rid}: params_hash != digest(params)")
    if req.get("prompt_sha256") != c.sha256_text(prompt):
        raise ValueError(f"{rid}: prompt_sha256 != sha256(prompt)")
    if req["params"].get("send_seed") and req["params"].get("seed") != req.get("api_seed"):
        raise ValueError(f"{rid}: params.seed != api_seed")


def _code_diffs(freeze: dict) -> list[str]:
    code = freeze.get("code")
    if not isinstance(code, dict):
        raise ValueError("freeze0.code must be an object")
    diffs = []
    for rel in sorted(code):
        path = c.REPO_ROOT / rel
        if not path.is_file():
            diffs.append(f"{rel} missing")
            continue
        actual = c.sha256_file(path)
        if actual != code[rel]:
            diffs.append(f"{rel} expected {code[rel]} actual {actual}")
    return diffs


def _check_freeze_prompts(freeze: dict, reqs: dict[str, dict]) -> None:
    prompts = freeze.get("prompts")
    if not isinstance(prompts, dict):
        raise ValueError("freeze0.prompts must be an object")
    locked = freeze.get("params_hash")
    for rid, req in reqs.items():
        if rid not in prompts:
            raise ValueError(f"{rid} missing from freeze0.prompts")
        if prompts[rid] != req["prompt_sha256"]:
            raise ValueError(f"{rid}: freeze0 prompt hash != request prompt_sha256")
        if isinstance(locked, dict) and locked.get(rid) != req["params_hash"]:
            raise ValueError(f"{rid}: freeze0 params_hash mismatch")


def _load_index(private: Path) -> list[str]:
    index = c.read_json(private / "request_index.json")
    if not isinstance(index, list) or not index or not all(isinstance(x, str) and x for x in index):
        raise ValueError("request_index.json must be a non-empty list of request ids")
    if len(index) != len(set(index)):
        raise ValueError("duplicate request id in request_index.json")
    return index


def _load_requests(private: Path, index: list[str]) -> dict[str, dict]:
    reqs = {}
    for rid in index:
        path = private / "requests" / f"{rid}.json"
        if not path.is_file():
            raise ValueError(f"missing request file {rid}")
        req = c.read_json(path)
        if req.get("request_id") != rid:
            raise ValueError(f"{path.name}: request_id mismatch")
        _check_request(req)
        reqs[rid] = req
    return reqs


def _blank_row(req: dict) -> dict:
    return {"protocol": req["protocol"], "fold": int(req["fold"]), "rep": int(req["rep"]), "arm": req["arm"],
            "request_id": req["request_id"], "prompt_hash": req["prompt_sha256"], "model_snapshot": "",
            "seed_sent": None, "params_hash": req["params_hash"], "input_tokens": 0, "output_tokens": 0,
            "latency_ms": 0, "status": "planned", "response_hash": "", "attempts": 0,
            "transport_errors": [], "cost_usd": 0.0}


def _load_rows(path: Path, reqs: dict[str, dict], index: list[str]) -> list[dict]:
    have = {}
    if path.exists():
        for row in c.read_jsonl(path):
            rid = row.get("request_id")
            if rid in have:
                raise ValueError(f"duplicate ledger row {rid}")
            if rid not in reqs:
                raise ValueError(f"ledger has unknown request_id {rid}")
            if row.get("status") not in _STATUSES:
                raise ValueError(f"{rid}: bad status {row.get('status')}")
            if row.get("prompt_hash") != reqs[rid]["prompt_sha256"] or row.get("params_hash") != reqs[rid]["params_hash"]:
                raise ValueError(f"{rid}: ledger hash drift")
            have[rid] = row
    return [have[rid] if rid in have else _blank_row(reqs[rid]) for rid in index]


def _budget_stop(rows: list[dict]) -> str | None:
    n_in = sum(int(r["input_tokens"]) for r in rows)
    n_out = sum(int(r["output_tokens"]) for r in rows)
    spent = _cost(n_in, n_out)
    model = c.FROZEN["model"]
    cap = c.FROZEN["token_budget"]
    if spent > model["max_cost_usd"] or n_in > cap["input_total"] or n_out > cap["output_total"]:
        return "budget"
    # Stop before a request that could cross the cap at the per-request maximum.
    if (spent + _cost(cap["input_per_request"], cap["output_per_request"]) > model["max_cost_usd"]
            or n_in + cap["input_per_request"] > cap["input_total"]
            or n_out + cap["output_per_request"] > cap["output_total"]):
        return "budget"
    return None


def _response_path(private: Path, rid: str) -> Path:
    return private / "responses" / f"{rid}.json"


def _load_response(path: Path) -> dict:
    resp = c.read_json(path)
    for key in ("request_id", "http_status", "received_utc", "latency_ms", "body"):
        if key not in resp:
            raise ValueError(f"{path.name} missing {key}")
    if not isinstance(resp["latency_ms"], int) or isinstance(resp["latency_ms"], bool) or resp["latency_ms"] < 0:
        raise ValueError(f"{path.name}: latency_ms must be a non-negative integer")
    return resp


def _write_response(path: Path, resp: dict) -> None:
    c.atomic_write_json(path, resp)


def _account(row: dict, body) -> None:
    n_in, n_out = _usage(body)
    row["input_tokens"] = int(row["input_tokens"]) + n_in
    row["output_tokens"] = int(row["output_tokens"]) + n_out
    row["cost_usd"] = _cost(int(row["input_tokens"]), int(row["output_tokens"]))
    row["response_hash"] = _hash_body(body)
    row["model_snapshot"] = _model_name(body)


def _adopt(row: dict, resp: dict) -> None:
    """Mark a saved receipt received. Used once: a second call on received checks the hash."""
    digest = _hash_body(resp["body"])
    if row["status"] == "received":
        if row["response_hash"] != digest:
            raise ValueError(f"{row['request_id']}: response_hash mismatch")
        return
    if resp["request_id"] != row["request_id"]:
        raise ValueError(f"{row['request_id']}: response file request_id mismatch")
    _account(row, resp["body"])
    row["latency_ms"] = int(row["latency_ms"]) + int(resp["latency_ms"])
    row["attempts"] = int(row["attempts"]) + 1
    row["status"] = "received"


def _slot_rows(rows: list[dict], private: Path) -> list[dict]:
    out = []
    for row in rows:
        rid = row["request_id"]
        if row["status"] != "received":
            for slot in range(1, _slots_n() + 1):
                item = _blank_slot(slot, "not_received", "")
                item["request_id"] = rid
                out.append(item)
            continue
        resp = _load_response(_response_path(private, rid))
        if resp["request_id"] != rid:
            raise ValueError(f"{rid}: response file request_id mismatch")
        if row["response_hash"] != _hash_body(resp["body"]):
            raise ValueError(f"{rid}: response_hash mismatch")
        for item in parse_slots(message_content(resp["body"])):
            out.append({"request_id": rid, **item})
    out.sort(key=lambda r: (r["request_id"], r["slot"]))
    return out


def _write_ledger(path: Path, rows: list[dict]) -> None:
    ordered = sorted(rows, key=lambda r: (r["fold"], r["rep"], r["arm"], r["request_id"]))
    c.write_jsonl(path, ordered)


def _sync_todo(path: Path, rows: list[dict]) -> None:
    if not path.is_file():
        raise ValueError(f"missing {path}")
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fields = list(reader.fieldnames or [])
        todo = list(reader)
    if "request_id" not in fields or "status" not in fields:
        raise ValueError("todo.csv missing request_id or status")
    status = {r["request_id"]: r["status"] for r in rows}
    seen = set()
    for item in todo:
        rid = item["request_id"]
        if rid in status:
            item["status"] = status[rid]
            seen.add(rid)
    missing = sorted(set(status) - seen)
    if missing:
        raise ValueError("todo.csv missing " + ", ".join(missing))
    ordered = sorted(todo, key=lambda r: (int(r["order_index"]), r["request_id"]))
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=fields, lineterminator="\n", extrasaction="raise")
    writer.writeheader()
    writer.writerows(ordered)
    c.atomic_write_text(path, buf.getvalue())


def _freeze_object(rows: list[dict], slots: list[dict], results: Path) -> dict:
    by_id: dict[str, list] = {}
    for item in slots:
        by_id.setdefault(item["request_id"], []).append(item)
    locked = []
    for row in sorted(rows, key=lambda r: (r["fold"], r["rep"], r["arm"], r["request_id"])):
        group = sorted(by_id.get(row["request_id"], []), key=lambda s: s["slot"])
        if len(group) != _slots_n():
            raise ValueError(f"{row['request_id']}: expected {_slots_n()} slots")
        locked.append({"request_id": row["request_id"], "fold": row["fold"], "rep": row["rep"],
                       "arm": row["arm"], "status": row["status"], "response_hash": row["response_hash"],
                       "model_snapshot": row["model_snapshot"],
                       "slots": [{"slot": s["slot"], "parse_status": s["parse_status"], "name": s["name"],
                                  "lhs": s["lhs"], "rhs": s["rhs"], "flags": s["flags"]} for s in group]})
    return {"protocol": c.PROTOCOL, "n_requests": len(locked),
            "requests_sha256": c.sha256_file(results / "requests.jsonl"),
            "slots_sha256": c.sha256_file(results / "slots.jsonl"), "requests": locked}


def _verify_freeze(results: Path, private: Path, rows: list[dict]) -> None:
    """Lock 1 already exists: compare it to the ledger and a fresh parse. Do not rewrite."""
    slots = _slot_rows(rows, private)
    disk = c.read_jsonl(results / "slots.jsonl")
    saved = c.read_json(results / "freeze1.json")
    if disk != slots or saved != _freeze_object(rows, slots, results):
        raise ValueError("freeze1.json does not match requests and slots")


def _maybe_freeze(results: Path, rows: list[dict], slots: list[dict]) -> None:
    path = results / "freeze1.json"
    if path.exists():
        return
    if len(rows) != c.FROZEN["requests"] or any(r["status"] not in _TERMINAL for r in rows):
        return
    if len(slots) != c.FROZEN["requests"] * _slots_n():
        raise ValueError("slot count is not 120 x 5")
    # Hash the files just written. A later run only checks this lock.
    c.atomic_write_json(path, _freeze_object(rows, slots, results))


def _save(results: Path, private: Path, rows: list[dict], lock: bool = True) -> list[dict]:
    if (results / "freeze1.json").exists():
        _verify_freeze(results, private, rows)
        return _slot_rows(rows, private)
    _write_ledger(results / "requests.jsonl", rows)
    slots = _slot_rows(rows, private)
    c.write_jsonl(results / "slots.jsonl", slots)
    _sync_todo(results / "todo.csv", rows)
    if lock:
        _maybe_freeze(results, rows, slots)
    return slots


def _receipt(rid: str, http_status, latency_ms: int, body) -> dict:
    return {"request_id": rid, "http_status": http_status,
            "received_utc": datetime.now(timezone.utc).isoformat(),
            "latency_ms": int(latency_ms), "body": body}


def _deliver(row: dict, req: dict, private: Path, save) -> None:
    """One request. Clear no-content failures retry once; timeout or a broken read does not."""
    payload = build_payload(req)
    timeout = float(req["params"]["timeout_seconds"])
    row["status"] = "submitted"
    row["seed_sent"] = payload["seed"] if "seed" in payload else None
    save()
    while True:
        started = time.perf_counter()
        code, body, category = send(payload, "", timeout)
        elapsed = int((time.perf_counter() - started) * 1000)
        if category == "ok":
            _write_response(_response_path(private, row["request_id"]),
                            _receipt(row["request_id"], code if code is not None else 0, elapsed, body))
            _adopt(row, _load_response(_response_path(private, row["request_id"])))
            save()
            return
        if category not in _RETRYABLE | _UNKNOWN | {"http_fatal"}:
            raise ValueError(f"unknown send category {category}")
        row["attempts"] = int(row["attempts"]) + 1
        row["latency_ms"] = int(row["latency_ms"]) + elapsed
        row["transport_errors"] = [*row["transport_errors"], category]
        if body is not None:
            n_in, n_out = _usage(body)
            row["input_tokens"] = int(row["input_tokens"]) + n_in
            row["output_tokens"] = int(row["output_tokens"]) + n_out
            row["cost_usd"] = _cost(int(row["input_tokens"]), int(row["output_tokens"]))
        if category in _UNKNOWN:
            row["status"] = "unknown"
            save()
            return
        if category == "http_fatal" or int(row["attempts"]) >= 2:
            row["status"] = "blocked"
            save()
            return
        row["status"] = "submitted"
        save()


def _normalize(rows: list[dict], private: Path) -> None:
    """A receipt on disk wins. A submitted row with no receipt is unknown and is not resent."""
    for row in rows:
        path = _response_path(private, row["request_id"])
        if path.exists():
            _adopt(row, _load_response(path))
            continue
        if row["status"] == "received":
            raise ValueError(f"{row['request_id']}: received but response file missing")
        if row["status"] == "submitted":
            row["status"] = "unknown"


def _wants_send(row: dict, retry_unknown: bool) -> bool:
    if row["status"] == "planned":
        return True
    return retry_unknown and row["status"] == "unknown"


def _prepare(args):
    results, private = Path(args.results_dir), Path(args.build_dir) / "private"
    freeze_path = results / "freeze0.json"
    if not freeze_path.is_file():
        raise ValueError(f"missing {freeze_path}")
    index = _load_index(private)
    reqs = _load_requests(private, index)
    freeze = c.read_json(freeze_path)
    if freeze.get("protocol") not in (None, c.PROTOCOL):
        raise ValueError("freeze0 protocol mismatch")
    _check_freeze_prompts(freeze, reqs)
    rows = _load_rows(results / "requests.jsonl", reqs, index)
    return results, private, index, reqs, rows, freeze


def _refuse_code(freeze: dict) -> bool:
    diffs = _code_diffs(freeze)
    if not diffs:
        return False
    print("refuse send: code hash mismatch", file=sys.stderr)
    for line in diffs:
        print(line, file=sys.stderr)
    return True


def _run_generate(args) -> int:
    if args.max_requests is not None and args.max_requests < 0:
        raise ValueError("--max-requests must be >= 0")
    results, private, index, reqs, rows, freeze = _prepare(args)
    by_id = {r["request_id"]: r for r in rows}
    if (results / "freeze1.json").exists():
        if args.retry_unknown:
            raise ValueError("freeze1.json exists; refusing --retry-unknown")
        _verify_freeze(results, private, rows)
        print("freeze1 ok")
        return 0
    _normalize(rows, private)
    pending = [rid for rid in index if _wants_send(by_id[rid], args.retry_unknown)]
    if pending and _refuse_code(freeze):
        return 1
    if not args.dry_run:
        _save(results, private, rows)

    def save():
        _save(results, private, rows)

    sent = 0
    for rid in index:
        row = by_id[rid]
        if not _wants_send(row, args.retry_unknown):
            continue
        if args.max_requests is not None and sent >= args.max_requests:
            break
        reason = _budget_stop(rows)
        if reason:
            print(f"stop {reason}")
            break
        payload = build_payload(reqs[rid])
        if args.dry_run:
            print(f"request_id={rid} payload_sha256={_payload_sha256(payload)}")
            sent += 1
            continue
        _deliver(row, reqs[rid], private, save)
        print(f"{rid} {row['status']}")
        sent += 1
    return 0


def _run_import(args) -> int:
    results, private, index, reqs, rows, _freeze = _prepare(args)
    if (results / "freeze1.json").exists():
        raise ValueError("freeze1.json exists; refusing import")
    folder = Path(args.directory)
    if not folder.is_dir():
        raise ValueError(f"missing import directory {folder}")
    found = {}
    for path in sorted(folder.glob("*.json")):
        resp = _load_response(path)
        rid = resp["request_id"]
        if path.stem != rid:
            raise ValueError(f"{path.name}: file name != request_id")
        if rid not in reqs:
            raise ValueError(f"{rid}: not in request_index")
        if rid in found:
            raise ValueError(f"duplicate import file {rid}")
        found[rid] = resp
    by_id = {r["request_id"]: r for r in rows}
    # A receipt already on disk is adopted first, so a crash between the copy and the ledger
    # does not leave the request planned. Importing it again is then "already received".
    _normalize(rows, private)
    _save(results, private, rows, lock=False)
    for rid in found:
        if by_id[rid]["status"] == "received":
            raise ValueError(f"{rid}: already received")
    for rid in index:
        if rid not in found:
            continue
        _write_response(_response_path(private, rid), found[rid])
        _adopt(by_id[rid], _load_response(_response_path(private, rid)))
        _save(results, private, rows, lock=False)
    _save(results, private, rows)
    print(f"imported {len(found)}")
    return 0


def _parser(prog: str, description: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=prog, description=description)
    parser.add_argument("--results-dir", type=Path, default=c.RESULTS)
    parser.add_argument("--build-dir", type=Path, default=c.BUILD)
    return parser


def _parse(parser: argparse.ArgumentParser, argv: list[str]):
    try:
        return parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)


def main_generate(argv: list[str]) -> int:
    parser = _parser("python -m phase3.exp35 generate",
                     "Send planned requests, or resume without repeating a stored receipt.")
    parser.add_argument("--max-requests", type=int, default=None,
                        help="send at most N unfinished requests, in request_index order")
    parser.add_argument("--dry-run", action="store_true", help="print request ids and payload hashes only")
    parser.add_argument("--resume", action="store_true", default=True,
                        help="do not resend received or unknown requests (default)")
    parser.add_argument("--retry-unknown", action="store_true",
                        help="send requests whose transport state is unknown; refused after freeze1")
    args = _parse(parser, argv)
    if isinstance(args, int):
        return args
    return _run_generate(args)


def main_import(argv: list[str]) -> int:
    parser = _parser("python -m phase3.exp35 import",
                     "Register offline response files as received. Same JSON shape as P/responses.")
    parser.add_argument("directory", type=Path)
    args = _parse(parser, argv)
    if isinstance(args, int):
        return args
    return _run_import(args)


def main_status(argv: list[str]) -> int:
    parser = _parser("python -m phase3.exp35 status", "Print ledger status counts, tokens and cost.")
    args = _parse(parser, argv)
    if isinstance(args, int):
        return args
    path = Path(args.results_dir) / "requests.jsonl"
    rows = c.read_jsonl(path) if path.is_file() else []
    counts = {name: 0 for name in _STATUSES}
    for row in rows:
        status = row.get("status")
        if status not in counts:
            raise ValueError(f"bad status {status}")
        counts[status] += 1
    n_in = sum(int(r["input_tokens"]) for r in rows)
    n_out = sum(int(r["output_tokens"]) for r in rows)
    for name in _STATUSES:
        print(f"{name} {counts[name]}")
    print(f"input_tokens {n_in}")
    print(f"output_tokens {n_out}")
    print(f"cost_usd {_cost(n_in, n_out):.10f}")
    return 0
