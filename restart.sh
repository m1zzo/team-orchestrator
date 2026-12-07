#!/usr/bin/env bash
# Linux: stop + start (как restart.ps1; проверки «нет активных ролей» нет — смотри /orchestrator перед перезапуском).
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
"$DIR/stop.sh"
sleep 2
exec "$DIR/start.sh"
