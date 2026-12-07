<script setup lang="ts">
interface ScoutBatch { id: string; status: string; cli: string; model: string; areas: { name: string; paths: string[]; questions: string[]; tag: string; report: string; tokens?: number; ok?: boolean }[] }
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NButton, NTag, NIcon, NTimeline, NTimelineItem, NCollapse, NCollapseItem, NTooltip, NAlert, useDialog, useMessage } from 'naive-ui'
import { ArrowBackOutline, PauseCircleOutline, PlayCircleOutline, RefreshOutline } from '@vicons/ionicons5'
import SectionCard from '@/components/SectionCard.vue'
import StateBlock from '@/components/StateBlock.vue'
import TaskPipeline from '@/components/TaskPipeline.vue'
import EscalationCard from '@/components/EscalationCard.vue'
import CopyBtn from '@/components/CopyBtn.vue'
import { get, post, errText } from '@/lib/api'
import { fmtTime, fmtClock, fmtTok } from '@/lib/format'
import { runStatus, EVENT, ESC, DECISION, RUN_KIND } from '@/lib/labels'
import { useDecisionHelp } from '@/lib/meta'
import type { RunDetail, Scheme } from '@/lib/types'
import SchemeGraph from '@/components/graph/SchemeGraph.vue'
import { buildGraph, applyRunState, type StageKey } from '@/lib/schemeGraph'
import { useEngines } from '@/lib/engines'
import { useApp } from '@/stores/app'
import { useOrch } from '@/stores/orch'

const route = useRoute()
const router = useRouter()
const app = useApp()
const orch = useOrch()
const dialog = useDialog()
const msg = useMessage()
const help = useDecisionHelp()
const slug = computed(() => String(route.params.run))
const runKey = computed(() => typeof route.query.key === 'string' ? route.query.key : '')
const d = ref<RunDetail | null>(null)
// live pipeline graph: the run's scheme + task stages (refreshed by the same SSE-driven load())
const scheme = ref<Scheme | null>(null)
const { engine, defaultFor, resolve } = useEngines()
const schemeName = computed(() => (d.value?.run.scheme as string | undefined) || 'standard')
watch(schemeName, async n => {
  if (!d.value) return
  try { scheme.value = await get<Scheme>('/orch/schemes/' + encodeURIComponent(n)) } catch { scheme.value = null }
})
// ub-mode resolved for the run (lead / repo settings / repo file / scheme); stage masks of the scheme still apply
const ubRes = computed(() => d.value?.run.ub_resolved)
const ubShort = (src: string) => src.startsWith('lead') ? 'lead' : src.startsWith('настройки') ? 'настройки репо'
  : src.startsWith('репозиторий: ') ? src.slice(13) : src.startsWith('схема') ? 'схема' : src
const runScheme = computed<Scheme | null>(() => {
  const s = scheme.value, u = ubRes.value
  if (!s || !u) return s
  return { ...JSON.parse(JSON.stringify(s)), ub: u.on ? 'on' : 'off' } as Scheme
})
const runGraph = computed(() => (runScheme.value && d.value
  ? applyRunState(buildGraph(runScheme.value, { engine, defaultFor, resolve, ubSrc: ubRes.value?.on ? ubShort(ubRes.value.src) : '' },
    app.isMobile ? 'TB' : 'LR'), d.value) : null))
const showRunGraph = ref(true)
function onRunNode(k: StageKey) { void router.push({ path: `/schemes/${schemeName.value}`, query: { stage: k } }) }
const err = ref<string | null>(null)
const loading = ref(false)

async function load() {
  loading.value = true
  try { const qs = runKey.value ? '?key=' + encodeURIComponent(runKey.value) : ''
    d.value = await get<RunDetail>('/orch/run/' + encodeURIComponent(slug.value) + qs); err.value = null; if (!scheme.value) void get<Scheme>('/orch/schemes/' + encodeURIComponent(schemeName.value)).then(x => { scheme.value = x }).catch(() => {}) }
  catch (e) { err.value = errText(e) } finally { loading.value = false }
}
let off: (() => void) | null = null
let t: number | null = null
watch([slug, runKey], () => { void load() })
onMounted(() => {
  void load()
  off = orch.onEvents(evs => { if (!evs.length || evs.some(e => e.run === slug.value)) void load() })
  t = window.setInterval(() => { if (orch.live !== 'sse' && !d.value?.run.archived) void load() }, 15000)
})
onUnmounted(() => { off?.(); if (t) clearInterval(t) })

const open = computed(() => (d.value?.escalations || []).filter(e => e.status === 'open'))
const closed = computed(() => (d.value?.escalations || []).filter(e => e.status !== 'open').reverse())
const rec = computed(() => d.value?.run.recommendation as { scheme: string; why: string[] } | undefined)
const runUsage = computed(() => ((d.value?.run.run_usage as { total: number }[] | undefined) || []).reduce((a, u) => a + (u.total || 0), 0))
const taskTokens = computed(() => (d.value?.tasks || []).reduce((a, t) => a + (t.state.tokens || 0), 0))
const timeline = computed(() => {
  const items: { ts: string; text: string; task: number | null; kind: string }[] = []
  for (const t of d.value?.tasks || []) for (const [ts, text] of t.state.log || []) items.push({ ts, text, task: t.n, kind: 'log' })
  for (const e of d.value?.events || []) if (!e.task) items.push({ ts: e.ts, text: `${EVENT[e.kind] || e.kind}: ${e.text}`, task: null, kind: e.kind })
  return items.sort((a, b) => b.ts.localeCompare(a.ts)).slice(0, 80)
})
const paused = computed(() => d.value?.run.status === 'PAUSED')

function pauseResume() {
  const action = paused.value ? 'resume' : 'pause'
  dialog.warning({
    title: paused.value ? 'Продолжить прогон?' : 'Поставить прогон на паузу?',
    content: paused.value ? 'orchd снова начнёт запускать роли.' : 'Новые роли не будут запускаться; уже запущенные доработают.',
    positiveText: paused.value ? 'Продолжить' : 'Пауза', negativeText: 'Отмена',
    onPositiveClick: async () => {
      try { const r = await post<{ ok: boolean; error?: string }>(`/orch/${action}`, { run: slug.value }); if (r.ok === false) throw new Error(r.error); msg.success('Готово'); void load(); void orch.refresh() }
      catch (e) { msg.error(errText(e)) }
    },
  })
}
</script>

<template>
  <div class="page">
    <div class="row-between">
      <div class="row" style="gap: 10px; min-width: 0">
        <n-button quaternary circle size="small" @click="router.push('/orchestrator')" aria-label="Назад"><template #icon><n-icon :component="ArrowBackOutline" /></template></n-button>
        <h2 class="run-title ellipsis">{{ slug }}</h2>
        <n-tag v-if="d" :type="runStatus(d.run.status)[1]" :bordered="false">{{ runStatus(d.run.status)[0] }}</n-tag>
        <n-tag v-if="d && d.run.kind" size="small" :type="(RUN_KIND[String(d.run.kind)] || [String(d.run.kind), 'default'])[1]" :bordered="false">{{ (RUN_KIND[String(d.run.kind)] || [String(d.run.kind)])[0] }}</n-tag>
      </div>
      <div class="row">
        <n-button size="small" quaternary @click="load" :loading="loading"><template #icon><n-icon :component="RefreshOutline" /></template></n-button>
        <n-tooltip :disabled="!app.readonly">
          <template #trigger>
            <n-button size="small" secondary :disabled="app.readonly || !d || d.run.status === 'DONE' || d.run.status === 'CLOSED' || !!d.run.archived" @click="pauseResume">
              <template #icon><n-icon :component="paused ? PlayCircleOutline : PauseCircleOutline" /></template>
              {{ paused ? 'Продолжить' : 'Пауза' }}
            </n-button>
          </template>
          Только с этого компьютера
        </n-tooltip>
      </div>
    </div>

    <StateBlock :loading="loading && !d" :error="err" @retry="load">
      <div v-if="d" class="stack">
        <SectionCard>
          <div class="meta">
            <div><div class="ml">Цель</div><div>{{ d.run.goal || d.run.title || '—' }}</div></div>
            <div><div class="ml">Схема прогона</div><div class="row" style="gap: 6px"><router-link :to="`/schemes/${d.run.scheme || 'standard'}`">{{ d.run.scheme || 'standard (по умолчанию)' }}</router-link>
              <n-tooltip v-if="rec"><template #trigger><n-tag size="tiny" type="info" :bordered="false">рекоменд.: {{ rec.scheme }}</n-tag></template>{{ rec.why.join('; ') }}</n-tooltip></div></div>
            <div><div class="ml">ub-mode прогона</div><div><n-tag size="small" :bordered="false" :type="ubRes?.on ? 'success' : 'default'">{{ ubRes?.on ? 'вкл' : 'выкл' }}</n-tag>
              <span class="small muted"> {{ ubRes?.src || '—' }}<template v-if="ubRes?.repo?.skill"> · в репо есть skill ub-mode</template></span></div></div>
            <div><div class="ml">Создан (Самара)</div><div>{{ fmtTime(String(d.run.created || '')) }}</div></div>
            <div><div class="ml">Токены задач / разведки</div><div class="num">{{ fmtTok(taskTokens) }} / {{ fmtTok(runUsage) }}</div></div>
            <div class="wide"><div class="ml">Каталог прогона</div><div class="row" style="gap: 6px"><span class="mono small ellipsis" style="max-width: 100%">{{ d.run.run_dir }}</span><CopyBtn :text="d.run.run_dir" label="" size="tiny" /></div></div>
          </div>
          <div v-for="b in (d.run.scout_batches as ScoutBatch[] | undefined) || []" :key="b.id" class="scouts">
            <span class="ml">Разведка {{ b.id }}:</span>
            <n-tag size="small" :bordered="false" :type="b.status === 'running' ? 'primary' : 'success'">{{ b.status === 'running' ? 'идёт' : 'готова' }}</n-tag>
            <span class="small mono muted">{{ b.cli }}:{{ b.model }}</span>
            <n-tooltip v-for="x in b.areas" :key="x.tag"><template #trigger>
              <n-tag size="small" :bordered="false" :type="x.ok === false ? 'warning' : 'info'">{{ x.name }}<span v-if="x.tokens"> · {{ fmtTok(x.tokens) }}</span></n-tag>
            </template><div>{{ x.paths.join(', ') || 'без путей' }}</div><div v-for="q in x.questions" :key="q">— {{ q }}</div><div class="mono small">{{ x.report }}</div></n-tooltip>
          </div>
          <div v-if="d.run.scout_hint && !(d.run.scout_batches as ScoutBatch[] | undefined)?.length" class="scouts">
            <span class="ml">Подсказка разведки:</span><span class="small muted">{{ (d.run.scout_hint as { why: string }).why }}</span>
            <n-tag v-for="a in (d.run.scout_hint as { areas: string[] }).areas" :key="a" size="small" :bordered="false">{{ a }}</n-tag>
            <span class="small muted">— lead решает сам (scout)</span>
          </div>
          <div v-if="d.run.scouts?.length" class="scouts">
            <span class="ml">Разведка:</span>
            <n-tag v-for="s in d.run.scouts" :key="s.tag" size="small" :bordered="false" type="info">{{ s.area }}</n-tag>
            <span class="small muted">{{ d.run.scout_reason }}</span>
          </div>
          <n-alert v-if="d.run.flags && (d.run.flags as Record<string, unknown>).tick_error" type="error" style="margin-top: 10px">{{ (d.run.flags as Record<string, unknown>).tick_error }}</n-alert>
        </SectionCard>
        <SectionCard v-if="runGraph" title="Граф прогона" :sub="`схема ${schemeName} · подсвечен текущий этап, ✓ готово, ✕ заблокировано; обновляется по событиям orchd`">
          <template #extra><n-button size="tiny" quaternary @click="showRunGraph = !showRunGraph">{{ showRunGraph ? 'скрыть' : 'показать' }}</n-button></template>
          <SchemeGraph v-if="showRunGraph" id="run-graph" :graph="runGraph" :height="app.isMobile ? Math.round(runGraph.height * 0.78 + 30) + 'px' : '420px'" @select="onRunNode" />
        </SectionCard>

        <div v-if="open.length" class="stack">
          <EscalationCard v-for="e in open" :key="e.id" :esc="e" :readonly="app.readonly" :help="help" open @resolved="() => { load(); orch.refresh() }" />
        </div>

        <SectionCard title="Конвейер задач" :sub="`${d.tasks.length} задач · кодер → gate → ревью → приёмка Cursor → lead · изоляция: ${d.run.isolation_mode === 'barrier' ? 'общее дерево + барьер gate' : 'свой worktree на задачу'}`">
          <StateBlock :empty="!d.tasks.length" empty-text="PLAN.md ещё без задач (ждёт submit_plan)">
            <div class="tasks">
              <div v-for="t in d.tasks" :key="t.n" class="task-card"><TaskPipeline :task="t" :escalations="d.escalations" :vertical="app.isMobile" /></div>
            </div>
          </StateBlock>
        </SectionCard>

        <div class="grid-2">
          <SectionCard title="Хронология" sub="журнал задач и события прогона, новые сверху">
            <div class="tl">
              <n-timeline size="medium">
                <n-timeline-item v-for="(x, i) in timeline" :key="i" :type="/escalat|FAIL|BLOCK/.test(x.text) ? 'error' : /PASS|OK|принят|winner|победил/.test(x.text) ? 'success' : 'default'"
                                 :time="fmtClock(x.ts)" :title="(x.task ? `#${x.task} · ` : '') + x.text" />
              </n-timeline>
              <div v-if="!timeline.length" class="muted small">Пусто</div>
            </div>
          </SectionCard>
          <SectionCard title="Решения по прогону" :sub="`${closed.length}`">
            <n-collapse v-if="closed.length" accordion>
              <n-collapse-item v-for="e in closed" :key="e.id" :name="e.id" :title="`${e.code} ${ESC[e.code] || ''}${e.task ? ' · #' + e.task : ''} → ${DECISION[e.resolution?.decision || ''] || e.resolution?.decision || '—'}`">
                <EscalationCard :esc="e" :readonly="true" />
              </n-collapse-item>
            </n-collapse>
            <div v-else class="muted small">Решений ещё не было</div>
          </SectionCard>
        </div>
      </div>
    </StateBlock>
  </div>
</template>

<style scoped>
.run-title { margin: 0; font-size: 18px; font-weight: 650; }
.meta { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 12px 20px; font-size: 13.5px; }
.meta .wide { grid-column: 1 / -1; min-width: 0; }
.ml { font-size: 11.5px; opacity: .58; margin-bottom: 2px; }
.meta a { color: #6e8bff; text-decoration: none; }
.scouts { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; margin-top: 12px; }
.tasks { display: flex; flex-direction: column; gap: 14px; }
.task-card { padding-bottom: 14px; border-bottom: 1px solid rgba(127,127,127,.14); }
.task-card:last-child { border-bottom: none; padding-bottom: 0; }
.tl { max-height: 520px; overflow: auto; padding-right: 4px; }
</style>
