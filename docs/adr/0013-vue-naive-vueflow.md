# ADR 0013: UI — Vue 3, Naive UI и vue-flow / dagre

| Поле | Значение |
|------|----------|
| **Статус** | Принято |
| **Дата** | 2026-11-20 (переписывание UI); граф схем — 2026-11-21 |
| **Контекст** | Интерфейс дашборда и оркестратора |
| **Связано** | [0002](0002-local-web-dashboard.md), [0014](0014-scheme-library.md); `frontend/`, `app/server.py` (`/legacy`) |

## Контекст

Первый UI шага 1 был на статической вёрстке в `static/`. Для оркестратора, схем, движков и настроек этого быстро стало мало: нужны страницы, графики расхода, карточки эскалаций и редактор конвейера.

## Решение

Фронтенд переписан на **Vue 3** + **Vite** + **TypeScript** + **Naive UI** + **ECharts** (`vue-echarts`) + **Pinia** + **vue-router**. Каталог `frontend/` (`team-orchestrator-ui`). Сборка: `npm run build`, dev-сервер `npm run dev` (порт 5173). Готовая сборка отдаётся основным сервисом; старый UI сохранён на `/legacy`, `/legacy/orch`, `/legacy/schemes` (`static/index.html`, `orch.html`, `schemes.html`).

Разделы (роутер `frontend/src/router.ts`): Обзор `/`, Расход `/usage`, Оркестратор `/orchestrator` и карточка прогона, Схемы `/schemes`, Движки `/engines`, Подключения `/connections`, Настройки `/settings`.

21.11.2026 в редактор схем добавлен визуальный граф: **@vue-flow/core** (плюс `@vue-flow/background`, `@vue-flow/controls`) и раскладка **@dagrejs/dagre**. Компоненты: `frontend/src/components/graph/SchemeGraph.vue`, `SchemeMini.vue`, логика `frontend/src/lib/schemeGraph.ts`.

## Отклонённые / рассмотренные альтернативы

- Оставить только `static/*.html`: быстрее на старте, хуже сопровождать формы схем и графики.
- React / другой UI-кит: не было причин менять уже выбранный Vue.
- Рисовать схемы таблицей без графа: для библиотеки схем пользователю понадобилась диаграмма конвейера.

## Последствия

Нужны Node.js и сборка перед выкладкой изменений UI в сервис (или dev-прокси). `/legacy` остаётся запасным экраном, но новые функции появляются только в Vue. Через Tailscale UI в режиме только чтения ([0006](0006-localhost-tailscale-readonly.md)).

## Артефакты

`frontend/package.json`, `frontend/src/*`, `static/` (legacy), монтирование статики и SPA в `app/server.py`.
