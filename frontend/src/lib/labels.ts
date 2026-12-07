type TagType = 'default' | 'info' | 'success' | 'warning' | 'error' | 'primary'

export const STAGE: Record<string, [string, TagType]> = {
  WAIT: ['ждёт', 'default'], READY: ['готова', 'info'], CODING: ['кодер', 'primary'],
  GATE_PENDING: ['gate в очереди', 'info'], GATING: ['gate', 'primary'],
  REVIEW_PENDING: ['ревью в очереди', 'info'], REVIEWING: ['ревью', 'primary'],
  ACCEPT_PENDING: ['приёмка в очереди', 'info'], ACCEPTING: ['приёмка Cursor', 'primary'],
  QA_PENDING: ['QA в очереди', 'info'], QAING: ['QA', 'primary'], RED_PENDING: ['red в очереди', 'info'], REDCHECK: ['red-проверка', 'primary'],
  DESIGN_PENDING: ['дизайнер ждёт', 'info'], DESIGNING: ['дизайнер', 'primary'],
  BESTOF_PENDING: ['best-of в очереди', 'info'], BESTOF_CODING: ['best-of: кодеры', 'primary'],
  BESTOF_GATE_PENDING: ['best-of: gate в очереди', 'info'], BESTOF_GATING: ['best-of: gate', 'primary'],
  ESCALATED: ['эскалация', 'error'], PAUSED: ['пауза', 'warning'], BLOCKED: ['заблокирована', 'error'], ACCEPTED: ['принята', 'success'],
}
export function stageLabel(s: string | null | undefined): [string, TagType] {
  return (s && STAGE[s]) || [s || '—', 'default']
}

export const RUN_STATUS: Record<string, [string, TagType]> = {
  RUNNING: ['идёт', 'primary'], SCOUTING: ['разведка', 'info'], PLANNING: ['план', 'info'], NEW: ['новый', 'info'],
  DONE: ['готов', 'success'], PAUSED: ['пауза', 'warning'], ERROR: ['ошибка', 'error'], CLOSED: ['закрыт', 'default'],
  ACTIVE: ['активен', 'primary'],
}
export function runStatus(s: string | null | undefined): [string, TagType] {
  return (s && RUN_STATUS[s]) || [s || '—', 'default']
}

export const RUN_KIND: Record<string, [string, TagType]> = {
  native: ['оркестратор', 'success'],
  legacy: ['старый', 'warning'],
  import: ['импорт', 'info'],
}

export const PLAN_STATUS: Record<string, TagType> = { ACCEPTED: 'success', BLOCKED: 'error', DONE: 'info', TODO: 'default', IN_PROGRESS: 'primary' }

export const ESC: Record<string, string> = {
  E1: 'Нужен план', E2: 'Повторный провал', E3: 'Вопрос роли', E4: 'Конфликт вердиктов',
  E5: 'Бюджет/пересечение', E6: 'Приёмка lead', E7: 'Прогон завершён', E8: 'Сбой роли', E9: 'Разведка готова',
  E10: 'Нужен дизайнер',
}

export const DECISION: Record<string, string> = {
  accept: 'Принять', retry_with_brief: 'Повтор с указанием', edit_task: 'Я поправил задачу', split: 'Я разбил задачу',
  block: 'Заблокировать', answer: 'Ответить', submitted: 'План отправлен',
}
export const DECISION_TYPE: Record<string, TagType> = { accept: 'success', block: 'error', retry_with_brief: 'warning', answer: 'info' }
export const NOTE_REQUIRED = new Set(['retry_with_brief', 'answer'])

export const EVENT: Record<string, string> = {
  launched: 'запуск', role_done: 'роль завершена', gate_started: 'gate', gate_done: 'gate итог', escalation: 'эскалация',
  resolved: 'решение', auto_retry: 'авто-повтор', plan_submitted: 'план', scouts_started: 'разведка', scouts_done: 'разведка готова',
  bestof_coded: 'best-of: код', bestof_winner: 'best-of: победитель', paused: 'пауза', resumed: 'продолжение', run_done: 'прогон готов',
  design_submitted: 'дизайн сдан',
}

export const SOURCE_LABEL: Record<string, string> = { all: 'Все источники', claude: 'Claude Code', cursor: 'Cursor (всё)', csv: 'Cursor CSV ≈', exact: 'Cursor точно (usage.json)' }
