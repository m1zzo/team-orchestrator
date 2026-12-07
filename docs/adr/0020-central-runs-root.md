# ADR 0020: Единый каталог прогонов через tf_paths.py

| Поле | Значение |
|------|----------|
| **Статус** | Принято |
| **Дата** | 2026-11-21 |
| **Контекст** | Шаг 12: прогоны team-feature жили в разных `.cursor/teams` репозиториев и worktree |
| **Связано** | [0003](0003-data-sources.md), [0005](0005-sqlite-persistence.md); `scripts/tf_paths.py` в скилле team-feature, `config.json` → `runs_root`, `app/runs_store.py` |

## Контекст

Каталоги прогонов были разбросаны: `<repo>\.cursor\teams`, закрытые `_closed`, копии в Claude worktree и `*.wt`. Дашборду и orchd приходилось обходить все эти места. Пользователь попросил **один** каталог, который задаёт оркестратор, а скрипты team-feature сами в него пишут.

## Решение

Единый корень по умолчанию: `<TEAM_ORCH_DIR>\runs` (`config.json` → `runs_root`). Страница «Настройки → Каталог прогонов» записывает его и в `~/.team-feature/config.json` (`runs_root`) — это читают скрипты team-feature через `scripts\tf_paths.py`.

Приоритет выбора корня (как в README оркестратора и `init_run.py`):

1. аргумент `init_run.py --runs-root` (пустая строка = принудить legacy);
2. переменная окружения `TEAM_RUNS_ROOT` (значения `off` / `-` / `none` / пусто = корня нет);
3. `~/.team-feature/config.json` → `runs_root`;
4. если корня нет — прежняя раскладка `<repo>\.cursor\teams`.

Новые прогоны: `<root>\<repo>\<worktree>\<slug>`, закрытые — `...\_closed\<slug>`. `<repo>` — имя основного дерева, `<worktree>` — имя папки worktree (для основного дерева совпадает с `<repo>`). Рабочее дерево кода по-прежнему в `run.json` → `"repo"`.

Старые каталоги `.cursor\teams` всех репозиториев и worktree при каждом импорте **зеркалируются только для чтения** в `<root>\_archive\<repo>\<worktree>\...`. Кнопка «Импорт папки прогонов» (`POST /api/runs/import_folder`, только localhost) копирует произвольную папку с прогонами туда же. Индекс `run_index` в `orch.db`: ключ `repo/worktree/slug@created`, источники, first/last seen, sha1 `PLAN.md`, сигнатура. Дашборд берёт один каталог на прогон (свой каталог корня важнее архивной копии).

`close_run` (MCP / `POST /orch/close_run`) закрывает прогон orchd (эскалации закрываются, `registry.py close` переносит в `_closed`).

## Отклонённые / рассмотренные альтернативы

- Оставить только `.cursor/teams` в каждом репо: привычно для скилла, плохо для обзора и бэкапа.
- Переносить старые прогоны перемещением, а не зеркалом: риск сломать открытые сессии и пути в транскриптах. Поэтому archive + чтение источников, без удаления оригинала.
- Жёстко зашить `<TEAM_ORCH_DIR>\runs` в каждый скрипт: сломается перенос на другой диск; вся логика в `tf_paths.py`.

## Последствия

Скрипты team-feature узнают новый корень только если видят `TEAM_RUNS_ROOT` или `~/.team-feature/config.json` (оркестратор должен записать этот файл). Старые пути продолжают работать. Менять team-feature разрешили точечно ради этого корня — это исключение из [0017](0017-missed-events-legacy-scripts-unfixed.md), не общая лицензия на переписывание скилла.

## Артефакты

`<TEAM_FEATURE_DIR>\\scripts\tf_paths.py`, `config.json` (`runs_root`), `~/.team-feature/config.json`, `app/runs_store.py`, `<TEAM_ORCH_DIR>\runs`.
