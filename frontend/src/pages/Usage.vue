<script setup lang="ts">
import { computed, h, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NDatePicker, NSelect, NTabs, NTab, NDataTable, NDrawer, NDrawerContent, NTag, NDescriptions, NDescriptionsItem, NButton, NTooltip, type DataTableColumns } from 'naive-ui'
import Chart from '@/components/Chart.vue'
import SectionCard from '@/components/SectionCard.vue'
import StateBlock from '@/components/StateBlock.vue'
import KpiCard from '@/components/KpiCard.vue'
import ContextChart from '@/components/ContextChart.vue'
import CopyBtn from '@/components/CopyBtn.vue'
import { get, qs, errText } from '@/lib/api'
import { fmtTok, fmtUsd, fmtPct, fmtInt, fmtTime, fmtDay, samaraDate, shortId, shortPath } from '@/lib/format'
import { SOURCE_LABEL, runStatus, PLAN_STATUS } from '@/lib/labels'
import type { Agg, Session, DbRun } from '@/lib/types'
import { useApp } from '@/stores/app'
import { useOrch } from '@/stores/orch'

const app = useApp()
const orch = useOrch()
const route = useRoute()
const router = useRouter()

type Tab = 'model' | 'role' | 'run' | 'sprint' | 'sessions' | 'day'
const TABS: [Tab, string][] = [['model', 'Модели'], ['role', 'Роли'], ['run', 'Прогоны'], ['sprint', 'Спринты'], ['sessions', 'Сессии lead'], ['day', 'Дни']]
const tab = ref<Tab>((route.query.tab === 'runs' ? 'run' : (route.query.tab as Tab)) || 'model')

function dayToTs(d: string) { const [y, m, dd] = d.split('-').map(Number); return new Date(y, m - 1, dd).getTime() }
function tsToDay(t: number) { const d = new Date(t); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}` }
const range = ref<[number, number]>([dayToTs(samaraDate(-29)), dayToTs(samaraDate(0))])
const repo = ref<string | null>(null)
const source = ref<string>('all')
const repoOpts = ref<{ label: string; value: string }[]>([])
const sourceOpts = Object.entries(SOURCE_LABEL).map(([value, label]) => ({ value, label }))
const shortcuts = {
  'Сегодня': () => [dayToTs(samaraDate(0)), dayToTs(samaraDate(0))] as [number, number],
  '7 дней': () => [dayToTs(samaraDate(-6)), dayToTs(samaraDate(0))] as [number, number],
  '30 дней': () => [dayToTs(samaraDate(-29)), dayToTs(samaraDate(0))] as [number, number],
  '90 дней': () => [dayToTs(samaraDate(-89)), dayToTs(samaraDate(0))] as [number, number],
}

const rows = ref<Agg[]>([])
const sess = ref<Session[]>([])
const loading = ref(false)
const err = ref<string | null>(null)
const runsIndex = ref<Map<string, DbRun>>(new Map())

const params = computed(() => ({ frm: tsToDay(range.value[0]), to: tsToDay(range.value[1]), repo: repo.value, source: source.value }))

async function load() {
  loading.value = true; err.value = null
  try {
    if (tab.value === 'sessions') sess.value = await get<Session[]>('/api/sessions' + qs({ frm: params.value.frm, to: params.value.to, repo: params.value.repo, limit: 300 }))
    else rows.value = await get<Agg[]>(`/api/by/${tab.value}` + qs(params.value))
  } catch (e) { err.value = errText(e) } finally { loading.value = false }
}
watch([tab, params], () => { void load(); router.replace({ query: { ...route.query, tab: tab.value } }) }, { deep: true })

onMounted(async () => {
  void load()
  try {
    const r = await get<{ team_repos: { path: string }[]; seen_in_runs: string[] }>('/api/config/repos')
    const all = [...r.team_repos.map(x => x.path), ...r.seen_in_runs]
    repoOpts.value = all.map(p => ({ label: shortPath(p, 2), value: p }))
  } catch { /* optional */ }
  try {
    const runs = await get<DbRun[]>('/api/runs')
    runsIndex.value = new Map(runs.map(r => [r.slug, r]))
  } catch { /* optional */ }
  if (route.query.run) openRun(String(route.query.run))
})

const total = computed(() => {
  const src = tab.value === 'sessions' ? [] : rows.value
  return src.reduce((a, r) => ({ total: a.total + r.total, cost: a.cost + (app.composerFast ? r.cost_alt_fast : r.cost), cache_r: a.cache_r + r.cache_r, events: a.events + r.events }),
    { total: 0, cost: 0, cache_r: 0, events: 0 })
})
const costOf = (r: Agg) => (app.composerFast ? r.cost_alt_fast : r.cost)
const keyTitle = computed(() => ({ model: 'Модель', role: 'Роль', run: 'Прогон', sprint: 'Спринт', day: 'День', sessions: 'Сессия' })[tab.value])

const aggCols = computed<DataTableColumns<Agg>>(() => [
  { title: keyTitle.value, key: 'key', fixed: 'left', width: app.isMobile ? 150 : 260, ellipsis: { tooltip: true },
    render: r => tab.value === 'day' ? fmtDay(r.key) + '.' + r.key.slice(2, 4) : (r.key || '—'),
    sorter: (a, b) => String(a.key).localeCompare(String(b.key)) },
  { title: app.composerFast ? '$ (Fast)' : '$', key: 'cost', align: 'right', width: 100, render: r => fmtUsd(costOf(r)), sorter: (a, b) => costOf(a) - costOf(b), defaultSortOrder: tab.value === 'day' ? false : 'descend' },
  { title: 'Токены', key: 'total', align: 'right', width: 110, render: r => fmtTok(r.total), sorter: (a, b) => a.total - b.total },
  { title: 'Кэш-чтение', key: 'cache_read_share', align: 'right', width: 110, render: r => fmtPct(r.cache_read_share), sorter: (a, b) => a.cache_read_share - b.cache_read_share },
  { title: 'Вход', key: 'inp', align: 'right', width: 100, render: r => fmtTok(r.inp + r.cache_w), sorter: (a, b) => a.inp + a.cache_w - b.inp - b.cache_w },
  { title: 'Выход', key: 'out', align: 'right', width: 100, render: r => fmtTok(r.out), sorter: (a, b) => a.out - b.out },
  { title: 'Событий', key: 'events', align: 'right', width: 90, render: r => fmtInt(r.events), sorter: (a, b) => a.events - b.events },
  { title: 'Без цены', key: 'unpriced_tokens', align: 'right', width: 100,
    render: r => r.unpriced_tokens ? h(NTooltip, null, { trigger: () => h('span', { style: 'color:#f5a524' }, fmtTok(r.unpriced_tokens)), default: () => r.unpriced_models.join(', ') }) : '—',
    sorter: (a, b) => a.unpriced_tokens - b.unpriced_tokens },
])

const sessCols = computed<DataTableColumns<Session>>(() => [
  { title: 'Сессия', key: 'session', fixed: 'left', width: app.isMobile ? 120 : 220, render: s => h('div', null, [h('div', { class: 'mono' }, shortId(s.session)), h('div', { class: 'small muted ellipsis', style: 'max-width: 200px' }, shortPath(s.cwd, 2))]) },
  { title: 'Период (Самара)', key: 'first', width: 190, render: s => `${fmtTime(s.first)} → ${fmtTime(s.last)}`, sorter: (a, b) => String(a.last).localeCompare(String(b.last)) },
  { title: '$ lead', key: 'cost', align: 'right', width: 90, render: s => fmtUsd(s.cost), sorter: (a, b) => a.cost - b.cost },
  { title: '$ сабагенты', key: 'side_cost', align: 'right', width: 110, render: s => fmtUsd(s.side_cost), sorter: (a, b) => a.side_cost - b.side_cost },
  { title: 'Ср. контекст', key: 'avg_ctx', align: 'right', width: 110, sorter: (a, b) => a.avg_ctx - b.avg_ctx,
    render: s => h('span', { style: s.avg_ctx > (app.who?.ctx_warn ?? 150000) ? 'color:#e5596b;font-weight:600' : '' }, fmtTok(s.avg_ctx)) },
  { title: 'Макс', key: 'max_ctx', align: 'right', width: 90, render: s => fmtTok(s.max_ctx), sorter: (a, b) => a.max_ctx - b.max_ctx },
  { title: 'Ходов', key: 'turns', align: 'right', width: 80, render: s => fmtInt(s.turns), sorter: (a, b) => a.turns - b.turns },
  { title: '> порога', key: 'over_warn', align: 'right', width: 90, render: s => fmtInt(s.over_warn), sorter: (a, b) => a.over_warn - b.over_warn },
  { title: 'Кэш', key: 'cache_read_share', align: 'right', width: 80, render: s => fmtPct(s.cache_read_share) },
  { title: 'Прогоны', key: 'runs', width: 180, ellipsis: { tooltip: true }, render: s => s.runs || '—' },
])

const chart = computed(() => {
  if (tab.value === 'day') {
    const rs = [...rows.value].sort((a, b) => a.key.localeCompare(b.key))
    return {
      grid: { left: 8, right: 12, top: 30, bottom: 8, containLabel: true }, legend: { top: 0, left: 0 },
      tooltip: { trigger: 'axis' },
      xAxis: { type: 'category', data: rs.map(r => fmtDay(r.key)) },
      yAxis: [{ type: 'value', axisLabel: { formatter: (v: number) => '$' + v } }, { type: 'value', axisLabel: { formatter: (v: number) => fmtTok(v) }, splitLine: { show: false } }],
      series: [
        { name: '$', type: 'bar', data: rs.map(r => +costOf(r).toFixed(2)), barMaxWidth: 22, tooltip: { valueFormatter: (v: number) => fmtUsd(v) } },
        { name: 'токены', type: 'line', yAxisIndex: 1, smooth: true, showSymbol: false, data: rs.map(r => r.total), tooltip: { valueFormatter: (v: number) => fmtTok(v) } },
      ],
    }
  }
  const top = [...rows.value].sort((a, b) => costOf(b) - costOf(a)).slice(0, 12).reverse()
  return {
    grid: { left: 8, right: 60, top: 8, bottom: 8, containLabel: true },
    tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' }, formatter: (ps: { dataIndex: number }[]) => { const r = top[ps[0].dataIndex]; return `<b>${r.key}</b><br/>${fmtUsd(costOf(r))} · ${fmtTok(r.total)} токенов<br/>кэш ${fmtPct(r.cache_read_share)}` } },
    xAxis: { type: 'value', axisLabel: { show: false }, splitLine: { show: false } },
    yAxis: { type: 'category', data: top.map(r => (r.key || '—').length > 28 ? r.key.slice(0, 27) + '…' : r.key), axisTick: { show: false } },
    series: [{ type: 'bar', data: top.map(r => +costOf(r).toFixed(2)), barMaxWidth: 18, label: { show: true, position: 'right', color: app.dark ? '#c9cdd6' : '#3b4252', textBorderWidth: 0, fontSize: 11, formatter: (p: { value: number }) => fmtUsd(p.value, 0) }, itemStyle: { borderRadius: [0, 4, 4, 0] } }],
  }
})

// ---- drill-down drawers
const sessOpen = ref<Session | null>(null)
const sessId = ref<string | null>(route.query.session ? String(route.query.session) : null)
watch(sessId, v => router.replace({ query: { ...route.query, session: v || undefined } }))
const sessInfo = computed(() => sessOpen.value || sess.value.find(s => s.session === sessId.value) || null)
if (sessId.value && tab.value !== 'sessions') tab.value = 'sessions'

interface RunFull { run: DbRun & Record<string, unknown>; tasks: Record<string, unknown>[]; participants: Record<string, unknown>[] }
const runOpen = ref<RunFull | null>(null)
const runErr = ref<string | null>(null)
const runShow = ref(false)
async function openRun(slugOrId: string) {
  runShow.value = true; runOpen.value = null; runErr.value = null
  const r = runsIndex.value.get(slugOrId)
  const id = r ? r.run_id : slugOrId
  try { runOpen.value = await get<RunFull>('/api/run' + qs({ id })) } catch (e) { runErr.value = errText(e) }
}
watch(runShow, v => { if (!v) router.replace({ query: { ...route.query, run: undefined } }) })
const isOrchRun = (slug: string) => !!orch.status?.runs.some(r => r.run === slug)

function rowProps(r: Agg) {
  return tab.value === 'run' && r.key && !r.key.startsWith('—') ? { style: 'cursor:pointer', onClick: () => { router.replace({ query: { ...route.query, run: r.key } }); void openRun(r.key) } } : {}
}
function sessRowProps(s: Session) {
  return { style: 'cursor:pointer', onClick: () => { sessOpen.value = s; sessId.value = s.session } }
}
const partCols: DataTableColumns<Record<string, unknown>> = [
  { title: 'Роль', key: 'tag', width: 200, ellipsis: { tooltip: true }, render: p => h('span', { class: 'mono' }, String(p.tag)) },
  { title: 'Модель', key: 'model', width: 150, render: p => String(p.model ?? '—') },
  { title: 'Старт (Самара)', key: 'started', width: 120, render: p => fmtTime(p.started as string) },
  { title: 'Выход', key: 'exit_code', width: 80, render: p => p.has_done ? String(p.exit_code ?? '') : h(NTag, { size: 'tiny', type: 'warning', bordered: false }, () => 'идёт') },
  { title: 'Токены', key: 'cursor_total', align: 'right', width: 100, render: p => fmtTok(p.cursor_total as number) },
  { title: '$', key: 'cursor_cost', align: 'right', width: 80, render: p => fmtUsd(p.cursor_cost as number) },
  { title: 'Учёт', key: 'usage_source', width: 70, render: p => String(p.usage_source ?? '—') },
]
</script>

<template>
  <div class="page">
    <SectionCard>
      <div class="filters">
        <n-date-picker v-model:value="range" type="daterange" :shortcuts="shortcuts" size="small" format="dd.MM.yyyy" :actions="['clear', 'confirm']" class="f-date" />
        <n-select v-model:value="repo" :options="repoOpts" clearable placeholder="Все репозитории" size="small" class="f-sel" filterable />
        <n-select v-model:value="source" :options="sourceOpts" size="small" class="f-sel" :disabled="tab === 'sessions'" />
      </div>
      <div v-if="repo" class="small muted" style="margin-top: 6px">Фильтр по репозиторию: строки Cursor без привязки к прогону не попадают; Claude — по прогону или папке сессии.</div>
    </SectionCard>

    <n-tabs v-model:value="tab" :type="app.isMobile ? 'line' : 'segment'" size="small" class="tabs">
      <n-tab v-for="[k, l] in TABS" :key="k" :name="k">{{ l }}</n-tab>
    </n-tabs>

    <div v-if="tab !== 'sessions'" class="grid-kpi">
      <KpiCard :label="app.composerFast ? 'Итого $ (Fast)' : 'Итого $'" :value="fmtUsd(total.cost)" :loading="loading && !rows.length" accent="#36c5a0" />
      <KpiCard label="Токены" :value="fmtTok(total.total)" :loading="loading && !rows.length" />
      <KpiCard label="Из кэша" :value="fmtPct(total.total ? total.cache_r / total.total : 0)" :loading="loading && !rows.length" accent="#a77bf3" />
      <KpiCard label="Строк" :value="fmtInt(rows.length)" :sub="`событий ${fmtInt(total.events)}`" :loading="loading && !rows.length" accent="#f5a524" />
    </div>

    <SectionCard v-if="tab !== 'sessions'" :title="tab === 'day' ? 'По дням' : 'Топ-12 по $'">
      <StateBlock :loading="loading" :error="err" :empty="!loading && !rows.length" @retry="load" :min-height="260">
        <Chart :option="chart" :height="tab === 'day' ? 300 : Math.max(220, Math.min(rows.length, 12) * 28 + 20)" />
      </StateBlock>
    </SectionCard>

    <SectionCard :title="tab === 'sessions' ? 'Сессии Claude Code (lead)' : 'Таблица'" :sub="tab === 'run' ? 'клик — роли прогона' : tab === 'sessions' ? 'клик — график контекста' : ''" flush>
      <StateBlock :loading="loading" :error="err" :empty="!loading && (tab === 'sessions' ? !sess.length : !rows.length)" @retry="load">
        <n-data-table v-if="tab === 'sessions'" :columns="sessCols" :data="sess" :row-key="(s: Session) => s.session" :row-props="sessRowProps"
                      size="small" :scroll-x="1300" :pagination="{ pageSize: 25 }" :bordered="false" />
        <n-data-table v-else :columns="aggCols" :data="rows" :row-key="(r: Agg) => r.key" :row-props="rowProps"
                      size="small" :scroll-x="980" :pagination="{ pageSize: 30 }" :bordered="false" />
      </StateBlock>
    </SectionCard>

    <n-drawer :show="!!sessId" @update:show="(v: boolean) => { if (!v) { sessId = null; sessOpen = null } }" :width="app.isMobile ? '100%' : 760" placement="right">
      <n-drawer-content closable :title="'Сессия ' + shortId(sessId || '')">
        <div class="stack">
          <n-descriptions v-if="sessInfo" :column="app.isMobile ? 1 : 2" size="small" label-placement="left" bordered>
            <n-descriptions-item label="Папка"><span class="small">{{ sessInfo.cwd }}</span></n-descriptions-item>
            <n-descriptions-item label="Ветка">{{ sessInfo.branch || '—' }}</n-descriptions-item>
            <n-descriptions-item label="Период">{{ fmtTime(sessInfo.first) }} → {{ fmtTime(sessInfo.last) }} (Самара)</n-descriptions-item>
            <n-descriptions-item label="Модели">{{ sessInfo.models }}</n-descriptions-item>
            <n-descriptions-item label="$ lead / сабагенты">{{ fmtUsd(sessInfo.cost) }} / {{ fmtUsd(sessInfo.side_cost) }}</n-descriptions-item>
            <n-descriptions-item label="Контекст ср./макс">{{ fmtTok(sessInfo.avg_ctx) }} / {{ fmtTok(sessInfo.max_ctx) }}</n-descriptions-item>
            <n-descriptions-item label="Ходов / выше порога">{{ fmtInt(sessInfo.turns) }} / {{ fmtInt(sessInfo.over_warn) }}</n-descriptions-item>
            <n-descriptions-item label="Прогоны">{{ sessInfo.runs || '—' }}</n-descriptions-item>
          </n-descriptions>
          <div class="row-between"><b>Размер контекста по ходам</b><CopyBtn v-if="sessId" :text="sessId" label="ID" size="tiny" /></div>
          <ContextChart v-if="sessId" :session="sessId" :height="app.isMobile ? 260 : 340" />
          <div class="small muted">Колёсико/жест — масштаб. Красная линия — порог «жирного» контекста. Если средний контекст выше порога, начни новую сессию lead с HANDOFF.</div>
        </div>
      </n-drawer-content>
    </n-drawer>

    <n-drawer v-model:show="runShow" :width="app.isMobile ? '100%' : 860" placement="right">
      <n-drawer-content closable :title="runOpen ? runOpen.run.slug : 'Прогон'">
        <StateBlock :loading="!runOpen && !runErr" :error="runErr">
          <div v-if="runOpen" class="stack">
            <div class="row">
              <n-tag :type="runStatus(runOpen.run.status)[1]" :bordered="false">{{ runStatus(runOpen.run.status)[0] }}</n-tag>
              <span class="muted small">{{ runOpen.run.title }}</span>
              <n-button v-if="isOrchRun(runOpen.run.slug)" size="tiny" type="primary" secondary @click="router.push(`/orchestrator/run/${runOpen.run.slug}`)">Конвейер orchd →</n-button>
            </div>
            <n-descriptions :column="app.isMobile ? 1 : 3" size="small" label-placement="top">
              <n-descriptions-item label="Репозиторий"><span class="small">{{ runOpen.run.repo }}</span></n-descriptions-item>
              <n-descriptions-item label="Спринт">{{ runOpen.run.sprint }}</n-descriptions-item>
              <n-descriptions-item label="Создан (Самара)">{{ fmtTime(runOpen.run.created) }}</n-descriptions-item>
              <n-descriptions-item label="Задач принято">{{ runOpen.run.tasks_accepted }} / {{ runOpen.run.tasks_total }}</n-descriptions-item>
              <n-descriptions-item label="Кодер / ревью">{{ runOpen.run.coder_runs }} / {{ runOpen.run.review_runs }}</n-descriptions-item>
              <n-descriptions-item label="Повторы">{{ runOpen.run.retries }}</n-descriptions-item>
            </n-descriptions>
            <b>Задачи</b>
            <div class="tasks">
              <div v-for="t in runOpen.tasks" :key="String(t.num)" class="task-row">
                <span class="muted">#{{ t.num }}</span>
                <span class="ellipsis" style="flex: 1">{{ t.title }}</span>
                <n-tag size="tiny" :type="PLAN_STATUS[String(t.status)] || 'default'" :bordered="false">{{ t.status }}</n-tag>
                <span class="small muted nowrap">кодер {{ t.coder_runs }} · ревью {{ t.review_runs }}</span>
              </div>
            </div>
            <b>Роли</b>
            <n-data-table :columns="partCols" :data="runOpen.participants" size="small" :scroll-x="800" :bordered="false" :max-height="420" />
          </div>
        </StateBlock>
      </n-drawer-content>
    </n-drawer>
  </div>
</template>

<style scoped>
.filters { display: flex; gap: 10px; flex-wrap: wrap; }
.f-date { width: 280px; }
.f-sel { width: 240px; }
.tabs { max-width: 760px; }
.tasks { display: flex; flex-direction: column; gap: 6px; }
.task-row { display: flex; gap: 8px; align-items: center; font-size: 13px; }
@media (max-width: 767px) {
  .f-date, .f-sel { width: 100%; }
  .tabs { max-width: 100%; overflow-x: auto; }
}
</style>
