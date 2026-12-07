#!/usr/bin/env bash
# Linux: запуск дашборда/orchd в фоне через супервизор (app/supervisor.py перезапускает сервер при падении).
# Если включён автозапуск (systemd --user юнит team-orchestrator) — запускает юнит, иначе отдельный процесс (setsid + nohup).
set -u
BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="$BASE/.venv/bin/python"
SUP="$BASE/app/supervisor.py"
mkdir -p "$BASE/data" "$BASE/logs"
[ -x "$PY" ] || { echo "Нет $PY — сначала ./setup.sh" >&2; exit 1; }
[ -f "$BASE/config.json" ] || { echo "Нет config.json — скопируй config.example.json (или ./setup.sh)" >&2; exit 1; }

rm -f "$BASE/data/stop.flag"
RUNNING="$(pgrep -f -- "$PY $SUP" || true)"
if [ -n "$RUNNING" ]; then
  echo "Супервизор уже запущен: PID $(echo $RUNNING | tr '\n' ' ')"
  exit 0
fi

if command -v systemctl >/dev/null 2>&1 && systemctl --user is-enabled team-orchestrator.service >/dev/null 2>&1; then
  systemctl --user start team-orchestrator.service
  echo "Запущен юнит team-orchestrator.service. Логи: $BASE/logs/supervisor.log, server.log; journalctl --user -u team-orchestrator"
else
  cd "$BASE"
  setsid nohup "$PY" "$SUP" >> "$BASE/logs/supervisor.out" 2>&1 < /dev/null &
  echo "Запущен супервизор PID $!. Логи: $BASE/logs/supervisor.log, server.log"
fi
