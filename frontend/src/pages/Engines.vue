<script setup lang="ts">
import { computed, h, onBeforeUnmount, onMounted, ref } from 'vue'
import { NButton, NTag, NIcon, NInput, NSelect, NDataTable, NTooltip, NAlert, NEmpty, useMessage, type DataTableColumns } from 'naive-ui'
import { RefreshOutline, CheckmarkCircle, CloseCircle, FlashOutline, SearchOutline } from '@vicons/ionicons5'
import SectionCard from '@/components/SectionCard.vue'
import StateBlock from '@/components/StateBlock.vue'
import CopyBtn from '@/components/CopyBtn.vue'
import { post, errText } from '@/lib/api'
import { fmtTime, fmtAgo, fmtTok, fmtUsd } from '@/lib/format'
import { useEngines, loadEngines, USAGE_LABEL, ROLE_LABEL, TIER_LABEL } from '@/lib/engines'
import type { Engine, EngineModel, EngineTest, Tier } from '@/lib/types'
import { useApp } from '@/stores/app'

const app = useApp()
const msg = useMessage()
const { view, error } = useEngines()
const ro = computed(() => app.readonly)
let timer: number | undefined

onMounted(() => { void loadEngines(true) })
onBeforeUnmount(() => { if (timer) window.clearInterval(timer) })

const adapters = computed(() => (view.value?.engines || []).filter(e => e.adapter))
const pathOnly = computed(() => (view.value?.engines || []).filter(e => !e.adapter))
const found = computed(() => adapters.value.filter(e => e.found))
const totalModels = computed(() => found.value.reduce((a, e) => a + e.models.length, 0))

async function refresh() {
  try {
    await post('/api/engines/refresh', {})
    msg.info('Ищу CLI и модели… (cursor-agent отвечает до минуты)')
    await loadEngines(true)
    if (timer) window.clearInterval(timer)
    timer = window.setInterval(async () => {
      await loadEngines(true)
      if (!view.value?.refreshing) { window.clearInterval(timer); timer = undefined; msg.success('Список обновлён') }
    }, 2500)
  } catch (e) { msg.error(errText(e)) }
}

// smoke test (tiny prompt, a few hundred tokens)
const testing = ref<string | null>(null)
const testModel = ref<Record<string, string | null>>({})
async function test(e: Engine) {
  testing.value = e.id
  try {
    const r = await post<EngineTest>('/api/engines/test', { cli: e.id, model: testModel.value[e.id] || e.defaults?.['*'] || e.models[0]?.id })
    if (r.ok) msg.success(`${e.label}: ответил «${r.answer}» за ${r.sec} с`)
    else msg.warning(`${e.label}: ответ «${r.answer || '—'}», exit ${r.exit}`)
    await loadEngines(true)
  } catch (err) { msg.error(errText(err)) } finally { testing.value = null }
}

// default models per role
const editing = ref<string | null>(null)
const draft = ref<Record<string, string | null>>({})
function startEdit(e: Engine) { editing.value = e.id; draft.value = { ...(e.defaults || {}) } }
async function saveDefaults(e: Engine) {
  try {
    const values: Record<string, string> = {}
    for (const r of view.value?.roles || []) values[r] = draft.value[r] || ''
    await post('/api/engines/defaults', { cli: e.id, values })
    editing.value = null
    msg.success('Модели по умолчанию сохранены')
    await loadEngines(true)
  } catch (err) { msg.error(errText(err)) }
}
const modelOpts = (e: Engine) => e.models.map(m => ({ label: m.id, value: m.id }))

// models table
const open = ref<string | null>(null)
const q = ref('')
const fmtP = (n: number | null | undefined) => (n == null ? '—' : '$' + String(n).replace('.', ','))
const cols = computed<DataTableColumns<EngineModel>>(() => [
  { title: 'Модель', key: 'id', sorter: (a, b) => a.id.localeCompare(b.id), render: m => h('span', { class: 'mono' }, m.id) },
  { title: 'Описание', key: 'label', ellipsis: { tooltip: true }, render: m => m.label || '—' },
  { title: 'Цена, $ за 1 млн (вход / кэш / выход)', key: 'price', width: 250,
    render: m => m.local ? h(NTag, { size: 'small', bordered: false, type: 'success' }, () => 'локально, $0')
      : m.price ? h('span', { class: 'num' }, `${fmtP(m.price.input)} / ${fmtP(m.price.cache_read)} / ${fmtP(m.price.output)}`)
        : h(NTag, { size: 'small', bordered: false, type: 'warning' }, () => 'нет цены') },
])
const rows = (e: Engine) => { const s = q.value.trim().toLowerCase(); return s ? e.models.filter(m => (m.id + ' ' + m.label).toLowerCase().includes(s)) : e.models }

// model tiers: one place for "smart" and "fast"; roles point at a tier, schemes may say @smart/@fast
const TIER_WHY: Record<string, string> = {
  smart: 'QA (red-тесты) и ревью: там нужна внимательность. Ревьюер на grok-4.7-medium с 30.10 находит BLOCKERS в 57% ревью против 11% у cursor-grok-4.5-high.',
  fast: 'Кодеры, приёмщик Cursor, разведка: composer-2.5 с 27.10 во всех линиях (≈375 запусков кодеров, 167 приёмок), быстрый и дешёвый ($0,5/$2,5).',
}
const tierEdit = ref(false)
const tDraft = ref<Record<string, Tier>>({})
const rDraft = ref<Record<string, string>>({})
function startTiers() {
  tDraft.value = JSON.parse(JSON.stringify(view.value?.tiers || {}))
  rDraft.value = { ...(view.value?.role_tiers || {}) }
  tierEdit.value = true
}
async function saveTiers() {
  try {
    await post('/api/engines/defaults', { tiers: tDraft.value, roles: rDraft.value })
    tierEdit.value = false
    msg.success('Уровни сохранены — схемы с пустой моделью и @smart/@fast подхватят их сразу')
    await loadEngines(true)
  } catch (err) { msg.error(errText(err)) }
}
const tierModelOk = (t: Tier | undefined) => { const e = view.value?.engines.find(x => x.id === t?.cli); return !!(e?.found && e.models.find(m => m.id === t?.model)) }
const cliOptsT = computed(() => adapters.value.filter(e => e.found).map(e => ({ label: e.label, value: e.id })))
const modelOptsFor = (cli: string) => (view.value?.engines.find(e => e.id === cli)?.models || []).map(m => ({ label: m.id, value: m.id }))
const tierOpts = [{ label: 'умная (@smart)', value: 'smart' }, { label: 'быстрая (@fast)', value: 'fast' }]
const keyList = computed(() => Object.entries(view.value?.api_keys || {}))
const testTag = (t?: EngineTest) => (t ? (t.ok ? 'success' : 'error') : 'default') as 'success' | 'error' | 'default'
</script>

<template>
  <div class="page">
    <div class="row-between">
      <div class="col">
        <div class="small muted">CLI агентов, найденные на этом компьютере, и модели, которые они умеют запускать прямо сейчас. Схемы берут CLI и модели отсюда (не из engines.json).</div>
        <div class="small muted" v-if="view">Проверено: {{ fmtTime(view.ts) }} (Самара) · {{ fmtAgo(view.ts) }}<span v-if="view.refreshing"> · идёт поиск…</span></div>
      </div>
      <n-button v-if="!ro" size="small" :loading="view?.refreshing" @click="refresh"><template #icon><n-icon :component="RefreshOutline" /></template>Обновить список</n-button>
    </div>

    <StateBlock :loading="!view && !error" :error="error" @retry="loadEngines(true)">
      <div v-if="view" class="stack">
        <div class="grid-kpi">
          <div class="mini"><span>CLI найдено</span><b>{{ found.length }} из {{ adapters.length }}</b></div>
          <div class="mini"><span>моделей доступно</span><b>{{ totalModels }}</b></div>
          <div class="mini"><span>с ценой в prices.json</span><b>{{ found.reduce((a, e) => a + (e.priced || 0), 0) }}</b></div>
          <div class="mini"><span>ещё в PATH без адаптера</span><b>{{ pathOnly.length }}</b></div>
        </div>

        <SectionCard title="Уровни моделей" sub="«умная» и «быстрая» задаются здесь один раз; роли ссылаются на уровень, в схемах — пустая модель (= уровень роли) или @smart / @fast">
          <template #extra><n-button v-if="!ro && !tierEdit" size="small" @click="startTiers">Изменить</n-button></template>
          <div v-if="!tierEdit" class="tiers">
            <div v-for="t in ['smart', 'fast']" :key="t" class="tier">
              <div class="row" style="gap: 8px"><b>{{ TIER_LABEL[t] }}</b><span class="mono small muted">@{{ t }}</span>
                <n-tag size="small" :bordered="false" :type="tierModelOk(view.tiers?.[t]) ? 'info' : 'error'"><span class="mono">{{ view.tiers?.[t]?.cli }}:{{ view.tiers?.[t]?.model }}</span></n-tag>
                <n-tag v-if="!tierModelOk(view.tiers?.[t])" size="small" type="error" :bordered="false">модель недоступна</n-tag></div>
              <div class="tags"><span class="small muted">роли:</span>
                <n-tag v-for="(tt, r) in view.role_tiers" v-show="tt === t" :key="r" size="small" :bordered="false">{{ ROLE_LABEL[r] || r }}</n-tag></div>
              <div class="small muted">{{ TIER_WHY[t] }}</div>
            </div>
          </div>
          <div v-else class="stack-s">
            <div v-for="t in ['smart', 'fast']" :key="t" class="fl2"><b>{{ TIER_LABEL[t] }}</b>
              <n-select v-model:value="tDraft[t].cli" :options="cliOptsT" size="small" class="tcli" />
              <n-select v-model:value="tDraft[t].model" :options="modelOptsFor(tDraft[t].cli)" size="small" filterable tag class="tmod" /></div>
            <div class="tags"><label v-for="r in ['qa', 'designer', 'reviewer', 'coder', 'accepter', 'scout']" :key="r" class="fl3"><span>{{ ROLE_LABEL[r] }}</span>
              <n-select v-model:value="rDraft[r]" :options="tierOpts" size="small" class="trole" /></label></div>
            <div class="row"><n-button size="small" type="primary" @click="saveTiers">Сохранить</n-button><n-button size="small" @click="tierEdit = false">Отмена</n-button></div>
          </div>
        </SectionCard>

        <div class="eg">
          <SectionCard v-for="e in adapters" :key="e.id" :title="e.label" :sub="e.id" :class="{ off: !e.found }">
            <template #extra>
              <n-tag size="small" :type="e.found ? 'success' : 'default'" :bordered="false">
                <template #icon><n-icon :component="e.found ? CheckmarkCircle : CloseCircle" /></template>{{ e.found ? 'найден' : 'не найден' }}</n-tag>
            </template>
            <div class="stack-s">
              <div class="tags">
                <n-tag size="small" :bordered="false" :type="e.can_write ? 'info' : 'default'">{{ e.can_write ? 'правит файлы' : 'только чтение' }}</n-tag>
                <n-tag size="small" :bordered="false" :type="e.usage === 'exact' ? 'success' : e.usage === 'approx' ? 'warning' : 'default'">{{ USAGE_LABEL[e.usage] }}</n-tag>
                <n-tag v-if="e.id === 'cursor'" size="small" :bordered="false">роли через run_engine.py</n-tag>
                <n-tag v-if="e.tools === false" size="small" :bordered="false">без инструментов: контекст в промпте</n-tag>
              </div>
              <template v-if="e.found">
                <div class="kv"><span>путь</span><span class="mono ellipsis">{{ e.path }}</span><CopyBtn v-if="e.path" :text="e.path" /></div>
                <div class="kv" v-if="e.version"><span>версия</span><span class="mono">{{ e.version }}</span></div>
                <div class="kv" v-if="e.auth"><span>вход</span>
                  <span><n-tag size="small" :bordered="false" :type="e.auth.ok ? 'success' : e.auth.ok === false ? 'error' : 'default'">{{ e.auth.ok ? `выполнен · ${e.auth.method}` : e.auth.ok === false ? 'не выполнен' : 'неизвестно' }}</n-tag>
                    <span v-if="e.auth.note" class="small muted"> {{ e.auth.note }}</span></span></div>
                <div class="kv" v-if="e.path_source || (e.path || '').includes('Claude-Data')"><span>источник</span>
                  <span class="small muted">{{ e.path_source ? 'путь задан вручную в data/engine_paths.json' : 'встроен в приложение Claude Desktop (обновляется вместе с ним)' }}</span></div>
                <div class="kv"><span>моделей</span><span><b>{{ e.models.length }}</b> <span class="muted small">· {{ e.models_source }} · с ценой {{ e.priced || 0 }}</span></span></div>
                <n-alert v-if="e.models_error" type="warning" :show-icon="false" class="small">{{ e.models_error }}</n-alert>
                <div class="kv defs">
                  <span>по умолчанию</span>
                  <div v-if="e.tiered?.length && editing !== e.id" class="tags">
                    <n-tag v-for="(m, r) in e.defaults" :key="r" size="small" :bordered="false"><span class="muted">{{ ROLE_LABEL[r] || r }}:</span>&nbsp;<span class="mono">{{ m }}</span></n-tag>
                    <span class="small muted">— из «Уровней моделей»</span>
                  </div>
                  <div v-else-if="editing !== e.id" class="tags">
                    <n-tag v-for="(m, r) in e.defaults" :key="r" size="small" :bordered="false"><span class="muted">{{ ROLE_LABEL[r] || r }}:</span>&nbsp;<span class="mono">{{ m }}</span></n-tag>
                    <span v-if="!Object.keys(e.defaults || {}).length" class="muted small">первая модель из списка</span>
                    <n-button v-if="!ro" size="tiny" quaternary @click="startEdit(e)">изменить</n-button>
                  </div>
                  <div v-else class="defedit">
                    <label v-for="r in view.roles" :key="r" class="fl"><span>{{ ROLE_LABEL[r] || r }}</span>
                      <n-select v-model:value="draft[r]" :options="modelOpts(e)" size="small" filterable tag clearable placeholder="—" class="ds" /></label>
                    <div class="row"><n-button size="small" type="primary" @click="saveDefaults(e)">Сохранить</n-button><n-button size="small" @click="editing = null">Отмена</n-button></div>
                  </div>
                </div>
                <div class="kv test">
                  <span>проверка</span>
                  <div class="row wrap">
                    <n-tooltip v-if="e.test"><template #trigger>
                      <n-tag size="small" :type="testTag(e.test)" :bordered="false">{{ e.test.ok ? 'работает' : 'сбой' }} · {{ e.test.model }} · {{ e.test.sec }} с<span v-if="e.test.tokens != null"> · {{ fmtTok(e.test.tokens) }} ток.</span></n-tag>
                    </template>{{ fmtTime(e.test.ts) }} (Самара): «{{ e.test.answer || '—' }}»<span v-if="e.test.cost_usd != null"> · {{ fmtUsd(e.test.cost_usd, 4) }}</span></n-tooltip>
                    <span v-else class="muted small">не проверялся</span>
                    <template v-if="!ro && e.models.length">
                      <n-select v-model:value="testModel[e.id]" :options="modelOpts(e)" size="tiny" filterable :placeholder="e.defaults?.['*'] || e.models[0]?.id" class="ts" />
                      <n-button size="tiny" :loading="testing === e.id" @click="test(e)"><template #icon><n-icon :component="FlashOutline" /></template>пинг</n-button>
                    </template>
                  </div>
                </div>
                <n-button size="small" quaternary @click="open = open === e.id ? null : e.id">{{ open === e.id ? 'Скрыть модели' : `Модели (${e.models.length})` }}</n-button>
                <div v-if="open === e.id" class="stack-s">
                  <n-input v-model:value="q" size="small" clearable placeholder="поиск модели"><template #prefix><n-icon :component="SearchOutline" /></template></n-input>
                  <n-data-table :columns="cols" :data="rows(e)" size="small" :max-height="360" virtual-scroll :row-key="(m: EngineModel) => m.id" :scroll-x="560" />
                </div>
              </template>
              <div v-else class="small muted">{{ e.models_error || 'Не установлен или не в PATH. После установки нажми «Обновить список».' }}</div>
              <div v-if="e.note" class="small muted">{{ e.note }}</div>
            </div>
          </SectionCard>
        </div>

        <SectionCard title="Ещё в PATH" sub="найдены, но адаптера нет — в схемах недоступны">
          <div v-if="pathOnly.length" class="tags"><n-tag v-for="e in pathOnly" :key="e.id" size="small" :bordered="false"><span class="mono">{{ e.id }}</span>&nbsp;<span class="muted">{{ e.path }}</span></n-tag></div>
          <n-empty v-else size="small" description="Других агентских CLI в PATH нет" />
        </SectionCard>
        <SectionCard title="Ключи провайдеров" sub="только факт наличия в окружении, значения не читаются и не показываются">
          <div class="tags"><n-tag v-for="[k, v] in keyList" :key="k" size="small" :bordered="false" :type="v ? 'success' : 'default'"><span class="mono">{{ k }}</span>: {{ v ? 'есть' : 'нет' }}</n-tag></div>
        </SectionCard>
      </div>
    </StateBlock>
  </div>
</template>

<style scoped>
.col { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.mini { border: 1px solid rgba(127,127,127,.18); border-radius: 10px; padding: 8px 12px; display: flex; flex-direction: column; gap: 2px; }
.mini span { font-size: 11.5px; opacity: .6; }
.mini b { font-size: 18px; font-variant-numeric: tabular-nums; }
.eg { display: grid; grid-template-columns: repeat(auto-fill, minmax(440px, 1fr)); gap: 12px; align-items: start; }
.off { opacity: .72; }
.stack-s { display: flex; flex-direction: column; gap: 8px; }
.tags { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.kv { display: grid; grid-template-columns: 110px 1fr auto; gap: 8px; align-items: center; font-size: 13px; }
.kv > span:first-child { opacity: .6; font-size: 12px; }
.kv.defs, .kv.test { grid-template-columns: 110px 1fr; }
.defedit { display: flex; flex-direction: column; gap: 6px; }
.fl { display: grid; grid-template-columns: 90px 1fr; gap: 8px; align-items: center; font-size: 12.5px; }
.ds { width: 100%; }
.ts { width: 190px; }
.tiers { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.tier { border: 1px solid rgba(127,127,127,.18); border-radius: 10px; padding: 10px 12px; display: flex; flex-direction: column; gap: 6px; }
.fl2 { display: grid; grid-template-columns: 80px 200px 1fr; gap: 8px; align-items: center; }
.fl3 { display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; margin-right: 10px; }
.trole { width: 160px; }
.row.wrap { flex-wrap: wrap; }
@media (max-width: 767px) {
  .eg { grid-template-columns: 1fr; }
  .kv, .kv.defs, .kv.test { grid-template-columns: 1fr; gap: 3px; }
  .ts { width: 100%; }
  .tiers { grid-template-columns: 1fr; }
  .fl2 { grid-template-columns: 1fr; }
}
</style>
