"""State database: append-only events, the five memory tables and the cost ledger.

Only the controller opens it for writing. Workers receive JSON views and return JSON results, so a retry of the same
work finds its business key and changes nothing.

Logical memory tables: primitives, candidates, evidence, counterexamples, gaps. The rest is bookkeeping.
"""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from . import common as c

MEMORY = ("primitives", "candidates", "evidence", "counterexamples", "gaps")
TABLES = (*MEMORY, "cases", "requests", "proposals", "validations", "releases", "rounds", "batches", "reviews")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events(
  seq INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT UNIQUE NOT NULL, type TEXT NOT NULL, key TEXT NOT NULL,
  round INTEGER, split TEXT, pool_version INTEGER, parent_ids TEXT NOT NULL, payload TEXT NOT NULL, at REAL NOT NULL,
  UNIQUE(type, key));
CREATE TABLE IF NOT EXISTS ledger(key TEXT, metric TEXT, phase TEXT, amount REAL NOT NULL, PRIMARY KEY(key, metric));
CREATE TABLE IF NOT EXISTS access(
  id INTEGER PRIMARY KEY, seq INTEGER, tbl TEXT, op TEXT, actor TEXT, round INTEGER, purpose TEXT, ids TEXT,
  UNIQUE(tbl, op, actor, round, purpose, ids));
""" + "\n".join(f"""
CREATE TABLE IF NOT EXISTS {t}(
  id TEXT PRIMARY KEY, kind TEXT, status TEXT, round INTEGER, created INTEGER, updated INTEGER, body TEXT NOT NULL);
""" for t in TABLES)


class State:
    """One writer. `identity` holds the fields every event must carry (run_id, arm, seed, config_digest, build_digest)."""

    def __init__(self, path: Path, identity: dict | None = None, readonly: bool = False):
        self.path = Path(path)
        if readonly:
            self.con = sqlite3.connect(f"file:{self.path.as_posix()}?mode=ro", uri=True)
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.con = sqlite3.connect(self.path, isolation_level=None)
            self.con.execute("PRAGMA synchronous=FULL")
            self.con.executescript(SCHEMA)
        self.con.row_factory = sqlite3.Row
        self.depth = 0
        if identity is not None:
            old = self.meta("identity")
            if old is not None and old != identity:
                raise ValueError("state.sqlite belongs to a different configuration; start a new run")
            self.set_meta("identity", identity)
        self.identity = self.meta("identity") or {}

    # ------------------------------------------------------------ transactions
    @contextmanager
    def tx(self):
        """Nested calls join the outer transaction."""
        if self.depth == 0:
            self.con.execute("BEGIN IMMEDIATE")
        self.depth += 1
        try:
            yield
        except BaseException:
            self.depth -= 1
            if self.depth == 0:
                self.con.execute("ROLLBACK")
            raise
        self.depth -= 1
        if self.depth == 0:
            self.con.execute("COMMIT")

    def close(self):
        self.con.close()

    # ------------------------------------------------------------ meta
    def meta(self, key: str):
        try:
            row = self.con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        except sqlite3.OperationalError:
            return None
        return None if row is None else json.loads(row[0])

    def set_meta(self, key: str, value) -> None:
        self.con.execute("INSERT INTO meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, c.canon(value)))

    # ------------------------------------------------------------ events
    def event(self, kind: str, key: str, payload: dict, parents=(), round: int | None = None, split: str | None = None,
              pool_version: int | None = None) -> str:
        """Append once per business key. A repeat with the same key returns the first event id and writes nothing."""
        eid = c.short("ev", kind, key)
        self.con.execute("INSERT OR IGNORE INTO events(event_id,type,key,round,split,pool_version,parent_ids,payload,at) "
                         "VALUES(?,?,?,?,?,?,?,?,?)", (eid, kind, key, round, split, pool_version, c.canon(sorted(set(parents))),
                                                      c.canon(payload), time.time()))
        return eid

    def has(self, kind: str, key: str) -> bool:
        return self.con.execute("SELECT 1 FROM events WHERE type=? AND key=?", (kind, key)).fetchone() is not None

    def get_event(self, kind: str, key: str) -> dict | None:
        row = self.con.execute("SELECT * FROM events WHERE type=? AND key=?", (kind, key)).fetchone()
        return None if row is None else self._event(row)

    def events(self, kind: str | None = None, upto: int | None = None) -> list[dict]:
        q, args = "SELECT * FROM events WHERE 1", []
        if kind:
            q, args = q + " AND type=?", [*args, kind]
        if upto is not None:
            q, args = q + " AND seq<=?", [*args, upto]
        return [self._event(r) for r in self.con.execute(q + " ORDER BY seq", args)]

    def _event(self, row) -> dict:
        return {**self.identity, **{k: row[k] for k in ("seq", "event_id", "type", "key", "round", "split", "pool_version", "at")},
                "parent_ids": json.loads(row["parent_ids"]), "payload": json.loads(row["payload"])}

    def last_seq(self) -> int:
        return self.con.execute("SELECT coalesce(max(seq),0) FROM events").fetchone()[0]

    # ------------------------------------------------------------ tables
    def put(self, table: str, id: str, body: dict, *, kind: str | None = None, status: str | None = None, round: int | None = None) -> None:
        """Insert or replace one row. `created` keeps the first write, `updated` the latest."""
        now = self.last_seq()
        self.con.execute(f"INSERT INTO {_name(table)} VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET kind=excluded.kind, "
                         "status=excluded.status, round=coalesce(excluded.round, round), updated=excluded.updated, body=excluded.body",
                         (id, kind, status, round, now, now, c.canon(body)))

    def get(self, table: str, id: str) -> dict | None:
        row = self.con.execute(f"SELECT body FROM {_name(table)} WHERE id=?", (id,)).fetchone()
        return None if row is None else json.loads(row[0])

    def rows(self, table: str, where: str = "1", args=()) -> list[dict]:
        return [json.loads(r[0]) for r in self.con.execute(f"SELECT body FROM {_name(table)} WHERE {where} ORDER BY created, id", args)]

    def count(self, table: str, where: str = "1", args=()) -> int:
        return self.con.execute(f"SELECT count(*) FROM {_name(table)} WHERE {where}", args).fetchone()[0]

    # ------------------------------------------------------------ cost and access records
    def charge(self, key: str, phase: str, **amounts) -> None:
        """Costs are keyed by the work they paid for, so repeating the commit of one piece of work is free."""
        for metric, amount in amounts.items():
            if amount:
                self.con.execute("INSERT OR IGNORE INTO ledger VALUES(?,?,?,?)", (key, metric, phase, amount))

    def spent(self, metric: str, phase: str | None = None) -> float:
        q, args = "SELECT coalesce(sum(amount),0) FROM ledger WHERE metric=?", [metric]
        if phase:
            q, args = q + " AND phase=?", [*args, phase]
        return self.con.execute(q, args).fetchone()[0]

    def costs(self) -> dict:
        out: dict = {}
        for phase, metric, amount in self.con.execute("SELECT phase, metric, sum(amount) FROM ledger GROUP BY 1,2 ORDER BY 1,2"):
            out.setdefault(phase, {})[metric] = round(amount, 6)
        return out

    def touch(self, table: str, op: str, actor: str, purpose: str, ids, round: int | None = None) -> None:
        """Who read or wrote which memory items, and for which decision."""
        ids = sorted(set(ids))
        if ids:
            self.con.execute("INSERT OR IGNORE INTO access(seq,tbl,op,actor,round,purpose,ids) VALUES(?,?,?,?,?,?,?)",
                             (self.last_seq(), _name(table), op, actor, -1 if round is None else round, purpose, c.canon(ids)))

    def accesses(self) -> list[dict]:
        return [{**dict(r), "ids": json.loads(r["ids"])} for r in self.con.execute("SELECT * FROM access ORDER BY id")]


def _name(table: str) -> str:
    if table not in TABLES:
        raise ValueError(f"unknown table {table}")
    return table
