"""Background waiter for the team-orch lead (stdlib only). Run it from Claude Code with Bash run_in_background: true:

  "<repo>/.venv/Scripts/python.exe" "<repo>/tools/orch_wait.py" --max 3000   (Linux: <repo>/.venv/bin/python)

It long-polls orchd (/orch/wait, 25 s per call, zero model tokens while waiting) and EXITS when there is an open escalation
the lead has not acked (new or old) — Claude Code then wakes the lead with a task notification, even after the turn ended.
Output: compact briefs, recent events and the cursor. While it runs it heartbeats to orchd, so the Stop hook and the
Telegram fallback know the lead is listening.

Exit codes: 0 = escalation(s) to handle, 1 = --max reached (re-arm), 2 = orchd unreachable > --down-sec, 3 = idle (no
active runs and nothing open: nothing to wait for).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

BASE_URL = os.environ.get("TEAM_ORCH_URL", "http://127.0.0.1:48740").rstrip("/")


class Down(Exception):
    pass


def call(method: str, path: str, params: dict | None = None, body: dict | None = None, timeout: float = 10.0):
    url = BASE_URL + path
    if params:
        url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    req = urllib.request.Request(url, data=json.dumps(body or {}).encode() if method == "POST" else None, method=method,
                                 headers={"Content-Type": "application/json", "X-Orch-Client": "orch_wait"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as ex:
        raise Down(f"HTTP {ex.code}") from None
    except (urllib.error.URLError, OSError, ValueError) as ex:
        raise Down(str(ex)) from None


def local_hhmm(ts: str | None) -> str:
    if not ts:
        return "?"
    try:
        return datetime.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).astimezone().strftime("%H:%M")
    except ValueError:
        return ts


def clip(s: str, n: int) -> str:
    s = s or ""
    return s if len(s) <= n else s[: n - 15] + "\n…[обрезано]"


def ev_line(e: dict) -> str:
    return f"{local_hhmm(e.get('ts'))} {e.get('kind')} {e.get('run') or ''} #{e.get('task') or '-'} {str(e.get('text') or '')[:120]}"


def wake_report(unacked: list[dict], events: list[str], cursor: str, brief_chars: int, max_briefs: int) -> str:
    out = [f"ORCH_WAKE unacked={len(unacked)} cursor={cursor}"]
    briefs: dict[str, dict] = {}
    try:
        allesc = call("GET", "/orch/escalations", {"brief": "true", "deliver": "true",
                                                    "ids": ",".join(e["id"] for e in unacked[:max_briefs])}).get("escalations", [])
        briefs = {e["id"]: e for e in allesc}
    except Down:
        pass
    for i, e in enumerate(unacked):
        task = f" #{e['task']}" if e.get("task") else ""
        out.append(f"\n=== {e['id']} {e['code']} {e.get('kind') or ''} · {e['run']}{task} · с {local_hhmm(e.get('created'))} "
                   f"({e.get('age_min', '?')} мин) · варианты: {', '.join((briefs.get(e['id']) or {}).get('options') or [])}")
        b = (briefs.get(e["id"]) or {}).get("brief")
        out.append(clip(b, brief_chars) if (b and i < max_briefs) else f"why: {e.get('why', '')} (полный brief: get_escalations)")
    if events:
        out.append("\n--- последние события ---")
        out += events[-15:]
    out.append("\nДальше: resolve(esc_id, decision, note) в MCP team-orch; если откладываешь — ack(ids). "
               "Потом снова запусти orch_wait в фоне.")
    return "\n".join(out)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    ap = argparse.ArgumentParser(description="Wait (in background) until team-orch needs the lead")
    ap.add_argument("--max", type=float, default=3000, help="seconds before giving up with exit 1 (0 = no limit)")
    ap.add_argument("--cursor", default=None, help="event cursor (default: the lead's last read cursor kept by orchd)")
    ap.add_argument("--brief-chars", type=int, default=1500)
    ap.add_argument("--max-briefs", type=int, default=3)
    ap.add_argument("--down-sec", type=float, default=120, help="exit 2 if orchd is unreachable this long")
    ap.add_argument("--poll", type=float, default=25, help="long-poll seconds per call (<=25)")
    a = ap.parse_args()

    start = time.time()
    until = start + a.max if a.max > 0 else None
    wid = f"w{os.getpid()}-{int(start)}"
    cursor = a.cursor
    events: list[str] = []
    down_since: float | None = None
    backoff = 2.0
    print(f"orch_wait {wid}: жду эскалаций (max {int(a.max) if a.max else '∞'} c)", flush=True)

    def bye() -> None:
        try:
            call("POST", "/orch/lead/waiter_bye", body={"id": wid}, timeout=3)
        except Down:
            pass

    try:
        while True:
            now = time.time()
            if until and now >= until:
                print(f"ORCH_TIMEOUT после {int(now - start)} c, cursor={cursor or '-'}. Запусти orch_wait в фоне снова, "
                      "если прогоны ещё идут.", flush=True)
                return 1
            try:
                t = max(0.0, min(a.poll, 25.0, (until - now) if until else 25.0))
                w = call("GET", "/orch/wait", {"cursor": cursor, "timeout": t, "limit": 200, "waiter": wid,
                                               "pid": os.getpid(), "until": int(until) if until else None}, timeout=t + 20)
                cursor = w.get("cursor") or cursor
                events += [ev_line(e) for e in w.get("events") or []]
                events = events[-30:]
                if w.get("has_more"):
                    continue
                un = w.get("unacked") or []
                if un:
                    print(wake_report(un, events, cursor or "-", a.brief_chars, a.max_briefs), flush=True)
                    return 0
                st = call("GET", "/orch/lead/state", timeout=5)
                if not st.get("active_runs") and not st.get("open"):
                    print(f"ORCH_IDLE: активных прогонов и открытых эскалаций нет, ждать нечего. cursor={cursor or '-'}", flush=True)
                    if events:
                        print("--- последние события ---\n" + "\n".join(events[-10:]), flush=True)
                    return 3
                down_since, backoff = None, 2.0
            except Down as ex:
                down_since = down_since or time.time()
                if time.time() - down_since > a.down_sec:
                    how = ("powershell -File <каталог team-orchestrator>\\start.ps1" if sys.platform == "win32"
                           else "<каталог team-orchestrator>/start.sh")
                    print(f"ORCH_DOWN: orchd недоступен {int(time.time() - down_since)} c ({ex}). "
                          f"Запусти {how} и снова orch_wait.", flush=True)
                    return 2
                time.sleep(backoff)
                backoff = min(15.0, backoff * 1.7)
    finally:
        bye()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
