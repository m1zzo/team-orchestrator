"""SQLite schema and connection helpers."""
from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
  path TEXT PRIMARY KEY, kind TEXT, size INTEGER, mtime REAL, offset INTEGER, imported_at TEXT
);
CREATE TABLE IF NOT EXISTS claude_turns (
  msg_id TEXT PRIMARY KEY, request_id TEXT, ts TEXT, session TEXT, project_dir TEXT, cwd TEXT, branch TEXT,
  model TEXT, sidechain INTEGER, inp INTEGER, cache_w INTEGER, cache_w5 INTEGER, cache_w1h INTEGER,
  cache_r INTEGER, out INTEGER, thinking INTEGER, src TEXT, run_id TEXT, run_n INTEGER
);
CREATE INDEX IF NOT EXISTS ix_ct_ts ON claude_turns(ts);
CREATE INDEX IF NOT EXISTS ix_ct_session ON claude_turns(session);
CREATE TABLE IF NOT EXISTS cursor_rows (
  key TEXT PRIMARY KEY, ts TEXT, cloud_agent TEXT, automation TEXT, kind TEXT, model TEXT, max_mode TEXT,
  in_cw INTEGER, in_nocw INTEGER, cache_r INTEGER, out INTEGER, total INTEGER, cost_text TEXT, src TEXT,
  run_id TEXT, role TEXT, task TEXT, part_tag TEXT, ambiguous INTEGER
);
CREATE INDEX IF NOT EXISTS ix_cr_ts ON cursor_rows(ts);
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY, slug TEXT, title TEXT, repo TEXT, location TEXT, status TEXT, closed INTEGER,
  sprint TEXT, created TEXT, last_ts TEXT, tasks_total INTEGER, tasks_accepted INTEGER,
  coder_runs INTEGER, retries INTEGER, review_runs INTEGER, questions INTEGER, engine_exits INTEGER
);
CREATE TABLE IF NOT EXISTS tasks (
  run_id TEXT, num INTEGER, title TEXT, status TEXT, role TEXT, review TEXT, accept TEXT, lead_accept TEXT,
  gate TEXT, coder_runs INTEGER, review_runs INTEGER, accept_runs INTEGER, PRIMARY KEY (run_id, num)
);
CREATE TABLE IF NOT EXISTS participants (
  run_id TEXT, tag TEXT, role TEXT, task TEXT, engine TEXT, model TEXT, status TEXT, started TEXT,
  finished TEXT, exit_code TEXT, has_done INTEGER, out_mtime TEXT, retry_lines INTEGER, PRIMARY KEY (run_id, tag)
);
CREATE TABLE IF NOT EXISTS role_usage (
  run_id TEXT, tag TEXT, role TEXT, task TEXT, model TEXT, ts TEXT, started TEXT, finished TEXT,
  inp INTEGER, cache_w INTEGER, cache_r INTEGER, out INTEGER, session_id TEXT, attempts INTEGER, src TEXT,
  PRIMARY KEY (run_id, tag)
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=60, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    return con


def init(path: Path) -> None:
    con = connect(path)
    con.executescript(SCHEMA)
    cols = {r[1] for r in con.execute("PRAGMA table_info(cursor_rows)")}
    if "superseded" not in cols:
        con.execute("ALTER TABLE cursor_rows ADD COLUMN superseded INTEGER DEFAULT 0")
    from runs_store import ensure_schema as _runs_index_schema  # noqa: WPS433

    _runs_index_schema(con)
    con.commit()
    con.close()
