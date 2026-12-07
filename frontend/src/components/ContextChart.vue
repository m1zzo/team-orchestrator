<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import Chart from './Chart.vue'
import StateBlock from './StateBlock.vue'
import { get, qs, errText } from '@/lib/api'
import { fmtTok, fmtTime } from '@/lib/format'
import type { Turn } from '@/lib/types'

const props = defineProps<{ session: string; height?: number }>()
const data = ref<{ turns: number; warn: number; points: Turn[] } | null>(null)
const err = ref<string | null>(null)
const loading = ref(false)

async function load() {
  loading.value = true; err.value = null
  try { data.value = await get('/api/session/' + encodeURIComponent(props.session) + '/turns' + qs({ max_points: 1500 })) }
  catch (e) { err.value = errText(e) } finally { loading.value = false }
}
watch(() => props.session, load, { immediate: true })

const option = computed(() => {
  const pts = data.value?.points || []
  const warn = data.value?.warn || 150000
  return {
    grid: { left: 8, right: 16, top: 30, bottom: 40, containLabel: true },
    legend: { top: 0, left: 0, itemWidth: 12, itemHeight: 8 },
    tooltip: {
      trigger: 'axis',
      formatter: (ps: { dataIndex: number }[]) => {
        const p = pts[ps[0]?.dataIndex ?? 0]
        if (!p) return ''
        return `${fmtTime(p.ts)} (Самара)<br/>контекст <b>${fmtTok(p.ctx)}</b><br/>кэш-чтение ${fmtTok(p.cache_r)} · запись ${fmtTok(p.cache_w)}<br/>выход ${fmtTok(p.out)} · ${p.model}${p.run ? '<br/>прогон ' + p.run : ''}`
      },
    },
    dataZoom: [{ type: 'inside' }, { type: 'slider', height: 18, bottom: 6 }],
    xAxis: { type: 'category', data: pts.map((_, i) => i + 1), name: 'ход', nameGap: 4, axisTick: { show: false } },
    yAxis: { type: 'value', axisLabel: { formatter: (v: number) => fmtTok(v) } },
    series: [
      {
        name: 'контекст', type: 'line', showSymbol: false, data: pts.map(p => p.ctx), areaStyle: { opacity: .18 }, lineStyle: { width: 1.6 },
        markLine: { symbol: 'none', silent: true, lineStyle: { color: '#e5596b', type: 'dashed' }, label: { formatter: `порог ${fmtTok(warn)}`, color: '#e5596b' }, data: [{ yAxis: warn }] },
      },
      { name: 'выход', type: 'bar', data: pts.map(p => p.out), barMaxWidth: 4, itemStyle: { opacity: .6 } },
    ],
  }
})
</script>

<template>
  <StateBlock :loading="loading" :error="err" :empty="!loading && !data?.points.length" empty-text="Нет ходов lead в этой сессии" @retry="load" :min-height="height || 300">
    <Chart :option="option" :height="height || 300" />
  </StateBlock>
</template>
