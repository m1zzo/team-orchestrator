<script setup lang="ts">
import { NCard, NSkeleton, NTooltip, NIcon } from 'naive-ui'
import { HelpCircleOutline } from '@vicons/ionicons5'
defineProps<{ label: string; value: string; sub?: string; hint?: string; accent?: string; loading?: boolean; to?: string }>()
</script>

<template>
  <n-card size="small" class="kpi" :class="{ link: !!to }" :style="{ '--accent': accent || '#5b7cfa' }" @click="to && $router.push(to)">
    <div class="kpi-label">
      <span>{{ label }}</span>
      <n-tooltip v-if="hint" :style="{ maxWidth: '300px' }">
        <template #trigger><n-icon :component="HelpCircleOutline" class="hint" /></template>
        {{ hint }}
      </n-tooltip>
    </div>
    <n-skeleton v-if="loading" text style="width: 70%; height: 30px; margin: 4px 0" />
    <div v-else class="kpi-value num">{{ value }}</div>
    <div v-if="sub" class="kpi-sub"><slot name="sub">{{ sub }}</slot></div>
    <slot />
  </n-card>
</template>

<style scoped>
.kpi { position: relative; overflow: hidden; }
.kpi::before { content: ''; position: absolute; left: 0; top: 0; bottom: 0; width: 3px; background: var(--accent); opacity: .9; }
.kpi.link { cursor: pointer; }
.kpi-label { display: flex; align-items: center; gap: 6px; font-size: 12.5px; opacity: .68; }
.hint { opacity: .7; cursor: help; }
.kpi-value { font-size: 26px; font-weight: 680; letter-spacing: -.3px; margin: 4px 0 2px; line-height: 1.2; }
.kpi-sub { font-size: 12px; opacity: .62; min-height: 16px; }
@media (max-width: 767px) { .kpi-value { font-size: 21px; } }
</style>
