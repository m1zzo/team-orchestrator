<script setup lang="ts">
/** Role mask for ub-mode: empty/"on" = this stage gets UB when the run has it; "off" = never. */
import { computed } from 'vue'
import { NSelect } from 'naive-ui'
import type { UbMode } from '@/lib/types'

const props = defineProps<{ base?: UbMode; disabled?: boolean }>()
const model = defineModel<UbMode | null | undefined>()
const opts = [{ label: 'при UB: получает', value: 'on' }, { label: 'без UB никогда', value: 'off' }]
const value = computed({ get: () => model.value ?? null, set: (v: UbMode | null) => { model.value = v ?? null } })
const ph = computed(() => (props.base === 'on' ? 'UB: получает (схема вкл)' : 'при UB: получает'))
</script>

<template>
  <n-select v-model:value="value" :options="opts" :placeholder="ph" clearable size="small" class="ubsel" :disabled="disabled"
    title="ub-mode team-feature: кодер — тест до кода и разделы ## Tests/## Log; ревьюер — UB-BLOCKER/UB-NOTE; приёмщик — строка [ub]" />
</template>

<style scoped>
.ubsel { width: 190px; }
</style>
