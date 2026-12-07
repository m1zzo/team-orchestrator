<script setup lang="ts">
import { computed, watch, nextTick } from 'vue'
import { VueFlow, MarkerType, useVueFlow, type Edge, type Node } from '@vue-flow/core'
import { Background } from '@vue-flow/background'
import { Controls } from '@vue-flow/controls'
import '@vue-flow/core/dist/style.css'
import '@vue-flow/core/dist/theme-default.css'
import '@vue-flow/controls/dist/style.css'
import StageNode from './StageNode.vue'
import type { Graph, StageKey } from '@/lib/schemeGraph'
import { useApp } from '@/stores/app'

const props = withDefaults(defineProps<{ graph: Graph; selected?: StageKey | null; height?: string; id?: string; controls?: boolean }>(),
  { selected: null, height: '320px', id: 'scheme-graph', controls: true })
const emit = defineEmits<{ select: [k: StageKey] }>()
const app = useApp()
const { fitView, onNodeClick } = useVueFlow(props.id)
onNodeClick(({ node }) => emit('select', node.id as StageKey))

const COLORS = { main: '#7a8599', optional: '#7a8599', bestof: '#f5a524', retry: '#ff8a5c', esc: '#a77bf3' }
const nodes = computed<Node[]>(() => props.graph.nodes.map(n => ({
  id: n.id, type: 'stage', position: { x: n.x, y: n.y }, draggable: false, selectable: false, connectable: false,
  data: { n, dir: props.graph.dir, selected: props.selected === n.id },
})))
const edges = computed<Edge[]>(() => props.graph.edges.map(e => {
  const c = COLORS[e.kind]
  const base: Edge = {
    id: e.id, source: e.source, target: e.target, label: e.label, type: 'smoothstep', selectable: false,
    markerEnd: { type: MarkerType.ArrowClosed, color: c, width: 16, height: 16 },
    style: { stroke: c, strokeWidth: e.kind === 'main' ? 1.8 : 1.4, strokeDasharray: e.kind === 'main' ? undefined : e.kind === 'esc' ? '2 4' : '6 4', opacity: e.kind === 'esc' ? 0.75 : 1 },
    labelStyle: { fill: c, fontSize: '10.5px', fontWeight: 600 },
    labelBgStyle: { fill: app.dark ? '#161920' : '#ffffff', fillOpacity: 0.92 }, labelBgPadding: [4, 2], labelBgBorderRadius: 4,
  }
  if (e.kind === 'retry') return { ...base, sourceHandle: 'loop-s', targetHandle: 'loop-t', animated: true, pathOptions: { offset: 26, borderRadius: 14 } } as Edge
  if (e.kind === 'esc') return { ...base, sourceHandle: 'esc', targetHandle: 'esc-in', pathOptions: { offset: 14, borderRadius: 12 } } as Edge
  return { ...base, sourceHandle: e.sh || 'out', targetHandle: e.th || 'in' } as Edge
}))
const fit = () => nextTick(() => fitView({ padding: 0.08, duration: 0 }))
watch(() => [props.graph.nodes.length, props.graph.dir, props.graph.edges.length], fit)
</script>

<template>
  <div class="sg" :class="{ dark: app.dark }" :style="{ height }">
    <VueFlow :id="id" :nodes="nodes" :edges="edges" :fit-view-on-init="true" :min-zoom="0.25" :max-zoom="1.6"
      :nodes-draggable="false" :nodes-connectable="false" :elements-selectable="false" :zoom-on-double-click="false"
      :prevent-scrolling="true" :zoom-on-scroll="false" :pan-on-scroll="false" @nodes-initialized="fit">
      <template #node-stage="p"><StageNode :data="p.data" /></template>
      <Background :gap="18" :size="1" :pattern-color="app.dark ? '#262a33' : '#dfe2ea'" />
      <Controls v-if="controls" :show-interactive="false" position="bottom-right" />
    </VueFlow>
  </div>
</template>

<style scoped>
.sg {
  --g-card: #ffffff; --g-term: #f2f4fa; --g-lead: #f6f1ff; --g-border: #d9dce6; --g-text: #1f2329; --g-chip: rgba(127, 127, 127, .12);
  --g-accent: #5b7cfa; --g-mono: "JetBrains Mono", "Cascadia Code", Consolas, monospace;
  width: 100%; border-radius: 10px; overflow: hidden; border: 1px solid rgba(127, 127, 127, .18); background: #fafbfd;
}
.sg.dark { --g-card: #1a1d25; --g-term: #20242e; --g-lead: #231d33; --g-border: #333845; --g-text: #e6e8ee; background: #12141a; }
.sg :deep(.vue-flow__controls) { box-shadow: none; border: 1px solid rgba(127, 127, 127, .25); border-radius: 8px; overflow: hidden; }
.sg.dark :deep(.vue-flow__controls-button) { background: #1d2029; border-color: #2a2e38; fill: #c9ccd4; }
.sg :deep(.vue-flow__edge-textbg) { stroke: none; }
.sg :deep(.vue-flow__node) { cursor: pointer; }
</style>
