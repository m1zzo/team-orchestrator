# ADR 0012: MCP team-orch и кнопки подключения с diff и backup

| Поле | Значение |
|------|----------|
| **Статус** | Принято |
| **Дата** | 2026-11-20 |
| **Контекст** | Как лид в Claude Code получает скилл и доступ к orchd |
| **Связано** | [0007](0007-orchd-event-state-machine.md), [0018](0018-lead-wakeup-orch-wait-hooks.md); `mcp/mcp_server.py`, `app/mcp_clients.py`, `skill/team-orch/SKILL.md`, страница `/connections` |

## Контекст

Лид работает в своей сессии Claude Code и не должен сам искать HTTP API. Нужен MCP-сервер, который одновременно объясняет, как вести фичу (скилл), и даёт инструменты (`start_run`, `submit_plan`, `resolve`, …). Ставить MCP, скилл и хуки в `~/.claude` тихо, без глаз пользователя, запрещено: кнопки в UI показывают diff и делают backup, подтверждает владелец.

## Решение

MCP-сервер **team-orch** (`mcp/mcp_server.py`, stdio, только стандартная библиотека, версия **0.4.0**). Это тонкий клиент HTTP API `http://127.0.0.1:48740/orch/*`. Скилл отдаётся тремя путями: инструмент `how_to`, prompt `team-orch`, resource `team-orch://skill` (текст из `skill/team-orch/SKILL.md`). Каждый ответ инструмента несёт сводку `_orch` (неподтверждённые эскалации, активные прогоны, состояние ожидания).

Инструменты (состав на 21.11.2026): `how_to`, `status`, `start_run`, `scout`, `adopt_run`, `submit_plan`, `submit_design`, `list_schemes`, `get_scheme`, `set_scheme`, `get_escalations`, `wait_for_escalation`, `ack`, `resolve`, `pause`, `resume`, `close_run`.

Подключение и установка — только с страницы **/connections** (раньше панель была на `/orch`). `app/mcp_clients.py`:

- клиенты: Claude Code (user scope), Claude Desktop, Cursor (global), Windsurf, VS Code;
- слияние JSON аддитивное, чужие серверы не удаляются;
- перед записью — backup `<имя>.bak-<YYYYMMDD-HHMMSS>`;
- `dry_run` возвращает unified diff и ничего не пишет; UI сначала показывает diff;
- отказ, если файл не обычный JSON (комментарии / порченый разбор);
- скилл ставится в `~/.claude/skills/team-orch/SKILL.md` и/или `~/.cursor/skills/...` той же схемой diff+backup;
- хуки Claude Code — отдельными кнопками, в `~/.claude/settings.json`, тоже diff+backup (см. [0018](0018-lead-wakeup-orch-wait-hooks.md)).

Тихая установка в `~/.claude` ассистентом не делается.

## Отклонённые / рассмотренные альтернативы

- Только копировать JSON в чат, без кнопок: легко ошибиться, нет backup.
- Ассистент сам правит `~/.claude.json` и `settings.json`: пользователь это прямо запретил.
- HTTP API без MCP: лиду пришлось бы помнить curl и схемы эскалаций.

## Последствия

Пока пользователь не нажал кнопки и не перезапустил сессии Claude, MCP и хуки в клиенте не появляются (так и было в день первой поставки). Скилл в репозитории и скилл у клиента могут разойтись, пока его не обновят кнопкой. MCP ходит только на localhost.

## Артефакты

`mcp/mcp_server.py`, `skill/team-orch/SKILL.md`, `app/mcp_clients.py`, `frontend/src/pages/Connections.vue`.
