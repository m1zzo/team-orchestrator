#!/usr/bin/env bash
# Linux: убирает автозапуск (юнит systemd --user «team-orchestrator»). Сам сервер не останавливает — для этого stop.sh.
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
if command -v systemctl >/dev/null 2>&1; then
  systemctl --user disable team-orchestrator.service >/dev/null 2>&1
fi
rm -f "$UNIT_DIR/team-orchestrator.service"
command -v systemctl >/dev/null 2>&1 && systemctl --user daemon-reload >/dev/null 2>&1
echo "Автозапуск снят. Остановить сейчас: ./stop.sh"
exit 0
