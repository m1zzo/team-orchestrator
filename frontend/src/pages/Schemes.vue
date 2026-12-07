<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { NButton, NTag, NIcon, NTooltip, NInput, NModal, NCard, useDialog, useMessage } from 'naive-ui'
import { DuplicateOutline, TrashOutline, LockClosedOutline, AddOutline, CreateOutline } from '@vicons/ionicons5'
import SectionCard from '@/components/SectionCard.vue'
import StateBlock from '@/components/StateBlock.vue'
import { get, post, errText } from '@/lib/api'
import { fmtUsd, fmtPct, fmtTok, fmtInt } from '@/lib/format'
import type { Scheme, SchemeListItem, SchemeStats } from '@/lib/types'
import { useApp } from '@/stores/app'
import SchemeMini from '@/components/graph/SchemeMini.vue'
import { buildGraph, type Graph } from '@/lib/schemeGraph'
import { useEngines } from '@/lib/engines'

const app = useApp()
const router = useRouter()
const dialog = useDialog()
const msg = useMessage()
const list = ref<SchemeListItem[]>([])
const { engine, defaultFor, resolve, view: engView } = useEngines()
const graphs = computed(() => {
  void engView.value
  const m: Record<string, Graph> = {}
  for (const s of list.value) if (s.scheme) { try { m[s.name] = buildGraph(s.scheme as Scheme, { engine, defaultFor, resolve }, 'LR') } catch { /* malformed scheme: no preview */ } }
  return m
})
const def = ref('standard')
const other = ref<Record<string, SchemeStats>>({})
const loading = ref(false)
const err = ref<string | null>(null)

async function load() {
  loading.value = true
  try {
    const r = await get<{ schemes: SchemeListItem[]; default: string; stats_other: Record<string, SchemeStats> }>('/orch/schemes')
    list.value = r.schemes; def.value = r.default; other.value = r.stats_other; err.value = null
  } catch (e) { err.value = errText(e) } finally { loading.value = false }
}
onMounted(load)

const dupOpen = ref(false)
const dupFrom = ref('standard')
const dupName = ref('')
function askDup(from: string) { dupFrom.value = from; dupName.value = from === 'standard' ? 'my-scheme' : `${from}-copy`; dupOpen.value = true }
async function doDup() {
  const name = dupName.value.trim()
  if (!/^[A-Za-z0-9_-]{2,40}$/.test(name)) { msg.warning('Имя: латиница, цифры, - и _, 2–40 символов'); return }
  if (list.value.some(s => s.name === name)) { msg.warning('Такая схема уже есть'); return }
  try {
    const src = await get<Scheme>('/orch/schemes/' + dupFrom.value)
    const body: Record<string, unknown> = { ...src, name, description: `Копия ${dupFrom.value}. ${src.description || ''}`.trim() }
    for (const k of ['version', 'builtin', 'summary', 'stats', 'errors', 'warnings']) delete body[k]
    const r = await post<{ ok: boolean; errors?: string[] }>('/orch/schemes/save', body)
    if (!r.ok) throw new Error((r.errors || []).join('; '))
    dupOpen.value = false
    msg.success('Схема создана')
    router.push('/schemes/' + name)
  } catch (e) { msg.error(errText(e)) }
}
function del(s: SchemeListItem) {
  dialog.error({
    title: `Удалить схему «${s.name}»?`, content: 'Файл уйдёт в schemes/.history (можно восстановить вручную). Прогоны, где она выбрана, перейдут на схему по умолчанию.',
    positiveText: 'Удалить', negativeText: 'Отмена',
    onPositiveClick: async () => {
      try { const r = await post<{ ok: boolean; errors?: string[] }>('/orch/schemes/delete', { name: s.name }); if (!r.ok) throw new Error((r.errors || []).join('; ')); msg.success('Удалена'); void load() }
      catch (e) { msg.error(errText(e)) }
    },
  })
}
const chips = (summary: string) => (summary || '').split(', ').filter(Boolean)
</script>

<template>
  <div class="page">
    <div class="row-between">
      <div class="small muted" style="max-width: 760px">Схема задаёт конвейер задачи: разведка, QA, кодер, gate, ревьюеры, приёмка Cursor, best-of и бюджет. Выбирает lead (MCP <span class="mono">list_schemes / set_scheme</span> или поле <span class="mono">Scheme:</span> в PLAN); orchd только рекомендует. Вторая приёмка lead есть всегда.</div>
      <n-button type="primary" :disabled="app.readonly" @click="askDup('standard')"><template #icon><n-icon :component="AddOutline" /></template>Новая схема</n-button>
    </div>
    <StateBlock :loading="loading && !list.length" :error="err" :empty="!loading && !list.length" @retry="load">
      <div class="grid-3">
        <div v-for="s in list" :key="s.name" class="scard" @click="router.push('/schemes/' + s.name)">
          <div class="row-between">
            <div class="row" style="gap: 6px">
              <span class="sname">{{ s.name }}</span>
              <n-tag v-if="s.name === def" size="tiny" type="primary" :bordered="false">по умолчанию</n-tag>
              <n-tag v-if="s.builtin" size="tiny" :bordered="false">пресет</n-tag>
              <n-tag size="tiny" :bordered="false" class="muted">v{{ s.version }}</n-tag>
              <n-tag v-if="s.errors?.length" size="tiny" type="error" :bordered="false">ошибки</n-tag>
              <n-tooltip v-if="s.warnings?.length"><template #trigger><n-tag size="tiny" type="warning" :bordered="false">движки: {{ s.warnings.length }}</n-tag></template><div v-for="w in s.warnings" :key="w">• {{ w }}</div></n-tooltip>
            </div>
          </div>
          <div class="desc">{{ s.description }}</div>
          <div v-if="graphs[s.name]" class="gmini" :title="'граф конвейера ' + s.name"><SchemeMini :graph="graphs[s.name]" /></div>
          <div class="chips"><n-tag v-for="c in chips(s.summary)" :key="c" size="tiny" round :bordered="false" :type="c.includes('lead') ? 'success' : 'default'">
            <template v-if="c.includes('lead')" #icon><n-icon :component="LockClosedOutline" /></template>{{ c }}</n-tag></div>
          <div class="stats" v-if="s.stats">
            <div><span>прогонов</span><b>{{ fmtInt(s.stats.runs) }}</b></div>
            <div><span>$ / задачу</span><b>{{ fmtUsd(s.stats.avg_cost_per_task) }}</b></div>
            <div><span>эскалаций</span><b>{{ fmtPct(s.stats.escalation_rate, 0) }}</b></div>
            <div><span>повторов</span><b>{{ fmtInt(s.stats.retries) }}</b></div>
            <n-tooltip><template #trigger><div><span>доп. ревьюеры</span><b>{{ s.stats.extra_catches }} / {{ s.stats.extra_reviewer_runs }}</b></div></template>поймали BLOCKERS, которые пропустил основной ревьюер / всего запусков доп. ревьюеров</n-tooltip>
            <div><span>токенов / задачу</span><b>{{ fmtTok(s.stats.avg_tokens_per_task) }}</b></div>
          </div>
          <div v-else class="small muted stats-empty">Статистики пока нет — схему ещё не применяли</div>
          <div class="actions" @click.stop>
            <n-button size="small" secondary @click="router.push('/schemes/' + s.name)"><template #icon><n-icon :component="CreateOutline" /></template>{{ app.readonly ? 'Открыть' : 'Изменить' }}</n-button>
            <n-button size="small" quaternary :disabled="app.readonly" @click="askDup(s.name)"><template #icon><n-icon :component="DuplicateOutline" /></template>Копия</n-button>
            <n-button size="small" quaternary type="error" :disabled="app.readonly || s.name === 'standard'" @click="del(s)"><template #icon><n-icon :component="TrashOutline" /></template></n-button>
          </div>
        </div>
      </div>
    </StateBlock>
    <SectionCard v-if="Object.keys(other).length" title="Статистика удалённых/временных схем">
      <div class="small" v-for="(st, n) in other" :key="n">{{ n }}: {{ st.tasks }} задач, {{ fmtUsd(st.avg_cost_per_task) }} / задачу, эскалаций {{ fmtPct(st.escalation_rate, 0) }}</div>
    </SectionCard>

    <n-modal v-model:show="dupOpen">
      <n-card style="width: min(440px, 94vw)" :title="`Новая схема на основе «${dupFrom}»`" size="small" :bordered="false" role="dialog">
        <n-input v-model:value="dupName" placeholder="имя (латиница)" @keyup.enter="doDup" autofocus />
        <template #footer><div class="row" style="justify-content: flex-end"><n-button @click="dupOpen = false">Отмена</n-button><n-button type="primary" @click="doDup">Создать</n-button></div></template>
      </n-card>
    </n-modal>
  </div>
</template>

<style scoped>
.gmini { height: 92px; border-radius: 8px; border: 1px solid rgba(127,127,127,.14); background: rgba(127,127,127,.04); padding: 4px 6px; }
.scard { border: 1px solid rgba(127,127,127,.2); border-radius: 12px; padding: 14px 16px; display: flex; flex-direction: column; gap: 10px; cursor: pointer; transition: border-color .15s, transform .15s; }
html[data-theme="dark"] .scard { background: #161920; }
html[data-theme="light"] .scard { background: #fff; }
.scard:hover { border-color: #5b7cfa; }
.sname { font-weight: 650; font-size: 15.5px; }
.desc { font-size: 13px; opacity: .78; line-height: 1.45; min-height: 38px; }
.chips { display: flex; gap: 4px; flex-wrap: wrap; }
.stats { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; padding-top: 8px; border-top: 1px solid rgba(127,127,127,.15); }
.stats div { display: flex; flex-direction: column; font-size: 11.5px; }
.stats span { opacity: .6; }
.stats b { font-size: 14px; font-variant-numeric: tabular-nums; }
.stats-empty { padding-top: 8px; border-top: 1px solid rgba(127,127,127,.15); }
.actions { display: flex; gap: 6px; margin-top: auto; }
</style>
