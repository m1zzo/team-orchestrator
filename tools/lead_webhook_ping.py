r"""Send ONE test message through the lead webhook (code PING). Only run this when the owner says the receiver is registered.

  .venv\Scripts\python.exe tools\lead_webhook_ping.py            # refuses while lead_webhook.enabled is false
  .venv\Scripts\python.exe tools\lead_webhook_ping.py --force    # send anyway (receiver registration check)
Prints status only; never the secret or the URL path.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE / "app"))
from orch import webhook as wh  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    cfg = json.loads((BASE / "config.json").read_text(encoding="utf-8-sig"))
    if not (cfg.get("lead_webhook") or {}).get("enabled") and not a.force:
        print("lead_webhook.enabled is false: not sending (use --force to test the receiver)")
        return 2
    h = wh.make_lead_webhook(cfg, BASE, print, force=True)
    if h is None:
        print("lead webhook not configured (url / secret_file)")
        return 2
    p = {"source": "orchd", "event": "ping", "run": "-", "esc_id": None, "code": "PING", "kind": "PING", "task": None,
         "title": "orchd lead webhook ping", "options": [], "brief": "ping from tools/lead_webhook_ping.py", "run_dir": None, "ts": wh._iso_now()}
    ok = h.post(p)
    print("PING", "ok" if ok else "FAILED", h.stats)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())