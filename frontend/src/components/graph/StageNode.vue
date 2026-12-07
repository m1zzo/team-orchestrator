<script setup lang="ts">
import { computed } from 'vue'
import { Handle, Position } from '@vue-flow/core'
import type { GNode, Dir } from '@/lib/schemeGraph'

const props = defineProps<{ data: { n: GNode; dir: Dir; selected: boolean } }>()
const n = computed(() => props.data.n)
const SIDE = { left: Position.Left, right: Position.Right, top: Position.Top, bottom: Position.Bottom }
const P = computed(() => ({ in: SIDE[n.value.hp.in], out: SIDE[n.value.hp.out], loop: SIDE[n.value.hp.loop], esc: SIDE[n.value.hp.esc] }))
const horiz = computed(() => n.value.hp.loop === 'top' || n.value.hp.loop === 'bottom')
const cls = computed(() => ({
  off: n.value.off, err: !!n.value.error, opt: n.value.optional, lead: n.value.kind === 'lead', term: n.value.kind === 'terminal',
  lock: n.value.lock, sel: props.data.selected, cur: n.value.live?.current, act: !!n.value.live?.active,
  fail: !!n.value.live?.failed, ok: !!n.value.live?.done && !n.value.live?.active,
}))
</script>

<template>
  <div class="sn" :class="cls" :title="n.error || ''">
    <template v-if="n.kind === 'lead'">
      <Handle id="esc-in" type="target" :position="P.in" />
    </template>
    <template v-else>
      <Handle id="in" type="target" :position="P.in" />
      <Handle id="out" type="source" :position="P.out" />
      <Handle id="loop-s" type="source" :position="P.loop" :style="horiz ? { left: '34%' } : { top: '34%' }" />
      <Handle id="loop-t" type="target" :position="P.loop" :style="horiz ? { left: '66%' } : { top: '66%' }" />
      <Handle id="esc" type="source" :position="P.esc" />
      <Handle id="up-s" type="source" :position="Position.Top" :style="{ left: '30%' }" />
      <Handle id="up-t" type="target" :position="Position.Top" :style="{ left: '70%' }" />
    </template>
    <div class="t"><span class="ti">{{ n.title }}</span>
      <span v-if="n.lock" class="lk">🔒</span><span v-if="n.optional" class="op">опц.</span><span v-if="n.off" class="op">выкл</span></div>
    <div class="s">{{ n.sub }}</div>
    <div v-if="n.badges.length" class="b"><span v-for="b in n.badges" :key="b.text" class="bd" :class="'bd-' + b.type">{{ b.text }}</span></div>
    <div v-if="n.error" class="e">⚠ {{ n.error }}</div>
    <div v-if="n.live && (n.live.active || n.live.waiting || n.live.done || n.live.failed)" class="lv">
      <span v-if="n.live.active" class="lv-a">● {{ n.live.active }} в работе</span>
      <span v-if="n.live.waiting" class="lv-w">{{ n.live.waiting }} ждут</span>
      <span v-if="n.live.done" class="lv-d">✓ {{ n.live.done }}</span>
      <span v-if="n.live.failed" class="lv-f">✕ {{ n.live.failed }}</span>
    </div>
  </div>
</template>

<style scoped>
.sn {
  width: 176px; min-height: 74px; box-sizing: border-box; padding: 7px 9px; border-radius: 10px; cursor: pointer;
  background: var(--g-card); border: 1.5px solid var(--g-border); color: var(--g-text); font-size: 11px; line-height: 1.3;
  display: flex; flex-direction: column; gap: 3px; transition: box-shadow .15s, border-color .15s, opacity .15s;
}
.sn:hover { border-color: var(--g-accent); }
.t { display: flex; align-items: center; gap: 5px; font-weight: 600; font-size: 12.5px; }
.ti { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.op { font-size: 9.5px; font-weight: 500; padding: 0 5px; border-radius: 6px; background: var(--g-chip); opacity: .85; }
.lk { font-size: 10px; }
.s { opacity: .66; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.b { display: flex; flex-wrap: wrap; gap: 3px; }
.bd { font-family: var(--g-mono); font-size: 9.5px; padding: 1px 5px; border-radius: 5px; background: var(--g-chip); max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.bd-info { color: var(--g-accent); }
.bd-warning { color: #d99a1e; }
.bd-error { color: #e5596b; }
.bd-success { color: #2fb68f; }
.e { color: #e5596b; font-size: 10px; font-weight: 500; }
.lv { display: flex; flex-wrap: wrap; gap: 6px; font-size: 10px; font-weight: 600; }
.lv-a { color: var(--g-accent); } .lv-w { opacity: .7; } .lv-d { color: #2fb68f; } .lv-f { color: #e5596b; }
.term { border-radius: 22px; background: var(--g-term); }
.opt { border-style: dashed; }
.off { opacity: .42; border-style: dashed; filter: grayscale(1); }
.err { border-color: #e5596b; box-shadow: 0 0 0 2px rgba(229, 89, 107, .18); }
.lock { border-color: rgba(47, 182, 143, .65); }
.lead { border-color: #a77bf3; background: var(--g-lead); }
.sel { border-color: var(--g-accent); box-shadow: 0 0 0 3px rgba(91, 124, 250, .28); }
.ok { border-color: rgba(47, 182, 143, .8); }
.fail { border-color: #e5596b; }
.act { border-color: var(--g-accent); }
.cur { box-shadow: 0 0 0 3px rgba(91, 124, 250, .35), 0 0 18px rgba(91, 124, 250, .35); animation: pulse 1.8s ease-in-out infinite; }
@keyframes pulse { 50% { box-shadow: 0 0 0 5px rgba(91, 124, 250, .18), 0 0 26px rgba(91, 124, 250, .45); } }
:deep(.vue-flow__handle) { width: 6px; height: 6px; min-width: 0; min-height: 0; background: var(--g-border); border: none; opacity: .0; }
</style>
