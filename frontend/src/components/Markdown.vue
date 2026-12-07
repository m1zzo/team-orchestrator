<script setup lang="ts">
import { computed } from 'vue'
import MarkdownIt from 'markdown-it'

const md = new MarkdownIt({ html: false, linkify: true, breaks: true })
const props = defineProps<{ source: string }>()
const html = computed(() => md.render(props.source || ''))
</script>

<template>
  <!-- html:false in markdown-it escapes any raw HTML in briefs -->
  <div class="md" v-html="html" />
</template>

<style>
.md { font-size: 13.5px; line-height: 1.55; word-break: break-word; overflow-wrap: anywhere; }
.md h1 { font-size: 16px; margin: 0 0 8px; }
.md h2, .md h3, .md h4 { font-size: 14px; margin: 14px 0 6px; }
.md p { margin: 6px 0; }
.md ul, .md ol { margin: 6px 0; padding-left: 20px; }
.md li { margin: 2px 0; }
.md code { font-family: var(--mono); font-size: 12px; padding: 1px 5px; border-radius: 4px; background: rgba(127,127,127,.16); }
.md pre { padding: 10px; border-radius: 8px; overflow: auto; background: rgba(127,127,127,.1); }
.md pre code { background: none; padding: 0; }
.md a { color: #6e8bff; }
.md table { border-collapse: collapse; font-size: 12.5px; }
.md td, .md th { border: 1px solid rgba(127,127,127,.25); padding: 3px 8px; }
</style>
