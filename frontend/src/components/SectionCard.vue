<script setup lang="ts">
import { NCard } from 'naive-ui'
defineProps<{ title?: string; sub?: string; flush?: boolean }>()
</script>

<template>
  <n-card size="small" :content-style="flush ? 'padding: 0' : undefined" class="sc">
    <template v-if="title || $slots.extra" #header>
      <div class="sc-head">
        <div class="sc-titles">
          <span class="sc-title">{{ title }}</span>
          <span v-if="sub" class="sc-sub">{{ sub }}</span>
        </div>
        <div v-if="$slots.extra" class="sc-extra"><slot name="extra" /></div>
      </div>
    </template>
    <slot />
  </n-card>
</template>

<style scoped>
.sc-head { display: flex; align-items: center; justify-content: space-between; gap: 8px 12px; flex-wrap: wrap; }
.sc-titles { display: flex; align-items: baseline; gap: 4px 10px; flex-wrap: wrap; min-width: 0; }
.sc-title { font-weight: 620; font-size: 15px; }
.sc-sub { font-size: 12px; opacity: .58; font-weight: 400; }
.sc-extra { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
</style>
