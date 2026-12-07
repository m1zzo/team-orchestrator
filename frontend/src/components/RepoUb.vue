<script setup lang="ts">
/** Per-repo ub-mode: override stored in orchd config (config.json repo_ub); the repo's own rule (.team-orch.json /
 *  `ub-mode:` in AGENTS.md|CLAUDE.md) is only read, never written. */
import { computed, ref } from 'vue'
import { NSelect, NTag, NTooltip, useMessage } from 'naive-ui'
import { post, errText } from '@/lib/api'
import type { RepoUbInfo } from '@/lib/types'

const props = defineProps<{ path: string; info?: RepoUbInfo | null; disabled?: boolean }>()
const emit = defineEmits<{ saved: [RepoUbInfo] }>()
const msg = useMessage()
const busy = ref(false)
const fileTxt = computed(() => {
  const i = props.info
  if (!i) return ''
  if (i.file_src) return `${i.file_src}: ${i.file ? 'вкл' : 'выкл'}`
  return 'в репо правила нет'
})
const opts = computed(() => [
  { label: `UB: как решит репо (${props.info?.file_src ? (props.info.file ? 'вкл' : 'выкл') : 'выкл'})`, value: 'auto' },
  { label: 'UB вкл для репо', value: 'on' }, { label: 'UB выкл для репо', value: 'off' }])
const value = computed(() => props.info?.override || 'auto')
async function save(v: string) {
  busy.value = true
  try {
    const r = await post<{ ok: boolean; errors?: string[]; ub: RepoUbInfo }>('/api/config/repo_ub', { repo: props.path, ub: v === 'auto' ? null : v })
    if (!r.ok) msg.error((r.errors || []).join('; '))
    else { msg.success('UB для репозитория сохранён'); emit('saved', r.ub) }
  } catch (e) { msg.error(errText(e)) } finally { busy.value = false }
}
</script>

<template>
  <div class="rub">
    <n-select :value="value" :options="opts" size="small" class="sel" :loading="busy" :disabled="disabled || !info" @update:value="save" />
    <n-tooltip><template #trigger><n-tag size="small" :bordered="false" :type="info?.effective === 'on' ? 'success' : 'default'">{{ info?.effective === 'on' ? 'UB' : 'без UB' }}</n-tag></template>
      <div>Итог для новых прогонов: {{ info?.effective === 'on' ? 'вкл' : 'выкл' }} — {{ info?.src }}</div>
      <div>Правило в репо: {{ fileTxt }}<span v-if="info && Object.keys(info.roles || {}).length"> · роли: {{ Object.entries(info.roles).map(([k, v]) => `${k}=${v ? 'on' : 'off'}`).join(', ') }}</span></div>
      <div v-if="info?.skill">В репо есть skill .cursor/skills/ub-mode (сам по себе UB не включает)</div>
      <div v-if="info?.error" style="color: #f5a524">{{ info.error }}</div>
      <div class="small">Выше по приоритету: строка UB в задаче PLAN и ub= у lead в start_run/submit_plan.</div>
    </n-tooltip>
  </div>
</template>

<style scoped>
.rub { display: flex; gap: 6px; align-items: center; flex-shrink: 0; }
.sel { width: 230px; }
</style>
