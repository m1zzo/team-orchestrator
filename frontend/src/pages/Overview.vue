<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { NRadioGroup, NRadioButton, NSwitch, NTabs, NTabPane, NTag, NBadge, NTooltip, NButton, NIcon } from 'naive-ui'
import { ChevronForward } from '@vicons/ionicons5'
import KpiCard from '@/components/KpiCard.vue'
import Chart from '@/components/Chart.vue'
import SectionCard from '@/components/SectionCard.vue'
import StateBlock from '@/components/StateBlock.vue'
import { get, qs, errText } from '@/lib/api'
import { fmtTok, fmtUsd, fmtPct, fmtDay, fmtInt, fmtMinutes, fmtTime, samaraDate, monthStart, shortId, shortPath } from '@/lib/format'
import { runStatus } from '@/lib/labels'
import type { Agg, Leaks, Summary } from '@/lib/types'
import { useApp } from '@/stores/app'
import { useOrch } from '@/stores/orch'

const app = useApp()
const orch = useOrch()
const router = useRouter()

type Period = 'today' | '7d' | 'month' | '30d'
const period = ref<Period>((localStorage.getItem('ov.period') as Period) || '7d')
const split = ref<'src' | 'model'>('src')
const metric = ref<'cost' | 'total'>('cost')
watch(period, v => localStorage.setItem('ov.period', v))

const ranges = computed<Record<Period, [string, string]>>(() => ({
  today: [samaraDate(0), samaraDate(0)],
  '7d': [samaraDate(-6), samaraDate(0)],
  month: [monthStart(), samaraDate(0)],
  '30d': [samaraDate(-29), samaraDate(0)],
}))
const periodLabel: Record<Period, string> = { today: 'сегодня', '7d': 'за 7 дней', month: 'с начала месяца', '30d': 'за 30 дней' }

const sums = ref<Partial<Record<Period, Summary>>>({})
const sumErr = ref<string | null>(null)
const days = ref<Agg[]>([])
const daysLoading = ref(false)
const daysErr = ref<string | null>(null)
const leaks = ref<Leaks | null>(null)
const leaksErr = ref<string | null>(null)

const cur = computed(() => sums.value[period.value]?.total)
const cost = (a?: Agg | null) => (a ? (app.composerFast ? a.cost_alt_fast : a.cost) : null)

async function loadSums() {
  sumErr.value = null
  try {
    const ps = (['today', '7d', 'month', '30d'] as Period[])
    const res = await Promise.all(ps.map(p => get<Summary>('/api/summary' + qs({ frm: ranges.value[p][0], to: ranges.value[p][1] }))))
    ps.forEach((p, i) => { sums.value[p] = res[i] })
  } catch (e) { sumErr.value = errText(e) }
}
async function loadDays() {
  daysLoading.value = true; daysErr.value = null
  try {
    const frm = period.value === 'month' ? monthStart() : samaraDate(-29)
    days.value = await get<Agg[]>('/api/by/day' + qs({ frm, split: split.value }))
  } catch (e) { daysErr.value = errText(e) } finally { daysLoading.value = false }
}
async function loadLeaks() {
  leaksErr.value = null
  try { leaks.value = await get<Leaks>('/api/leaks' + qs({ frm: samaraDate(-29) })) } catch (e) { leaksErr.value = errText(e) }
}
watch(split, loadDays)
watch(period, (v, o) => { if (v === 'month' || o === 'month') void loadDays() })
onMounted(() => { void loadSums(); void loadDays(); void loadLeaks() })

const trend = computed(() => {
  const keys = [...new Set(days.value.map(d => d.key))].sort()
  const val = (a: Agg) => metric.value === 'cost' ? (cost(a) ?? 0) : a.total
  const totals = new Map<string, number>()
  for (const d of days.value) totals.set(d.split || '?', (totals.get(d.split || '?') || 0) + val(d))
  let series = [...totals.entries()].sort((a, b) => b[1] - a[1]).map(x => x[0])
  const top = split.value === 'model' ? series.slice(0, 7) : series
  const other = split.value === 'model' && series.length > 7
  if (other) series = [...top, 'прочие']
  const grid = new Map<string, number[]>(series.map(s => [s, keys.map(() => 0)]))
  for (const d of days.value) {
    const s = top.includes(d.split || '?') ? (d.split || '?') : 'прочие'
    grid.get(s)![keys.indexOf(d.key)] += val(d)
  }
  return {
    grid: { left: 8, right: 12, top: 40, bottom: 8, containLabel: true },
    legend: { top: 0, left: 0, itemWidth: 12, itemHeight: 8 },
    tooltip: {
      trigger: 'axis', axisPointer: { type: 'shadow' },
      valueFormatter: (v: number) => metric.value === 'cost' ? fmtUsd(v) : fmtTok(v),
    },
    xAxis: { type: 'category', data: keys.map(fmtDay), axisTick: { show: false } },
    yAxis: { type: 'value', axisLabel: { formatter: (v: number) => metric.value === 'cost' ? '$' + v : fmtTok(v) } },
    series: series.map(s => ({ name: s, type: 'bar', stack: 'a', barMaxWidth: 26, emphasis: { focus: 'series' }, data: grid.get(s) })),
  }
})

const warn = computed(() => app.who?.ctx_warn ?? 150000)
const fat = computed(() => (leaks.value?.top_ctx_sessions || []).filter(s => s.avg_ctx > warn.value || s.over_warn > 0))
const stuck = computed(() => (leaks.value?.open_roles || []))
const stuckLive = computed(() => stuck.value.filter(r => !['CLOSED', 'DONE'].includes(r.run_status)))
const retries = computed(() => leaks.value?.retries || [])
const overruns = computed(() => {
  const out: { run: string; n: number; title: string; tokens: number; budget: number; scheme: string | null }[] = []
  for (const r of orch.status?.runs || []) for (const t of r.tasks) if (t.budget && t.tokens > t.budget) out.push({ run: r.run, n: t.n, title: t.title, tokens: t.tokens, budget: t.budget, scheme: t.scheme })
  return out
})
const failed = computed(() => leaks.value?.failed_roles || [])

const bySrc = computed(() => sums.value[period.value]?.by_source || [])
const srcLine = computed(() => bySrc.value.map(s => `${s.key} ${fmtTok(s.total)}`).join(' · '))
const cmp = (p: Period) => cost(sums.value[p]?.total)
const usdShort = (v: number | null | undefined) => fmtUsd(v, v != null && Math.abs(v) >= 100 ? 0 : 2)
</script>

<template>
  <div class="page">
    <div class="row-between">
      <n-radio-group v-model:value="period" size="small">
        <n-radio-button value="today">Сегодня</n-radio-button>
        <n-radio-button value="7d">7 дней</n-radio-button>
        <n-radio-button value="month">Месяц</n-radio-button>
        <n-radio-button value="30d">30 дней</n-radio-button>
      </n-radio-group>
      <n-tooltip :style="{ maxWidth: '320px' }">
        <template #trigger>
          <label class="row small" style="gap: 8px; cursor: pointer">
            <n-switch v-model:value="app.composerFast" size="small" /> composer как Fast
          </label>
        </template>
        Пересчитать composer-2.5 по тарифу composer-2.5-fast (CSV Cursor не различает режим). Влияет на все суммы $ в интерфейсе.
      </n-tooltip>
    </div>

    <StateBlock :error="sumErr" @retry="loadSums" :min-height="100">
      <div class="grid-kpi">
        <KpiCard label="Токены" :value="fmtTok(cur?.total)" :loading="!cur" :sub="srcLine" accent="#5b7cfa"
                 hint="Все токены: вход, запись и чтение кэша, выход. Claude Code — из логов сессий, Cursor — из CSV и точных usage.json ролей." />
        <KpiCard :label="app.composerFast ? 'Эквивалент $ (Fast)' : 'Эквивалент $'" :value="fmtUsd(cost(cur))" :loading="!cur" accent="#36c5a0"
                 :sub="cur ? (app.composerFast ? `обычный тариф: ${fmtUsd(cur.cost)}` : `если composer = Fast: ${fmtUsd(cur.cost_alt_fast)}`) : ''"
                 hint="Деньги по API-прайсу (prices.json), а не фактический счёт: подписка и пул Cursor не учитываются." />
        <KpiCard label="Доля чтения кэша" :value="fmtPct(cur?.cache_read_share)" :loading="!cur" accent="#a77bf3" class="span2-m"
                 :sub="cur ? `${fmtTok(cur.cache_r)} из кэша` : ''" hint="Чем выше, тем дешевле контекст: чтение кэша в 10 раз дешевле входа." />
        <KpiCard label="Сравнение периодов" value="" :loading="!sums.month" accent="#f5a524" class="span2-m">
          <div class="cmp num">
            <div><span class="muted">сегодня</span><b>{{ usdShort(cmp('today')) }}</b></div>
            <div><span class="muted">7 дней</span><b>{{ usdShort(cmp('7d')) }}</b></div>
            <div><span class="muted">месяц</span><b>{{ usdShort(cmp('month')) }}</b></div>
          </div>
        </KpiCard>
      </div>
      <div v-if="cur?.unpriced_tokens" class="small muted" style="margin-top: 8px">
        Без цены {{ fmtTok(cur.unpriced_tokens) }} токенов ({{ cur.unpriced_models.slice(0, 5).join(', ') }}{{ cur.unpriced_models.length > 5 ? '…' : '' }}) — в $ не вошли.
        <router-link to="/settings">Цены →</router-link>
      </div>
    </StateBlock>

    <SectionCard :title="period === 'month' ? 'По дням — текущий месяц' : 'По дням — 30 дней'" :sub="metric === 'cost' ? 'эквивалент $' : 'токены'">
      <template #extra>
        <div class="row">
          <n-radio-group v-model:value="metric" size="small">
            <n-radio-button value="cost">$</n-radio-button>
            <n-radio-button value="total">токены</n-radio-button>
          </n-radio-group>
          <n-radio-group v-model:value="split" size="small">
            <n-radio-button value="src">источник</n-radio-button>
            <n-radio-button value="model">модель</n-radio-button>
          </n-radio-group>
        </div>
      </template>
      <StateBlock :loading="daysLoading" :error="daysErr" :empty="!daysLoading && !days.length" @retry="loadDays" :min-height="300">
        <Chart :option="trend" :height="app.isMobile ? 280 : 340" />
      </StateBlock>
    </SectionCard>

    <SectionCard title="Утечки и аномалии" sub="за 30 дней; клик — подробности">
      <StateBlock :loading="!leaks && !leaksErr" :error="leaksErr" @retry="loadLeaks" :min-height="160">
        <n-tabs type="line" animated size="small">
          <n-tab-pane name="fat">
            <template #tab>Жирные сессии lead <n-badge :value="fat.length" :max="99" type="warning" class="tb" /></template>
            <div class="list">
              <div v-if="!fat.length" class="muted small pad">Нет сессий lead со средним контекстом выше {{ fmtTok(warn) }}.</div>
              <div v-for="s in fat" :key="s.session" class="li" @click="router.push({ path: '/usage', query: { tab: 'sessions', session: s.session } })">
                <div class="li-main">
                  <div class="ellipsis"><span class="mono">{{ shortId(s.session) }}</span> · {{ shortPath(s.cwd, 2) }}</div>
                  <div class="small muted">{{ fmtTime(s.first) }} → {{ fmtTime(s.last) }} · {{ fmtInt(s.turns) }} ходов · выше порога {{ fmtInt(s.over_warn) }}</div>
                </div>
                <div class="li-side num">
                  <div><b>{{ fmtTok(s.avg_ctx) }}</b> <span class="small muted">ср. ctx</span></div>
                  <div class="small muted">макс {{ fmtTok(s.max_ctx) }} · {{ fmtUsd(s.cost + s.side_cost) }}</div>
                </div>
                <n-icon :component="ChevronForward" class="chev" />
              </div>
            </div>
          </n-tab-pane>
          <n-tab-pane name="stuck">
            <template #tab>Зависшие роли <n-badge :value="stuckLive.length" :max="99" type="error" class="tb" /></template>
            <div class="list">
              <div v-if="!stuck.length" class="muted small pad">Нет ролей без .done дольше 30 минут.</div>
              <div v-for="r in stuck" :key="r.slug + r.tag" class="li" @click="router.push({ path: '/usage', query: { tab: 'runs', run: r.slug } })">
                <div class="li-main">
                  <div class="ellipsis">{{ r.slug }} · <span class="mono">{{ r.tag }}</span></div>
                  <div class="small muted">старт {{ fmtTime(r.started) }} · {{ r.model || 'модель ?' }} · <n-tag size="tiny" :type="runStatus(r.run_status)[1]" :bordered="false">{{ runStatus(r.run_status)[0] }}</n-tag></div>
                </div>
                <div class="li-side num">
                  <div><b>{{ fmtMinutes(r.age_min) }}</b></div>
                  <div class="small muted">тишина {{ fmtMinutes(r.silent_min) }}</div>
                </div>
                <n-icon :component="ChevronForward" class="chev" />
              </div>
            </div>
          </n-tab-pane>
          <n-tab-pane name="retries">
            <template #tab>Повторы <n-badge :value="retries.length" :max="99" type="info" class="tb" /></template>
            <div class="list">
              <div v-if="!retries.length" class="muted small pad">Нет задач с ≥3 запусками кодера или ≥2 ревью.</div>
              <div v-for="r in retries" :key="r.slug + r.num" class="li" @click="router.push({ path: '/usage', query: { tab: 'runs', run: r.slug } })">
                <div class="li-main">
                  <div class="ellipsis">{{ r.slug }} · #{{ r.num }} {{ r.title }}</div>
                  <div class="small muted">gate {{ r.gate || '—' }} · ревью {{ r.review || '—' }} · {{ r.status }}</div>
                </div>
                <div class="li-side num"><div><b>{{ r.coder_runs }}×</b> <span class="small muted">кодер</span></div><div class="small muted">{{ r.review_runs }}× ревью</div></div>
                <n-icon :component="ChevronForward" class="chev" />
              </div>
            </div>
          </n-tab-pane>
          <n-tab-pane name="budget">
            <template #tab>Перерасход бюджета <n-badge :value="overruns.length" :max="99" type="error" class="tb" /></template>
            <div class="list">
              <div v-if="!overruns.length" class="muted small pad">Ни одна задача orchd не превысила бюджет токенов своей схемы.</div>
              <div v-for="r in overruns" :key="r.run + r.n" class="li" @click="router.push(`/orchestrator/run/${r.run}`)">
                <div class="li-main"><div class="ellipsis">{{ r.run }} · #{{ r.n }} {{ r.title }}</div><div class="small muted">схема {{ r.scheme }}</div></div>
                <div class="li-side num"><div><b>{{ fmtTok(r.tokens) }}</b></div><div class="small muted">бюджет {{ fmtTok(r.budget) }}</div></div>
                <n-icon :component="ChevronForward" class="chev" />
              </div>
            </div>
          </n-tab-pane>
          <n-tab-pane name="failed">
            <template #tab>Сбои ролей <n-badge :value="failed.length" :max="99" type="default" class="tb" /></template>
            <div class="list">
              <div v-if="!failed.length" class="muted small pad">Сбоев нет.</div>
              <div v-for="r in failed" :key="r.slug + r.tag + r.finished" class="li" @click="router.push({ path: '/usage', query: { tab: 'runs', run: r.slug } })">
                <div class="li-main"><div class="ellipsis">{{ r.slug }} · <span class="mono">{{ r.tag }}</span></div><div class="small muted">{{ fmtTime(r.finished) }} · {{ r.model || '—' }}</div></div>
                <div class="li-side"><n-tag size="small" type="error" :bordered="false">{{ r.exit_code || 'retry' }}</n-tag></div>
                <n-icon :component="ChevronForward" class="chev" />
              </div>
            </div>
          </n-tab-pane>
        </n-tabs>
      </StateBlock>
    </SectionCard>
    <div class="row small muted" style="justify-content: flex-end">
      Период KPI: {{ periodLabel[period] }} ({{ ranges[period][0] }} — {{ ranges[period][1] }}), даты по Самаре
      <n-button text size="tiny" @click="() => { loadSums(); loadDays(); loadLeaks() }">обновить</n-button>
    </div>
  </div>
</template>

<style scoped>
.cmp { display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; margin-top: 2px; }
.cmp div { display: flex; flex-direction: column; font-size: 12px; }
.cmp b { font-size: 15.5px; font-weight: 650; white-space: nowrap; }
.tb { margin-left: 4px; }
.list { display: flex; flex-direction: column; }
.pad { padding: 16px 4px; }
.li { display: flex; align-items: center; gap: 12px; padding: 10px 6px; border-bottom: 1px solid rgba(127,127,127,.14); cursor: pointer; border-radius: 6px; }
.li:hover { background: rgba(127,127,127,.07); }
.li:last-child { border-bottom: none; }
.li-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 3px; }
.li-side { text-align: right; flex-shrink: 0; }
.chev { opacity: .4; flex-shrink: 0; }
@media (max-width: 767px) { .cmp b { font-size: 15px; } .li { gap: 8px; padding: 10px 2px; } .chev { display: none; } }
</style>
