<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter, onBeforeRouteLeave } from 'vue-router'
import { NTabs, NTabPane, NInput, NInputNumber, NSwitch, NSelect, NRadioGroup, NRadioButton, NButton, NIcon, NTag, NAlert, NDataTable, NModal, NCard, NTooltip, NFormItem, NDynamicInput, useDialog, useMessage, type DataTableColumns } from 'naive-ui'
import { ArrowBackOutline, LockClosedOutline, SaveOutline, CheckmarkCircle, DuplicateOutline, TrashOutline } from '@vicons/ionicons5'
import SectionCard from '@/components/SectionCard.vue'
import EngineSelect from '@/components/EngineSelect.vue'
import UbSelect from '@/components/UbSelect.vue'
import { useEngines } from '@/lib/engines'
import SchemeGraph from '@/components/graph/SchemeGraph.vue'
import { buildGraph, NODE_STAGE_ID, type StageKey } from '@/lib/schemeGraph'
import StateBlock from '@/components/StateBlock.vue'
import { get, post, errText } from '@/lib/api'
import { fmtTok, fmtUsd, fmtPct, fmtInt } from '@/lib/format'
import type { Scheme, Reviewer2 } from '@/lib/types'
import { useApp } from '@/stores/app'

const route = useRoute()
const router = useRouter()
const app = useApp()
const dialog = useDialog()
const msg = useMessage()
const name = computed(() => String(route.params.name))

const orig = ref<Scheme | null>(null)
const form = ref<Scheme | null>(null)
const err = ref<string | null>(null)
const tab = ref<'form' | 'json' | 'history'>('form')
const json = ref('')
const jsonErr = ref<string | null>(null)
const errors = ref<string[]>([])
const saving = ref(false)
const ro = computed(() => app.readonly)

const STRIP = ['summary', 'stats', 'errors', 'warnings']
const warnings = ref<string[]>([])
const { engine, defaultFor, resolve } = useEngines()
// live graph of the form being edited
const gDir = computed(() => (app.isMobile ? 'TB' : 'LR') as 'TB' | 'LR')
const graph = computed(() => (form.value ? buildGraph(form.value, { engine, defaultFor, resolve }, gDir.value) : null))
const bigGraph = computed(() => (form.value ? buildGraph(form.value, { engine, defaultFor, resolve }, 'LR') : null))
const showGraph = ref(localStorage.getItem('schemeGraph') !== 'off')
watch(showGraph, v => localStorage.setItem('schemeGraph', v ? 'on' : 'off'))
const graphBig = ref(false)
const hlStage = ref<string | null>(null)
const selNode = ref<StageKey | null>(null)
const STAGE_NODE: Record<string, StageKey> = { 'st-scout': 'scout', 'st-qa': 'qa', 'st-designer': 'designer', 'st-coder': 'coder', 'st-gate': 'gate', 'st-review': 'review',
  'st-accepter': 'accepter', 'st-bestof': 'bestof', 'st-escalate': 'lead', 'st-leadacc': 'leadacc', 'st-budget': 'done' }
let hlTimer: number | undefined
function onSelectNode(k: StageKey) {
  graphBig.value = false
  tab.value = 'form'
  selNode.value = k
  const id = NODE_STAGE_ID[k]
  if (!id) return
  hlStage.value = id
  window.clearTimeout(hlTimer)
  hlTimer = window.setTimeout(() => { hlStage.value = null }, 1800)
  window.setTimeout(() => document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'center' }), 30)
}
function onFocusStage(id: string) { selNode.value = STAGE_NODE[id] || null }
function clean(s: Scheme): Scheme {
  const c = JSON.parse(JSON.stringify(s)) as Record<string, unknown>
  for (const k of STRIP) delete c[k]
  return c as unknown as Scheme
}
async function load() {
  try {
    const s = await get<Scheme>('/orch/schemes/' + encodeURIComponent(name.value))
    orig.value = s
    form.value = clean(s)
    if (!form.value.qa_engine) form.value.qa_engine = { cli: 'cursor', model: null }
    if (!form.value.designer) form.value.designer = { when: 'plan', mode: 'lead', lead_review: false, cli: 'cursor', model: null }
    if (!form.value.designer.cli) form.value.designer.cli = 'cursor'
    if (!form.value.scout.cli) form.value.scout.cli = 'cursor'
    if (!form.value.coder.cli) form.value.coder.cli = 'cursor'
    if (!form.value.accepter.cli) form.value.accepter.cli = 'cursor'
    if (!form.value.ub) form.value.ub = 'off'
    for (const r of [...form.value.review.reviewers, ...form.value.review.pool]) if (!r.cli) r.cli = 'cursor'
    orig.value = { ...s, ...JSON.parse(JSON.stringify(form.value)), summary: s.summary, stats: s.stats, warnings: s.warnings }
    warnings.value = s.warnings || []
    if (route.query.stage) window.setTimeout(() => onSelectNode(String(route.query.stage) as StageKey), 400)
    json.value = JSON.stringify(form.value, null, 2)
    err.value = null; errors.value = []
  } catch (e) { err.value = errText(e) }
}
onMounted(load)

const dirty = computed(() => !!form.value && !!orig.value && JSON.stringify(form.value) !== JSON.stringify(clean(orig.value)))
onBeforeRouteLeave(() => (dirty.value && !ro.value ? window.confirm('Есть несохранённые изменения. Уйти?') : true))

watch(tab, (v, o) => {
  if (o === 'form' && v === 'json' && form.value) json.value = JSON.stringify(form.value, null, 2)
  if (o === 'json' && v !== 'json') applyJson(false)
})
function applyJson(notify = true) {
  try {
    const d = JSON.parse(json.value)
    if (typeof d !== 'object' || Array.isArray(d)) throw new Error('нужен объект')
    if (d.name !== name.value) throw new Error(`имя должно остаться «${name.value}» (для другого имени — «Копия»)`)
    form.value = d
    jsonErr.value = null
    if (notify) msg.success('JSON применён к форме')
  } catch (e) { jsonErr.value = errText(e) }
}
watch(json, () => { try { JSON.parse(json.value); jsonErr.value = null } catch (e) { jsonErr.value = errText(e) } })

async function validate(): Promise<boolean> {
  if (tab.value === 'json') applyJson(false)
  if (jsonErr.value) { msg.error('JSON с ошибкой'); return false }
  try {
    const r = await post<{ errors: string[]; warnings?: string[] }>('/orch/schemes/validate', form.value)
    errors.value = r.errors
    warnings.value = r.warnings || []
    if (r.errors.length) msg.error('Есть ошибки'); else msg.success('Схема корректна')
    return !r.errors.length
  } catch (e) { msg.error(errText(e)); return false }
}
async function save() {
  if (!(await validate())) return
  saving.value = true
  try {
    const body = { ...form.value, _expect_version: orig.value?.version }
    delete (body as Record<string, unknown>).version
    delete (body as Record<string, unknown>).builtin
    const r = await post<{ ok: boolean; errors?: string[]; version?: number; backup?: string }>('/orch/schemes/save', body)
    if (!r.ok) { errors.value = r.errors || []; throw new Error((r.errors || []).join('; ')) }
    msg.success(`Сохранено: версия ${r.version}` + (r.backup ? ' (прошлая — в истории)' : ''))
    await load(); void loadHist()
  } catch (e) { msg.error(errText(e)) } finally { saving.value = false }
}
function del() {
  dialog.error({
    title: `Удалить схему «${name.value}»?`, content: 'Файл уйдёт в schemes/.history.', positiveText: 'Удалить', negativeText: 'Отмена',
    onPositiveClick: async () => {
      try { const r = await post<{ ok: boolean; errors?: string[] }>('/orch/schemes/delete', { name: name.value }); if (!r.ok) throw new Error((r.errors || []).join('; ')); orig.value = form.value; msg.success('Удалена'); router.push('/schemes') }
      catch (e) { msg.error(errText(e)) }
    },
  })
}
const dupOpen = ref(false)
const dupName = ref('')
async function dup() {
  const n = dupName.value.trim()
  if (!/^[A-Za-z0-9_-]{2,40}$/.test(n)) { msg.warning('Имя: латиница, цифры, - и _'); return }
  try {
    const body = { ...form.value, name: n } as Record<string, unknown>
    delete body.version; delete body.builtin
    const r = await post<{ ok: boolean; errors?: string[] }>('/orch/schemes/save', body)
    if (!r.ok) throw new Error((r.errors || []).join('; '))
    dupOpen.value = false
    msg.success('Копия создана')
    if (orig.value && form.value) form.value = clean(orig.value)
    router.push('/schemes/' + n)
  } catch (e) { msg.error(errText(e)) }
}

// ---- history
interface Hist { file: string; version: string; saved: string; size: number }
const hist = ref<Hist[]>([])
const histView = ref<{ file: string; text: string } | null>(null)
async function loadHist() { try { hist.value = await get<Hist[]>(`/orch/schemes/${encodeURIComponent(name.value)}/history`) } catch { hist.value = [] } }
onMounted(loadHist)
async function viewHist(h: Hist) {
  try { histView.value = { file: h.file, text: JSON.stringify(await get(`/orch/schemes/${encodeURIComponent(name.value)}/history/${encodeURIComponent(h.file)}`), null, 2) } }
  catch (e) { msg.error(errText(e)) }
}
function restore(h: Hist) {
  dialog.warning({
    title: `Восстановить версию v${h.version}?`, content: 'Текущая версия уйдёт в историю, восстановленная станет новой версией.',
    positiveText: 'Восстановить', negativeText: 'Отмена',
    onPositiveClick: async () => {
      try { const r = await post<{ ok: boolean; errors?: string[] }>('/orch/schemes/restore', { name: name.value, file: h.file }); if (!r.ok) throw new Error((r.errors || []).join('; ')); msg.success('Восстановлено'); await load(); void loadHist() }
      catch (e) { msg.error(errText(e)) }
    },
  })
}
const histCols = computed<DataTableColumns<Hist>>(() => [
  { title: 'Версия', key: 'version', width: 80, render: h => 'v' + h.version },
  { title: 'Заменена (время сохранения, Самара)', key: 'saved', width: 230 },
  { title: '', key: 'a', render: h => [
    { label: 'Смотреть', onClick: () => viewHist(h), dis: false },
    { label: 'Восстановить', onClick: () => restore(h), dis: ro.value },
  ].map(b => (b.dis ? null : hBtn(b.label, b.onClick))) },
])
import { h as hh } from 'vue'
const hBtn = (label: string, onClick: () => void) => hh(NButton, { size: 'tiny', secondary: true, style: 'margin-right: 6px', onClick }, () => label)

// ---- helpers for form
const focusOpts = ['general', 'logic', 'tests', 'scope', 'security', 'perf', 'api', 'ux'].map(x => ({ label: x, value: x }))
const newReviewer = (): Reviewer2 => ({ focus: 'logic', cli: 'cursor', model: null })
const stats = computed(() => orig.value?.stats)
const thresholds = computed({
  get: () => (form.value?.review.risk_thresholds || [2, 4]).join(', '),
  set: (v: string) => { if (form.value) form.value.review.risk_thresholds = v.split(/[,\s]+/).filter(Boolean).map(Number).filter(n => !Number.isNaN(n)) },
})
const budgetM = computed({
  get: () => (form.value ? form.value.token_budget / 1e6 : 0),
  set: (v: number | null) => { if (form.value) form.value.token_budget = Math.round((v ?? 0) * 1e6) },
})
const minLeftM = computed({
  get: () => (form.value ? form.value.bestof.min_budget_left / 1e6 : 0),
  set: (v: number | null) => { if (form.value) form.value.bestof.min_budget_left = Math.round((v ?? 0) * 1e6) },
})
</script>

<template>
  <div class="page">
    <div class="row-between">
      <div class="row" style="gap: 10px; min-width: 0">
        <n-button quaternary circle size="small" @click="router.push('/schemes')" aria-label="Назад"><template #icon><n-icon :component="ArrowBackOutline" /></template></n-button>
        <h2 class="t">{{ name }}</h2>
        <n-tag v-if="orig" size="small" :bordered="false">v{{ orig.version }}</n-tag>
        <n-tag v-if="orig?.builtin" size="small" :bordered="false">пресет</n-tag>
        <n-tag v-if="dirty" size="small" type="warning" :bordered="false">не сохранено</n-tag>
        <n-tag v-if="ro" size="small" type="warning" :bordered="false"><template #icon><n-icon :component="LockClosedOutline" /></template>только чтение</n-tag>
      </div>
      <div class="row" v-if="!ro && form">
        <n-button size="small" @click="validate"><template #icon><n-icon :component="CheckmarkCircle" /></template>Проверить</n-button>
        <n-button size="small" @click="dupName = name + '-copy'; dupOpen = true"><template #icon><n-icon :component="DuplicateOutline" /></template>Копия</n-button>
        <n-button size="small" type="error" quaternary :disabled="name === 'standard'" @click="del"><template #icon><n-icon :component="TrashOutline" /></template></n-button>
        <n-button size="small" type="primary" :loading="saving" :disabled="!dirty" @click="save"><template #icon><n-icon :component="SaveOutline" /></template>Сохранить</n-button>
      </div>
    </div>

    <StateBlock :loading="!form && !err" :error="err" @retry="load">
      <div v-if="form" class="stack">
        <n-alert v-if="errors.length" type="error" title="Ошибки схемы"><div v-for="e in errors" :key="e">• {{ e }}</div></n-alert>
        <n-alert v-if="warnings.length" type="warning" title="Предупреждения: движки"><div v-for="e in warnings" :key="e">• {{ e }}</div>
          <div class="small muted" style="margin-top: 4px">Список CLI и моделей — на странице <router-link to="/engines">Движки</router-link> (там же «Обновить»).</div></n-alert>
        <div v-if="stats" class="grid-kpi">
          <div class="mini"><span>прогонов / задач</span><b>{{ stats.runs }} / {{ stats.tasks }}</b></div>
          <div class="mini"><span>средний $ на задачу</span><b>{{ fmtUsd(stats.avg_cost_per_task) }}</b></div>
          <div class="mini"><span>эскалаций на задачу</span><b>{{ fmtPct(stats.escalation_rate, 0) }}</b></div>
          <div class="mini"><span>повторов / best-of побед</span><b>{{ stats.retries }} / {{ stats.bestof_wins }}</b></div>
          <div class="mini"><span>находки доп. ревьюеров</span><b>{{ stats.extra_catches }} из {{ stats.extra_reviewer_runs }}</b></div>
          <div class="mini"><span>токенов на задачу</span><b>{{ fmtTok(stats.avg_tokens_per_task) }}</b></div>
        </div>

        <n-tabs v-model:value="tab" type="line" animated>
          <n-tab-pane name="form" tab="Конвейер">
            <fieldset :disabled="ro" class="fs">
              <n-form-item label="Описание (видит lead в list_schemes)" :show-feedback="false" style="margin-bottom: 14px">
                <n-input v-model:value="form.description" type="textarea" :autosize="{ minRows: 1, maxRows: 4 }" :disabled="ro" />
              </n-form-item>
              <div class="gpanel">
                <div class="row-between"><div class="row" style="gap: 8px"><b class="small">Граф конвейера</b>
                  <span class="small muted">обновляется по мере правки · клик по узлу — к этапу</span></div>
                  <div class="row" style="gap: 6px"><n-button size="tiny" quaternary @click="showGraph = !showGraph">{{ showGraph ? 'скрыть' : 'показать' }}</n-button>
                    <n-button v-if="showGraph && !app.isMobile" size="tiny" quaternary @click="graphBig = true">развернуть</n-button></div></div>
                <SchemeGraph v-if="showGraph && graph" id="edit-graph" :graph="graph" :selected="selNode" :height="app.isMobile ? Math.round(graph.height * 0.78 + 30) + 'px' : '420px'" @select="onSelectNode" />
                <div v-if="showGraph" class="legend small muted">
                  <span><i class="lg lg-main" /> поток</span><span><i class="lg lg-retry" /> авто-повтор</span><span><i class="lg lg-bo" /> best-of</span>
                  <span><i class="lg lg-esc" /> эскалация к lead</span><span><i class="lg lg-off" /> выключено</span><span><i class="lg lg-err" /> CLI/модель недоступны</span>
                </div>
              </div>
              <div class="stages">
                <div id="st-scout" class="stage" :class="{ hl: hlStage === 'st-scout' }" @focusin="onFocusStage('st-scout')">
                  <div class="sh"><span class="sn">1</span><b>Разведка</b><span class="sd">запускает lead вызовом scout() после чтения цели/ADR; здесь — CLI/модель по умолчанию и лимит. Итог — E9 с выжимкой</span></div>
                  <div class="sf">
                    <label class="fl">CLI и модель <EngineSelect v-model:cli="form.scout.cli" v-model:model="form.scout.model" role="scout" :disabled="ro" /></label>
                    <label class="fl">макс. областей за вызов <n-input-number v-model:value="form.scout.max" :min="1" :max="8" size="small" :disabled="ro" class="nn" /></label>
                  </div>
                  <div class="sf">
                    <span class="small muted">подсказка в E1:</span>
                    <n-radio-group v-model:value="form.scout.mode" size="small" :disabled="ro">
                      <n-radio-button value="off">нет</n-radio-button><n-radio-button value="on">всегда</n-radio-button><n-radio-button value="auto">по правилу</n-radio-button>
                    </n-radio-group>
                    <template v-if="form.scout.mode !== 'off'">
                      <label v-if="form.scout.mode === 'auto'" class="fl">мин. областей <n-input-number v-model:value="form.scout.min_areas" :min="1" :max="10" size="small" :disabled="ro" class="nn" /></label>
                      <label v-if="form.scout.mode === 'auto'" class="fl">HANDOFF свежий, дней <n-input-number v-model:value="form.scout.handoff_fresh_days" :min="0" :max="90" size="small" :disabled="ro" class="nn" /></label>
                    </template>
                  </div>
                </div>
                <div id="st-qa" class="stage" :class="{ hl: hlStage === 'st-qa' }" @focusin="onFocusStage('st-qa')">
                  <div class="sh"><span class="sn">2</span><b>QA / red-тесты</b><span class="sd">«как в PLAN» — по полю QA задачи</span></div>
                  <div class="sf"><n-radio-group v-model:value="form.qa" size="small" :disabled="ro">
                    <n-radio-button value="plan">как в PLAN</n-radio-button><n-radio-button value="on">всегда</n-radio-button><n-radio-button value="off">выкл</n-radio-button></n-radio-group>
                    <label v-if="form.qa !== 'off' && form.qa_engine" class="fl">CLI и модель <EngineSelect v-model:cli="form.qa_engine.cli" v-model:model="form.qa_engine.model" role="qa" :disabled="ro" /></label></div>
                </div>
                <div id="st-designer" class="stage" :class="{ hl: hlStage === 'st-designer' }" @focusin="onFocusStage('st-designer')">
                  <div class="sh"><span class="sn">2b</span><b>Дизайнер</b><span class="sd">до кодера, по UI-задаче. По умолчанию — в сессии лида (E10 + submit_design). CLI — по желанию</span></div>
                  <div class="sf" v-if="form.designer">
                    <span class="small muted">когда:</span>
                    <n-radio-group v-model:value="form.designer.when" size="small" :disabled="ro">
                      <n-radio-button value="plan">как в PLAN</n-radio-button>
                      <n-radio-button value="ui">поле + эвристика</n-radio-button>
                      <n-radio-button value="off">выкл</n-radio-button>
                    </n-radio-group>
                  </div>
                  <div class="sf" v-if="form.designer && form.designer.when !== 'off'">
                    <span class="small muted">кто делает:</span>
                    <n-radio-group v-model:value="form.designer.mode" size="small" :disabled="ro">
                      <n-radio-button value="lead">сессия лида</n-radio-button>
                      <n-radio-button value="cli">CLI</n-radio-button>
                    </n-radio-group>
                    <label v-if="form.designer.mode === 'cli'" class="fl">CLI и модель <EngineSelect v-model:cli="form.designer.cli" v-model:model="form.designer.model" role="designer" :disabled="ro" /></label>
                    <label v-if="form.designer.mode === 'cli'" class="fl"><n-switch v-model:value="form.designer.lead_review" :disabled="ro" /> ревью lead после CLI</label>
                  </div>
                </div>
                <div id="st-coder" class="stage" :class="{ hl: hlStage === 'st-coder' }" @focusin="onFocusStage('st-coder')">
                  <div class="sh"><span class="sn">3</span><b>Кодер</b><span class="sd">CLI, который правит файлы; cursor — через run_engine.py team-feature</span></div>
                  <div class="sf col"><label class="fl">CLI и модель <EngineSelect v-model:cli="form.coder.cli" v-model:model="form.coder.model" role="coder" :disabled="ro" /></label>
                    <div class="row"><label class="fl">ub-mode
                      <n-radio-group v-model:value="form.ub" size="small" :disabled="ro"><n-radio-button value="off">по прогону/репо</n-radio-button><n-radio-button value="on">всегда (схема)</n-radio-button></n-radio-group></label>
                      <label class="fl">кодер <UbSelect v-model="form.coder.ub" :base="form.ub" :disabled="ro" /></label></div>
                    <div class="small muted">ub-mode (тест до кода · UB-BLOCKER · [ub]) включается по желанию, по умолчанию выкл. Приоритет:
                      строка <code>UB: on|off</code> / <code>UB-roles:</code> в задаче PLAN → lead на прогон (start_run/submit_plan ub=) →
                      репозиторий (Настройки → Репозитории, затем <code>.team-orch.json</code> / <code>ub-mode: on</code> в AGENTS.md|CLAUDE.md) → схема.
                      Выбор у этапов — маска ролей: «без UB никогда» убирает роль, даже когда UB включён.</div></div>
                </div>
                <div id="st-gate" class="stage" :class="{ hl: hlStage === 'st-gate' }" @focusin="onFocusStage('st-gate')">
                  <div class="sh"><span class="sn">4</span><b>Gate</b><span class="sd">сборка/тесты/scope-проверка после кодера</span></div>
                  <div class="sf"><n-switch v-model:value="form.gate" :disabled="ro" /><span class="small muted">{{ form.gate ? 'включён' : 'выключен — сразу ревью' }}</span></div>
                </div>
                <div id="st-review" class="stage" :class="{ hl: hlStage === 'st-review' }" @focusin="onFocusStage('st-review')">
                  <div class="sh"><span class="sn">5</span><b>Ревью</b><span class="sd">единогласные BLOCKERS → повтор; разногласие → E4</span></div>
                  <div class="sf col">
                    <n-radio-group v-model:value="form.review.mode" size="small" :disabled="ro">
                      <n-radio-button value="fixed">фиксированный состав</n-radio-button><n-radio-button value="risk">по риску (1–3 из пула)</n-radio-button>
                    </n-radio-group>
                    <template v-if="form.review.mode === 'fixed'">
                      <div class="small muted">Ревьюеры (0 — без ревью):</div>
                      <n-dynamic-input v-model:value="form.review.reviewers" :on-create="newReviewer" :disabled="ro" :max="5" :min="0">
                        <template #default="{ value }">
                          <div class="rv"><n-select v-model:value="value.focus" :options="focusOpts" size="small" tag filterable class="fo" :disabled="ro" />
                            <EngineSelect v-model:cli="value.cli" v-model:model="value.model" role="reviewer" :disabled="ro" />
                            <UbSelect v-model="value.ub" :base="form.ub" :disabled="ro" /></div>
                        </template>
                      </n-dynamic-input>
                      <n-button v-if="!form.review.reviewers.length && !ro" size="small" dashed @click="form.review.reviewers.push(newReviewer())">+ ревьюер</n-button>
                    </template>
                    <template v-else>
                      <div class="row">
                        <label class="fl">пороги риска <n-input v-model:value="thresholds" size="small" style="width: 90px" :disabled="ro" /></label>
                        <label class="fl">большой diff, строк <n-input-number v-model:value="form.review.diff_lines" :min="1" size="small" class="nn" :disabled="ro" /></label>
                        <label class="fl">файлов <n-input-number v-model:value="form.review.diff_files" :min="1" size="small" class="nn" :disabled="ro" /></label>
                      </div>
                      <div class="small muted">Пул (берутся первые 1/2/3 по риску):</div>
                      <n-dynamic-input v-model:value="form.review.pool" :on-create="newReviewer" :disabled="ro" :max="5">
                        <template #default="{ value }">
                          <div class="rv"><n-select v-model:value="value.focus" :options="focusOpts" size="small" tag filterable class="fo" :disabled="ro" />
                            <EngineSelect v-model:cli="value.cli" v-model:model="value.model" role="reviewer" :disabled="ro" />
                            <UbSelect v-model="value.ub" :base="form.ub" :disabled="ro" /></div>
                        </template>
                      </n-dynamic-input>
                    </template>
                  </div>
                </div>
                <div id="st-accepter" class="stage" :class="{ hl: hlStage === 'st-accepter' }" @focusin="onFocusStage('st-accepter')">
                  <div class="sh"><span class="sn">6</span><b>Приёмка Cursor</b><span class="sd">приёмщик проверяет Acceptance; выкл — сразу к lead</span></div>
                  <div class="sf"><n-switch v-model:value="form.accepter.enabled" :disabled="ro" />
                    <label v-if="form.accepter.enabled" class="fl">CLI и модель <EngineSelect v-model:cli="form.accepter.cli" v-model:model="form.accepter.model" role="accepter" :disabled="ro" /></label>
                    <UbSelect v-if="form.accepter.enabled" v-model="form.accepter.ub" :base="form.ub" :disabled="ro" /></div>
                </div>
                <div id="st-bestof" class="stage" :class="{ hl: hlStage === 'st-bestof' }" @focusin="onFocusStage('st-bestof')">
                  <div class="sh"><span class="sn">7</span><b>Best-of-N</b><span class="sd">вместо повтора — N кодеров в отдельных worktree, берётся прошедший gate с меньшим diff</span></div>
                  <div class="sf"><n-switch v-model:value="form.bestof.enabled" :disabled="ro" />
                    <template v-if="form.bestof.enabled">
                      <label class="fl">N <n-input-number v-model:value="form.bestof.n" :min="2" :max="4" size="small" class="nn" :disabled="ro" /></label>
                      <label class="fl">на повторе № <n-input-number v-model:value="form.bestof.at_retry" :min="1" :max="5" size="small" class="nn" :disabled="ro" /></label>
                      <label class="fl">мин. остаток бюджета, млн <n-input-number v-model:value="minLeftM" :min="0" :step="0.5" size="small" class="nn" :disabled="ro" /></label>
                    </template></div>
                </div>
                <div id="st-escalate" class="stage" :class="{ hl: hlStage === 'st-escalate' }" @focusin="onFocusStage('st-escalate')">
                  <div class="sh"><span class="sn">8</span><b>Повторы и эскалации</b><span class="sd">после стольких авто-повторов — E2 к lead</span></div>
                  <div class="sf col">
                    <label class="fl">авто-повторов <n-input-number v-model:value="form.auto_retries" :min="0" :max="5" size="small" class="nn" :disabled="ro" /></label>
                    <div class="row">
                      <label class="sw"><n-switch v-model:value="form.escalate.verdict_conflict" size="small" :disabled="ro" /> конфликт ревьюеров → E4</label>
                      <label class="sw"><n-switch v-model:value="form.escalate.overlap" size="small" :disabled="ro" /> пересечение путей</label>
                      <label class="sw"><n-switch v-model:value="form.escalate.budget" size="small" :disabled="ro" /> превышение бюджета</label>
                      <label class="sw"><n-switch v-model:value="form.escalate.questions" size="small" :disabled="ro" /> вопросы ролей → E3</label>
                    </div>
                  </div>
                </div>
                <div id="st-leadacc" class="stage locked" :class="{ hl: hlStage === 'st-leadacc' }" @focusin="onFocusStage('st-leadacc')">
                  <div class="sh"><span class="sn"><n-icon :component="LockClosedOutline" /></span><b>Вторая приёмка lead</b><span class="sd">правило пользователя: всегда, отключить нельзя (E6)</span></div>
                  <div class="sf"><n-tooltip><template #trigger><n-switch :value="true" disabled /></template>Всегда включено</n-tooltip><n-tag size="small" type="success" :bordered="false">всегда</n-tag></div>
                </div>
                <div id="st-budget" class="stage" :class="{ hl: hlStage === 'st-budget' }" @focusin="onFocusStage('st-budget')">
                  <div class="sh"><span class="sn">Σ</span><b>Бюджет токенов на задачу</b><span class="sd">при превышении — эскалация (если включено)</span></div>
                  <div class="sf"><label class="fl">млн токенов <n-input-number v-model:value="budgetM" :min="0.5" :max="100" :step="0.5" size="small" class="nn" :disabled="ro" /></label>
                    <span class="small muted">= {{ fmtInt(form.token_budget) }} токенов</span></div>
                </div>
              </div>
            </fieldset>
          </n-tab-pane>
          <n-tab-pane name="json" tab="JSON">
            <div class="stack">
              <n-input v-model:value="json" type="textarea" :autosize="{ minRows: 18, maxRows: 40 }" :readonly="ro" class="mono json" spellcheck="false" />
              <n-alert v-if="jsonErr" type="error" :show-icon="false">{{ jsonErr }}</n-alert>
              <div class="row" v-if="!ro"><n-button size="small" @click="applyJson()">Применить к форме</n-button><n-button size="small" @click="validate">Проверить</n-button>
                <span class="small muted">lead_accept должен быть "always"; поля, которых нет, берутся из standard.</span></div>
            </div>
          </n-tab-pane>
          <n-tab-pane name="history" :tab="`История (${hist.length})`">
            <SectionCard flush>
              <n-data-table :columns="histCols" :data="hist" size="small" :bordered="false" />
              <div v-if="!hist.length" class="small muted" style="padding: 14px">Прошлых версий нет: схему ещё не меняли.</div>
            </SectionCard>
          </n-tab-pane>
        </n-tabs>
      </div>
    </StateBlock>

    <n-modal v-model:show="dupOpen">
      <n-card style="width: min(440px, 94vw)" title="Сохранить как новую схему" size="small" :bordered="false">
        <n-input v-model:value="dupName" placeholder="имя (латиница)" @keyup.enter="dup" />
        <div class="small muted" style="margin-top: 6px">Возьмёт текущее состояние формы, исходная схема не изменится.</div>
        <template #footer><div class="row" style="justify-content: flex-end"><n-button @click="dupOpen = false">Отмена</n-button><n-button type="primary" @click="dup">Создать</n-button></div></template>
      </n-card>
    </n-modal>
    <n-modal :show="!!histView" @update:show="(v: boolean) => { if (!v) histView = null }">
      <n-card style="width: min(760px, 96vw)" :title="histView?.file" size="small" :bordered="false" closable @close="histView = null">
        <pre class="code">{{ histView?.text }}</pre>
      </n-card>
    </n-modal>
    <n-modal v-model:show="graphBig">
    <n-card style="width: min(1400px, 96vw)" :title="`Граф схемы «${name}»`" size="small" :bordered="false" closable @close="graphBig = false">
      <SchemeGraph v-if="bigGraph" id="big-graph" :graph="bigGraph" :selected="selNode" height="min(72vh, 640px)" @select="onSelectNode" />
    </n-card>
    </n-modal>
  </div>
</template>

<style scoped>
.t { margin: 0; font-size: 18px; font-weight: 650; }
.mini { border: 1px solid rgba(127,127,127,.18); border-radius: 10px; padding: 8px 12px; display: flex; flex-direction: column; gap: 2px; }
.mini span { font-size: 11.5px; opacity: .6; }
.mini b { font-size: 16px; font-variant-numeric: tabular-nums; }
.fs { border: 0; padding: 0; margin: 0; min-width: 0; }
.stages { display: flex; flex-direction: column; gap: 10px; position: relative; }
.stage { border: 1px solid rgba(127,127,127,.2); border-radius: 12px; padding: 12px 14px; display: flex; flex-direction: column; gap: 10px; }
html[data-theme="dark"] .stage { background: #161920; }
html[data-theme="light"] .stage { background: #fff; }
.stage { transition: box-shadow .25s, border-color .25s; scroll-margin: 80px; }
.stage.hl { border-color: #5b7cfa; box-shadow: 0 0 0 3px rgba(91,124,250,.28); }
.gpanel { display: flex; flex-direction: column; gap: 8px; margin-bottom: 14px; }
.legend { display: flex; flex-wrap: wrap; gap: 14px; }
.legend span { display: inline-flex; align-items: center; gap: 6px; }
.lg { display: inline-block; width: 22px; height: 0; border-top: 2px solid #7a8599; }
.lg-retry { border-top: 2px dashed #ff8a5c; } .lg-bo { border-top: 2px dashed #f5a524; } .lg-esc { border-top: 2px dotted #a77bf3; }
.lg-off { width: 14px; height: 10px; border: 1.5px dashed rgba(127,127,127,.6); border-radius: 3px; }
.lg-err { width: 14px; height: 10px; border: 1.5px solid #e5596b; border-radius: 3px; }
.stage.locked { border-color: rgba(54,197,160,.45); background: rgba(54,197,160,.05) !important; }
.sh { display: flex; align-items: baseline; gap: 10px; flex-wrap: wrap; }
.sn { width: 22px; height: 22px; border-radius: 50%; background: rgba(91,124,250,.16); color: #7591ff; display: inline-flex; align-items: center; justify-content: center; font-size: 12px; font-weight: 700; flex-shrink: 0; align-self: center; }
.sd { font-size: 12px; opacity: .58; }
.sf { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.sf.col { flex-direction: column; align-items: stretch; }
.fl { display: inline-flex; align-items: center; gap: 8px; font-size: 12.5px; opacity: .92; }
.sw { display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; margin-right: 12px; }
.nn { width: 110px; }
.ms { width: 240px; }
.fo { width: 140px; }
.rv { display: flex; gap: 8px; flex: 1; flex-wrap: wrap; }
.json :deep(textarea) { font-family: var(--mono) !important; font-size: 12.5px !important; }
@media (max-width: 767px) { .ms { width: 100%; } .fl { flex-wrap: wrap; } }
</style>
