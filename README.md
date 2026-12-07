# team-orchestrator

Локальный дашборд расхода ИИ-агентов (токены, деньги, активность) и **orchd** — детерминированный оркестратор,
который ведёт фичу через конвейер ролей: разведка → QA → дизайнер → кодер → gate → ревьюеры → приёмщик → вторая приёмка лидом.
Лид (сессия Claude Code, Cursor или Codex) общается с orchd через MCP-сервер `team-orch`, orchd зовёт его только когда нужно человеческое решение (эскалации E1–E10).

Всё работает локально: FastAPI + SQLite + Vue-интерфейс, порт `48740`.

> **Важно: чего нет в этом репозитории.** orchd вызывает внешние скрипты навыка **team-feature**
> (`run_engine.py`, `gate.py`, `init_run.py`, `plan_lint.py`, `teams_overlap.py`, `handoff.py`, `registry.py`, `team_mail.py`, `tf_paths.py` и др.).
> Они лежат в каталоге `scripts\` навыка и сюда **не входят**. Путь к ним задаётся в `config.json` → `orch.tf_scripts`
> (или переменной окружения `TEAM_FEATURE_SCRIPTS`). Без них работает только часть «дашборд расхода»; запуск прогонов и ролей — нет.

## Содержание

1. [Что это](#что-это)
2. [Требования](#требования)
3. [Установка (Windows)](#установка)
4. [Linux](#linux)
5. [Подключение агента (MCP + скилл)](#подключение-агента-mcp--скилл)
6. [Движки и модели](#движки-и-модели)
7. [Схемы](#схемы)
8. [Gate](#gate)
9. [Бюджеты и эскалации](#бюджеты-и-эскалации)
10. [Защита от записи и изоляция](#защита-от-записи-и-изоляция)
11. [Tailscale: только чтение](#tailscale-только-чтение)
12. [Telegram и webhook](#telegram-и-webhook)
13. [Архитектурные решения (ADR)](#архитектурные-решения-adr)
14. [Адаптация под свои задачи](#адаптация-под-свои-задачи)
15. [Тесты и E2E](#тесты-и-e2e)
16. [Что не коммитить](#что-не-коммитить)

## Что это

**Дашборд (только чтение).** Импортирует расход из:
- Claude Code: `~\.claude\projects\**\*.jsonl` (инкрементально, дедуп по `message.id`);
- Cursor: CSV «Dashboard → Usage → Export CSV» (глобы в `cursor_csv_globs`; положи файл в `inbox\`, дубли строк отбрасываются);
- прогонов team-feature / orchd (каталог прогонов `runs_root`).

Цены — `prices.json` (USD за 1M токенов); модели без цены показываются как «нет цены». Данные хранятся в `data\orch.db` (SQLite).

**Оркестратор orchd.** Живёт в том же процессе, что и дашборд (`app\orch\*`, HTTP `/orch/*`). Ведёт только прогоны с `"driver": "orch"` в `run.json`.
Состояние прогона: `<RUN_DIR>\state\orch.json`, брифы эскалаций: `<RUN_DIR>\state\escalations\*.md`.

Страницы интерфейса: `/` обзор, `/usage` расход, `/orchestrator` прогоны, `/schemes` схемы, `/engines` движки, `/connections` подключения (MCP, Telegram), `/settings`. API: `/api/docs`.

## Требования

- Windows 10/11 (скрипты — PowerShell, автозапуск — Планировщик задач) или Linux (скрипты `*.sh`, автозапуск — `systemd --user`, см. раздел [Linux](#linux)).
- Python 3.12 (`requirements.txt`: fastapi, uvicorn, watchdog, pytest).
- Node.js (LTS) — только чтобы собрать фронтенд (`frontend\`, Vue 3 + Naive UI + vue-flow).
- Git (для worktree-изоляции задач).
- Хотя бы один CLI-агент: Cursor CLI (`cursor-agent`), Claude Code (`claude`), Codex CLI (`codex`); адаптеры есть ещё для Ollama, Aider, OpenCode, Gemini CLI.
- Навык team-feature (см. предупреждение выше).

## Установка

Этот раздел — Windows; для Linux см. [Linux](#linux).

В примерах `<repo>` — каталог, куда ты клонировал репозиторий.

```powershell
cd <repo>
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# фронтенд
cd frontend
npm install
npm run build        # собирает frontend\dist, его отдаёт сервер
cd ..

# конфиг
Copy-Item config.example.json config.json
notepad config.json
```

Что обязательно поправить в `config.json` (абсолютные пути; `~` и `%VAR%` в них **не раскрываются**):

| Ключ | Что это |
|------|---------|
| `claude_projects` | каталог логов Claude Code, обычно `C:\Users\<you>\.claude\projects` |
| `cursor_csv_globs` | где лежат CSV с usage Cursor (например `...\Downloads\usage-events-*.csv` и `<repo>\inbox\*.csv`) |
| `team_repos` | репозитории, где ведутся прогоны |
| `orch.tf_scripts` | каталог `scripts\` навыка team-feature |
| `orch.python` | полный путь к `python.exe` |
| `runs_root` | каталог прогонов; пусто = значение по умолчанию |
| `hosts` | `["127.0.0.1"]`; `"tailscale"` добавляет Tailscale IPv4 (только чтение, см. ниже) |

Остальные ключи (необязательные, значения по умолчанию из кода): `import_interval_sec` 300, `ctx_warn_tokens` 150000, `role_long_running_min` 30,
`attribution_pad_before_sec` 30 / `attribution_pad_after_sec` 90, `orch.max_parallel` 4, `orch.max_auto_retries` 2, `orch.task_token_budget`,
`orch.lead_idle_sec` 120, `orch.rescan_sec` 30, `orch.strict_scope` true, `orch.isolation` (`worktree` | `barrier`),
`orch.max_parallel_gates` 1, `orch.shared_paths`, `orch.event_retention_days` 30, `orch.engine_idle_min` 20, `orch.default_scheme` (по умолчанию `standard`).

Управление:

```powershell
.\start.ps1      # супервизор (app\supervisor.py) без окна; перезапускает сервер при падении
.\stop.ps1       # останавливает только супервизор и сервер этого проекта (data\stop.flag не даёт поднять заново)
.\restart.ps1    # stop + start
```

- Дашборд: <http://127.0.0.1:48740/>. Логи: `logs\server.log`, `logs\supervisor.log`.
- Автозапуск при входе в Windows (задача планировщика `team-orchestrator`, без админа, задержка 30 с): `.\autostart-install.ps1`; снять — `.\autostart-remove.ps1`.
- Полный переимпорт расхода с нуля: `stop.ps1`, удалить `data\orch.db*`, `start.ps1`.
- Правка фронтенда: `cd frontend; npm run dev` (порт 5173, проксирует `/api` и `/orch` на 127.0.0.1:48740).

## Linux

Проект работает и на Linux (проверено: Debian-подобный дистрибутив, Python 3.13, Node 24; полный `pytest` проходит). Те же `config.json`, схемы, gate и MCP — меняются только скрипты запуска и места, где ищутся CLI.

**Требования:** Python 3.11+ с модулем `venv` (Debian/Ubuntu: `sudo apt install python3-venv`), Git, Node.js LTS (только для сборки фронтенда), `systemd` для автозапуска (необязательно).

**Установка:**

```bash
git clone https://github.com/m1zzo/team-orchestrator.git && cd team-orchestrator
./setup.sh                 # .venv + pip install -r requirements.txt + npm ci && npm run build + config.json из config.example.json
$EDITOR config.json        # пути Linux: claude_projects (~/.claude/projects), cursor_csv_globs, team_repos, orch.tf_scripts, orch.python
```

`./setup.sh --no-frontend` пропускает сборку фронтенда (без неё сервер отдаёт упрощённую страницу `/legacy`). В `config.json` пишем абсолютные пути (`~` не раскрывается);
`orch.python` — `<repo>/.venv/bin/python`.

**Управление** (те же правила, что у `.ps1`):

```bash
./start.sh      # супервизор app/supervisor.py в фоне (setsid + nohup), перезапускает сервер при падении; логи logs/supervisor.log, logs/server.log
./stop.sh       # останавливает только супервизор и сервер этого проекта (по командной строке); data/stop.flag не даёт поднять заново до start.sh или до перезагрузки
./restart.sh    # stop + start (как restart.ps1, без проверки «нет активных ролей» — смотри /orchestrator перед перезапуском)
```

Дашборд: <http://127.0.0.1:48740/>. Повторный `start.sh` при запущенном супервизоре ничего не делает (single instance через `flock` на `data/supervisor.lock`).

**Автозапуск (systemd --user, без root):**

```bash
./install-autostart.sh     # пишет ~/.config/systemd/user/team-orchestrator.service и включает его
./uninstall-autostart.sh   # убирает юнит; сам сервер не останавливает (для этого ./stop.sh)
loginctl enable-linger "$USER"   # необязательно: чтобы сервис жил без открытой сессии (сервер, ssh)
```

Юнит запускает `app/supervisor.py` с `Restart=on-failure`; в него записывается `PATH` на момент установки (там обычно уже есть `~/.local/bin`, npm/nvm).
Секреты для сервиса (например `TEAM_ORCH_TG_TOKEN=...`) — в `~/.config/team-orchestrator/env` (создаётся с правами 600, подключается как `EnvironmentFile`), не в юните и не в репозитории.
Статус также виден на `/connections` (блок «Автозапуск» показывает юнит systemd). Если запускал `start.sh` и юнит включён, `start.sh` стартует именно юнит.
Установка и запуск юнита проверены только до уровня генерации файла и синтаксиса скриптов: на машине, где разрабатывалась Linux-версия, не было user-сессии systemd, так что `systemctl --user enable/start` вживую не прогонялись.

**Где ищутся CLI-агенты** (`app/orch/engines.py`): сначала `PATH`, затем каталоги, которых часто нет в урезанном `PATH` у `systemd --user`/cron:
`~/.local/bin` (сюда ставятся `cursor-agent`, `claude`), `~/.npm-global/bin`, `~/bin`, `~/.claude/local`, `~/.bun/bin`, `~/.cargo/bin`, `/usr/local/bin`, `/opt/homebrew/bin`, `~/.nvm/versions/node/*/bin` (глобальный `npm i -g`, например `codex`).
Если CLI лежит в другом месте — добавь его каталог в `PATH` (для юнита: перезапусти `./install-autostart.sh` из шелла с нужным `PATH`) или пропиши путь в `data/engine_paths.json` (`{"claude": "/путь/к/claude"}`).
Проверено на поддельных исполняемых файлах в `~/.local/bin` и `~/.npm-global/bin` (обнаружение и запуск `--version`); реальные `cursor-agent`, `claude`, `codex` на Linux-машине разработки не запускались.

**MCP на Linux** (кнопки на `/connections` работают так же, пути другие):

| Клиент | Файл | Команда в записи |
|--------|------|------------------|
| Cursor | `~/.cursor/mcp.json` | `<repo>/.venv/bin/python` + `<repo>/mcp/mcp_server.py` |
| Claude Code | `claude mcp add --transport stdio --scope user team-orch -- "<repo>/.venv/bin/python" "<repo>/mcp/mcp_server.py"` (пишет `~/.claude.json`) | то же |
| Codex CLI | `~/.codex/config.toml` (вручную, синтаксис — по документации Codex) | то же |
| VS Code | `~/.config/Code/User/mcp.json` | то же |
| Windsurf | `~/.codeium/windsurf/mcp_config.json` | то же |

```toml
# ~/.codex/config.toml
[mcp_servers.team-orch]
command = "<repo>/.venv/bin/python"
args = ["<repo>/mcp/mcp_server.py"]
```

Скилл лида — `skill/team-orch/SKILL.md` → `~/.claude/skills/team-orch/SKILL.md` (кнопка на `/connections` кладёт его же). Хуки лида (`tools/hooks`, `tools/orch_wait.py`) — чистый Python и работают на Linux.
`tools/lead.ps1` требует PowerShell 7 (`pwsh`); на Linux проще звать те же инструменты через MCP.

**Что осталось Windows-специфичным:** `*.ps1` и Планировщик задач (на Linux их заменяют `*.sh` и systemd), Claude Desktop (официальной сборки под Linux нет; путь `~/.config/Claude/claude_desktop_config.json` оставлен на случай неофициальных сборок), поиск Claude Code внутри WSL, чтение переменных окружения из реестра.
Роли с Cursor-движком идут через `run_engine.py` из навыка team-feature, как и на Windows.

## Подключение агента (MCP + скилл)

MCP-сервер `team-orch` — `mcp\mcp_server.py` (только стандартная библиотека, stdio). Он отдаёт инструменты оркестратора и сам скилл лида
(tool `how_to`, prompt `team-orch`, resource `team-orch://skill`). Инструменты: `how_to`, `status`, `start_run`, `scout`, `adopt_run`, `submit_plan`,
`submit_design`, `list_schemes`, `get_scheme`, `set_scheme`, `get_escalations`, `wait_for_escalation`, `ack`, `resolve`, `pause`, `resume`, `close_run`.

**Проще всего:** страница `/connections` — кнопки подключения показывают diff, делают backup (`<файл>.bak-<время>`) и добавляют запись аддитивно, чужие серверы не трогают.
Поддерживаются Claude Code, Claude Desktop, Cursor, Windsurf, VS Code.

**Вручную.** Подставь свои пути к `python.exe` из `.venv` и к `mcp_server.py`:

Claude Code:
```powershell
claude mcp add --transport stdio --scope user team-orch -- "<repo>\.venv\Scripts\python.exe" "<repo>\mcp\mcp_server.py"
```

Cursor (`%USERPROFILE%\.cursor\mcp.json`):
```json
{ "mcpServers": { "team-orch": { "command": "<repo>\\.venv\\Scripts\\python.exe", "args": ["<repo>\\mcp\\mcp_server.py"] } } }
```

Codex CLI (`~/.codex/config.toml`; синтаксис — по документации Codex, кнопки для него в `/connections` нет):
```toml
[mcp_servers.team-orch]
command = "<repo>\\.venv\\Scripts\\python.exe"
args = ["<repo>\\mcp\\mcp_server.py"]
```

**Скилл лида.** Файл `skill\team-orch\SKILL.md` скопируй в `%USERPROFILE%\.claude\skills\team-orch\SKILL.md` (Claude Code).
Тот же текст отдаёт MCP, поэтому в других клиентах достаточно вызвать `how_to`. В скилле пути к проекту написаны как `<TEAM_ORCH_DIR>` — подставь свой каталог.

**Хуки пробуждения лида** (`tools\hooks\`, `tools\orch_wait.py`) ставятся только кнопкой на `/connections` (с diff и backup `settings.json`) и работают только в сессиях лида.
Мутирующие вызовы (`start_run`, `submit_plan`, `resolve`, `pause`, ...) принимаются только с 127.0.0.1.

Типичный поток лида: `start_run` → (E1: нужен PLAN) → при необходимости `scout` → написать `PLAN.md` → `submit_plan` → ждать эскалации (`wait_for_escalation` / фоновый `tools\orch_wait.py`) → `resolve`.
Консольная обёртка для тех же вызовов: `tools\lead.ps1`.

## Движки и модели

Страница `/engines` показывает найденные CLI (адаптеры в `app\orch\engines.py`: `cursor`, `claude`, `ollama`, `aider`, `opencode`, `codex`, `gemini`), их версию, авторизацию и список моделей.
Кеш обнаружения — `data\engine_registry.json`, ручные пути к exe — `data\engine_paths.json` (`{"claude": "C:\\...\\claude.exe"}`), модели по умолчанию — `data\engine_defaults.json`.

**Уровни моделей.** В схемах вместо конкретной модели пишут `@smart` или `@fast`; сама модель лежит в реестре движков (редактируется на `/engines`).
Значения по умолчанию при первом запуске (из кода, меняй под свои подписки):

| Уровень | CLI | Модель |
|---------|-----|--------|
| `@smart` | `cursor` | `grok-4.7-medium` |
| `@fast` | `cursor` | `composer-2.5` |

Роли по умолчанию: `qa`, `designer`, `reviewer` — smart; `coder`, `accepter`, `scout` — fast. Для `claude` по умолчанию `sonnet`.
`model: null` в схеме = уровень роли; любая другая строка = конкретный id модели.

**Какие CLI могут играть роль.** Править файлы (qa, coder, designer) умеют все, кроме `ollama`; `ollama` — только read-only роли (scout, reviewer, accepter),
оркестратор сам кладёт в промпт файлы и diff.

**Добавить свой движок.**
1. В `app\orch\engines.py` реализуй класс-наследник `Adapter`: `locate` (где искать exe), `models`, `command(path, model, prompt, workspace, write)` (команда headless-запуска), `parse(stdout, stderr)` (текст и usage токенов); для API без инструментов — `generate` и `tools = False`.
2. Добавь экземпляр в словарь `ADAPTERS`.
3. Добавь id в `CLIS` в `app\orch\schemes.py`, иначе валидатор схем его не примет.
4. Обнови список на `/engines`, выбери CLI и модель в схеме или в уровнях.

Роли `cursor` запускаются через `run_engine.py` из team-feature; все остальные CLI — через `app\orch\engine_job.py`.

## Схемы

Схема — именованный конвейер одной задачи: `schemes\<name>.json`. Из коробки (создаются при старте, если файла нет): `light`, `standard`, `heavy`, `spike`, `auto`.
Править можно на `/schemes` (форма с валидацией и графом) или руками в JSON. Каждое сохранение через UI увеличивает `version`, прошлый файл уходит в `schemes\.history\<name>.v<N>.<время>.json`;
пресет, который ты не сохранял, при обновлении проекта сам подтягивается к поставляемой версии (старый файл тоже в `.history`).

Структура (поля и значения по умолчанию — в `DEFAULT` в `app\orch\schemes.py`):

```jsonc
{
  "name": "my-scheme",                 // латиница/цифры/-/_, до 40 символов; имя файла
  "description": "…",
  "scout":   { "mode": "off|on|auto", "max": 5, "cli": "cursor", "model": null, "min_areas": 3, "handoff_fresh_days": 7 },
  "qa": "plan|on|off",                 // plan = как написано в поле `QA:` задачи в PLAN.md
  "qa_engine": { "cli": "cursor", "model": null },
  "coder":     { "cli": "cursor", "model": "@fast" },
  "designer":  { "when": "off|plan|ui", "mode": "lead|cli", "lead_review": false, "cli": "cursor", "model": null },
  "gate": true,                        // запускать gate после кодера
  "review": {
    "mode": "fixed|risk",              // fixed: ровно `reviewers`; risk: 1–3 ревьюера из `pool` по риск-скорингу
    "reviewers": [ { "focus": "logic", "model": "@smart" } ],
    "pool": [ { "focus": "logic" }, { "focus": "tests", "model": "@fast" }, { "focus": "scope", "model": "@fast", "ub": "off" } ],
    "risk_thresholds": [2, 4], "diff_lines": 300, "diff_files": 8
  },
  "accepter": { "enabled": true, "cli": "cursor", "model": null },
  "bestof":   { "enabled": false, "n": 2, "at_retry": 1, "min_budget_left": 1500000 },
  "auto_retries": 2,                   // 0..5 повторов кодера до эскалации E2
  "escalate": { "verdict_conflict": true, "overlap": true, "budget": true, "questions": true },
  "lead_accept": "always",             // только "always": вторая приёмка лидом (E6) не отключается
  "token_budget": 8000000,             // токенов на задачу; 0 = без лимита
  "ub": "off", "isolation": null       // необязательно: ub-mode схемы; worktree|barrier
}
```

Пояснения:
- **Роли в схеме:** `scout`, `qa_engine`, `designer`, `coder`, ревьюеры (`review.reviewers` / `review.pool`), `accepter`. У каждой — `cli` и `model`.
- **focus ревьюера:** `general`, `logic`, `tests`, `scope`, `security`, `perf`, `api`. Максимум 5 ревьюеров в списке; для `mode: "risk"` в `pool` нужно не меньше 3.
- **`model`:** `null` (уровень роли), `"@smart"`, `"@fast"` или конкретный id. Любой другой префикс `@` валидатор отвергает.
- **Какую схему использовать.** У прогона — схема из `start_run`/`submit_plan` или `set_scheme` (на прогон или на одну задачу); в PLAN.md у задачи может быть строка `Scheme: <имя>`.
  Если не указана — берётся `orch.default_scheme` из `config.json` (по умолчанию `standard`). Лид выбирает схему по рекомендации orchd (E1 / `submit_plan`).
- **Быстрый способ сделать свою схему:** на `/schemes` скопируй пресет, поменяй модели и бюджет, сохрани. Или положи `schemes\<имя>.json` и перезапусти.
- Ошибки валидации показываются на странице и в `list_schemes`; невалидную схему orchd сохранить не даст.

## Gate

Gate — блокирующая проверка после кодера (сборка/тесты), до ревью. Результат читается из двух мест: **код возврата 0** и **первая строка `reports\gate-<N>.md`**, в которой должно быть слово `PASS` (иначе `FAIL`).
Если gate прошёл, но задача изменила файлы вне своих `Paths:` (в своём worktree, `strict_scope`), это тоже возврат кодеру как «scope».
FAIL → автоповтор кодера (до `auto_retries`), потом эскалация E2.

По умолчанию orchd запускает `gate.py` из team-feature (профиль .NET). Для любого другого проекта задай свою команду в `run.json` прогона:

```json
{ "orch": { "gate_cmd": ["{python}", "C:\\path\\to\\my_gate.py", "{run}", "{task}", "{repo}"] } }
```

Подстановки (Python `str.format`, поэтому литеральные `{` `}` удваивай): `{python}` — `orch.python`, `{run}` — каталог прогона, `{task}` — номер задачи, `{repo}` — дерево задачи (worktree), `{tf}` — каталог скриптов team-feature.
Команда запускается с `cwd={repo}`, лимит 3600 с, переменная `TEAM_TREE` указывает на то же дерево.

Минимальный свой gate (pytest + отчёт):

```python
# my_gate.py <run_dir> <task> <repo>
import subprocess, sys
from pathlib import Path

run, task, repo = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
r = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=repo, capture_output=True, text=True)
ok = r.returncode == 0
rep = run / "reports" / f"gate-{task}.md"
rep.parent.mkdir(parents=True, exist_ok=True)
rep.write_text(f"GATE: task #{task} — {'PASS' if ok else 'FAIL'}\n\n" + (r.stdout + r.stderr)[-3000:], encoding="utf-8")
sys.exit(0 if ok else 1)
```

Готовый пример для скретч-репозиториев (сначала `gate.py`, потом python-проверка из `run.json` → `orch.e2e.checks`): `tools\orch_gate.py`.
Пер-задачные проверки можно хранить в `run.json` прогона (например, свой ключ внутри `orch`) и читать их из своего gate-скрипта, как это делает `tools\orch_gate.py` с `orch.e2e`.
В схеме gate отключается флагом `"gate": false`.

## Бюджеты и эскалации

**Бюджет.** `token_budget` схемы (если 0/не задан — `orch.task_token_budget` из `config.json`) — лимит токенов на **задачу** (все её роли и повторы). Превышение → эскалация E8 «задача съела N токенов > бюджета»;
лид решает: `accept`, `retry_with_brief`, `edit_task`, `block`. Пресеты: light 3M, standard и новые схемы 8M, heavy 15M, spike 4M. Маленький бюджет быстро срабатывает: одна простая задача легко тратит ~150k токенов.
Также ограничены `orch.max_parallel` (параллельные задачи), `orch.max_parallel_gates`, лимит повторов `auto_retries`.

**Эскалации** (`ESC_KINDS` / `ACTIONS` в `app\orch\core.py`; подробно в ADR 0008):

| Код | Вид | Когда | Решения |
|-----|-----|-------|---------|
| E1 | PLAN_REQUIRED | нужен PLAN.md | `accept` |
| E2 | REPEATED_FAIL | провал gate/роли после автоповторов | `retry_with_brief`, `edit_task`, `split`, `block`, `accept` |
| E3 | QUESTION | вопрос роли к лиду | `answer`, `edit_task`, `block` |
| E4 | VERDICT_CONFLICT | ревьюеры расходятся | `accept`, `retry_with_brief`, `edit_task`, `block` |
| E5 | OVERLAP | пересечение путей с другим прогоном | `accept`, `block` |
| E6 | LEAD_ACCEPT | обязательная вторая приёмка лидом | `accept`, `retry_with_brief`, `edit_task`, `split`, `block` |
| E7 | RUN_DONE | все задачи приняты | `accept` |
| E8 | ENGINE_OR_BUDGET | сбой движка, бюджет, конфликт слияния, «движок молчит» | `retry_with_brief`, `edit_task`, `block`, `accept` |
| E9 | SCOUT_DONE | разведка готова | `accept` |
| E10 | DESIGN_NEEDED | нужен дизайн UI-задачи | `accept` |

Каждая эскалация получает id и brief (`state\escalations\<id>.md`, в MCP — до ~1.5K токенов). Пока она открыта, новые роли по задаче не стартуют.
Неподтверждённые эскалации уходят в Telegram (если включён) и будят лида через `orch_wait`.

## Защита от записи и изоляция

Что реально делает код (проверено по `app\orch\*`):
- **Read-only роли.** Разведчики и дополнительные ревьюеры запускаются как отдельные задания `engine_job.py job` с пометкой «You are read-only: do not edit any files»; для Codex используется `-s read-only` (запись — `workspace-write`), для Ollama инструментов нет вообще.
- **Изоляция задач** (`orch.isolation`, по умолчанию `worktree`): у каждой задачи свой `git worktree` (detached HEAD + снимок незакоммиченного); после второй приёмки diff задачи переносится в основное дерево 3-way merge-ом по файлам, при конфликте ничего не пишется и лид получает E8.
  `barrier` — общее дерево с барьером «gate ждёт писателей». Автоматический откат на `barrier`, если каталог не git-репозиторий.
- **Scope по Paths** (`orch.strict_scope`): файл вне `Paths:` задачи ломает gate и возвращается кодеру на откат.
- **Проверка пересечений.** `teams_overlap` и очередь по `Paths:`: задачи с пересекающимися путями идут друг за другом (E5 при конфликте с другим прогоном).
- orchd **ничего не пишет в репозитории** сам (ub-mode читает правила репо, но хранит переопределения в `config.json`); дашборд только читает источники расхода.
- Мутирующий HTTP API доступен только с localhost.

Отдельной проверки «после роли сверить хэши файлов» в этой версии нет.

## Tailscale: только чтение

Если в `hosts` указан `"tailscale"`, сервер слушает ещё и Tailscale IPv4 (`tailscale ip -4` при старте).
Запросы не с localhost работают в режиме **read-only**: смотреть можно (`/`, прогоны, схемы), менять — нет (`start_run`, `submit_plan`, `resolve`, `pause`, правка схем/настроек, импорт папки прогонов — только 127.0.0.1).
UI в этом режиме блокирует кнопки правки. Доступ по Tailscale защищён самим tailnet, отдельной аутентификации в проекте нет — не выставляй порт в публичный интернет. Подробности: `docs\adr\0006-localhost-tailscale-readonly.md`.

## Telegram и webhook

- **Telegram.** `config.json` → `telegram.chat_id`; токен бота — **только** переменная окружения пользователя `TEAM_ORCH_TG_TOKEN` (имя меняется в `telegram.token_env`), в файлы он не пишется и не логируется.
  Узнать `chat_id`: кнопка «Найти chat_id» на `/connections` или `python tools\tg_find_chat.py`. После установки токена — `restart.ps1`.
  Первое сообщение через `orch.tg_delay_sec` (120 с) после эскалации, если она ещё открыта и не подтверждена; напоминания каждые `orch.tg_reminder_min` (10) минут, до `orch.tg_max_reminders` (3).
- **lead_webhook** (необязательно): `url` (https или localhost), подпись HMAC-секретом из `secret_file` (`secrets\lead_webhook.secret`, в git не попадает), заголовок `Orchd-Signature`. Проверка: `python tools\lead_webhook_ping.py`.

## Архитектурные решения (ADR)

Все значимые решения записаны в [docs/adr/](docs/adr/README.md): FastAPI + SQLite, событийная машина orchd, коды эскалаций, автоповторы, автозапуск, MCP, библиотека схем,
реестр движков, уровни моделей, этап дизайнера, ub-mode и др. Новое решение — новый файл `docs/adr/00NN-….md` и строка в индексе.

## Адаптация под свои задачи

**Новая схема.** Скопируй пресет на `/schemes`, задай `coder`/`reviewers`/`accepter` (cli и модель или `@smart`/`@fast`), `token_budget`, `auto_retries`; при желании сделай её схемой по умолчанию (`orch.default_scheme`) или передавай лидом в `start_run(scheme=…)`.

**Другая модель/подписка.** Поменяй `@smart`/`@fast` на `/engines`; схемы трогать не надо.

**Свой gate.** См. раздел [Gate](#gate): `orch.gate_cmd` в `run.json` прогона.

**Новая роль.** Список ролей жёстко задан в коде (`ROLES` в `app\orch\engines.py`, этапы конвейера в `app\orch\core.py`), поэтому новая роль — это изменение кода и тестов, а не только схемы.
Типичный путь без кода: новый `focus` ревьюера (из допустимого списка) с нужной моделью и отдельный ревьюер-«специалист» в `review.pool`.

**Пример: CAD-проект (AutoCAD / Civil 3D через MCP).** В этой версии orchd сам не прокидывает MCP-серверы в роли — роль видит те MCP, что настроены в самом CLI-агенте.
Поэтому: (1) зарегистрируй MCP своего CAD в CLI, который будет кодером (например, в `~/.codex/config.toml` для Codex); (2) в схеме поставь `coder.cli` на этот CLI и конкретную модель;
(3) AutoCAD однопоточный — поставь `orch.max_parallel` = 1, чтобы CAD-роли шли по очереди, и правь копии файлов, а не оригиналы; (4) вместо сборки .NET напиши свой gate (проверка файла чертежа, консольный запуск `accoreconsole` и т. п.)
и подключи его через `gate_cmd`; (5) проверку «что роль не тронула лишнего» делай в gate: orchd не видит несохранённых правок внутри открытого CAD.

## Тесты и E2E

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests
```

Linux: `.venv/bin/python -m pytest -q tests`.

E2E на скретч-репозитории (тратит реальные токены, около $0.2): `tools\e2e_setup.py` + `tools\e2e_mcp_client.py` (нужен навык team-feature; путь — переменная `TEAM_FEATURE_DIR`).
Типизация фронтенда: `cd frontend; npm run typecheck`.

## Что не коммитить

`.gitignore` исключает: `config.json`, `data\` (БД, usage), `runs\`, `inbox\` (CSV Cursor), `logs\`, `worktrees\`, `secrets\`, `.venv`, `node_modules`, `frontend\dist`, `*.bak*`, `schemes\.history`.
Токены, ключи, `chat_id`, tailnet-адреса и личные пути держи только в `config.json` и переменных окружения.

## Лицензия

[MIT](LICENSE): можно использовать, менять и распространять, сохраняя уведомление об авторских правах.
