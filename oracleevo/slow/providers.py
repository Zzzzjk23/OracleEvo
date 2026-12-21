"""Model access in three explicit modes. A mode never falls back to another one.

recorded  answers from a file named in the configuration; only `replay` and `rehearsal` runs accept it
import    the request is exported, an answer file bound to request id and prompt hash is read back
live      one HTTP request per id to the configured service; an unclear delivery is final and never paid for twice

Files: requests/<id>.json, requests/<id>.sent (written before the bytes leave), responses/<id>.json.
"""
from __future__ import annotations

import json
import os
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path

from phase3.exp35 import generate as old

from .. import common as c

TERMINAL = ("received", "failed", "unknown", "blocked_provider", "blocked_budget", "no_recording", "injected_timeout")


class AwaitingImport(RuntimeError):
    """Answers are missing in import mode. The run stops and can be resumed after the files are placed."""

    def __init__(self, ids):
        super().__init__("waiting for imported answers: " + ", ".join(ids))
        self.ids = list(ids)

    def __reduce__(self):
        return AwaitingImport, (self.ids,)


def payload_of(params: dict, prompt: str) -> dict:
    body = dict(model=params["model"], messages=[dict(role="user", content=prompt)], max_tokens=params["max_tokens"], stream=False)
    for k in ("temperature", "top_p", "seed"):
        if params.get(k) is not None:
            body[k] = params[k]
    return {**body, **(params.get("extra") or {})}


def post(url: str, payload: dict, key: str, timeout: float) -> tuple[int | None, dict | None, str]:
    """(http status, JSON body with the key masked, category). Same categories as the 3.5 client."""
    req = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = old._json_object(resp.read(), key)
            return int(resp.status), body, "ok" if old._has_choices(body) else "http_fatal"
    except urllib.error.HTTPError as err:
        body = old._json_object(err.read() if err.fp is not None else b"", key)
        return int(err.code), body, "http_retryable" if err.code in (429, 500, 502, 503, 504) else "http_fatal"
    except (TimeoutError, socket.timeout):
        return None, None, "read_timeout"
    except urllib.error.URLError as err:
        return None, None, old._url_category(err)
    except (ConnectionError, OSError):
        return None, None, "broken"


class Provider:
    """`ask` is idempotent per request id: an answer on disk is returned without a new call."""

    def __init__(self, cfg: dict, run_dir: Path, send=post):
        self.cfg, self.dir, self.send = cfg, Path(run_dir), send
        self.kind = cfg["kind"]
        if self.kind not in ("recorded", "import", "live", "none"):
            raise ValueError(f"unknown provider {self.kind}")

    def paths(self, rid: str) -> tuple[Path, Path, Path]:
        return self.dir / "requests" / f"{rid}.json", self.dir / "requests" / f"{rid}.sent", self.dir / "responses" / f"{rid}.json"

    def sent(self) -> int:
        """Requests that left this machine or may have."""
        return len(list((self.dir / "requests").glob("*.sent")))

    def ask(self, request: dict) -> dict:
        rid = request["request_id"]
        req_path, sent_path, resp_path = self.paths(rid)
        if req_path.exists():
            if c.read_json(req_path)["prompt_sha256"] != request["prompt_sha256"]:
                raise ValueError(f"{rid}: the same request id carries another prompt")
        else:
            c.write_json(req_path, {**request, "provider": self.kind, "params": self.public_params()})
        if resp_path.exists():
            return c.read_json(resp_path)
        start = time.time()
        body = dict(request_id=rid, prompt_sha256=request["prompt_sha256"], provider=self.kind, model=None, usage=None, content=None, http_status=None,
                    category=None, delivered=False)
        body.update(getattr(self, "_" + self.kind)(request, sent_path))
        body["latency_seconds"] = round(time.time() - start, 3)
        c.write_json(resp_path, body)
        c.crash_point("response_received")
        return body

    def public_params(self) -> dict:
        return {k: v for k, v in self.cfg.get("params", {}).items() if k in ("model", "temperature", "top_p", "max_tokens", "extra", "seed", "timeout_seconds", "url")}

    # ------------------------------------------------------------ modes
    def _none(self, request, sent_path) -> dict:
        return dict(status="blocked_provider", category="no provider configured")

    def _recorded(self, request, sent_path) -> dict:
        """First entry whose `match` fields all equal the request's. There is no match by round number.

        With `by_order` (rehearsal of comparison arms only) the k-th request gets the k-th entry whatever it asks.
        """
        if self.cfg.get("by_order"):
            entries = c.read_json(c.REPO_ROOT / self.cfg["recorded"])["entries"]
            k = len(list((self.dir / "requests").glob("*.json"))) - 1
            if k >= len(entries):
                return dict(status="no_recording")
            return dict(status="received", content=entries[k]["content"], model=entries[k].get("model", "recorded"), recording=f"by order: {entries[k].get('label')}")
        for entry in c.read_json(c.REPO_ROOT / self.cfg["recorded"])["entries"]:
            if entry["match"] and all(_same(request["match"].get(k), v) for k, v in entry["match"].items()):
                if entry.get("timeout"):
                    return dict(status="injected_timeout", category="read_timeout", recording=entry.get("label"))
                return dict(status="received", content=entry["content"], model=entry.get("model", "recorded"), recording=entry.get("label"))
        return dict(status="no_recording")

    def _import(self, request, sent_path) -> dict:
        path = self.dir / "imports" / f"{request['request_id']}.json"
        if not path.exists():
            raise AwaitingImport([request["request_id"]])
        answer = c.read_json(path)
        if answer.get("request_id") != request["request_id"] or answer.get("prompt_sha256") != request["prompt_sha256"]:
            raise ValueError(f"{path.name} does not belong to this request")
        return dict(status="received", content=answer["content"], model=answer.get("model", "imported offline"), usage=answer.get("usage"))

    def _live(self, request, sent_path) -> dict:
        p = self.cfg["params"]
        if not os.environ.get(p["key_env"]):
            return dict(status="blocked_provider", category=f"{p['key_env']} is not set")
        if sent_path.exists():                       # sent before a crash, no answer on disk: it may have been paid for
            return dict(status="unknown", category="delivery unknown after restart", delivered=True)
        if self.sent() >= self.cfg["max_requests"]:
            return dict(status="blocked_budget", category="request limit reached")
        c.write_json(sent_path, dict(request_id=request["request_id"], at=time.time()))
        payload = payload_of(p, request["prompt"])
        for attempt in (1, 2):
            status, body, category = self.send(p["url"], payload, os.environ[p["key_env"]], p["timeout_seconds"])
            if category not in ("refused", "dns") or attempt == 2:
                break                                # only a request that provably never arrived is sent again
        out = dict(http_status=status, category=category, attempts=attempt, delivered=category not in ("refused", "dns"))
        if category == "ok":
            n_in, n_out = old._usage(body)
            price = p.get("price_usd_per_mtok") or {}
            out.update(status="received", content=old.message_content(body), model=old._model_name(body),
                       usage=dict(input_tokens=n_in, output_tokens=n_out) if body.get("usage") else None, finish_reason=body["choices"][0].get("finish_reason"),
                       cost_usd_upper=round((n_in * price["input"] + n_out * price["output"]) / 1e6, 6) if price and body.get("usage") else None)
        else:
            # a server error may come after the work was done and billed; 429 is a refusal before any work
            out["status"] = "unknown" if category in ("read_timeout", "broken") or (status or 0) >= 500 else "failed"
        return out


def _same(have, want) -> bool:
    """A list in the request matches a single wanted member."""
    return want in have if isinstance(have, list) and not isinstance(want, list) else have == want
