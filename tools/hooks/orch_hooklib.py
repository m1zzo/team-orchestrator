"""Shared helpers for the team-orch Claude Code hooks and tools/orch_wait.py (stdlib only, Python 3.10+).

Hooks are installed into ~/.claude/settings.json only by the user (button on /connections). They fire in EVERY Claude Code
session, so each one first checks that this session is a team-orch lead: the transcript mentions the MCP tools
(mcp__team-orch__*) or orch_wait.py. The scan is incremental (offset cached in data/hook_sessions.json). Override with env
TEAM_ORCH_LEAD=1 / 0. If orchd is down, hooks do nothing (fail open: never trap a session).
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parents[2]
BASE_URL = os.environ.get("TEAM_ORCH_URL", "http://127.0.0.1:48740").rstrip("/")
CACHE = BASE / "data" / "hook_sessions.json"
MARKERS = (b"mcp__team-orch__", b"orch_wait.py")
LOCAL_TZ_NOTE = ""


def fwd(p: str | Path) -> str:
    return str(p).replace("\\", "/")


def python_exe() -> str:
    venv = BASE / ".venv" / ("Scripts" if sys.platform == "win32" else "bin") / ("python.exe" if sys.platform == "win32" else "python")
    return fwd(venv if venv.is_file() else sys.executable)


def wait_cmd(max_sec: int = 3000) -> str:
    return f'"{python_exe()}" "{fwd(BASE / "tools" / "orch_wait.py")}" --max {max_sec}'


def http_json(method: str, path: str, body: dict | None = None, timeout: float = 3.0, client: str = "hook"):
    req = urllib.request.Request(BASE_URL + path, data=json.dumps(body or {}).encode() if method == "POST" else None, method=method,
                                 headers={"Content-Type": "application/json", "X-Orch-Client": client})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def lead_state(timeout: float = 3.0) -> dict | None:
    try:
        return http_json("GET", "/orch/lead/state", timeout=timeout)
    except (urllib.error.URLError, OSError, ValueError):
        return None


def read_stdin() -> dict:
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", "replace")
        d = json.loads(raw) if raw.strip() else {}
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _load_cache() -> dict:
    try:
        d = json.loads(CACHE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_cache(d: dict) -> None:
    try:
        now = time.time()
        d = {k: v for k, v in d.items() if now - float(v.get("ts", 0)) < 7 * 86400}
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE.with_name(CACHE.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(d), encoding="utf-8")
        os.replace(tmp, CACHE)
    except OSError:
        pass


def session_entry(session_id: str) -> dict:
    return dict(_load_cache().get(session_id or "?") or {})


def update_session(session_id: str, **kw) -> None:
    c = _load_cache()
    e = dict(c.get(session_id or "?") or {})
    e.update(kw, ts=time.time())
    c[session_id or "?"] = e
    _save_cache(c)


def is_lead_session(session_id: str, transcript_path: str | None) -> bool:
    forced = os.environ.get("TEAM_ORCH_LEAD", "").strip()
    if forced in ("1", "0"):
        return forced == "1"
    e = session_entry(session_id)
    if e.get("lead"):
        return True
    if not transcript_path:
        return False
    p = Path(transcript_path)
    try:
        size = p.stat().st_size
    except OSError:
        return False
    off = int(e.get("offset") or 0)
    if off > size:
        off = 0
    found = False
    try:
        with p.open("rb") as f:
            f.seek(max(0, off - 64))
            tail = b""
            while True:
                chunk = f.read(4 << 20)
                if not chunk:
                    break
                buf = tail + chunk
                if any(m in buf for m in MARKERS):
                    found = True
                    break
                tail = buf[-64:]
    except OSError:
        return False
    update_session(session_id, lead=found, offset=size)
    return found


def esc_lines(unacked: list[dict], limit: int = 6) -> list[str]:
    out = []
    for e in unacked[:limit]:
        task = f" #{e['task']}" if e.get("task") else ""
        seen = "видел" if e.get("delivered") else "НЕ видел"
        out.append(f"- {e['id']} {e['code']} {e.get('kind') or ''} {e['run']}{task}, ждёт {e.get('age_min', '?')} мин ({seen} brief): {e.get('why', '')}")
    if len(unacked) > limit:
        out.append(f"- …и ещё {len(unacked) - limit}")
    return out


def runs_line(active: list[dict]) -> str:
    parts = []
    for r in active:
        bits = [f"в работе {r['in_flight']}"] if r.get("in_flight") else []
        if r.get("waiting_lead"):
            bits.append(f"ждут lead {r['waiting_lead']}")
        if r.get("scouting"):
            bits.append("разведка")
        parts.append(f"{r['run']} ({', '.join(bits) or r.get('status')})")
    return ", ".join(parts)


def context_text(st: dict) -> str:
    lines = ["[team-orch] сводка оркестратора (автоматически, хук):"]
    un = st.get("unacked") or []
    if un:
        lines.append(f"Неподтверждённые эскалации ({len(un)}):")
        lines += esc_lines(un)
        lines.append("→ get_escalations (brief) → resolve(esc_id, decision, note); если откладываешь — ack(ids).")
        if any(e.get("code") == "E10" for e in un):
            lines.append("E10: нужен дизайнер. Сделай макет/спеку в этой сессии и вызови submit_design(run, task, path= или summary=). "
                         "Кодер этой задачи ждёт. resolve(accept) — пропустить дизайнера или принять CLI-дизайн.")
    act = st.get("active_runs") or []
    if act:
        lines.append("Активные прогоны: " + runs_line(act) + ".")
        if (st.get("bg_wait") or {}).get("live"):
            lines.append("Фоновое ожидание orch_wait: работает.")
        else:
            lines.append("Фоновое ожидание orch_wait НЕ запущено. Запусти в фоне (Bash, run_in_background: true) до конца хода: " + wait_cmd())
    cur = st.get("cursor")
    lc = st.get("lead_cursor") or "—"
    n = st.get("events_since_lead_cursor")
    lines.append(f"cursor: текущий {cur}, последний прочитанный lead {lc}" + (f" (+{n} событий)" if n else ""))
    return "\n".join(lines)
