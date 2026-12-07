#!/usr/bin/env bash
# Linux: создаёт .venv, ставит зависимости, при наличии Node собирает фронтенд, создаёт config.json из примера.
# Использование: ./setup.sh [--no-frontend]
set -euo pipefail
BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$BASE"

PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  for c in python3.13 python3.12 python3.11 python3; do
    if command -v "$c" >/dev/null 2>&1; then PY="$c"; break; fi
  done
fi
[ -n "$PY" ] || { echo "Не найден python3 (нужен 3.11+; проверялось на 3.12/3.13)" >&2; exit 1; }
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' || { echo "Нужен Python 3.11+, найден: $("$PY" --version)" >&2; exit 1; }

if [ ! -x .venv/bin/python ]; then
  echo "== venv: $("$PY" --version)"
  "$PY" -m venv .venv || { echo "venv не создался. Debian/Ubuntu: sudo apt install python3-venv" >&2; exit 1; }
fi
echo "== pip install -r requirements.txt"
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -r requirements.txt

if [ ! -f config.json ]; then
  cp config.example.json config.json
  echo "== создан config.json из config.example.json: поправь пути (claude_projects, cursor_csv_globs, team_repos, orch.tf_scripts, orch.python)"
fi

if [ "${1:-}" != "--no-frontend" ]; then
  if command -v npm >/dev/null 2>&1; then
    echo "== frontend: npm ci && npm run build"
    (cd frontend && npm ci --no-audit --no-fund && npm run build)
  else
    echo "== npm не найден: фронтенд не собран (сервер отдаст упрощённую страницу /legacy). Поставь Node.js LTS и запусти ./setup.sh ещё раз."
  fi
fi
chmod +x start.sh stop.sh restart.sh install-autostart.sh uninstall-autostart.sh setup.sh 2>/dev/null || true
echo "Готово. Дальше: ./start.sh"
