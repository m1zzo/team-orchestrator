<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { NButton, NTag, NIcon, NModal, NCard, NInput, NInputNumber, NSwitch, NAlert, NDescriptions, NDescriptionsItem, NTooltip, NCollapseTransition, useDialog, useMessage } from 'naive-ui'
import { CheckmarkCircle, CloseCircle, RefreshOutline, CodeSlashOutline } from '@vicons/ionicons5'
import SectionCard from '@/components/SectionCard.vue'
import StateBlock from '@/components/StateBlock.vue'
import DiffView from '@/components/DiffView.vue'
import CopyBtn from '@/components/CopyBtn.vue'
import { get, post, errText } from '@/lib/api'
import { fmtTime } from '@/lib/format'
import type { McpView, McpClient, SkillTarget, DryRun, Telegram, Autostart } from '@/lib/types'
import { useApp } from '@/stores/app'

interface HookEvent { installed: boolean; up_to_date: boolean; other_hooks: number }
interface HooksView { local: boolean; path: string; exists: boolean; installed: boolean | null; partial?: boolean; up_to_date: boolean | null
  scripts_present: boolean; events: Record<string, HookEvent>; wait_cmd: string; error?: string }
interface TgChat { chat_id: string; type?: string; name?: string; username?: string; text?: string; date?: number }
interface TgChats { ok: boolean; error?: string; bot?: string; chats?: TgChat[] }

const app = useApp()
const msg = useMessage()
const dialog = useDialog()

const mcp = ref<McpView | null>(null)
const mcpErr = ref<string | null>(null)
async function loadMcp() { try { mcp.value = await get<McpView>('/orch/mcp/clients'); mcpErr.value = null } catch (e) { mcpErr.value = errText(e) } }

// dry-run → confirm → apply
const preview = ref<{ title: string; url: string; body: Record<string, unknown>; res: DryRun; note?: string } | null>(null)
const applying = ref(false)
async function dry(title: string, url: string, body: Record<string, unknown>, note?: string) {
  try {
    const res = await post<DryRun>(url, { ...body, dry_run: true })
    if (res.ok === false) { msg.error(res.error || (res.errors || []).join('; ') || 'Отказ'); return }
    if (res.unchanged) { msg.info('Уже так — менять нечего'); return }
    preview.value = { title, url, body, res, note }
  } catch (e) { msg.error(errText(e)) }
}
async function apply() {
  if (!preview.value) return
  applying.value = true
  try {
    const r = await post<DryRun>(preview.value.url, { ...preview.value.body, dry_run: false })
    if (r.ok === false) throw new Error(r.error || (r.errors || []).join('; '))
    msg.success('Готово' + (r.backup ? ' · копия: ' + String(r.backup).split(/[\\/]/).pop() : ''))
    if (preview.value.note) msg.info(preview.value.note, { duration: 8000 })
    preview.value = null
    void loadMcp()
    void loadHooks()
  } catch (e) { msg.error(errText(e)) } finally { applying.value = false }
}
const connect = (c: McpClient) => dry(`Подключить team-orch → ${c.title}`, '/orch/mcp/connect', { client: c.id }, c.restart)
const disconnect = (c: McpClient) => dry(`Отключить team-orch от ${c.title}`, '/orch/mcp/disconnect', { client: c.id }, c.restart)
const skillInstall = (s: SkillTarget) => dry(`${s.installed ? 'Обновить' : 'Установить'} SKILL.md → ${s.title}`, '/orch/skill/install', { target: s.id })
const skillRemove = (s: SkillTarget) => dry(`Удалить SKILL.md из ${s.title}`, '/orch/skill/uninstall', { target: s.id })
const showCmd = ref<string | null>(null)

// Claude Code hooks (Stop / UserPromptSubmit / SessionStart) — only by this button, with diff preview + backup
const hooks = ref<HooksView | null>(null)
const hooksErr = ref<string | null>(null)
async function loadHooks() { try { hooks.value = await get<HooksView>('/orch/hooks'); hooksErr.value = null } catch (e) { hooksErr.value = errText(e) } }
const HOOK_HELP: Record<string, string> = {
  Stop: 'не даёт lead закончить ход, пока идут прогоны без фонового orch_wait',
  UserPromptSubmit: 'к каждому твоему сообщению — неподтверждённые эскалации и cursor',
  SessionStart: 'после сжатия контекста / resume — та же сводка',
}
const hooksInstall = () => dry(`${hooks.value?.installed ? 'Обновить' : 'Установить'} хуки team-orch в Claude Code`, '/orch/hooks/install', {},
  'Хуки подхватят новые сессии Claude Code; в открытой — перезапусти сессию')
const hooksRemove = () => dry('Удалить хуки team-orch из Claude Code', '/orch/hooks/uninstall', {})
const clientState = (c: McpClient) => c.connected ? ['подключён', 'success'] as const : c.installed || c.config_exists ? ['не подключён', 'default'] as const : ['не найден', 'warning'] as const

// telegram
type TgView = Telegram & { delay_sec?: number; reminder_min?: number; max_reminders?: number }
const tg = ref<TgView | null>(null)
const tgChat = ref('')
const tgEnabled = ref(true)
const tgDelay = ref<number | null>(120)
const tgSaving = ref(false)
async function loadTg() { try { tg.value = await get<TgView>('/api/telegram'); tgChat.value = tg.value.chat_id; tgEnabled.value = tg.value.enabled; tgDelay.value = tg.value.delay_sec ?? 120 } catch { tg.value = null } }
async function saveTg() {
  tgSaving.value = true
  try {
    const r = await post<TgView & { ok: boolean; errors?: string[] }>('/api/telegram', { chat_id: tgChat.value, enabled: tgEnabled.value, delay_sec: tgDelay.value ?? 120 })
    if (!r.ok) throw new Error((r.errors || []).join('; '))
    tg.value = r; tgDelay.value = r.delay_sec ?? tgDelay.value; msg.success('Сохранено' + (r.active ? ' — уведомления включены' : ''))
  } catch (e) { msg.error(errText(e)) } finally { tgSaving.value = false }
}
const tgChats = ref<TgChats | null>(null)
const tgFinding = ref(false)
async function findChat() {
  tgFinding.value = true
  try {
    tgChats.value = await get<TgChats>('/orch/telegram/chats')
    if (!tgChats.value.ok) msg.error(tgChats.value.error || 'Не получилось')
    else if (!tgChats.value.chats?.length) msg.warning(`Сообщений нет: напиши боту @${tgChats.value.bot || '…'} /start и нажми ещё раз`)
  } catch (e) { msg.error(errText(e)) } finally { tgFinding.value = false }
}
function useChat(c: TgChat) {
  dialog.info({
    title: 'Использовать этот чат?',
    content: `chat_id ${c.chat_id} (${c.name || c.username || c.type}) запишу в config.json (копия .bak-время) и отправлю тестовое сообщение.`,
    positiveText: 'Записать и проверить', negativeText: 'Отмена',
    onPositiveClick: async () => {
      try {
        const r = await post<{ ok: boolean; test?: { ok: boolean; error?: string } }>('/orch/telegram/use_chat', { chat_id: c.chat_id, test: true })
        if (r.test && !r.test.ok) msg.warning('chat_id записан, но тест не ушёл: ' + (r.test.error || ''))
        else msg.success('chat_id записан, тестовое сообщение отправлено')
        tgChats.value = null
        void loadTg()
      } catch (e) { msg.error(errText(e)) }
    },
  })
}
const tgDirty = computed(() => tg.value && (tgChat.value !== tg.value.chat_id || tgEnabled.value !== tg.value.enabled || (tgDelay.value ?? 120) !== (tg.value.delay_sec ?? 120)))

// autostart
const as = ref<Autostart | null>(null)
const asErr = ref<string | null>(null)
const asBusy = ref(false)
async function loadAs(fresh = false) { try { as.value = await get<Autostart>('/api/autostart' + (fresh ? '?fresh=true' : '')); asErr.value = null } catch (e) { asErr.value = errText(e) } }
function toggleAs(enable: boolean) {
  dialog.warning({
    title: enable ? 'Включить автозапуск?' : 'Выключить автозапуск?',
    content: as.value?.platform === 'linux'
      ? (enable ? 'Включу systemd --user юнит «team-orchestrator» (запуск при входе, перезапуск при сбое).' : 'Отключу и удалю юнит systemd. Текущий сервис продолжит работать до перезагрузки или stop.sh.')
      : (enable ? 'Зарегистрирую задачу планировщика «team-orchestrator» (вход в Windows, без окна, перезапуск при сбое).' : 'Удалю задачу планировщика. Текущий сервис продолжит работать до перезагрузки или stop.ps1.'),
    positiveText: enable ? 'Включить' : 'Выключить', negativeText: 'Отмена',
    onPositiveClick: async () => {
      asBusy.value = true
      try { as.value = await post<Autostart>(`/api/autostart/${enable ? 'enable' : 'disable'}`); msg.success('Готово') } catch (e) { msg.error(errText(e)) } finally { asBusy.value = false }
    },
  })
}
const RESULT: Record<number, string> = { 0: 'успешно', 267009: 'выполняется', 267011: 'ещё не запускалась', 267014: 'остановлена пользователем' }

onMounted(() => { void loadMcp(); void loadHooks(); void loadTg(); void loadAs() })
</script>

<template>
  <div class="page">
    <n-alert v-if="app.readonly" type="warning" :show-icon="true">Открыто через Tailscale: можно смотреть статус и копировать команды; подключать и менять — только с самого компьютера.</n-alert>

    <SectionCard title="MCP team-orch в программах" sub="перед записью показываю diff; копия конфига .bak-время; другие серверы не трогаю">
      <template #extra><n-button size="small" quaternary @click="loadMcp"><template #icon><n-icon :component="RefreshOutline" /></template></n-button></template>
      <StateBlock :loading="!mcp && !mcpErr" :error="mcpErr" @retry="loadMcp">
        <div v-if="mcp" class="clients">
          <div v-for="c in mcp.clients" :key="c.id" class="client">
            <div class="row-between">
              <b>{{ c.title }}</b>
              <n-tag size="small" :type="clientState(c)[1]" :bordered="false">
                <template #icon><n-icon :component="c.connected ? CheckmarkCircle : CloseCircle" /></template>{{ clientState(c)[0] }}
              </n-tag>
            </div>
            <div class="small muted mono path">{{ c.config }}{{ c.config_exists ? '' : ' (будет создан)' }}</div>
            <div class="small muted">{{ c.other_servers.length ? `другие серверы: ${c.other_servers.join(', ')}` : 'других серверов нет' }}</div>
            <div class="row">
              <n-tooltip :disabled="!(app.readonly || (!c.installed && !c.config_exists))">
                <template #trigger>
                  <n-button size="small" type="primary" :secondary="c.connected" :disabled="app.readonly || (!c.installed && !c.config_exists)" @click="connect(c)">{{ c.connected ? 'Обновить' : 'Подключить' }}</n-button>
                </template>
                {{ app.readonly ? 'Только с этого компьютера' : 'Программа не найдена' }}
              </n-tooltip>
              <n-button size="small" secondary type="error" :disabled="app.readonly || !c.connected" @click="disconnect(c)">Отключить</n-button>
              <n-button size="small" quaternary @click="showCmd = showCmd === c.id ? null : c.id"><template #icon><n-icon :component="CodeSlashOutline" /></template>Команда</n-button>
            </div>
            <n-collapse-transition :show="showCmd === c.id">
              <div class="stack" style="gap: 8px">
                <pre class="code">{{ c.command }}</pre>
                <div class="row"><CopyBtn :text="c.command" size="tiny" /><span class="small muted">{{ c.restart }}</span></div>
              </div>
            </n-collapse-transition>
          </div>
          <div class="client">
            <div class="row-between"><b>Любая другая программа</b><n-tag size="small" :bordered="false">JSON</n-tag></div>
            <div class="small muted">Вставь в её конфиг MCP (раздел mcpServers):</div>
            <pre class="code">{{ mcp.snippet }}</pre>
            <div class="row"><CopyBtn :text="mcp.snippet" label="Копировать JSON" /></div>
          </div>
        </div>
      </StateBlock>
    </SectionCard>

    <SectionCard title="Скилл team-orch (SKILL.md)" sub="инструкция для lead: как работать с orchd">
      <StateBlock :loading="!mcp && !mcpErr" :error="mcpErr" @retry="loadMcp">
        <div v-if="mcp" class="skills">
          <div v-for="s in mcp.skills" :key="s.id" class="skill">
            <div class="skill-main">
              <div class="row"><b>{{ s.title }}</b>
                <n-tag size="tiny" :type="s.installed ? (s.up_to_date === false ? 'warning' : 'success') : 'default'" :bordered="false">{{ s.installed ? (s.up_to_date === false ? 'устарел' : 'установлен') : 'не установлен' }}</n-tag>
              </div>
              <div class="small muted mono path">{{ s.path }}</div>
            </div>
            <div class="row">
              <n-button size="small" type="primary" :secondary="s.installed && s.up_to_date !== false" :disabled="app.readonly" @click="skillInstall(s)">{{ s.installed ? 'Обновить' : 'Установить' }}</n-button>
              <n-button size="small" secondary type="error" :disabled="app.readonly || !s.installed" @click="skillRemove(s)">Удалить</n-button>
            </div>
          </div>
        </div>
      </StateBlock>
    </SectionCard>

    <SectionCard title="Хуки Claude Code для lead" sub="чтобы lead не пропускал события: пишу в ~/.claude/settings.json только по кнопке, с diff и копией .bak-время; чужие хуки не трогаю">
      <template #extra><n-button size="small" quaternary @click="loadHooks"><template #icon><n-icon :component="RefreshOutline" /></template></n-button></template>
      <StateBlock :loading="!hooks && !hooksErr" :error="hooksErr" @retry="loadHooks">
        <div v-if="hooks" class="stack" style="gap: 10px">
          <div class="row">
            <n-tag size="small" :bordered="false" :type="hooks.installed ? (hooks.up_to_date ? 'success' : 'warning') : (hooks.partial ? 'warning' : 'default')">
              <template #icon><n-icon :component="hooks.installed ? CheckmarkCircle : CloseCircle" /></template>
              {{ hooks.installed ? (hooks.up_to_date ? 'установлены' : 'устарели') : (hooks.partial ? 'установлены частично' : 'не установлены') }}
            </n-tag>
            <span class="small muted mono path">{{ hooks.path }}{{ hooks.exists ? '' : ' (будет создан)' }}</span>
          </div>
          <n-alert v-if="hooks.error" type="error" :show-icon="false">{{ hooks.error }}</n-alert>
          <div class="skills">
            <div v-for="(ev, name) in hooks.events" :key="name" class="skill">
              <div class="skill-main">
                <div class="row"><b class="mono">{{ name }}</b>
                  <n-tag size="tiny" :bordered="false" :type="ev.installed ? (ev.up_to_date ? 'success' : 'warning') : 'default'">{{ ev.installed ? (ev.up_to_date ? 'есть' : 'устарел') : 'нет' }}</n-tag>
                  <span v-if="ev.other_hooks" class="small muted">чужих хуков: {{ ev.other_hooks }}</span>
                </div>
                <div class="small muted">{{ HOOK_HELP[name] }}</div>
              </div>
            </div>
          </div>
          <div class="small muted">Хуки молчат во всех сессиях, где не вызывались инструменты team-orch. Если orchd выключен — ничего не делают.</div>
          <div class="row">
            <n-button size="small" type="primary" :secondary="!!hooks.installed && !!hooks.up_to_date" :disabled="app.readonly || !hooks.scripts_present" @click="hooksInstall">{{ hooks.installed ? 'Обновить хуки' : 'Установить хуки' }}</n-button>
            <n-button size="small" secondary type="error" :disabled="app.readonly || !(hooks.installed || hooks.partial)" @click="hooksRemove">Удалить</n-button>
          </div>
          <div class="small muted">Фоновое ожидание для lead (Claude Code запускает его сам, Bash в фоне):</div>
          <pre class="code">{{ hooks.wait_cmd }}</pre>
          <div class="row"><CopyBtn :text="hooks.wait_cmd" size="tiny" /></div>
        </div>
      </StateBlock>
    </SectionCard>

    <div class="grid-2">
      <SectionCard title="Telegram" sub="эскалации, когда lead не на связи">
        <StateBlock :loading="!tg" :min-height="120">
          <div v-if="tg" class="stack" style="gap: 12px">
            <div class="row">
              <n-tag :type="tg.token_present ? 'success' : 'warning'" :bordered="false" size="small">
                <template #icon><n-icon :component="tg.token_present ? CheckmarkCircle : CloseCircle" /></template>
                токен {{ tg.token_present ? 'задан' : 'не задан' }}
              </n-tag>
              <n-tag :type="tg.active ? 'success' : 'default'" :bordered="false" size="small">{{ tg.active ? 'уведомления работают' : 'уведомления выключены' }}</n-tag>
            </div>
            <div class="small muted">Токен бота хранится только в переменной окружения пользователя <span class="mono">{{ tg.token_env }}</span>, его значение интерфейс не показывает и не хранит.
              Задать: <span class="mono">setx {{ tg.token_env }} "токен-от-BotFather"</span>, затем перезапуск сервиса.</div>
            <div class="tg-form">
              <label class="small">chat_id</label>
              <n-input v-model:value="tgChat" placeholder="например 123456789 или @channel" :disabled="app.readonly" size="small" />
              <label class="sw small"><n-switch v-model:value="tgEnabled" :disabled="app.readonly" size="small" /> включено</label>
              <n-button size="small" type="primary" :disabled="app.readonly || !tgDirty" :loading="tgSaving" @click="saveTg">Сохранить</n-button>
            </div>
            <div class="row small">
              <span>Задержка перед сообщением</span>
              <n-input-number v-model:value="tgDelay" :min="0" :max="3600" :step="30" size="small" :disabled="app.readonly" style="width: 110px" />
              <span>с</span>
              <span class="muted">сообщение уйдёт, только если за это время эскалацию не решили и не подтвердили (ack); доставка lead через ожидание не отменяет. Напоминания: через {{ tg.reminder_min ?? 10 }} мин, не больше {{ tg.max_reminders ?? 3 }} раз.</span>
            </div>
            <div class="row">
              <n-button size="small" secondary :disabled="app.readonly || !tg.token_present" :loading="tgFinding" @click="findChat">Найти chat_id</n-button>
              <span class="small muted">напиши боту /start, потом нажми — покажу чаты из getUpdates</span>
            </div>
            <div v-if="tgChats?.chats?.length" class="skills">
              <div v-for="c in tgChats.chats" :key="c.chat_id" class="skill">
                <div class="skill-main"><div class="row"><b class="mono">{{ c.chat_id }}</b><span class="small muted">{{ c.name || c.username }} · {{ c.type }}{{ c.text ? ' · «' + c.text + '»' : '' }}</span></div></div>
                <n-button size="small" type="primary" :disabled="app.readonly" @click="useChat(c)">Использовать</n-button>
              </div>
            </div>
          </div>
        </StateBlock>
      </SectionCard>

      <SectionCard title="Автозапуск" :sub="as?.platform === 'linux' ? 'юнит systemd --user при входе' : 'задача планировщика Windows при входе'">
        <template #extra><n-button size="small" quaternary @click="loadAs(true)"><template #icon><n-icon :component="RefreshOutline" /></template></n-button></template>
        <StateBlock :loading="!as && !asErr" :error="asErr" @retry="loadAs(true)" :min-height="120">
          <div v-if="as" class="stack" style="gap: 12px">
            <div class="row">
              <n-tag :type="as.task ? 'success' : 'warning'" size="small" :bordered="false">
                <template #icon><n-icon :component="as.task ? CheckmarkCircle : CloseCircle" /></template>
                {{ as.task ? 'автозапуск включён' : (as.supported ? 'автозапуск выключен' : 'не поддерживается') }}
              </n-tag>
              <n-tag v-if="as.task" size="small" :bordered="false">{{ as.task.state === 'Running' ? 'задача работает' : as.task.state }}</n-tag>
              <n-tag :type="as.supervisor_alive ? 'success' : 'default'" size="small" :bordered="false">супервизор {{ as.supervisor_alive ? `PID ${as.supervisor_pid}` : 'не найден' }}</n-tag>
            </div>
            <n-descriptions v-if="as.task" :column="app.isMobile ? 1 : 2" size="small" label-placement="left">
              <n-descriptions-item label="Пользователь">{{ as.task.user }}</n-descriptions-item>
              <n-descriptions-item label="Задержка">{{ as.task.delay?.replace('PT', '').toLowerCase() || '—' }}</n-descriptions-item>
              <n-descriptions-item label="Последний запуск">{{ as.task.last_run ? fmtTime(as.task.last_run) + ' (Самара)' : '—' }}</n-descriptions-item>
              <n-descriptions-item label="Результат">{{ RESULT[as.task.last_result] ?? as.task.last_result }}</n-descriptions-item>
              <n-descriptions-item label="Перезапусков при сбое">{{ as.task.restart_count }}</n-descriptions-item>
              <n-descriptions-item label="Сервер PID">{{ as.server_pid ?? '—' }}</n-descriptions-item>
            </n-descriptions>
            <div class="row">
              <n-button v-if="as.task" size="small" secondary type="error" :disabled="app.readonly || !as.supported" :loading="asBusy" @click="toggleAs(false)">Выключить автозапуск</n-button>
              <n-button v-else size="small" type="primary" :disabled="app.readonly || !as.supported" :loading="asBusy" @click="toggleAs(true)">Включить автозапуск</n-button>
            </div>
            <div v-if="as.platform === 'linux'" class="small muted">Вручную, в каталоге проекта: перезапуск <span class="mono">restart.sh</span>, остановка <span class="mono">stop.sh</span>, автозапуск <span class="mono">install-autostart.sh / uninstall-autostart.sh</span>.</div>
            <div v-else class="small muted">Вручную, в каталоге проекта: перезапуск <span class="mono">restart.ps1</span>, остановка <span class="mono">stop.ps1</span>, автозапуск <span class="mono">autostart-install.ps1 / autostart-remove.ps1</span>.</div>
          </div>
        </StateBlock>
      </SectionCard>
    </div>

    <n-modal :show="!!preview" @update:show="(v: boolean) => { if (!v) preview = null }">
      <n-card style="width: min(820px, 96vw)" :title="preview?.title" size="small" :bordered="false" closable @close="preview = null">
        <div class="stack" style="gap: 10px">
          <div class="small muted">Файл: <span class="mono">{{ preview?.res.path }}</span>. Перед записью будет создана копия <span class="mono">.bak-время</span>.</div>
          <DiffView :diff="String(preview?.res.diff || '')" />
          <div v-if="preview?.note" class="small muted">После: {{ preview.note }}</div>
        </div>
        <template #footer>
          <div class="row" style="justify-content: flex-end"><n-button @click="preview = null">Отмена</n-button><n-button type="primary" :loading="applying" @click="apply">Применить</n-button></div>
        </template>
      </n-card>
    </n-modal>
  </div>
</template>

<style scoped>
.clients { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 330px), 1fr)); gap: 12px; }
.client { border: 1px solid rgba(127,127,127,.2); border-radius: 12px; padding: 12px 14px; display: flex; flex-direction: column; gap: 8px; min-width: 0; }
.path { word-break: break-all; }
.skills { display: flex; flex-direction: column; gap: 10px; }
.skill { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; padding: 6px 0; border-bottom: 1px solid rgba(127,127,127,.13); }
.skill:last-child { border-bottom: none; }
.skill-main { min-width: 0; flex: 1; display: flex; flex-direction: column; gap: 4px; }
.tg-form { display: grid; grid-template-columns: auto 1fr auto auto; gap: 10px; align-items: center; }
.sw { display: inline-flex; align-items: center; gap: 6px; }
@media (max-width: 767px) { .tg-form { grid-template-columns: 1fr; } }
</style>
