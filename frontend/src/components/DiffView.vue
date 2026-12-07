<script setup lang="ts">
import { computed } from 'vue'
const props = defineProps<{ diff: string }>()
const lines = computed(() => (props.diff || '').split('\n').map(l => ({
  l, c: l.startsWith('+++') || l.startsWith('---') ? 'muted' : l.startsWith('+') ? 'diff-add' : l.startsWith('-') ? 'diff-del' : l.startsWith('@@') ? 'diff-hunk' : '',
})))
</script>

<template>
  <pre class="code"><template v-for="(x, i) in lines" :key="i"><span :class="x.c">{{ x.l }}</span>
</template></pre>
</template>
