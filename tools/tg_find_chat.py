"""Find the Telegram chat_id for team-orch notifications (getUpdates) and optionally save it.

  python tools/tg_find_chat.py            # list chats that wrote to the bot (send /start to the bot first)
  python tools/tg_find_chat.py --use ID   # write telegram.chat_id to config.json (backup .bak-<time>) + test message
The token is read from user env TEAM_ORCH_TG_TOKEN and never printed. Restart the service afterwards (restart.ps1) or use the
«Найти chat_id» button on /connections, which also re-creates the notifier without a restart.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "app"))
from orch.notify import find_chats, send_test  # noqa: E402


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--use", help="chat_id to save into config.json")
    ap.add_argument("--no-test", action="store_true")
    a = ap.parse_args()
    cfg_p = BASE / "config.json"
    cfg = json.loads(cfg_p.read_text(encoding="utf-8-sig"))
    if not a.use:
        r = find_chats(cfg)
        if not r.get("ok"):
            print("ошибка:", r.get("error"))
            return 2
        print(f"бот @{r.get('bot')}; чатов: {len(r['chats'])}")
        for c in r["chats"]:
            print(f"  {c['chat_id']:>15}  {c.get('type')}  {c.get('name') or c.get('username') or ''}  «{c.get('text') or ''}»")
        return 0 if r["chats"] else 1
    bak = cfg_p.with_name(cfg_p.name + ".bak-" + time.strftime("%Y%m%d-%H%M%S"))
    shutil.copy2(cfg_p, bak)
    tg = cfg.setdefault("telegram", {})
    tg["chat_id"] = a.use.strip()
    tg.setdefault("enabled", True)
    tg.setdefault("token_env", "TEAM_ORCH_TG_TOKEN")
    tmp = cfg_p.with_name(cfg_p.name + ".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(cfg_p)
    print(f"chat_id записан, копия: {bak.name}")
    if not a.no_test:
        print("тест:", send_test(cfg, tg["chat_id"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
