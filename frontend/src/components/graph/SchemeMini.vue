<script setup lang="ts">
import { computed } from 'vue'
import type { Graph, GNode } from '@/lib/schemeGraph'

/** Static, lightweight preview (plain SVG, no Vue Flow instance) for the schemes library. */
const props = defineProps<{ graph: Graph }>()
const byId = computed(() => new Map(props.graph.nodes.map(n => [n.id, n])))
const COL: Record<string, string> = { main: '#8590a6', optional: '#8590a6', bestof: '#f5a524', retry: '#ff8a5c', esc: '#a77bf3' }
type Side = GNode['hp']['in']
const anchor = (n: GNode, side: Side, f = 0.5) => side === 'left' ? [n.x, n.y + n.h * f] : side === 'right' ? [n.x + n.w, n.y + n.h * f]
  : side === 'top' ? [n.x + n.w * f, n.y] : [n.x + n.w * f, n.y + n.h]
const norm = (side: Side, k: number) => side === 'left' ? [-k, 0] : side === 'right' ? [k, 0] : side === 'top' ? [0, -k] : [0, k]
const paths = computed(() => props.graph.edges.map(e => {
  const a = byId.value.get(e.source)!, b = byId.value.get(e.target)!
  const [ss, ts, fs, ft] = e.kind === 'retry' ? [a.hp.loop, b.hp.loop, 0.34, 0.66] : e.kind === 'esc' ? [a.hp.esc, b.hp.in, 0.5, 0.5]
    : [e.sh === 'up-s' ? 'top' : a.hp.out, e.th === 'up-t' ? 'top' : b.hp.in, e.sh === 'up-s' ? 0.3 : 0.5, e.th === 'up-t' ? 0.7 : 0.5] as [Side, Side, number, number]
  const [x1, y1] = anchor(a, ss, fs), [x2, y2] = anchor(b, ts, ft)
  const k = e.kind === 'retry' ? 60 : Math.max(30, Math.hypot(x2 - x1, y2 - y1) / 3)
  const [n1x, n1y] = norm(ss, k), [n2x, n2y] = norm(ts, k)
  const d = `M${x1},${y1} C${x1 + n1x},${y1 + n1y} ${x2 + n2x},${y2 + n2y} ${x2},${y2}`
  return { id: e.id, d, col: COL[e.kind], dash: e.kind === 'main' ? '' : e.kind === 'esc' ? '3 6' : '9 6', w: e.kind === 'main' ? 3 : 2.4, op: e.kind === 'esc' ? 0.45 : 0.9 }
}))
const vb = computed(() => `0 -30 ${props.graph.width} ${props.graph.height + 30}`)
const fill = (n: GNode) => (n.kind === 'lead' ? 'rgba(167,123,243,.16)' : n.kind === 'terminal' ? 'rgba(127,127,127,.12)' : 'rgba(91,124,250,.12)')
const stroke = (n: GNode) => (n.error ? '#e5596b' : n.kind === 'lead' ? '#a77bf3' : n.lock ? '#2fb68f' : n.off ? 'rgba(127,127,127,.4)' : 'rgba(91,124,250,.75)')
</script>

<template>
  <svg class="mini" :viewBox="vb" preserveAspectRatio="xMidYMid meet" role="img" aria-label="схема конвейера">
    <path v-for="p in paths" :key="p.id" :d="p.d" fill="none" :stroke="p.col" :stroke-width="p.w" :stroke-dasharray="p.dash" :opacity="p.op" />
    <g v-for="n in graph.nodes" :key="n.id" :opacity="n.off ? 0.38 : 1">
      <rect :x="n.x" :y="n.y" :width="n.w" :height="n.h" :rx="n.kind === 'terminal' ? 30 : 12" :fill="fill(n)" :stroke="stroke(n)"
        :stroke-width="n.error ? 5 : 2.5" :stroke-dasharray="n.off || n.optional ? '10 6' : ''" />
      <text :x="n.x + n.w / 2" :y="n.y + n.h / 2 + 2" text-anchor="middle" dominant-baseline="middle" class="tx">{{ n.title }}</text>
    </g>
  </svg>
</template>

<style scoped>
.mini { width: 100%; height: 100%; display: block; }
.tx { font-size: 22px; font-weight: 600; fill: currentColor; opacity: .85; font-family: inherit; }
</style>
