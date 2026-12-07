"""Persistent orchd event feed + escalation/decision log in the dashboard SQLite (data/orch.db).

Before this, the feed lived only in memory (lost on restart, so wait_for_escalation/SSE cursors broke). Now every event
gets a global, monotonically increasing seq in table orch_events; the cursor is "<gen>:<seq>" where gen is a constant stored
in meta (orch_event_gen), so a cursor taken before a restart stays valid after it. Escalations and decisions are mirrored
into orch_escalations (the run's state/orch.json stays the source of truth for the state machine).

Migrations: meta.orch_schema = N; each step is idempotent. Retention: events older than N days are pruned (config
orch.event_retention_days, default 30; 0 = keep forever) — escalations are kept.

Delivery guarantees (step 11): a sidecar high-water mark (<db>.hwm = {"gen", "seq"}) is written after every append. If the DB
on start is behind the mark of the same generation (DB restored from an older copy, lost WAL), the generation is bumped so
old cursors report gap=True instead of silently skipping re-used seq numbers. orch_schema 2 adds delivered/acked to the
escalation log.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

MIGRATIONS: list[str] = [
    # 1: event feed + escalation log
    """
    CREATE TABLE IF NOT EXISTS orch_events (
      seq INTEGER PRIMARY KEY, ts TEXT NOT NULL, kind TEXT NOT NULL, run TEXT, run_dir TEXT, task TEXT, esc_id TEXT, text TEXT
    );
    CREATE INDEX IF NOT EXISTS ix_oe_ts ON orch_events(ts);
    CREATE INDEX IF NOT EXISTS ix_oe_run ON orch_events(run);
    CREATE TABLE IF NOT EXISTS orch_escalations (
      id TEXT PRIMARY KEY, run TEXT, run_dir TEXT, code TEXT, kind TEXT, task INTEGER, why TEXT, created TEXT,
      status TEXT, decision TEXT, note TEXT, resolved TEXT, brief TEXT
    );
    CREATE INDEX IF NOT EXISTS ix_oesc_created ON orch_escalations(created);
    CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
    """,
    # 2: delivery bookkeeping for escalations (first delivery of the brief to the lead, explicit ack, telegram reminders)
    """
    ALTER TABLE orch_escalations ADD COLUMN delivered TEXT;
    ALTER TABLE orch_escalations ADD COLUMN acked TEXT;
    ALTER TABLE orch_escalations ADD COLUMN ack_note TEXT;
    ALTER TABLE orch_escalations ADD COLUMN reminded INTEGER DEFAULT 0;
    """,
]


class EventStore:
    def __init__(self, path: Path, retention_days: int = 30, log: Callable[[str], None] | None = None):
        self.path = Path(path)
        self.retention_days = int(retention_days)
        self.log = log or (lambda m: None)
        self.lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(str(self.path), timeout=10, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA synchronous=NORMAL")
        self.migrate()
        self.gen = int(self._meta("orch_event_gen") or 0)
        if not self.gen:
            self.gen = int(time.time())
            self._set_meta("orch_event_gen", str(self.gen))
        self.hwm_path = self.path.with_name(self.path.name + ".hwm")
        self.diverged = False
        hwm = self._read_hwm()
        if hwm and int(hwm.get("gen") or 0) == self.gen and int(hwm.get("seq") or 0) > self.last_seq():
            self.log(f"orch.db behind its high-water mark (seq {self.last_seq()} < {hwm.get('seq')}): new event generation")
            self.bump_gen()
            self.diverged = True
        self.n_since_prune = 0
        self.prune()

    # ---- schema
    def _meta(self, key: str) -> str | None:
        try:
            r = self.con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return r[0] if r else None
        except sqlite3.OperationalError:
            return None

    def _set_meta(self, key: str, value: str) -> None:
        self.con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, value))
        self.con.commit()

    def get_meta(self, key: str) -> str | None:
        with self.lock:
            return self._meta(key)

    def set_meta(self, key: str, value: str) -> None:
        with self.lock:
            self._set_meta(key, value)

    def bump_gen(self) -> int:
        """New event generation: every cursor of the old one gets gap=True (the lead re-reads open escalations)."""
        with self.lock:
            self.gen = max(int(time.time()), self.gen + 1)
            self._set_meta("orch_event_gen", str(self.gen))
            self._write_hwm(self.last_seq())
            return self.gen

    def _read_hwm(self) -> dict | None:
        try:
            d = json.loads(self.hwm_path.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else None
        except (OSError, ValueError):
            return None

    def _write_hwm(self, seq: int) -> None:
        try:
            tmp = self.hwm_path.with_name(self.hwm_path.name + ".tmp")
            tmp.write_text(json.dumps({"gen": self.gen, "seq": int(seq)}), encoding="utf-8")
            os.replace(tmp, self.hwm_path)
        except OSError as ex:
            self.log(f"hwm write failed: {ex!r}")

    def migrate(self) -> int:
        with self.lock:
            self.con.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
            v = int(self._meta("orch_schema") or 0)
            for i, sql in enumerate(MIGRATIONS[v:], start=v + 1):
                self.con.executescript(sql)
                self._set_meta("orch_schema", str(i))
                self.log(f"orch.db migrated to orch_schema={i}")
            return len(MIGRATIONS)

    # ---- events
    def last_seq(self) -> int:
        with self.lock:
            return int(self.con.execute("SELECT COALESCE(MAX(seq), 0) FROM orch_events").fetchone()[0])

    def append(self, ev: dict) -> int:
        with self.lock:
            cur = self.con.execute("INSERT INTO orch_events(ts, kind, run, run_dir, task, esc_id, text) VALUES (?,?,?,?,?,?,?)",
                                   (ev["ts"], ev["kind"], ev.get("run"), ev.get("run_dir"),
                                    None if ev.get("task") is None else str(ev["task"]), ev.get("esc_id"), ev.get("text")))
            self.con.commit()
            seq = int(cur.lastrowid or 0)
            self._write_hwm(seq)
            self.n_since_prune += 1
            if self.n_since_prune >= 200:
                self.prune()
            return seq

    def oldest_seq(self) -> int:
        with self.lock:
            return int(self.con.execute("SELECT COALESCE(MIN(seq), 0) FROM orch_events").fetchone()[0])

    @staticmethod
    def _row(r: sqlite3.Row) -> dict:
        t = r["task"]
        return {"seq": r["seq"], "ts": r["ts"], "kind": r["kind"], "run": r["run"],
                "task": int(t) if t is not None and str(t).isdigit() else t, "esc_id": r["esc_id"], "text": r["text"]}

    def since(self, seq: int, limit: int = 500) -> list[dict]:
        with self.lock:
            rows = self.con.execute("SELECT * FROM orch_events WHERE seq > ? ORDER BY seq LIMIT ?", (seq, limit)).fetchall()
        return [self._row(r) for r in rows]

    def recent(self, limit: int = 500, run: str | None = None) -> list[dict]:
        q, args = "SELECT * FROM orch_events", []  # type: tuple[str, list]
        if run:
            q += " WHERE run = ?"
            args.append(run)
        q += " ORDER BY seq DESC LIMIT ?"
        args.append(limit)
        with self.lock:
            rows = self.con.execute(q, args).fetchall()
        return [self._row(r) for r in reversed(rows)]

    def prune(self) -> int:
        self.n_since_prune = 0
        if self.retention_days <= 0:
            return 0
        cut = (datetime.now(timezone.utc) - timedelta(days=self.retention_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self.lock:
            # never delete the newest event: it carries the current seq after a restart
            n = self.con.execute("DELETE FROM orch_events WHERE ts < ? AND seq < (SELECT MAX(seq) FROM orch_events)", (cut,)).rowcount
            self.con.commit()
        if n:
            self.log(f"orch events pruned: {n} older than {self.retention_days} d")
        return n

    def stats(self) -> dict:
        with self.lock:
            r = self.con.execute("SELECT COUNT(*), MIN(ts), MAX(seq) FROM orch_events").fetchone()
            e = self.con.execute("SELECT COUNT(*) FROM orch_escalations").fetchone()[0]
        return {"events": r[0], "oldest": r[1], "last_seq": r[2] or 0, "escalations": e, "retention_days": self.retention_days,
                "gen": self.gen, "schema": int(self._meta("orch_schema") or 0), "db": str(self.path)}

    # ---- escalations / decisions
    def upsert_esc(self, st: dict, e: dict) -> None:
        res = e.get("resolution") or {}
        with self.lock:
            self.con.execute(
                "INSERT INTO orch_escalations(id, run, run_dir, code, kind, task, why, created, status, decision, note, resolved, brief, "
                "delivered, acked, ack_note, reminded) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "status=excluded.status, decision=excluded.decision, note=excluded.note, resolved=excluded.resolved, brief=excluded.brief, "
                "delivered=excluded.delivered, acked=excluded.acked, ack_note=excluded.ack_note, reminded=excluded.reminded",
                (e["id"], st.get("slug"), st.get("run_dir"), e.get("code"), e.get("kind"), e.get("task"), e.get("why"), e.get("created"),
                 e.get("status"), res.get("decision"), res.get("note"), res.get("ts"), e.get("brief"),
                 e.get("delivered"), e.get("acked"), e.get("ack_note"), int(e.get("reminded") or 0)))
            self.con.commit()

    def history(self, limit: int = 200, run: str | None = None, resolved_only: bool = True) -> list[dict]:
        q = ("SELECT id, run, code, kind, task, why, created, status, decision, note, resolved, delivered, acked "
             "FROM orch_escalations WHERE 1=1")
        args: list = []
        if resolved_only:
            q += " AND status = 'resolved'"
        if run:
            q += " AND run = ?"
            args.append(run)
        q += " ORDER BY COALESCE(resolved, created) DESC LIMIT ?"
        args.append(limit)
        with self.lock:
            return [dict(r) for r in self.con.execute(q, args).fetchall()]

    def close(self) -> None:
        with self.lock:
            self.con.close()
