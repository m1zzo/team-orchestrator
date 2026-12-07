<script setup lang="ts">
import { computed, ref } from 'vue'
import { NCard, NTag, NButton, NInput, NCollapseTransition, NTooltip, useDialog, useMessage } from 'naive-ui'
import Markdown from './Markdown.vue'
import { post, errText } from '@/lib/api'
import { fmtAgo, fmtTime } from '@/lib/format'
import { ESC, DECISION, DECISION_TYPE, NOTE_REQUIRED } from '@/lib/labels'
import type { Escalation } from '@/lib/types'

const props = defineProps<{ esc: Escalation; readonly: boolean; help?: Record<string, string>; showRun?: boolean; open?: boolean }>()
const emit = defineEmits<{ resolved: [] }>()
const dialog = useDialog()
const msg = useMessage()
const expanded = ref(!!props.open)
const note = ref('')
const busy = ref<string | null>(null)
const isOpen = computed(() => props.esc.status === 'open')
const codeType = computed(() => (['E6', 'E7', 'E1', 'E9', 'E10'].includes(props.esc.code) ? 'info' : props.esc.code === 'E4' || props.esc.code === 'E3' ? 'warning' : 'error'))

function act(decision: string) {
  if (NOTE_REQUIRED.has(decision) && !note.value.trim()) {
    msg.warning(decision === 'answer' ? 'Напиши ответ в поле примечания' : 'Напиши, что исправить: это уйдёт кодеру как «Указание lead»')
    return
  }
  dialog.create({
    type: decision === 'block' ? 'error' : decision === 'accept' ? 'success' : 'warning',
    title: `${DECISION[decision] || decision}: ${props.esc.code} ${props.esc.run}${props.esc.task ? ' #' + props.esc.task : ''}`,
    content: (props.help?.[decision] || '') + (note.value.trim() ? `\n\nПримечание: ${note.value.trim()}` : ''),
    positiveText: 'Подтвердить', negativeText: 'Отмена',
    onPositiveClick: async () => {
      busy.value = decision
      try {
        const r = await post<{ ok: boolean; error?: string }>('/orch/resolve', { esc_id: props.esc.id, decision, note: note.value.trim() })
        if (r.ok === false) throw new Error(r.error || 'отказ')
        msg.success('Решение принято')
        note.value = ''
        emit('resolved')
      } catch (e) { msg.error(errText(e)) } finally { busy.value = null }
    },
  })
}
</script>

<template>
  <n-card size="small" class="esc" :class="{ resolved: !isOpen }">
    <div class="head">
      <div class="row" style="gap: 6px; min-width: 0">
        <n-tag :type="codeType" size="small" :bordered="false" strong>{{ esc.code }}</n-tag>
        <span class="kind">{{ ESC[esc.code] || esc.kind }}</span>
        <router-link v-if="showRun" :to="`/orchestrator/run/${esc.run}`" class="run-link small">{{ esc.run }}</router-link>
        <span v-if="esc.task" class="small muted">задача #{{ esc.task }}</span>
      </div>
      <n-tooltip>
        <template #trigger><span class="small muted nowrap">{{ fmtAgo(esc.created) }}</span></template>
        {{ fmtTime(esc.created, true) }} (Самара)
      </n-tooltip>
    </div>
    <div class="why">{{ esc.why }}</div>
    <div v-if="isOpen && esc.code === 'E10'" class="small muted" style="margin-top: 6px">Дизайн делается в сессии лида. Сдай его через MCP <span class="mono">submit_design(run, task, path= или summary=)</span> — кодер этой задачи ждёт. «Принять» здесь = пропустить дизайнера или принять CLI-дизайн как есть.</div>
    <div v-if="!isOpen && esc.resolution" class="row small" style="margin-top: 6px">
      <n-tag size="tiny" :type="DECISION_TYPE[esc.resolution.decision] || 'default'" :bordered="false">{{ DECISION[esc.resolution.decision] || esc.resolution.decision }}</n-tag>
      <span class="muted">{{ fmtTime(esc.resolution.ts) }}</span>
      <span v-if="esc.resolution.note" class="muted ellipsis" style="max-width: 420px">«{{ esc.resolution.note }}»</span>
    </div>
    <div class="row" style="margin-top: 8px">
      <n-button v-if="esc.brief" text size="small" type="primary" @click="expanded = !expanded">{{ expanded ? 'Скрыть бриф' : 'Показать бриф' }}</n-button>
    </div>
    <n-collapse-transition :show="expanded">
      <div class="brief"><Markdown :source="esc.brief || ''" /></div>
    </n-collapse-transition>
    <template v-if="isOpen">
      <div v-if="readonly" class="small muted ro">Решения доступны только с этого компьютера (localhost).</div>
      <div v-else class="actions">
        <n-input v-model:value="note" type="textarea" size="small" :autosize="{ minRows: 1, maxRows: 5 }"
                 :placeholder="esc.options.includes('answer') ? 'Ответ роли / примечание' : 'Примечание (для «Повтор с указанием» — что исправить)'" />
        <div class="row">
          <n-tooltip v-for="o in esc.options" :key="o" :style="{ maxWidth: '320px' }">
            <template #trigger>
              <n-button size="small" :type="o === 'accept' ? 'primary' : o === 'block' ? 'error' : 'default'" :secondary="o !== 'accept'"
                        :loading="busy === o" :disabled="!!busy" @click="act(o)">{{ DECISION[o] || o }}</n-button>
            </template>
            {{ help?.[o] || o }}
          </n-tooltip>
        </div>
      </div>
    </template>
  </n-card>
</template>

<style scoped>
.esc { border-left: 3px solid #e5596b; }
.esc.resolved { border-left-color: rgba(127,127,127,.35); opacity: .9; }
.head { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.kind { font-weight: 600; font-size: 13.5px; }
.run-link { color: #6e8bff; text-decoration: none; }
.why { margin-top: 6px; font-size: 13.5px; }
.brief { margin-top: 8px; padding: 10px 12px; border-radius: 8px; background: rgba(127,127,127,.07); max-height: 520px; overflow: auto; }
.actions { display: flex; flex-direction: column; gap: 8px; margin-top: 10px; }
.ro { margin-top: 8px; }
</style>
