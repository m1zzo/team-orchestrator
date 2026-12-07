<script setup lang="ts">
import { NSpin, NEmpty, NResult, NButton } from 'naive-ui'
defineProps<{ loading?: boolean; error?: string | null; empty?: boolean; emptyText?: string; minHeight?: number }>()
defineEmits<{ retry: [] }>()
</script>

<template>
  <div v-if="error" class="state" :style="{ minHeight: (minHeight ?? 160) + 'px' }">
    <n-result status="error" title="Не удалось загрузить" :description="error" size="small">
      <template #footer><n-button size="small" @click="$emit('retry')">Повторить</n-button></template>
    </n-result>
  </div>
  <div v-else-if="loading && empty !== false" class="state" :style="{ minHeight: (minHeight ?? 160) + 'px' }">
    <n-spin size="medium" />
  </div>
  <div v-else-if="empty" class="state" :style="{ minHeight: (minHeight ?? 120) + 'px' }">
    <n-empty :description="emptyText || 'Нет данных'" />
  </div>
  <n-spin v-else :show="!!loading" :delay="250"><slot /></n-spin>
</template>

<style scoped>
.state { display: flex; align-items: center; justify-content: center; }
</style>
