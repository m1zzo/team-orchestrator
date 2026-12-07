<script setup lang="ts">
import { computed, h } from 'vue'
import { NSelect, NTag, NTooltip } from 'naive-ui'
import { useEngines, TIER_LABEL } from '@/lib/engines'
import type { SelectOption } from 'naive-ui'

// Two dependent selects: CLI (discovered engines) + model of that CLI. model null = default of the CLI for this role.
const cli = defineModel<string | undefined>('cli')
const model = defineModel<string | null>('model', { required: true })
const props = defineProps<{ role: string; disabled?: boolean }>()
const { view, engine, defaultFor, tierOf, tier, resolve } = useEngines()
const DEF = '__default__'
const WRITE = new Set(['coder', 'qa'])

const cur = computed(() => cli.value || 'cursor')
const cliOpts = computed<SelectOption[]>(() => {
  const list = (view.value?.engines || []).filter(e => e.adapter)
  const opts = list.map(e => ({
    label: e.label + (e.found ? '' : ' — не найден'), value: e.id,
    disabled: (!e.found && e.id !== cur.value) || (WRITE.has(props.role) && !e.can_write),
  }))
  if (!list.find(e => e.id === cur.value)) opts.unshift({ label: cur.value + ' (неизвестный)', value: cur.value, disabled: false })
  return opts
})
const res = computed(() => resolve(cur.value, model.value, props.role))
const eng = computed(() => engine(res.value.cli))
const dflt = computed(() => defaultFor(cur.value, props.role))
const roleTier = computed(() => tierOf(props.role))
const modelOpts = computed<SelectOption[]>(() => {
  const ms = engine(cur.value)?.models || []
  const rt = tier(roleTier.value)
  const opts: SelectOption[] = [{ label: rt && rt.cli === cur.value ? `по умолчанию: ${TIER_LABEL[roleTier.value]} (${rt.model})` : `по умолчанию${dflt.value ? ` (${dflt.value})` : ''}`, value: DEF }]
  for (const t of ['smart', 'fast']) { const x = tier(t); if (x) opts.push({ label: `@${t} — ${TIER_LABEL[t]}: ${x.model}${x.cli !== cur.value ? ` (${x.cli})` : ''}`, value: '@' + t }) }
  for (const m of ms) opts.push({ label: m.id, value: m.id, sub: m.label, price: m.price, local: m.local } as SelectOption)
  if (model.value && !model.value.startsWith('@') && !ms.find(m => m.id === model.value)) opts.push({ label: model.value, value: model.value, sub: 'нет в списке', missing: true } as SelectOption)
  return opts
})
const v = computed({ get: () => model.value ?? DEF, set: (x: string | null) => {
  model.value = !x || x === DEF ? null : x
  const t = x && x.startsWith('@') ? tier(x.slice(1)) : null
  if (t && t.cli !== cur.value) cli.value = t.cli  // the tier decides the CLI
} })
const vCli = computed({ get: () => cur.value, set: (x: string) => { if (x !== cur.value) { cli.value = x; model.value = null } } })

const fmtP = (n: number | null | undefined) => (n == null ? '—' : n < 1 ? n.toFixed(2).replace('.', ',') : String(n).replace('.', ','))
function renderLabel(o: SelectOption) {
  const x = o as SelectOption & { sub?: string; price?: { input: number | null; output: number | null } | null; local?: boolean; missing?: boolean }
  if (o.value === DEF || String(o.value).startsWith('@')) return h('span', { style: String(o.value).startsWith('@') ? 'font-weight:600' : 'opacity:.85' }, String(o.label))
  const right = x.local ? 'локально' : x.price ? `$${fmtP(x.price.input)} / $${fmtP(x.price.output)}` : 'нет цены'
  return h('div', { class: 'eo' }, [
    h('div', { class: 'eo-main' }, [h('span', { class: 'mono' }, String(o.label)), x.sub ? h('span', { class: 'eo-sub' }, x.sub) : null]),
    h('span', { class: ['eo-price', !x.local && !x.price ? 'np' : ''] }, x.missing ? 'нет сейчас' : right),
  ])
}

const badge = computed<{ text: string; type: 'error' | 'warning'; tip: string } | null>(() => {
  if (!view.value) return null
  const e = eng.value
  if (model.value?.startsWith('@') && !tier(model.value.slice(1))) return { text: 'нет уровня', type: 'error', tip: `уровня ${model.value} нет` }
  if (!e) return { text: 'нет адаптера', type: 'error', tip: `CLI «${res.value.cli}» не поддерживается` }
  if (!e.found) return { text: 'CLI не найден', type: 'error', tip: `${e.label} сейчас не найден на компьютере — этап не запустится` }
  if (WRITE.has(props.role) && !e.can_write) return { text: 'без записи', type: 'error', tip: `${e.label} не умеет править файлы` }
  const m = res.value.model
  if (!m) return { text: 'нет модели', type: 'warning', tip: 'Нет модели по умолчанию — выбери модель' }
  if (e.models.length && !e.models.find(x => x.id === m) && !(res.value.cli === 'claude' && m.startsWith('claude-')))
    return { text: 'модель недоступна', type: 'warning', tip: `«${m}» нет в текущем списке ${e.label}` }
  return null
})
const priceNote = computed(() => {
  const m = res.value.model
  const x = eng.value?.models.find(y => y.id === m)
  if (!x) return null
  return x.local ? 'локально' : x.price ? null : 'нет цены'
})
</script>

<template>
  <div class="es">
    <n-select v-model:value="vCli" :options="cliOpts" size="small" class="es-cli" :disabled="disabled" :consistent-menu-width="false" :render-tag="({ option }) => String(option.value)" />
    <n-select v-model:value="v" :options="modelOpts" size="small" filterable tag class="es-model" :disabled="disabled"
      :render-label="renderLabel" :consistent-menu-width="false" :menu-props="{ class: 'es-menu' }" placeholder="модель" />
    <n-tooltip v-if="badge"><template #trigger><n-tag size="small" :type="badge.type" :bordered="false">{{ badge.text }}</n-tag></template>{{ badge.tip }}</n-tooltip>
    <n-tag v-else-if="priceNote" size="small" :bordered="false">{{ priceNote }}</n-tag>
  </div>
</template>

<style scoped>
.es { display: inline-flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.es-cli { width: 170px; }
.es-model { width: 250px; }
@media (max-width: 767px) { .es { display: flex; width: 100%; } .es-cli { width: 100%; } .es-model { width: 100%; } }
</style>
<style>
.es-menu { min-width: 320px; }
.eo { display: flex; align-items: center; justify-content: space-between; gap: 14px; width: 100%; }
.eo-main { display: flex; flex-direction: column; min-width: 0; line-height: 1.25; padding: 2px 0; }
.eo-sub { font-size: 11px; opacity: .55; }
.eo-price { font-size: 11px; opacity: .7; white-space: nowrap; font-variant-numeric: tabular-nums; }
.eo-price.np { color: #f5a524; opacity: .85; }
</style>
