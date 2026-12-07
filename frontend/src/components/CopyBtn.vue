<script setup lang="ts">
import { NButton, NIcon, useMessage } from 'naive-ui'
import { CopyOutline } from '@vicons/ionicons5'
const props = defineProps<{ text: string; label?: string; size?: 'tiny' | 'small' | 'medium' }>()
const msg = useMessage()

async function copy() {
  try {
    if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(props.text)
    else {
      // Tailscale http:// is not a secure context: fall back to a hidden textarea.
      const ta = document.createElement('textarea')
      ta.value = props.text
      ta.style.position = 'fixed'; ta.style.opacity = '0'
      document.body.appendChild(ta); ta.select()
      document.execCommand('copy'); ta.remove()
    }
    msg.success('Скопировано')
  } catch {
    msg.error('Не удалось скопировать')
  }
}
</script>

<template>
  <n-button :size="size || 'small'" secondary @click="copy">
    <template #icon><n-icon :component="CopyOutline" /></template>
    {{ label ?? 'Копировать' }}
  </n-button>
</template>
