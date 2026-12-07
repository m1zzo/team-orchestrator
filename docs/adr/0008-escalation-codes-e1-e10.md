# ADR 0008: Коды эскалаций E1–E10

| Поле | Значение |
|------|----------|
| **Статус** | Принято |
| **Дата** | 2026-11-20 (E1–E8); E9 и E10 добавлены 2026-11-21 |
| **Контекст** | Единственный канал, которым orchd зовёт лида |
| **Связано** | [0007](0007-orchd-event-state-machine.md), [0009](0009-lead-second-acceptance-always.md), [0016](0016-scouting-ordered-by-lead.md), [0022](0022-designer-stage.md); `app/orch/core.py` (`ESC_KINDS`, `ACTIONS`) |

## Контекст

Лид не сидит в цикле опроса файлов почты. Ему нужны короткие, типизированные поводы с brief и фиксированным набором решений (`resolve`). Без закрытого списка кодов MCP, UI и Telegram не могут единообразно показывать, что случилось и какие действия допустимы.

## Решение

Эскалации кодируются как **E1–E10**. Код, вид, допустимые решения и подсказка к `accept` заданы в `app/orch/core.py`:

| Код | Вид | Типичный смысл | Решения |
|-----|-----|----------------|---------|
| E1 | PLAN_REQUIRED | Нужен PLAN (после `start_run`; в brief может быть подсказка разведки) | `accept` |
| E2 | REPEATED_FAIL | Провал роли/gate после исчерпания автоповторов | `retry_with_brief`, `edit_task`, `split`, `block`, `accept` |
| E3 | QUESTION | Вопрос роли к лиду | `answer`, `edit_task`, `block` |
| E4 | VERDICT_CONFLICT | Ревьюеры разошлись | `accept`, `retry_with_brief`, `edit_task`, `block` |
| E5 | OVERLAP | Пересечение с другим прогоном / конфликтующие пути | `accept`, `block` |
| E6 | LEAD_ACCEPT | Обязательная вторая приёмка лидом | `accept`, `retry_with_brief`, `edit_task`, `split`, `block` |
| E7 | RUN_DONE | Прогон закончен | `accept` |
| E8 | ENGINE_OR_BUDGET | Сбой движка или исчерпан бюджет токенов | `retry_with_brief`, `edit_task`, `block`, `accept` |
| E9 | SCOUT_DONE | Пачка разведки готова, выжимка в brief | `accept` |
| E10 | DESIGN_NEEDED | Нужен дизайн UI-задачи (режим лида) | `accept` (пропустить дизайнера или принять CLI-дизайн) |

Каждая эскалация получает id, brief в `state/escalations/<id>.md` и запись в `orch_escalations`. Пока она `open`, задача в стадии `ESCALATED`, новые роли по ней не стартуют (кроме оговорённых ждущих этапов вроде кодера, который ждёт E10).

E9 появилась вместе с разведкой по заказу лида ([0016](0016-scouting-ordered-by-lead.md)), E10 — вместе с этапом дизайнера ([0022](0022-designer-stage.md)).

## Отклонённые / рассмотренные альтернативы

- Свободный текст без кода: неудобно фильтровать в UI и описывать допустимые `decision`.
- Звать лида на каждый DONE/ENGINE_DONE, как в почте team-feature: это как раз порождало пропущенные события ([0017](0017-missed-events-legacy-scripts-unfixed.md)). Оркестратор эскалирует только поводы, где нужно решение человека.

## Последствия

Новый повод = новый код (E11 и далее) и правка скилла, MCP и UI. Brief должен быть коротким (в MCP открытые эскалации отдаются с brief ≤ 1.5K токенов): лид не читает `out.txt` целиком.

## Артефакты

`app/orch/core.py`, `frontend/src/components/EscalationCard.vue`, скилл `skill/team-orch/SKILL.md`.
