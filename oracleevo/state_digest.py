"""The decisions of one arm, without times. Two runs that decided the same have the same digest. Standard library only."""
from __future__ import annotations

from pathlib import Path

from . import common as c
from .memory import State

TIMED = {"seconds", "latency_seconds"}
CACHED = {"sql", "cache_hits"}


def bill(costs: dict) -> dict:
    """Statements are compared as a total. The in-memory cache is empty after a restart, so only the split between run and
    cached moves; requests and tokens are compared exactly."""
    out = {}
    for phase, v in costs.items():
        x = {m: n for m, n in v.items() if m not in TIMED | CACHED}
        if CACHED & set(v):
            x["statements"] = sum(v.get(m, 0) for m in CACHED)
        if x:
            out[phase] = x
    return out


def decisions(arm_dir) -> dict:
    """Final pool, coverage, feedback, requests and bills, read from the state database and the pool files."""
    arm_dir = Path(arm_dir)
    st = State(arm_dir / "state.sqlite", readonly=True)
    try:
        pools = {p.stem: [m["revision"] for m in c.read_json(p)["members"]] for p in sorted((arm_dir / "pools").glob("pool_v*.json"))}
        return dict(
            version=st.meta("active_version"), pools=pools,
            covered=sorted({x["bug_id"] for x in st.rows("cases") if x["status"] == "solved"}),
            cases={x["case_id"]: x["status"] for x in st.rows("cases")},
            gaps={g["gap_id"]: [g["status"], g["attempts"], [[h["before"], h["after"], h["round"]] for h in g["history"]]] for g in st.rows("gaps")},
            evidence={e["evidence_id"]: [e.get("outcome"), e.get("resolution")] for e in st.rows("evidence")},
            candidates={x["revision"]: [x["status"], x["reason"]] for x in st.rows("candidates")},
            counterexamples=sorted(x["cx_id"] for x in st.rows("counterexamples")),
            proposals={p["proposal_id"]: [p["route"], p["status"], p.get("revision")] for p in st.rows("proposals")},
            requests={q["request_id"]: [q["status"], q["prompt_sha256"]] for q in st.rows("requests")},
            releases={x["release_id"]: [x["added"], x["removed"], x["status"]] for x in st.rows("releases")},
            bills=bill(st.costs()),
            events=sorted([e["type"], e["key"], e["parent_ids"]] for e in st.events() if e["type"] not in ("resumed", "finished", "started")))
    finally:
        st.close()


def digest(arm_dir) -> str:
    return c.digest("decisions", decisions(arm_dir))
