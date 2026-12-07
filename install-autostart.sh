#!/usr/bin/env bash
# Linux: автозапуск при входе — юнит systemd --user «team-orchestrator» (без root).
# Юнит запускает app/supervisor.py и перезапускает его при сбое (Restart=on-failure).
# Хочешь, чтобы сервис жил без входа в систему (сервер, ssh) — один раз выполни: loginctl enable-linger "$USER"
set -euo pipefail
BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="$BASE/.venv/bin/python"
[ -x "$PY" ] || { echo "Нет $PY — сначала ./setup.sh" >&2; exit 1; }
command -v systemctl >/dev/null 2>&1 || { echo "systemctl не найден: нужен systemd" >&2; exit 1; }
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
ENV_FILE="${XDG_CONFIG_HOME:-$HOME/.config}/team-orchestrator/env"
mkdir -p "$UNIT_DIR" "$(dirname "$ENV_FILE")"
if [ ! -f "$ENV_FILE" ]; then
  cat > "$ENV_FILE" <<EOT
# Переменные окружения для сервиса (формат KEY=value, без кавычек и export). Права: chmod 600.
# Токен Telegram-бота (если используешь уведомления):
# TEAM_ORCH_TG_TOKEN=
EOT
  chmod 600 "$ENV_FILE"
fi
cat > "$UNIT_DIR/team-orchestrator.service" <<EOT
[Unit]
Description=team-orchestrator: дашборд расхода + orchd

[Service]
Type=simple
WorkingDirectory=$BASE
# PATH на момент установки: сюда попадают npm/nvm/~/.local/bin, где обычно лежат cursor-agent, claude, codex
Environment="PATH=${PATH//%/%%}"
Environment=PYTHONUNBUFFERED=1
EnvironmentFile=-$ENV_FILE
ExecStart=$PY $BASE/app/supervisor.py
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
EOT
if ! systemctl --user daemon-reload 2>/dev/null; then
  echo "Юнит записан в $UNIT_DIR, но systemd --user недоступен (нет user-сессии/шины)." >&2
  echo "Через ssh: export XDG_RUNTIME_DIR=/run/user/\$(id -u) (и loginctl enable-linger \"\$USER\"), затем запусти скрипт ещё раз." >&2
  exit 1
fi
systemctl --user enable team-orchestrator.service
echo "Юнит team-orchestrator.service установлен и включён (автозапуск при входе)."
echo "Запустить сейчас: ./start.sh   Статус: systemctl --user status team-orchestrator   Токены: $ENV_FILE"
