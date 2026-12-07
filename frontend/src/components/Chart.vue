<script setup lang="ts">
import { computed } from 'vue'
import { use } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { BarChart, LineChart, PieChart } from 'echarts/charts'
import { GridComponent, TooltipComponent, LegendComponent, MarkLineComponent, DataZoomComponent, MarkAreaComponent } from 'echarts/components'
import VChart from 'vue-echarts'
import type { EChartsCoreOption } from 'echarts/core'
import { useApp } from '@/stores/app'
import { PALETTE } from '@/lib/theme'

use([CanvasRenderer, BarChart, LineChart, PieChart, GridComponent, TooltipComponent, LegendComponent, MarkLineComponent, DataZoomComponent, MarkAreaComponent])

const props = defineProps<{ option: EChartsCoreOption; height?: number | string }>()
defineEmits<{ click: [p: unknown] }>()
const app = useApp()

const merged = computed<EChartsCoreOption>(() => {
  const text = app.dark ? '#c9cdd6' : '#3b4252'
  const axis = app.dark ? '#2a2f3a' : '#e3e6ee'
  return {
    color: PALETTE,
    backgroundColor: 'transparent',
    textStyle: { fontFamily: 'Inter, Segoe UI, Roboto, sans-serif', color: text },
    tooltip: { backgroundColor: app.dark ? '#1d2029' : '#fff', borderColor: axis, textStyle: { color: text, fontSize: 12 }, confine: true },
    legend: { textStyle: { color: text }, type: 'scroll', pageTextStyle: { color: text } },
    ...props.option,
    xAxis: decorateAxis((props.option as Record<string, unknown>).xAxis, text, axis),
    yAxis: decorateAxis((props.option as Record<string, unknown>).yAxis, text, axis),
  }
})

function decorateAxis(a: unknown, text: string, line: string): unknown {
  if (!a) return a
  const one = (x: Record<string, unknown>) => ({
    axisLabel: { color: text, ...(x.axisLabel as object) },
    axisLine: { lineStyle: { color: line } },
    splitLine: { lineStyle: { color: line, type: 'dashed' } },
    ...x,
  })
  return Array.isArray(a) ? a.map(one) : one(a as Record<string, unknown>)
}
</script>

<template>
  <v-chart :option="merged" autoresize :style="{ height: typeof height === 'number' ? height + 'px' : (height || '320px'), width: '100%' }"
           @click="(p: unknown) => $emit('click', p)" />
</template>
