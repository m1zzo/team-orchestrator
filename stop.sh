#!/usr/bin/env bash
# Linux: останавливает только супервизор и сервер этого проекта (по командной строке). Другие python-процессы не трогает.
# data/stop.flag не даёт супервизору/юниту поднять сервер снова до start.sh или до следующей загрузки.
set -u
BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="$BASE/.venv/bin/python"
mkdir -p "$BASE/data"
date -Iseconds > "$BASE/data/stop.flag"

if command -v systemctl >/dev/null 2>&1 && systemctl --user is-active team-orchestrator.service >/dev/null 2>&1; then
  systemctl --user stop team-orchestrator.service && echo "Остановлен юнит team-orchestrator.service"
fi

found=0
for pat in "$PY $BASE/app/supervisor.py" "$PY $BASE/app/server.py"; do
  pids="$(pgrep -f -- "$pat" || true)"
  for p in $pids; do
    kill "$p" 2>/dev/null && echo "Остановлен PID $p ($(basename "${pat##* }"))" && found=1
  done
done
# дать серверу закрыть сокеты; если завис — добить
sleep 1
for pat in "$PY $BASE/app/supervisor.py" "$PY $BASE/app/server.py"; do
  for p in $(pgrep -f -- "$pat" || true); do kill -9 "$p" 2>/dev/null; done
done
[ "$found" = 1 ] || echo "Не запущен"
exit 0
