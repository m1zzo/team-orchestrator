<script setup lang="ts">
import { computed, h, onMounted, onUnmounted, ref } from 'vue'
import { NButton, NIcon, NTag, NUpload, NUploadDragger, NInput, NInputNumber, NDataTable, NTabs, NTabPane, NAlert, NDynamicInput, NText, NTooltip, NRadioGroup, NRadio, useMessage, type DataTableColumns, type UploadCustomRequestOptions } from 'naive-ui'
import { CloudUploadOutline, RefreshOutline, TrashOutline, AddOutline, SaveOutline, CheckmarkCircle, WarningOutline } from '@vicons/ionicons5'
import SectionCard from '@/components/SectionCard.vue'
import RepoUb from '@/components/RepoUb.vue'
import StateBlock from '@/components/StateBlock.vue'
import { get, post, postRaw, qs, errText } from '@/lib/api'
import { fmtInt, fmtTime, fmtAgo, shortPath } from '@/lib/format'
import type { RepoUbInfo, Status } from '@/lib/types'
import { useApp } from '@/stores/app'

const app = useApp()
const msg = useMessage()
const ro = computed(() => app.readonly)

// ---- import status
const st = ref<Status | null>(null)
const stErr = ref<string | null>(null)
let poll: number | null = null
async function loadSt() { try { st.value = await get<Status>('/api/status'); stErr.value = null } catch (e) { stErr.value = errText(e) } }
async function reimport() {
  try {
    const r = await post<{ started: boolean; busy?: boolean }>('/api/import')
    msg.info(r.started ? 'Импорт запущен' : 'Импорт уже идёт')
    startPoll()
  } catch (e) { msg.error(errText(e)) }
}
function startPoll() {
  if (poll) return
  poll = window.setInterval(async () => { await loadSt(); if (st.value && !st.value.import_running) { clearInterval(poll!); poll = null; msg.success('Импорт завершён') } }, 1500)
}
onUnmounted(() => { if (poll) clearInterval(poll) })
const li = computed(() => (st.value?.last_import || {}) as Record<string, Record<string, number> | number | string>)
const liRows = computed(() => {
  const r = li.value
  const g = (k: string) => (r[k] || {}) as Record<string, number>
  return [
    ['Claude Code (логи сессий)', `файлов ${fmtInt(g('claude').files)}, изменилось ${fmtInt(g('claude').files_changed)}, новых ходов ${fmtInt(g('claude').rows)}`],
    ['Cursor CSV', `файлов ${fmtInt(g('cursor_csv').files)}, изменилось ${fmtInt(g('cursor_csv').files_changed)}, новых строк ${fmtInt(g('cursor_csv').rows_new)}`],
    ['Прогоны team-feature', `прогонов ${fmtInt(g('runs').runs)}, задач ${fmtInt(g('runs').tasks)}, ролей ${fmtInt(g('runs').participants)}, точных usage.json ${fmtInt(g('runs').exact_usage)}`],
    ['Привязка Cursor → роли', `окон ${fmtInt(g('attr_cursor').windows)}, строк ${fmtInt(g('attr_cursor').rows)}, неоднозначных ${fmtInt(g('attr_cursor').ambiguous)}`],
  ]
})

// ---- CSV upload
async function upload({ file, onFinish, onError }: UploadCustomRequestOptions) {
  try {
    const r = await postRaw<{ saved: string; bytes: number; import_started: boolean }>('/api/inbox/upload' + qs({ name: file.name }), file.file as File)
    msg.success(`Сохранён ${shortPath(r.saved, 2)}${r.import_started ? ', импорт запущен' : ''}`)
    onFinish(); startPoll()
  } catch (e) { msg.error(errText(e)); onError() }
}

// ---- repos
const repos = ref<string[]>([])
const repoInfo = ref<{ team_repos: { path: string; exists: boolean; ub?: RepoUbInfo }[]; seen_in_runs: string[]; seen_ub?: Record<string, RepoUbInfo> } | null>(null)
const ubInfo = (p: string) => repoInfo.value?.team_repos.find(r => r.path === p)?.ub || repoInfo.value?.seen_ub?.[p] || null
const reposSaving = ref(false)
async function loadRepos() { try { repoInfo.value = await get('/api/config/repos'); repos.value = repoInfo.value!.team_repos.map(r => r.path) } catch { /* shown empty */ } }
const reposDirty = computed(() => JSON.stringify(repos.value) !== JSON.stringify(repoInfo.value?.team_repos.map(r => r.path) || []))
const exists = (p: string) => repoInfo.value?.team_repos.find(r => r.path === p)?.exists
async function saveRepos() {
  reposSaving.value = true
  try {
    const r = await post<{ ok: boolean; errors?: string[]; missing?: string[] }>('/api/config/repos', { team_repos: repos.value.filter(x => x.trim()) })
    if (!r.ok) throw new Error((r.errors || []).join('; '))
    msg.success('Сохранено' + (r.missing?.length ? ` (нет папок: ${r.missing.length})` : ''))
    void loadRepos()
  } catch (e) { msg.error(errText(e)) } finally { reposSaving.value = false }
}

// ---- central runs root
interface RunsSync { root: string; native: number; legacy: number; copied: number; unchanged: number; errors: string[]; seconds: number; finished: string }
interface RunsRoot {
  root: string; default: string; configured: boolean; exists: boolean; skill_config: string; skill_root: string | null; skill_root_matches: boolean
  env_TEAM_RUNS_ROOT: string | null; index: Record<string, number>; files: number; bytes: number; free_bytes: number | null; last_sync: RunsSync | null
}
interface ImportRes { ok: boolean; error?: string; found?: number; copied?: number; unchanged?: number; native?: number; errors?: string[] }
const rr = ref<RunsRoot | null>(null)
const rrPath = ref('')
const rrBusy = ref('')
const impFolder = ref('')
const impRepo = ref('')
const impTree = ref('')
const fmtMb = (b: number | null | undefined) => b == null ? '—' : b > 1e9 ? `${(b / 1e9).toFixed(1)} ГБ` : `${(b / 1e6).toFixed(1)} МБ`
async function loadRr() { try { rr.value = await get<RunsRoot>('/api/config/runs_root'); if (!rrPath.value) rrPath.value = rr.value.root } catch { /* empty */ } }
async function saveRr() {
  rrBusy.value = 'save'
  try {
    const r = await post<{ ok: boolean; errors?: string[] }>('/api/config/runs_root', { path: rrPath.value, write_skill_config: true })
    if (!r.ok) throw new Error((r.errors || []).join('; '))
    msg.success('Каталог прогонов сохранён (config.json и ~/.team-feature/config.json, с бэкапом)')
    void loadRr()
  } catch (e) { msg.error(errText(e)) } finally { rrBusy.value = '' }
}
async function syncRr() {
  rrBusy.value = 'sync'
  try { const r = await post<RunsSync>('/api/runs/sync', {}); msg.success(`Синхронизация: прогонов в корне ${r.native}, старых каталогов ${r.legacy}, скопировано ${r.copied}`); void loadRr() }
  catch (e) { msg.error(errText(e)) } finally { rrBusy.value = '' }
}
async function importFolder() {
  rrBusy.value = 'import'
  try {
    const r = await post<ImportRes>('/api/runs/import_folder', { folder: impFolder.value, repo: impRepo.value, tree: impTree.value })
    if (!r.ok) throw new Error(r.error || 'ошибка')
    msg.success(`Найдено прогонов: ${r.found}, скопировано: ${r.copied}, уже были: ${(r.unchanged || 0) + (r.native || 0)}` + (r.errors?.length ? `, ошибок: ${r.errors.length}` : ''))
    void loadRr()
  } catch (e) { msg.error(errText(e)) } finally { rrBusy.value = '' }
}

// ---- prices
type PF = 'input' | 'cache_write' | 'cache_write_5m' | 'cache_write_1h' | 'cache_read' | 'output'
const PFS: PF[] = ['input', 'cache_write', 'cache_write_5m', 'cache_write_1h', 'cache_read', 'output']
interface PriceRow { model: string; input: number | null; cache_write: number | null; cache_write_5m: number | null; cache_write_1h: number | null; cache_read: number | null; output: number | null; source?: string; extra: Record<string, unknown> }
const prices = ref<Record<string, unknown> | null>(null)
const rows = ref<PriceRow[]>([])
const alt = ref<{ key: string; value: string }[]>([])
const pjson = ref('')
const ptab = ref('table')
const pErr = ref<string[]>([])
const pSaving = ref(false)
const pOrig = ref('')
async function loadPrices() {
  try {
    const p = await get<Record<string, unknown>>('/api/prices')
    prices.value = p
    const ms = (p.models || {}) as Record<string, Record<string, unknown> | null>
    rows.value = Object.entries(ms).map(([model, m0]) => {
      const m = m0 || {}
      const extra = Object.fromEntries(Object.entries(m).filter(([k]) => !(PFS as string[]).includes(k) && k !== 'source'))
      const r = { model, source: m.source as string | undefined, extra } as PriceRow
      for (const f of PFS) r[f] = (m[f] as number | null | undefined) ?? null
      return r
    })
    alt.value = Object.entries((p.alt_if_fast || {}) as Record<string, string>).map(([key, value]) => ({ key, value }))
    pjson.value = JSON.stringify(p, null, 2)
    pOrig.value = JSON.stringify(build())
  } catch (e) { pErr.value = [errText(e)] }
}
function build(): Record<string, unknown> {
  const models: Record<string, unknown> = {}
  for (const r of rows.value) {
    if (!r.model.trim()) continue
    if (PFS.every(f => r[f] == null)) { models[r.model.trim()] = null; continue }
    const m: Record<string, unknown> = { ...r.extra }
    for (const f of PFS) if (r[f] != null || f === 'input' || f === 'cache_write' || f === 'cache_read' || f === 'output') m[f] = r[f]
    if (r.source) m.source = r.source
    models[r.model.trim()] = m
  }
  return { ...(prices.value || {}), models, alt_if_fast: Object.fromEntries(alt.value.filter(a => a.key && a.value).map(a => [a.key, a.value])) }
}
const pDirty = computed(() => prices.value && JSON.stringify(build()) !== pOrig.value)
async function savePrices(fromJson = false) {
  let body: Record<string, unknown>
  try { body = fromJson ? JSON.parse(pjson.value) : build() } catch (e) { pErr.value = ['JSON: ' + errText(e)]; return }
  pSaving.value = true
  try {
    const r = await post<{ ok: boolean; errors?: string[]; backup?: string }>('/api/prices', body)
    if (!r.ok) { pErr.value = r.errors || []; throw new Error('Есть ошибки') }
    pErr.value = []
    msg.success('Цены сохранены, суммы пересчитаются сразу')
    void loadPrices()
  } catch (e) { msg.error(errText(e)) } finally { pSaving.value = false }
}
const srcLabel = (u: string) => { try { const x = new URL(u.split(' ')[0]); return x.hostname.replace(/^www\./, '') + (u.includes(' ') ? ' ' + u.slice(u.indexOf(' ') + 1) : '') } catch { return u } }
const num = (r: PriceRow, k: PF) =>
  h(NInputNumber, { value: r[k], 'onUpdate:value': (v: number | null) => { r[k] = v }, size: 'small', min: 0, step: 0.1, placeholder: 'нет', disabled: ro.value, showButton: false, style: 'width: 92px' })
const priceCols = computed<DataTableColumns<PriceRow>>(() => [
  { title: 'Модель', key: 'model', width: app.isMobile ? 150 : 230, fixed: 'left', render: r => h(NInput, { value: r.model, 'onUpdate:value': (v: string) => { r.model = v }, size: 'small', disabled: ro.value }) },
  { title: 'Вход', key: 'input', width: 110, render: r => num(r, 'input') },
  { title: 'Запись кэша', key: 'cache_write', width: 110, render: r => num(r, 'cache_write') },
  { title: 'Запись 5 мин', key: 'cache_write_5m', width: 110, render: r => num(r, 'cache_write_5m') },
  { title: 'Запись 1 ч', key: 'cache_write_1h', width: 110, render: r => num(r, 'cache_write_1h') },
  { title: 'Чтение кэша', key: 'cache_read', width: 110, render: r => num(r, 'cache_read') },
  { title: 'Выход', key: 'output', width: 110, render: r => num(r, 'output') },
  { title: 'Источник', key: 'source', minWidth: 200, ellipsis: { tooltip: true }, render: r => r.source ? h('a', { href: r.source.split(' ')[0], target: '_blank', rel: 'noreferrer', class: 'small', title: r.source }, srcLabel(r.source)) : h(NText, { depth: 3 }, () => '—') },
  { title: '', key: 'del', width: 50, render: (r) => ro.value ? null : h(NButton, { size: 'tiny', quaternary: true, type: 'error', onClick: () => { rows.value = rows.value.filter(x => x !== r) } }, { icon: () => h(NIcon, { component: TrashOutline }) }) },
])

// ---- isolation of parallel tasks (orch.isolation): own git worktree per task | shared tree + gate barrier
interface IsoView { mode: 'worktree' | 'barrier'; max_parallel_gates: number; worktrees_dir: string; modes: Record<string, string> }
const iso = ref<IsoView | null>(null)
const isoMode = ref<'worktree' | 'barrier'>('worktree')
const isoGates = ref<number | null>(1)
const isoSaving = ref(false)
async function loadIso() { try { iso.value = await get<IsoView>('/api/config/isolation'); isoMode.value = iso.value.mode; isoGates.value = iso.value.max_parallel_gates } catch { iso.value = null } }
const isoDirty = computed(() => !!iso.value && (isoMode.value !== iso.value.mode || (isoGates.value ?? 1) !== iso.value.max_parallel_gates))
async function saveIso() {
  isoSaving.value = true
  try {
    const r = await post<IsoView & { ok: boolean; errors?: string[] }>('/api/config/isolation', { mode: isoMode.value, max_parallel_gates: isoGates.value ?? 1 })
    if (!r.ok) throw new Error((r.errors || []).join('; '))
    iso.value = r
    msg.success('Сохранено: действует для следующих запусков кодеров')
  } catch (e) { msg.error(errText(e)) } finally { isoSaving.value = false }
}

onMounted(() => { void loadSt(); void loadRepos(); void loadPrices(); void loadRr(); void loadIso() })
</script>

<template>
  <div class="page">
    <n-alert v-if="ro" type="warning">Открыто через Tailscale: настройки только для просмотра.</n-alert>
    <div class="grid-2">
      <SectionCard title="Импорт данных" sub="каждые 5 минут автоматически">
        <template #extra><n-button size="small" quaternary @click="loadSt"><template #icon><n-icon :component="RefreshOutline" /></template></n-button></template>
        <StateBlock :loading="!st && !stErr" :error="stErr" @retry="loadSt" :min-height="140">
          <div v-if="st" class="stack" style="gap: 10px">
            <div class="row">
              <n-tag :type="st.import_error ? 'error' : st.import_running ? 'info' : 'success'" :bordered="false" size="small">
                <template #icon><n-icon :component="st.import_error ? WarningOutline : CheckmarkCircle" /></template>
                {{ st.import_running ? 'импорт идёт…' : st.import_error ? 'ошибка импорта' : 'данные актуальны' }}
              </n-tag>
              <span class="small muted">последний: {{ fmtTime(String(li.finished || '')) }} ({{ fmtAgo(String(li.finished || '')) }}), {{ li.seconds }} с · следующий: {{ fmtTime(st.next_import_utc) }} (Самара)</span>
            </div>
            <n-alert v-if="st.import_error" type="error" :show-icon="false" class="small">{{ st.import_error }}</n-alert>
            <div class="kv"><template v-for="[k, v] in liRows" :key="k"><span class="muted small">{{ k }}</span><span class="small">{{ v }}</span></template></div>
            <div class="small muted">В базе: ходов Claude {{ fmtInt(st.counts.claude_turns) }} · строк Cursor {{ fmtInt(st.counts.cursor_rows) }} · прогонов {{ fmtInt(st.counts.runs) }} · ролей {{ fmtInt(st.counts.participants) }}</div>
            <div><n-button type="primary" size="small" :disabled="ro || st.import_running" :loading="st.import_running" @click="reimport"><template #icon><n-icon :component="RefreshOutline" /></template>Импортировать сейчас</n-button></div>
          </div>
        </StateBlock>
      </SectionCard>

      <SectionCard title="CSV из Cursor" sub="usage-events-*.csv → inbox, потом импорт">
        <n-upload :custom-request="upload" accept=".csv" :disabled="ro" :show-file-list="true" :max="5" multiple directory-dnd>
          <n-upload-dragger>
            <n-icon :component="CloudUploadOutline" size="40" style="opacity: .6" />
            <div style="margin-top: 6px">Перетащи CSV сюда или нажми</div>
            <div class="small muted" style="margin-top: 4px">Cursor → Dashboard → Usage → Export CSV. Файл попадёт в inbox\ проекта, дубли строк отбрасываются.</div>
          </n-upload-dragger>
        </n-upload>
        <div class="small muted" style="margin-top: 8px">Также подхватываются файлы из Загрузок по маске usage-events-*.csv.</div>
      </SectionCard>
    </div>

    <SectionCard title="Репозитории" sub="где orchd и импорт ищут прогоны team-feature (.cursor/teams)">
      <template #extra><n-button size="small" type="primary" :disabled="ro || !reposDirty" :loading="reposSaving" @click="saveRepos"><template #icon><n-icon :component="SaveOutline" /></template>Сохранить</n-button></template>
      <div class="stack" style="gap: 10px">
        <n-dynamic-input v-model:value="repos" placeholder="C:\путь\к\репозиторию" :disabled="ro" :min="0">
          <template #default="{ value, index }">
            <div class="row" style="flex: 1; flex-wrap: nowrap">
              <n-input :value="value" @update:value="(v: string) => (repos[index] = v)" :disabled="ro" class="mono" />
              <n-tooltip v-if="exists(value) === false"><template #trigger><n-icon :component="WarningOutline" color="#f5a524" /></template>Папка не найдена</n-tooltip>
              <RepoUb v-if="ubInfo(value)" :path="value" :info="ubInfo(value)" :disabled="ro" @saved="loadRepos" />
            </div>
          </template>
        </n-dynamic-input>
        <n-button v-if="!repos.length && !ro" dashed size="small" @click="repos.push('')"><template #icon><n-icon :component="AddOutline" /></template>Добавить</n-button>
        <div v-if="repoInfo?.seen_in_runs.length" class="row small"><span class="muted">Встречались в прогонах:</span>
          <n-button v-for="p in repoInfo.seen_in_runs" :key="p" size="tiny" dashed :disabled="ro" @click="repos.push(p)">+ {{ p }}</n-button></div>
        <div class="small muted">ub-mode (тест до кода · UB-BLOCKER · [ub]) включается по желанию: на прогон — lead (ub=on), на репозиторий — здесь
          или файлом <code>.team-orch.json</code> <code>{"ub": "on", "ub_roles": {"reviewer": "off"}}</code> / строкой <code>ub-mode: on</code> в AGENTS.md|CLAUDE.md
          (orchd их только читает). По умолчанию выкл.</div>
      </div>
    </SectionCard>

    <SectionCard title="Изоляция параллельных задач" sub="чтобы gate одной задачи не собирал недописанный код другой">
        <template #extra><n-button size="small" type="primary" :disabled="ro || !isoDirty" :loading="isoSaving" @click="saveIso"><template #icon><n-icon :component="SaveOutline" /></template>Сохранить</n-button></template>
        <div v-if="iso" class="stack">
          <n-radio-group v-model:value="isoMode" :disabled="ro">
            <div class="stack">
              <n-radio value="worktree"><b>worktree</b> (по умолчанию) — {{ iso.modes.worktree }}</n-radio>
              <n-radio value="barrier"><b>barrier</b> — {{ iso.modes.barrier }}</n-radio>
            </div>
          </n-radio-group>
          <div class="row" style="gap: 10px"><span class="small muted">gate одновременно (worktree)</span><n-input-number v-model:value="isoGates" size="small" :min="1" :max="4" :disabled="ro" style="width: 90px" /></div>
          <div class="small muted">Папка worktree: {{ iso.worktrees_dir }}. Схема может задать isolation сама, lead — submit_plan(isolation=…). Не git-репозиторий → barrier автоматически.</div>
        </div>
        <span v-else class="small muted">нет данных</span>
      </SectionCard>

    <SectionCard title="Каталог прогонов" sub="все прогоны team-feature в одной папке: новые пишутся сюда, старые копируются (источники не трогаем)">
      <template #extra><n-button size="small" quaternary @click="loadRr"><template #icon><n-icon :component="RefreshOutline" /></template></n-button></template>
      <div v-if="rr" class="stack" style="gap: 10px">
        <div class="row" style="flex-wrap: nowrap">
          <n-input v-model:value="rrPath" :disabled="ro" class="mono" :placeholder="rr.default" />
          <n-button type="primary" size="small" :disabled="ro || !rrPath.trim()" :loading="rrBusy === 'save'" @click="saveRr"><template #icon><n-icon :component="SaveOutline" /></template>Сохранить</n-button>
        </div>
        <div class="row small">
          <n-tag size="small" :bordered="false" :type="rr.skill_root_matches ? 'success' : 'warning'">
            {{ rr.skill_root_matches ? 'скрипты team-feature пишут сюда' : 'скрипты team-feature ещё не знают этот путь — нажми «Сохранить»' }}
          </n-tag>
          <span class="muted">{{ rr.skill_config }}<template v-if="rr.env_TEAM_RUNS_ROOT !== null"> · env TEAM_RUNS_ROOT={{ rr.env_TEAM_RUNS_ROOT || '(пусто)' }} (важнее файла)</template></span>
        </div>
        <div class="small muted">Структура: &lt;корень&gt;\&lt;repo&gt;\&lt;worktree&gt;\&lt;прогон&gt; (закрытые — в _closed); копии старых каталогов и импорт — в &lt;корень&gt;\_archive.</div>
        <div class="kv">
          <span class="muted small">в индексе</span><span class="small">{{ Object.entries(rr.index).map(([k, v]) => `${k}: ${v}`).join(' · ') || '—' }}</span>
          <span class="muted small">размер</span><span class="small">{{ fmtMb(rr.bytes) }} ({{ fmtInt(rr.files) }} файлов) · свободно на диске {{ fmtMb(rr.free_bytes) }}</span>
          <span class="muted small">синхронизация</span><span class="small" v-if="rr.last_sync">{{ fmtTime(rr.last_sync.finished) }} ({{ fmtAgo(rr.last_sync.finished) }}): в корне {{ rr.last_sync.native }}, старых каталогов {{ rr.last_sync.legacy }}, скопировано {{ rr.last_sync.copied }}, {{ rr.last_sync.seconds }} с<template v-if="rr.last_sync.errors?.length">, ошибок {{ rr.last_sync.errors.length }}</template></span><span v-else class="small">ещё не было (идёт с каждым импортом)</span>
        </div>
        <n-alert v-if="rr.last_sync?.errors?.length" type="warning" :show-icon="false" class="small">{{ rr.last_sync.errors.slice(0, 3).join('\n') }}</n-alert>
        <div><n-button size="small" :disabled="ro" :loading="rrBusy === 'sync'" @click="syncRr"><template #icon><n-icon :component="RefreshOutline" /></template>Синхронизировать сейчас</n-button></div>
        <div class="small" style="margin-top: 4px"><b>Импорт папки прогонов</b> <span class="muted">(только чтение папки; копия в _archive)</span></div>
        <div class="row" style="flex-wrap: wrap">
          <n-input v-model:value="impFolder" :disabled="ro" class="mono" placeholder="D:\backup-runs" style="min-width: 260px; flex: 2" />
          <n-input v-model:value="impRepo" :disabled="ro" placeholder="repo, если нет run.json" style="width: 170px" />
          <n-input v-model:value="impTree" :disabled="ro" placeholder="worktree, если нет run.json" style="width: 190px" />
          <n-button size="small" :disabled="ro || !impFolder.trim()" :loading="rrBusy === 'import'" @click="importFolder"><template #icon><n-icon :component="CloudUploadOutline" /></template>Импорт папки прогонов</n-button>
        </div>
      </div>
    </SectionCard>

    <SectionCard title="Цены моделей" sub="USD за 1 млн токенов; пусто = нет цены (в $ не входит)">
      <template #extra>
        <n-button v-if="ptab === 'table'" size="small" type="primary" :disabled="ro || !pDirty" :loading="pSaving" @click="savePrices(false)"><template #icon><n-icon :component="SaveOutline" /></template>Сохранить</n-button>
        <n-button v-else size="small" type="primary" :disabled="ro" :loading="pSaving" @click="savePrices(true)"><template #icon><n-icon :component="SaveOutline" /></template>Сохранить JSON</n-button>
      </template>
      <n-alert v-if="pErr.length" type="error" style="margin-bottom: 10px"><div v-for="e in pErr" :key="e">• {{ e }}</div></n-alert>
      <n-tabs v-model:value="ptab" type="line" size="small">
        <n-tab-pane name="table" tab="Таблица">
          <div class="stack" style="gap: 10px">
            <n-data-table :columns="priceCols" :data="rows" size="small" :scroll-x="1240" :bordered="false" :max-height="520" :row-key="(r: PriceRow) => rows.indexOf(r)" />
            <div class="row"><n-button size="small" dashed :disabled="ro" @click="rows.push({ model: '', input: null, cache_write: null, cache_write_5m: null, cache_write_1h: null, cache_read: null, output: null, extra: {} })"><template #icon><n-icon :component="AddOutline" /></template>Модель</n-button>
              <span class="small muted">Ключ ищется точно, затем по самому длинному префиксу. Все поля пустые = «нет цены». «Запись 5 мин / 1 ч» — только для Claude.</span></div>
            <div><b class="small">Пересчёт «как Fast»</b> <span class="small muted">(модель → её Fast-вариант, для переключателя «composer как Fast»)</span></div>
            <n-dynamic-input v-model:value="alt" preset="pair" key-placeholder="модель" value-placeholder="fast-модель" :disabled="ro" />
          </div>
        </n-tab-pane>
        <n-tab-pane name="json" tab="JSON">
          <n-input v-model:value="pjson" type="textarea" :autosize="{ minRows: 14, maxRows: 36 }" :readonly="ro" class="mono json" spellcheck="false" />
        </n-tab-pane>
      </n-tabs>
    </SectionCard>

    <SectionCard v-if="st" title="Как считаются деньги" sub="допущения из prices.json">
      <ul class="assump"><li v-for="a in st.assumptions" :key="a" class="small">{{ a }}</li></ul>
      <div class="small muted">Адреса сервиса: {{ st.bound.join(' · ') }} · API: <a href="/api/docs" target="_blank">/api/docs</a> · старый интерфейс: <a href="/legacy">/legacy</a></div>
    </SectionCard>
  </div>
</template>

<style scoped>
.kv { display: grid; grid-template-columns: max-content 1fr; gap: 6px 14px; }
.assump { margin: 0 0 10px; padding-left: 18px; display: flex; flex-direction: column; gap: 4px; }
a { color: #6e8bff; }
.json :deep(textarea) { font-family: var(--mono) !important; font-size: 12.5px !important; }
@media (max-width: 767px) { .kv { grid-template-columns: 1fr; gap: 2px; } }
</style>
