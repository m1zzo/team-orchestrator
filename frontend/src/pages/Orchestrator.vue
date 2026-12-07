<script setup lang="ts">
import { computed, h, onMounted, onUnmounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { NTag, NProgress, NDataTable, NTooltip, NIcon, NEmpty, NInput, NSelect, NDatePicker, NTabs, NTabPane, type DataTableColumns, type SelectOption } from 'naive-ui'
import { ChevronForward } from '@vicons/ionicons5'
import KpiCard from '@/components/KpiCard.vue'
import SectionCard from '@/components/SectionCard.vue'
import StateBlock from '@/components/StateBlock.vue'
import EscalationCard from '@/components/EscalationCard.vue'
import { get, errText } from '@/lib/api'
import { fmtTok, fmtTime, fmtClock, fmtAgo } from '@/lib/format'
import { runStatus, stageLabel, ESC, DECISION, DECISION_TYPE, EVENT, RUN_KIND } from '@/lib/labels'
import { useDecisionHelp } from '@/lib/meta'
import type { ArchiveList, ArchiveRun, Escalation, OrchEvent } from '@/lib/types'
import { useApp } from '@/stores/app'
import { useOrch } from '@/stores/orch'

const app = useApp()
const orch = useOrch()
const router = useRouter()
const help = useDecisionHelp()
const tab = ref<'now' | 'archive'>('now')

interface HistRow { id: string; run: string; code: string; kind: string; task: number | null; why: string | null; created: string; status: string; decision: string | null; note: string | null; resolved: string | null }
interface StoreStats { events: number; oldest: string | null; retention_days: number; escalations: number }
const store = ref<StoreStats | null>(null)
const all = ref<Escalation[]>([])
const allErr = ref<string | null>(null)
const events = ref<OrchEvent[]>([])

const archive = ref<ArchiveList | null>(null)
const archErr = ref<string | null>(null)
const q = ref('')
const kindF = ref<string | null>(null)
const statusF = ref<string | null>(null)
const prefixF = ref<string | null>(null)
const dateRange = ref<[number, number] | null>(null)

async function loadAll() {
  try {
    // persistent log in orch.db: survives orchd restarts and runs that are no longer registered
    const r = await get<{ items: HistRow[]; store: StoreStats }>('/orch/history?limit=1000')
    store.value = r.store
    all.value = r.items.map(x => ({ id: x.id, code: x.code, kind: x.kind, task: x.task, why: x.why || '', created: x.created, status: x.status,
      options: [], run: x.run, run_dir: '', resolution: x.decision ? { decision: x.decision, ts: x.resolved || x.created, note: x.note || '' } : null }))
    allErr.value = null
  } catch (e) { allErr.value = errText(e) }
}
async function loadEvents() {
  try { events.value = (await get<{ events: OrchEvent[] }>('/orch/events/recent?limit=80')).events.reverse() } catch { /* optional */ }
}
async function loadArchive() {
  try { archive.value = await get<ArchiveList>('/orch/runs'); archErr.value = null }
  catch (e) { archErr.value = errText(e) }
}
let off: (() => void) | null = null
onMounted(() => {
  void loadAll(); void loadEvents(); void loadArchive(); void orch.refresh()
  off = orch.onEvents(evs => {
    if (evs.length) { events.value = [...evs.reverse(), ...events.value].slice(0, 120); void loadAll(); void loadArchive() }
    else void loadEvents()
  })
})
onUnmounted(() => { off?.() })

const runs = computed(() => orch.status?.runs || [])
const activeRuns = computed(() => runs.value.filter(r => !['DONE', 'CLOSED'].includes(r.status)))
const history = computed(() => all.value.filter(e => e.status !== 'open').sort((a, b) => String(b.resolution?.ts || b.created).localeCompare(String(a.resolution?.ts || a.created))))

function dayOf(ms: number) {
  return new Intl.DateTimeFormat('en-CA', { timeZone: 'Europe/Samara', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date(ms))
}

const archiveRows = computed(() => {
  const items = archive.value?.items || []
  const needle = q.value.trim().toLowerCase()
  const from = dateRange.value ? dayOf(dateRange.value[0]) : ''
  const to = dateRange.value ? dayOf(dateRange.value[1]) : ''
  return items.filter(r => {
    if (kindF.value && r.kind !== kindF.value) return false
    if (statusF.value && r.status !== statusF.value) return false
    if (prefixF.value && r.prefix !== prefixF.value) return false
    const day = (r.created || '').slice(0, 10)
    if (from && (!day || day < from)) return false
    if (to && (!day || day > to)) return false
    if (needle) {
      const blob = [r.slug, r.title, r.repo, r.tree, r.key, r.prefix].join(' ').toLowerCase()
      if (!blob.includes(needle)) return false
    }
    return true
  })
})

const kindOpts = computed<SelectOption[]>(() => (archive.value?.kinds || []).map(k => ({ label: (RUN_KIND[k] || [k])[0] + '', value: k })))
const statusOpts = computed<SelectOption[]>(() => (archive.value?.statuses || []).map(s => ({ label: runStatus(s)[0], value: s })))
const prefixOpts = computed<SelectOption[]>(() => (archive.value?.prefixes || []).map(p => ({ label: `${p.prefix} (${p.n})`, value: p.prefix })))

function openRun(r: ArchiveRun) {
  router.push({ name: 'run', params: { run: r.slug }, query: r.ambiguous ? { key: r.key } : {} })
}

const archCols = computed<DataTableColumns<ArchiveRun>>(() => [
  { title: 'Когда (Самара)', key: 'created', width: 130, render: r => fmtTime(r.created, true) },
  { title: 'Слаг', key: 'slug', width: 220, ellipsis: { tooltip: true }, render: r => r.slug },
  { title: 'Репо / дерево', key: 'repo', minWidth: 180, ellipsis: { tooltip: true }, render: r => `${r.repo}${r.tree && r.tree !== r.repo ? ' / ' + r.tree : ''}` },
  { title: 'Тип', key: 'kind', width: 100, render: r => { const [l, typ] = RUN_KIND[r.kind] || [r.kind, 'default' as const]; return h(NTag, { size: 'tiny', type: typ, bordered: false }, { default: () => l }) } },
  { title: 'Статус', key: 'status', width: 110, render: r => { const [l, typ] = runStatus(r.status); return h(NTag, { size: 'tiny', type: typ, bordered: false }, { default: () => l }) } },
  { title: 'Задачи', key: 'tasks', width: 100, render: r => r.tasks_total == null ? '—' : `${r.tasks_accepted ?? 0}/${r.tasks_total}` },
])

const histCols = computed<DataTableColumns<Escalation>>(() => [
  { title: 'Когда (Самара)', key: 'ts', width: 120, render: e => fmtTime(e.resolution?.ts || e.created) },
  { title: 'Прогон', key: 'run', width: 160, ellipsis: { tooltip: true } },
  { title: 'Задача', key: 'task', width: 70, render: e => (e.task ? '#' + e.task : '—') },
  { title: 'Эскалация', key: 'code', width: 190, render: e => `${e.code} · ${ESC[e.code] || e.kind}` },
  { title: 'Решение', key: 'decision', width: 150, render: e => e.resolution ? DECISION[e.resolution.decision] || e.resolution.decision : '—' },
  { title: 'Примечание', key: 'note', minWidth: 200, ellipsis: { tooltip: true }, render: e => e.resolution?.note || '' },
])
const evType = (k: string) => (k === 'escalation' ? 'error' : k === 'resolved' ? 'success' : k.includes('done') || k === 'bestof_winner' ? 'info' : 'default')
</script>

<template>
  <div class="page">
    <div class="grid-kpi">
      <KpiCard label="Движки сейчас" :value="orch.status ? `${orch.status.engines_running} / ${orch.status.max_parallel}` : '—'" :loading="!orch.status" accent="#5b7cfa" sub="параллельные роли Cursor" />
      <KpiCard label="Lead (Claude Code)" :value="orch.status ? (orch.status.lead_connected ? 'на связи' : 'не на связи') : '—'" :loading="!orch.status"
               :accent="orch.status?.lead_connected ? '#36c5a0' : '#7a8599'" sub="по MCP team-orch; без lead эскалации идут в Telegram" />
      <KpiCard label="Открытые эскалации" :value="String(orch.open.length)" :loading="!orch.status" :accent="orch.open.length ? '#e5596b' : '#36c5a0'" sub="ждут решения" />
      <KpiCard label="Прогоны orchd" :value="`${activeRuns.length} / ${runs.length}`" :loading="!orch.status" accent="#f5a524" sub="активные / в памяти orchd" />
    </div>

    <SectionCard title="Очередь эскалаций" :sub="orch.open.length ? 'решение — кнопкой; бриф раскрывается' : ''">
      <StateBlock :loading="!orch.status && !orch.error" :error="orch.error" @retry="orch.refresh" :min-height="90">
        <div v-if="!orch.open.length" class="empty-ok">
          <n-empty description="Открытых эскалаций нет — orchd работает сам" size="small" />
        </div>
        <div v-else class="stack">
          <EscalationCard v-for="e in orch.open" :key="e.id" :esc="e" :readonly="app.readonly" :help="help" show-run :open="orch.open.length === 1"
                          @resolved="() => { orch.refresh(); loadAll() }" />
        </div>
      </StateBlock>
    </SectionCard>

    <n-tabs v-model:value="tab" type="line" class="orch-tabs">
      <n-tab-pane name="now" :tab="`Сейчас${activeRuns.length ? ' · ' + activeRuns.length : ''}`">
        <div class="grid-2 main-grid">
          <SectionCard title="Прогоны" sub="активные; клик — конвейер задач" flush>
            <StateBlock :loading="!orch.status && !orch.error" :error="orch.error" :empty="!!orch.status && !activeRuns.length" empty-text="Сейчас нет активных прогонов — старые в вкладке «Архив»" @retry="orch.refresh">
              <div class="runs">
                <div v-for="r in activeRuns" :key="r.run" class="run" @click="router.push(`/orchestrator/run/${r.run}`)">
                  <div class="run-main">
                    <div class="row" style="gap: 8px">
                      <b class="ellipsis">{{ r.run }}</b>
                      <n-tag size="tiny" :type="runStatus(r.status)[1]" :bordered="false">{{ runStatus(r.status)[0] }}</n-tag>
                      <n-tag v-if="r.open_escalations" size="tiny" type="error" round :bordered="false">{{ r.open_escalations }} эск.</n-tag>
                      <n-tag v-if="r.error" size="tiny" type="error" :bordered="false">ошибка</n-tag>
                    </div>
                    <div class="chips">
                      <n-tooltip v-for="t in r.tasks" :key="t.n">
                        <template #trigger><n-tag size="tiny" :type="stageLabel(t.stage)[1]" :bordered="false">#{{ t.n }} {{ stageLabel(t.stage)[0] }}</n-tag></template>
                        #{{ t.n }} {{ t.title }} · схема {{ t.scheme }} · {{ fmtTok(t.tokens) }} токенов
                      </n-tooltip>
                    </div>
                    <div class="row small muted" style="gap: 10px">
                      <n-progress type="line" :percentage="r.tasks.length ? Math.round(100 * r.tasks.filter(t => t.stage === 'ACCEPTED').length / r.tasks.length) : 0"
                                  :show-indicator="false" :height="5" style="width: 120px" status="success" />
                      <span>{{ r.tasks.filter(t => t.stage === 'ACCEPTED').length }}/{{ r.tasks.length }} принято</span>
                      <span>{{ fmtTok(r.tasks.reduce((a, t) => a + t.tokens, 0)) }} токенов</span>
                    </div>
                  </div>
                  <n-icon :component="ChevronForward" class="chev" />
                </div>
              </div>
            </StateBlock>
          </SectionCard>

          <SectionCard title="Лента событий" :sub="orch.live === 'sse' ? 'в реальном времени' : 'обновление опросом'" flush>
            <div class="feed">
              <div v-if="!events.length" class="muted small" style="padding: 16px">Событий пока нет (лента живёт в памяти orchd с последнего перезапуска).</div>
              <div v-for="e in events" :key="e.seq" class="ev">
                <span class="ev-time mono">{{ fmtClock(e.ts) }}</span>
                <n-tag size="tiny" :type="evType(e.kind)" :bordered="false" class="ev-kind">{{ EVENT[e.kind] || e.kind }}</n-tag>
                <div class="ev-text">
                  <router-link v-if="e.run" :to="`/orchestrator/run/${e.run}`" class="run-link">{{ e.run }}</router-link><span v-if="e.task" class="muted"> #{{ e.task }}</span>
                  <span> {{ e.text }}</span>
                </div>
              </div>
            </div>
          </SectionCard>
        </div>
      </n-tab-pane>

      <n-tab-pane name="archive" :tab="`Архив${archive ? ' · ' + archive.all : ''}`">
        <SectionCard title="Все прогоны" :sub="(archive ? `${archiveRows.length} из ${archive.all}` : 'из run_index') + ' · поиск по слагу, фильтры по дате, типу, статусу и префиксу (client-s8, rsn-ifc…)'" flush>
          <div class="arch-filters">
            <n-input v-model:value="q" clearable placeholder="слаг, репо, название…" style="min-width: 180px; flex: 2" />
            <n-select v-model:value="prefixF" clearable placeholder="Спринт / префикс" :options="prefixOpts" style="min-width: 170px; flex: 1" />
            <n-select v-model:value="kindF" clearable placeholder="Тип" :options="kindOpts" style="min-width: 130px" />
            <n-select v-model:value="statusF" clearable placeholder="Статус" :options="statusOpts" style="min-width: 130px" />
            <n-date-picker v-model:value="dateRange" type="daterange" clearable start-placeholder="с" end-placeholder="по" style="min-width: 220px; flex: 1" />
          </div>
          <StateBlock :loading="!archive && !archErr" :error="archErr" :empty="!!archive && !archiveRows.length" empty-text="Нет прогонов по фильтру" @retry="loadArchive">
            <n-data-table v-if="!app.isMobile" :columns="archCols" :data="archiveRows" size="small" :pagination="{ pageSize: 20 }" :bordered="false" :scroll-x="900"
                          :row-props="(r: ArchiveRun) => ({ style: 'cursor: pointer', onClick: () => openRun(r) })" />
            <div v-else class="hist-m">
              <div v-for="r in archiveRows" :key="r.key" class="hm run-m" @click="openRun(r)">
                <div class="row-between">
                  <b class="ellipsis">{{ r.slug }}</b>
                  <span class="small muted">{{ fmtTime(r.created) }}</span>
                </div>
                <div class="row small" style="gap: 6px; flex-wrap: wrap">
                  <n-tag size="tiny" :type="(RUN_KIND[r.kind] || ['', 'default'])[1]" :bordered="false">{{ (RUN_KIND[r.kind] || [r.kind])[0] }}</n-tag>
                  <n-tag size="tiny" :type="runStatus(r.status)[1]" :bordered="false">{{ runStatus(r.status)[0] }}</n-tag>
                  <span class="muted ellipsis">{{ r.repo }}{{ r.tree && r.tree !== r.repo ? ' / ' + r.tree : '' }}</span>
                  <span class="muted">{{ r.tasks_total == null ? '' : (r.tasks_accepted ?? 0) + '/' + r.tasks_total }}</span>
                </div>
              </div>
            </div>
          </StateBlock>
        </SectionCard>
      </n-tab-pane>
    </n-tabs>

    <SectionCard title="История решений" :sub="`${history.length} закрытых эскалаций · хранится в orch.db` + (store ? ` · лента: ${store.events} событий, хранение ${store.retention_days || '∞'} дн.` : '')" flush>
      <StateBlock :error="allErr" :empty="!history.length" empty-text="Решений ещё не было" @retry="loadAll">
        <n-data-table v-if="!app.isMobile" :columns="histCols" :data="history" size="small" :pagination="{ pageSize: 10 }" :bordered="false" :scroll-x="900" />
        <div v-else class="hist-m">
          <div v-for="e in history.slice(0, 30)" :key="e.id" class="hm">
            <div class="row-between"><b class="small">{{ e.code }} · {{ e.run }}{{ e.task ? ' #' + e.task : '' }}</b><span class="small muted">{{ fmtAgo(e.resolution?.ts || e.created) }}</span></div>
            <div class="row small"><n-tag size="tiny" :type="DECISION_TYPE[e.resolution?.decision || ''] || 'default'" :bordered="false">{{ DECISION[e.resolution?.decision || ''] || e.resolution?.decision }}</n-tag><span class="muted ellipsis">{{ e.why }}</span></div>
          </div>
        </div>
      </StateBlock>
    </SectionCard>
  </div>
</template>

<style scoped>
.empty-ok { padding: 10px 0; }
.orch-tabs { margin-top: 4px; }
.runs { display: flex; flex-direction: column; }
.run { display: flex; align-items: center; gap: 10px; padding: 12px 16px; border-bottom: 1px solid rgba(127,127,127,.13); cursor: pointer; }
.run:hover { background: rgba(127,127,127,.06); }
.run:last-child { border-bottom: none; }
.run-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 7px; }
.chips { display: flex; gap: 4px; flex-wrap: wrap; }
.chev { opacity: .4; }
.feed { max-height: 460px; overflow: auto; padding: 6px 0; }
.ev { display: grid; grid-template-columns: 62px auto 1fr; gap: 8px; align-items: start; padding: 6px 16px; font-size: 12.5px; }
.ev-time { opacity: .55; font-size: 11.5px; padding-top: 2px; }
.ev-kind { justify-self: start; }
.ev-text { min-width: 0; word-break: break-word; }
.run-link { color: #6e8bff; text-decoration: none; }
.hist-m { display: flex; flex-direction: column; }
.hm { padding: 10px 14px; border-bottom: 1px solid rgba(127,127,127,.13); display: flex; flex-direction: column; gap: 4px; }
.run-m { cursor: pointer; }
.run-m:hover { background: rgba(127,127,127,.06); }
.arch-filters { display: flex; flex-wrap: wrap; gap: 8px; padding: 12px 16px 8px; align-items: center; }
@media (max-width: 767px) { .ev { grid-template-columns: 54px 1fr; } .ev-kind { display: none; } }
</style>
