"""Claude Code Stop hook for the team-orch lead (stdlib only).

Blocks ending the turn when orchd has active runs (RUNNING / scouting) but no background orch_wait.py is alive: otherwise
nothing wakes the lead when a role finishes (the root cause of the "lead missed events" problem in sprints). The block
reason tells the lead exactly which command to start in the background.

Loop safety: never blocks when stop_hook_active is true (Claude already continued once because of a Stop hook), at most
one block per session per 90 s, non-lead sessions are ignored, and orchd down = allow (fail open).
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import orch_hooklib as L  # noqa: E402

COOLDOWN = 90


def decide(data: dict, state: dict | None, lead: bool, last_block: float, now: float) -> dict | None:
    if data.get("stop_hook_active"):
        return None
    if not lead or not state:
        return None
    active = state.get("active_runs") or []
    if not active or (state.get("bg_wait") or {}).get("live"):
        return None
    if now - last_block < COOLDOWN:
        return None
    lines = [f"team-orch: идут прогоны {L.runs_line(active)}, но фоновое ожидание orch_wait не запущено — "
             "после конца хода тебя никто не разбудит, когда роль закончит.",
             "Перед тем как закончить ход, запусти в фоне (Bash, run_in_background: true):",
             L.wait_cmd(),
             "Он завершится сам при новой/неподтверждённой эскалации (или когда прогоны закончатся), и ты получишь уведомление."]
    un = state.get("unacked") or []
    if un:
        lines.append(f"Сейчас не подтверждены {len(un)} эскалаций (orch_wait сразу вернёт их): реши (resolve) или ack(ids), если откладываешь:")
        lines += L.esc_lines(un, 4)
    lines.append("Если ждёшь ответа пользователя — всё равно запусти ожидание (оно фоновое и не мешает разговору).")
    return {"decision": "block", "reason": "\n".join(lines)}


def main() -> int:
    data = L.read_stdin()
    sid = str(data.get("session_id") or "")
    if data.get("stop_hook_active"):
        return 0
    lead = L.is_lead_session(sid, data.get("transcript_path"))
    if not lead:
        return 0
    now = time.time()
    out = decide(data, L.lead_state(), lead, float(L.session_entry(sid).get("blocked_at") or 0), now)
    if out:
        L.update_session(sid, blocked_at=now)
        sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001  (a hook must never break the session)
        sys.exit(0)
