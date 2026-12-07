"""Claude Code hook (UserPromptSubmit / SessionStart incl. source=compact|resume): injects unacked team-orch escalations,
active runs, background-wait status and the current cursor into the lead's context. Silent for non-lead sessions, when
there is nothing to say, or when orchd is down. stdlib only."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import orch_hooklib as L  # noqa: E402


def decide(event: str, data: dict, state: dict | None, lead: bool) -> dict | None:
    """-> hook JSON output or None (print nothing)."""
    if not lead or not state:
        return None
    if event == "session" and str(data.get("source") or "") not in ("compact", "resume", ""):
        return None
    if not state.get("unacked") and not state.get("active_runs"):
        return None
    name = "SessionStart" if event == "session" else "UserPromptSubmit"
    text = L.context_text(state)
    if event == "session":
        text = "Контекст сжат/восстановлен. " + text + "\nЕсли нужен полный brief — get_escalations; skill — how_to."
    return {"hookSpecificOutput": {"hookEventName": name, "additionalContext": text}}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--event", choices=["prompt", "session"], default="prompt")
    a = ap.parse_args()
    data = L.read_stdin()
    lead = L.is_lead_session(str(data.get("session_id") or ""), data.get("transcript_path"))
    out = decide(a.event, data, L.lead_state() if lead else None, lead)
    if out:
        sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001  (a hook must never break the session)
        sys.exit(0)
