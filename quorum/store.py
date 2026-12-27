"""Durable state for Quorum: runs, step checkpoints, append-only event trace, LLM ledger, cache.

SQLite (WAL) — the whole run can be resumed after a crash: every completed step's
output is committed before the next one starts, and identical LLM calls are served
from the cache so a resumed run never pays twice for the same work.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    tender_id TEXT NOT NULL,
    title TEXT,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    policy_json TEXT,
    credits_spent REAL NOT NULL DEFAULT 0,
    llm_calls INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    approval_json TEXT
);
CREATE TABLE IF NOT EXISTS steps (
    run_id TEXT NOT NULL,
    step_key TEXT NOT NULL,
    role TEXT NOT NULL,
    status TEXT NOT NULL,           -- running | done | failed
    attempts INTEGER NOT NULL DEFAULT 0,
    model TEXT,
    started_at TEXT,
    ended_at TEXT,
    error TEXT,
    output_json TEXT,
    PRIMARY KEY (run_id, step_key)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    agent TEXT,
    payload_json TEXT
);
CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT,
    step_key TEXT,
    role TEXT,
    model TEXT,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    credits REAL,
    latency_s REAL,
    attempts INTEGER,
    cached INTEGER DEFAULT 0,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS cache (
    key TEXT PRIMARY KEY,
    model TEXT,
    content TEXT,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id, id);
CREATE INDEX IF NOT EXISTS idx_steps_run ON steps(run_id);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class Store:
    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
        self._write_lock = threading.Lock()
        with self._connect() as cx:
            cx.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        cx = sqlite3.connect(self.path, timeout=30.0)
        cx.row_factory = sqlite3.Row
        cx.execute("PRAGMA journal_mode=WAL")
        cx.execute("PRAGMA busy_timeout=30000")
        return cx

    # ---- runs -----------------------------------------------------------
    def create_run(self, tender_id: str, title: str, policy: dict) -> str:
        run_id = "run_" + uuid.uuid4().hex[:10]
        ts = now_iso()
        with self._write_lock, self._connect() as cx:
            cx.execute(
                "INSERT INTO runs(id, tender_id, title, status, created_at, updated_at, policy_json) VALUES (?,?,?,?,?,?,?)",
                (run_id, tender_id, title, "queued", ts, ts, json.dumps(policy, ensure_ascii=False)),
            )
        self.add_event(run_id, "run_created", None, {"tender_id": tender_id, "title": title})
        return run_id

    def set_run_status(self, run_id: str, status: str, error: str | None = None) -> None:
        with self._write_lock, self._connect() as cx:
            if status in ("failed", "blocked_budget"):
                cx.execute("UPDATE runs SET status=?, updated_at=?, error=? WHERE id=?",
                           (status, now_iso(), error, run_id))
            else:
                cx.execute("UPDATE runs SET status=?, updated_at=?, error=NULL WHERE id=?",
                           (status, now_iso(), run_id))
        self.add_event(run_id, "run_status", None, {"status": status, **({"error": error} if error else {})})

    def get_run(self, run_id: str) -> dict | None:
        with self._connect() as cx:
            row = cx.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["policy"] = json.loads(d.pop("policy_json") or "{}")
        d["approval"] = json.loads(d.pop("approval_json") or "null")
        return d

    def list_runs(self, limit: int = 30) -> list[dict]:
        with self._connect() as cx:
            rows = cx.execute("SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for row in rows:
            d = dict(row)
            d["policy"] = json.loads(d.pop("policy_json") or "{}")
            d["approval"] = json.loads(d.pop("approval_json") or "null")
            out.append(d)
        return out

    def set_approval(self, run_id: str, approval: dict) -> None:
        with self._write_lock, self._connect() as cx:
            cx.execute(
                "UPDATE runs SET approval_json=?, status=?, updated_at=? WHERE id=?",
                (json.dumps(approval, ensure_ascii=False), "approved", now_iso(), run_id),
            )
        self.add_event(run_id, "human_approval", "human", approval)

    # ---- steps ----------------------------------------------------------
    def step_start(self, run_id: str, step_key: str, role: str) -> None:
        ts = now_iso()
        with self._write_lock, self._connect() as cx:
            cx.execute(
                """INSERT INTO steps(run_id, step_key, role, status, attempts, started_at)
                   VALUES (?,?,?,?,1,?)
                   ON CONFLICT(run_id, step_key) DO UPDATE SET
                     status='running', attempts=attempts+1, started_at=excluded.started_at, error=NULL""",
                (run_id, step_key, role, "running", ts),
            )

    def step_done(self, run_id: str, step_key: str, output: dict, model: str | None = None) -> None:
        with self._write_lock, self._connect() as cx:
            cx.execute(
                """UPDATE steps SET status='done', ended_at=?, output_json=?, model=COALESCE(?, model), error=NULL
                   WHERE run_id=? AND step_key=?""",
                (now_iso(), json.dumps(output, ensure_ascii=False), model, run_id, step_key),
            )

    def step_fail(self, run_id: str, step_key: str, error: str) -> None:
        with self._write_lock, self._connect() as cx:
            cx.execute(
                "UPDATE steps SET status='failed', ended_at=?, error=? WHERE run_id=? AND step_key=?",
                (now_iso(), error[:2000], run_id, step_key),
            )

    def steps(self, run_id: str) -> list[dict]:
        with self._connect() as cx:
            rows = cx.execute("SELECT * FROM steps WHERE run_id=? ORDER BY rowid", (run_id,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["output"] = json.loads(d.pop("output_json") or "null")
            out.append(d)
        return out

    def completed_steps(self, run_id: str) -> dict[str, dict]:
        with self._connect() as cx:
            rows = cx.execute("SELECT step_key, output_json FROM steps WHERE run_id=? AND status='done'", (run_id,)).fetchall()
        return {r["step_key"]: json.loads(r["output_json"]) for r in rows}

    # ---- events ---------------------------------------------------------
    def add_event(self, run_id: str, kind: str, agent: str | None, payload: dict) -> int:
        with self._write_lock, self._connect() as cx:
            cur = cx.execute(
                "INSERT INTO events(run_id, ts, kind, agent, payload_json) VALUES (?,?,?,?,?)",
                (run_id, now_iso(), kind, agent, json.dumps(payload, ensure_ascii=False)),
            )
            return cur.lastrowid

    def events(self, run_id: str, after_id: int = 0, limit: int = 2000) -> list[dict]:
        with self._connect() as cx:
            rows = cx.execute(
                "SELECT * FROM events WHERE run_id=? AND id>? ORDER BY id LIMIT ?", (run_id, after_id, limit)
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["payload"] = json.loads(d.pop("payload_json") or "{}")
            out.append(d)
        return out

    # ---- LLM ledger + cache ---------------------------------------------
    def record_llm_call(self, run_id: str | None, step_key: str | None, role: str, model: str,
                        prompt_tokens: int, completion_tokens: int, credits: float,
                        latency_s: float, attempts: int, cached: bool) -> None:
        with self._write_lock, self._connect() as cx:
            cx.execute(
                """INSERT INTO llm_calls(run_id, step_key, role, model, prompt_tokens, completion_tokens, credits,
                                         latency_s, attempts, cached, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (run_id, step_key, role, model, prompt_tokens, completion_tokens, credits,
                 latency_s, attempts, 1 if cached else 0, now_iso()),
            )
            if run_id and not cached:
                cx.execute(
                    "UPDATE runs SET credits_spent = credits_spent + ?, llm_calls = llm_calls + 1, updated_at=? WHERE id=?",
                    (credits, now_iso(), run_id),
                )

    def cache_get(self, key: str) -> dict | None:
        with self._connect() as cx:
            row = cx.execute("SELECT * FROM cache WHERE key=?", (key,)).fetchone()
        return dict(row) if row else None

    def cache_put(self, key: str, model: str, content: str, prompt_tokens: int, completion_tokens: int) -> None:
        with self._write_lock, self._connect() as cx:
            cx.execute(
                "INSERT OR REPLACE INTO cache(key, model, content, prompt_tokens, completion_tokens, created_at) VALUES (?,?,?,?,?,?)",
                (key, model, content, prompt_tokens, completion_tokens, now_iso()),
            )

    def usage(self, run_id: str | None = None) -> dict:
        q = "SELECT COUNT(*) AS calls, COALESCE(SUM(credits),0) AS credits, COALESCE(SUM(prompt_tokens),0) AS pt, COALESCE(SUM(completion_tokens),0) AS ct, COALESCE(AVG(latency_s),0) AS avg_lat, COALESCE(SUM(cached),0) AS cached FROM llm_calls"
        args: tuple = ()
        if run_id:
            q += " WHERE run_id=?"
            args = (run_id,)
        with self._connect() as cx:
            r = cx.execute(q, args).fetchone()
        return {"calls": r["calls"], "credits": round(r["credits"], 6), "prompt_tokens": r["pt"],
                "completion_tokens": r["ct"], "avg_latency_s": round(r["avg_lat"], 2), "cached": r["cached"]}


class Budget:
    """Per-run credit + call governor shared by every agent thread of the run."""

    def __init__(self, max_credits: float, max_calls: int, spent_credits: float = 0.0, calls: int = 0):
        self.max_credits = max_credits
        self.max_calls = max_calls
        self.spent_credits = spent_credits
        self.calls = calls
        self._lock = threading.Lock()

    def reserve(self, est_credits: float) -> None:
        with self._lock:
            if self.spent_credits + est_credits > self.max_credits + 1e-12:
                raise BudgetExceeded(
                    f"credit budget exhausted: spent {self.spent_credits:.4f} + estimate {est_credits:.4f} > cap {self.max_credits:.4f}")
            if self.calls + 1 > self.max_calls:
                raise BudgetExceeded(f"call budget exhausted: {self.calls} >= {self.max_calls}")
            # optimistic reservation keeps concurrent threads from overshooting
            self.spent_credits += est_credits

    def settle(self, reserved: float, actual: float) -> None:
        with self._lock:
            self.spent_credits += (actual - reserved)
            self.calls += 1


class BudgetExceeded(Exception):
    pass
